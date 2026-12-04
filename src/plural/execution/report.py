"""Publish one locally executed TrialExecution to a hosted Trial.

The engine writes each execution to the local store as ``receipt.json``,
``result.json``, ``logs/``, and ``artifacts/`` (with ``episode.jsonl`` when the
Harness ran through ``HarnessEnvironment``). ``publish_execution`` replays that
record through the hosted worker contracts: it opens a hosted execution,
streams episode and log events, uploads artifacts, and reports the terminal
transition with usage, phase timings, and Verifier results.

Every write is idempotent. A hosted execution is keyed by the local Job,
Trial, and execution number, event keys are ``{hosted execution id}:{n}``, and
artifacts are immutable per path, so publishing the same execution twice
records it once. A measurement the local run did not record is omitted, and
the server shows it as not reported. Tokens and cost come from the gateway,
which billed each call; ``request_id`` on each model call links that billed
record to the hosted Trial.

``HostedTracker`` does the same while a Job runs: attached to a ``JobStore``,
it opens each hosted execution when the local one starts, keeps it alive with
heartbeats, and publishes it when it finishes.
"""

from __future__ import annotations

import json
import queue
import threading
import time
from collections.abc import Collection, Iterator, Mapping
from concurrent.futures import Future
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import quote

from plural import __version__
from plural.execution.metering import GatewayUsage
from plural.execution.steps import STEPS_FILE, episode_terminated
from plural.execution.store import JobStore
from plural.harness.episode import EPISODE_FILE, EPISODE_SCHEMA
from plural.hosted import Client
from plural.hosted.api import UPLOAD_TIMEOUT
from plural.jobs import (
    ForkRecord,
    JobPlan,
    JobSpec,
    ProgressEvent,
    TrialResult,
    VerifierResult,
)
from plural.metrics import METRICS_FILE
from plural.rewards import LEDGER_FILE, read_ledger
from plural.usage import TokenUsage, UsageTotals

EVENT_BATCH = 200
LOG_LINES_PER_EVENT = 50
_EPISODE_KINDS = {
    "environment.reset": ("observation", "environment"),
    "environment.step": ("action", "environment"),
    "model.call": ("model_call", "model"),
}
_ROLES = {
    "rendering": "rendering",
    "trajectory": "trajectory",
    "verifier_evidence": "verifier",
    "state": "log",
    "observation": "log",
    "result": "log",
    "episode": "log",
}
"""Hosted roles for the files Plural records about a run. Anything else the
Harness returned is the Agent's ``output``."""
_LOGS = (
    ("stdout.log", "stdout", "harness"),
    ("stderr.log", "stderr", "harness"),
    ("verifier.stdout.log", "stdout", "verifier"),
    ("verifier.stderr.log", "stderr", "verifier"),
)


AgentPin = tuple[str, str]
"""The hosted Agent a local binding ran as: its name and definition hash."""

_FINISHED = {"succeeded", "failed", "cancelled", "awaiting_review"}
_ADVANCE = {"queued": 0, "stale": 0, "provisioning": 1, "running": 2}
_KEY_TIMEOUT_SECONDS = 60.0


@dataclass(frozen=True)
class _KeyRequest:
    """A Trial execution's request for its own gateway key, answered on the tracker's thread."""

    local: tuple[str, int]
    ttl_seconds: int
    reply: Future[str | None]


@dataclass(frozen=True)
class _UsageRequest:
    """What the gateway metered on one execution's key."""

    local: tuple[str, int]
    reply: Future[GatewayUsage | None]


class PublishError(ValueError):
    """The local execution cannot be represented faithfully on the hosted Trial."""


@dataclass(frozen=True)
class Published:
    execution_id: str
    status: str
    events: int
    artifacts: int
    republished: bool = False


def _records(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    records = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            record = json.loads(line)
            if isinstance(record, dict) and record.get("schema") == EPISODE_SCHEMA:
                records.append(record)
    return records


def episode_events(
    records: list[dict[str, Any]], *, stream_id: str, execution_id: str
) -> list[dict[str, Any]]:
    """Map episode records onto hosted progress events, keeping causal links.

    An Environment step's parent is the model call that opened its turn.
    """
    events: list[dict[str, Any]] = []
    opener: dict[int, str] = {}
    for record in records:
        mapped = _EPISODE_KINDS.get(str(record.get("kind")))
        if mapped is None:
            continue
        kind, component = mapped
        sequence = int(record["sequence"])
        key = f"{execution_id}:episode:{sequence}"
        turn = record.get("turn")
        parent = None
        if isinstance(turn, int):
            if kind == "model_call":
                opener.setdefault(turn, key)
            else:
                parent = opener.get(turn)
        payload = {
            name: value
            for name, value in record.items()
            if name not in {"schema", "kind", "sequence", "turn", "started_at", "ended_at"}
        }
        message = (
            str(record.get("action") or "step")
            if kind == "action"
            else str(record.get("model") or "model call")
            if kind == "model_call"
            else "reset"
        )
        events.append(
            {
                "stream_type": "trial",
                "stream_id": stream_id,
                "ingest_key": key,
                "timestamp": record["started_at"],
                "ended_at": record.get("ended_at"),
                "kind": kind,
                "phase": "agent_execution",
                "message": message,
                "payload": payload,
                "execution_id": execution_id,
                "source_sequence": sequence,
                "parent_key": parent,
                "turn": turn if isinstance(turn, int) else None,
                "component": component,
            }
        )
    return events


def log_events(
    logs: Path, *, stream_id: str, execution_id: str, timestamp: str, offset: int
) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    for name, stream, component in _LOGS:
        path = logs / name
        if not path.exists():
            continue
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        for start in range(0, len(lines), LOG_LINES_PER_EVENT):
            chunk = "\n".join(lines[start : start + LOG_LINES_PER_EVENT])
            events.append(
                {
                    "stream_type": "trial",
                    "stream_id": stream_id,
                    "ingest_key": f"{execution_id}:log:{name}:{start}",
                    "timestamp": timestamp,
                    "kind": "log",
                    "phase": "verification" if component == "verifier" else "agent_execution",
                    "message": "",
                    "payload": {"stream": stream, "chunk": chunk},
                    "execution_id": execution_id,
                    "source_sequence": offset + len(events),
                    "component": component,
                }
            )
    return events


def agent_usage(records: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Total the model calls an episode recorded. ``None`` when there were none.

    ``model_calls`` lists each call with the gateway's ``request_id``, which the
    service uses to attach the gateway's billed usage record to the Trial.
    """
    totals = UsageTotals()
    calls: list[dict[str, Any]] = []
    for record in records:
        if record.get("kind") != "model.call":
            continue
        raw = record.get("usage")
        usage = TokenUsage.model_validate(raw) if isinstance(raw, dict) else TokenUsage()
        totals = totals.add(usage)
        calls.append(
            {
                "model": record.get("model"),
                "started_at": record.get("started_at"),
                "duration_ms": record.get("duration_ms"),
                "input_tokens": usage.input_tokens,
                "output_tokens": usage.output_tokens,
                "cached_input_tokens": usage.cached_input_tokens,
                "reasoning_tokens": usage.reasoning_tokens,
                "tool_calls": len(record.get("tool_calls") or ()),
                "cost_usd": usage.cost_usd,
                "request_id": record.get("request_id"),
                "error": record.get("error"),
            }
        )
    if totals.calls == 0:
        return None
    return {
        "input_tokens": totals.input_tokens,
        "output_tokens": totals.output_tokens,
        "cached_input_tokens": totals.cached_input_tokens,
        "calls": totals.calls,
        "calls_missing_tokens": totals.calls_missing_tokens,
        "calls_missing_cost": totals.calls_missing_cost,
        "cost_usd": totals.cost_usd,
        "model_calls": calls,
    }


def _hosted_results(
    results: tuple[VerifierResult, ...], pins: list[Mapping[str, Any]]
) -> list[dict[str, Any]]:
    by_digest = {str(pin.get("content_hash")): pin for pin in pins}
    out = []
    for result in results:
        pin = by_digest.get(result.verifier_digest)
        if pin is None:
            raise PublishError(
                f"Verifier {result.verifier_name} ran at {result.verifier_digest}, which "
                "the hosted Trial does not pin. Push the same Verifier revision first."
            )
        if result.status == "awaiting_review":
            continue
        out.append(
            {
                "verifier_revision_id": pin["revision_id"],
                "verifier_name": result.verifier_name,
                "verifier_digest": result.verifier_digest,
                "kind": result.kind,
                "status": result.status,
                "score": result.score,
                "scores": dict(result.scores),
                **({"seats": dict(result.seats)} if result.seats else {}),
                "evidence": list(result.evidence),
                "feedback": result.feedback,
                "started_at": result.started_at.isoformat() if result.started_at else None,
                "completed_at": result.completed_at.isoformat() if result.completed_at else None,
            }
        )
    return out


def _host_steps(artifacts: Path) -> list[dict[str, Any]] | None:
    path = artifacts / STEPS_FILE
    if not path.is_file():
        return None
    steps: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(row, dict):
            steps.append(row)
    return steps


def _outcome(artifacts: Path, records: list[dict[str, Any]]) -> dict[str, Any]:
    """How the episode ended.

    The stop reason is the Harness's, from ``result.json``. With Apps, whether
    the Environment ended and the step reward total come from the App host's
    ``steps.jsonl``, since the Harness is the code under test.
    """
    path = artifacts / "result.json"
    reported: dict[str, Any] = {}
    if path.exists():
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            raw = None
        if isinstance(raw, dict):
            reported = raw
    outcome: dict[str, Any] = {
        key: reported[key]
        for key in ("stop_reason", "terminated", "truncated", "total_reward")
        if key in reported
    }
    rewards = [
        record["reward"]
        for record in records
        if record.get("kind") == "environment.step"
        and isinstance(record.get("reward"), (int, float))
    ]
    if "total_reward" not in outcome and rewards:
        outcome["total_reward"] = float(sum(rewards))
    steps = _host_steps(artifacts)
    if steps is not None:
        outcome["terminated"], outcome["truncated"] = episode_terminated(steps)
        outcome["total_reward"] = float(sum(float(step.get("reward") or 0) for step in steps))
    return outcome


def _batches(items: list[dict[str, Any]]) -> Iterator[list[dict[str, Any]]]:
    for start in range(0, len(items), EVENT_BATCH):
        yield items[start : start + EVENT_BATCH]


def execution_key(job_id: str, trial_id: str, execution_id: int) -> str:
    """Idempotency key of one local execution, known before it starts."""
    return f"local:{job_id}:{trial_id}:{execution_id}"


def agent_pins(spec: JobSpec) -> dict[str, AgentPin]:
    """Each Agent binding of ``spec`` as the hosted Agent of the same definition."""
    return {
        binding.content_hash: (binding.name, binding.agent.content_hash) for binding in spec.agents
    }


def _advance(client: Client, execution_id: str, status: str, worker_id: str, until: str) -> str:
    """Move a hosted execution forward through provisioning to ``until``."""
    steps = ("provisioning", "running")
    if status not in _ADVANCE or _ADVANCE[status] > steps.index(until):
        return status
    for step in steps[_ADVANCE[status] : steps.index(until) + 1]:
        client.request(
            "POST",
            f"/trial-executions/{quote(execution_id)}/transition",
            json={"status": step, "worker_id": worker_id},
        )
    return until


def publish_execution(
    client: Client,
    trial_id: str,
    execution_root: Path,
    *,
    worker_id: str = "local",
    agent_definition: str | None = None,
    seat_definitions: Mapping[str, str] | None = None,
    republish: bool = False,
) -> Published:
    """Report one local execution directory as an execution of hosted ``trial_id``.

    A receipt records the Agent binding's digest; the hosted pin is the Agent
    definition's. Pass ``agent_definition`` so the two can be compared, and for a
    Trial several Agents share, ``seat_definitions``: each binding's digest to its
    Agent definition's, which the hosted seats are planned with.

    An execution the hosted Trial already finished is left as it is, unless
    ``republish``: then its report is sent again, so the hosted Trial's outcome,
    seats, score, and gates are derived from what the local execution holds now.
    Its events and files are not sent again.
    """
    result = TrialResult.model_validate_json(
        (execution_root / "result.json").read_text(encoding="utf-8")
    )
    receipt = result.receipt
    trial = client.trials.get(trial_id)
    pins = trial.get("pins") or {}
    for label, local, hosted in (
        ("Environment", receipt.environment_digest, pins.get("environment")),
        ("Agent", agent_definition or receipt.agent_digest, pins.get("agent")),
    ):
        if hosted and local != hosted:
            raise PublishError(f"{label} {local} does not match the hosted pin {hosted}")
    verifier_results = _hosted_results(result.verifier_results, list(pins.get("verifiers") or []))

    execution = client.trials.create_execution(
        trial_id,
        idempotency_key=execution_key(receipt.job_id, receipt.trial_id, receipt.execution_id),
        worker_id=worker_id,
    )
    execution_id = str(execution["id"])
    path = f"/trial-executions/{quote(execution_id)}"
    status = str(execution.get("status") or "queued")
    artifacts_root = execution_root / "artifacts"
    records = _records(artifacts_root / EPISODE_FILE)
    if status in {"succeeded", "failed", "cancelled", "awaiting_review"}:
        if not republish:
            return Published(execution_id, status, 0, 0)
        body = _final_body(
            result,
            _report(result, artifacts_root, records, worker_id, seat_definitions),
            verifier_results,
        )
        done = client.request("POST", f"{path}/transition", json={**body, "republish": True})
        return Published(execution_id, str(done.get("status") or status), 0, 0, True)
    status = _advance(client, execution_id, status, worker_id, "running")

    events = episode_events(records, stream_id=trial_id, execution_id=execution_id)
    started = receipt.started_at or receipt.completed_at
    if started is not None:
        events += log_events(
            execution_root / "logs",
            stream_id=trial_id,
            execution_id=execution_id,
            timestamp=started.isoformat(),
            offset=len(records),
        )
    for batch in _batches(events):
        client.request("POST", "/events/batch", json={"events": batch})

    manifest_path = artifacts_root / "manifest.json"
    manifest = (
        json.loads(manifest_path.read_text(encoding="utf-8")).get("artifacts", [])
        if manifest_path.exists()
        else []
    )
    uploaded = 0
    for entry in manifest:
        relative = str(entry["path"])
        client.request(
            "POST",
            f"{path}/artifacts",
            params={
                "path": relative,
                "role": _ROLES.get(str(entry.get("role")), "output"),
                "producer": "harness",
            },
            content=artifacts_root / relative,
            content_type=str(entry.get("media_type") or "application/octet-stream"),
            timeout=UPLOAD_TIMEOUT,
        )
        uploaded += 1

    report = _report(result, artifacts_root, records, worker_id, seat_definitions)
    if result.status in {"succeeded", "awaiting_review"}:
        client.request("POST", f"{path}/transition", json={"status": "verifying"})
    done = client.request(
        "POST", f"{path}/transition", json=_final_body(result, report, verifier_results)
    )
    return Published(execution_id, str(done.get("status") or result.status), len(events), uploaded)


def _report(
    result: TrialResult,
    artifacts_root: Path,
    records: list[dict[str, Any]],
    worker_id: str,
    seat_definitions: Mapping[str, str] | None,
) -> dict[str, Any]:
    """What a finished execution reports: its outcome, usage, seats, and metrics."""
    receipt = result.receipt
    usage: dict[str, Any] = {}
    agent = agent_usage(records)
    if agent is not None:
        usage["agent"] = agent
    elif receipt.cost_usd is not None:
        usage["agent"] = {"cost_usd": receipt.cost_usd}
    report: dict[str, Any] = {
        **_outcome(artifacts_root, records),
        "credentials": [item.model_dump(mode="json") for item in result.credentials],
        "usage": usage,
        "phases": [phase.model_dump(mode="json") for phase in receipt.phases],
        "timings": dict(receipt.timings),
        "runtime": {
            "plural_version": __version__,
            "provider": receipt.runtime_provider,
            "worker": worker_id,
            **({"app_isolation": result.app_isolation} if result.app_isolation else {}),
        },
    }
    if result.seed is not None:
        report["seed"] = result.seed
    if result.reward_failures:
        report["reward_failures"] = [
            item.model_dump(mode="json") for item in result.reward_failures
        ]
    if result.integrity:
        report["integrity"] = [item.model_dump(mode="json") for item in result.integrity]
    if result.metrics:
        report["metrics"] = dict(result.metrics)
    if result.metric_failures:
        report["metric_failures"] = [
            item.model_dump(mode="json") for item in result.metric_failures
        ]
    if result.trust is not None:
        report["trust"] = result.trust.model_dump(mode="json")
    if result.tools_offered:
        report["tools_offered"] = list(result.tools_offered)
    if result.fork is not None:
        report["fork"] = fork_report(result.fork)
    if result.model_identity is not None:
        report["model_identity"] = result.model_identity.model_dump(mode="json")
    if result.environment_cost_usd is not None:
        report["environment_cost_usd"] = result.environment_cost_usd
    if result.resumed is not None:
        report["resumed"] = result.resumed.model_dump(mode="json")
    if result.seats:
        hashes = seat_definitions or {}
        report["seats"] = [
            {
                **item.model_dump(mode="json"),
                "agent_digest": hashes.get(item.agent_digest, item.agent_digest),
            }
            for item in result.seats
        ]
        report["seat_isolation"] = result.seat_isolation
    return report


def _final_body(
    result: TrialResult, report: dict[str, Any], verifier_results: list[dict[str, Any]]
) -> dict[str, Any]:
    """The transition that finishes a hosted execution with ``report``."""
    if result.status in {"succeeded", "awaiting_review"}:
        return {"status": "succeeded", "result": report, "verifier_results": verifier_results}
    return {
        "status": result.status,
        "result": report,
        "error_code": result.error_code,
        "error_message": result.error_message,
    }


def fork_report(fork: ForkRecord) -> dict[str, Any]:
    """A fork record as the hosted project reads it: the original by its hosted id.

    Returns:
        The record, with ``of_trial_id`` the hosted Trial's when it was recorded.
    """
    payload = fork.model_dump(mode="json", exclude_none=True)
    hosted = payload.pop("of_hosted_trial_id", None)
    return {**payload, "of_trial_id": hosted} if hosted else payload


_HostedKey = tuple[str, str, int]


def _hosted_trials(client: Client, hosted_job_id: str) -> dict[_HostedKey, str]:
    """Each hosted Trial by its Task's name, its Agent's content hash, and attempt.

    The pins hold the Task's name and the Agent's hash, never a display title.
    A server that returns no pins is keyed by the names it does return.
    """
    found: dict[_HostedKey, str] = {}
    for item in client.jobs.trials(hosted_job_id):
        attempt = int(item["attempt"])
        pins = item.get("pins")
        pins = pins if isinstance(pins, dict) else {}
        task = pins.get("task")
        task = task if isinstance(task, dict) else {}
        if task.get("name") and pins.get("agent"):
            found[(str(task["name"]), str(pins["agent"]), attempt)] = str(item["id"])
        found.setdefault(
            (str(item.get("task_name")), str(item.get("agent_name")), attempt), str(item["id"])
        )
    return found


def _find_hosted(
    hosted: Mapping[_HostedKey, str], task: str, pin: AgentPin | None, attempt: int
) -> str | None:
    """The hosted Trial for one local Trial: by Agent hash, else by hosted Agent name."""
    name, digest = pin if pin is not None else ("", "")
    return (digest and hosted.get((task, digest, attempt))) or hosted.get((task, name, attempt))


def _result_key(result: TrialResult, pins: Mapping[str, AgentPin]) -> _HostedKey:
    """A local result's Task, hosted Agent name, and attempt, as people read them.

    A Trial several Agents share is the first seat's Agent's.
    """
    receipt = result.receipt
    pin = _agent_pin(receipt.agent_digest, pins)
    return (receipt.task_pin.name, pin[0] if pin else "", receipt.attempt)


def _result_target(
    hosted: Mapping[_HostedKey, str], result: TrialResult, pins: Mapping[str, AgentPin]
) -> str | None:
    receipt = result.receipt
    return _find_hosted(
        hosted, receipt.task_pin.name, _agent_pin(receipt.agent_digest, pins), receipt.attempt
    )


def _agent_pin(digest: str, pins: Mapping[str, AgentPin]) -> AgentPin | None:
    """The hosted Agent a local result ran as.

    A binding's digest covers its whole Harness package, so a Job run before a
    Plural upgrade that added a package field records a digest its reloaded
    spec no longer computes. A Job with one Agent is still that Agent's.
    """
    if digest in pins:
        return pins[digest]
    distinct = set(pins.values())
    return next(iter(distinct)) if len(distinct) == 1 else None


def publish_job(
    client: Client,
    store: JobStore,
    local_job_id: str,
    hosted_job_id: str,
    *,
    worker_id: str = "local",
    agents: Mapping[str, AgentPin] | None = None,
    republish: bool = False,
) -> list[Published]:
    """Publish every execution of a local Job to the hosted Job with the same plan.

    Trials are matched on Task name, Agent content hash, and attempt. Every local
    execution, including failed ones, becomes a hosted execution in order, so
    retries and their cost are kept. ``agents`` maps each local Agent binding
    to the hosted Agent it ran as; by default, the Agent of the same name and
    definition. With ``republish``, executions already published are reported
    again (see ``publish_execution``).
    """
    pins = dict(agents) if agents is not None else agent_pins(store.load_spec(local_job_id))
    hosted = _hosted_trials(client, hosted_job_id)
    published: list[Published] = []
    trials_root = store.job_path(local_job_id) / "trials"
    for trial_root in sorted(path for path in trials_root.iterdir() if path.is_dir()):
        executions = sorted(
            (path for path in (trial_root / "executions").iterdir() if path.name.isdigit()),
            key=lambda path: int(path.name),
        )
        for execution_root in executions:
            outcome = TrialResult.model_validate_json(
                (execution_root / "result.json").read_text(encoding="utf-8")
            )
            receipt = outcome.receipt
            _, definition = _agent_pin(receipt.agent_digest, pins) or ("", None)
            target = _result_target(hosted, outcome, pins)
            if target is None:
                key = _result_key(outcome, pins)
                raise PublishError(
                    f"No hosted Trial for Task {key[0]} attempt {key[2]} with Agent {key[1]}"
                )
            published.append(
                publish_execution(
                    client,
                    target,
                    execution_root,
                    worker_id=worker_id,
                    agent_definition=definition,
                    seat_definitions={digest: pin[1] for digest, pin in pins.items()},
                    republish=republish,
                )
            )
    return published


def publish_rewards(
    client: Client,
    store: JobStore,
    local_job_id: str,
    hosted_job_id: str,
    *,
    trial_ids: Collection[str] | None = None,
    agents: Mapping[str, AgentPin] | None = None,
) -> int:
    """Add each execution's reward ledger to its hosted Trial's ledger.

    Use this after ``plural verifier apply`` appends to a pushed Job's ledgers.
    The hosted ledger keeps each record once, so publishing again adds only
    new records. Executions not yet published are skipped; ``publish_job``
    sends their whole ledger with them.

    Returns:
        How many records the hosted ledgers did not have.
    """
    pins = dict(agents) if agents is not None else agent_pins(store.load_spec(local_job_id))
    hosted = _hosted_trials(client, hosted_job_id)
    added = 0
    trials_root = store.job_path(local_job_id) / "trials"
    for trial_root in sorted(path for path in trials_root.iterdir() if path.is_dir()):
        if trial_ids is not None and trial_root.name not in trial_ids:
            continue
        for execution_root in sorted(
            (path for path in (trial_root / "executions").iterdir() if path.name.isdigit()),
            key=lambda path: int(path.name),
        ):
            ledger = read_ledger(execution_root / "artifacts" / LEDGER_FILE)
            if not ledger:
                continue
            outcome = TrialResult.model_validate_json(
                (execution_root / "result.json").read_text(encoding="utf-8")
            )
            receipt = outcome.receipt
            target = _result_target(hosted, outcome, pins)
            if target is None:
                continue
            execution = client.trials.create_execution(
                target,
                idempotency_key=execution_key(
                    receipt.job_id, receipt.trial_id, receipt.execution_id
                ),
            )
            response = client.trials.add_rewards(
                target,
                [item.model_dump(mode="json") for item in ledger],
                execution_id=str(execution["id"]),
            )
            added += int(response.get("added") or 0)
    return added


def publish_metric_points(
    client: Client,
    store: JobStore,
    local_job_id: str,
    hosted_job_id: str,
    *,
    verifier: str,
    version: str,
    trial_ids: Collection[str] | None = None,
    agents: Mapping[str, AgentPin] | None = None,
) -> int:
    """Send one Verifier version's running metric points to each hosted Trial.

    Use this after ``plural verifier apply`` stores them in a pushed Job's
    ``metrics.jsonl``. The hosted Trial keeps one set per Verifier version, so
    publishing again stores nothing new.

    Returns:
        How many points the hosted Trials stored.
    """
    pins = dict(agents) if agents is not None else agent_pins(store.load_spec(local_job_id))
    hosted = _hosted_trials(client, hosted_job_id)
    stored = 0
    trials_root = store.job_path(local_job_id) / "trials"
    for trial_root in sorted(path for path in trials_root.iterdir() if path.is_dir()):
        if trial_ids is not None and trial_root.name not in trial_ids:
            continue
        for execution_root in sorted(
            (path for path in (trial_root / "executions").iterdir() if path.name.isdigit()),
            key=lambda path: int(path.name),
        ):
            path = execution_root / "artifacts" / METRICS_FILE
            points = [
                line
                for line in (
                    json.loads(text)
                    for text in (path.read_text("utf-8").splitlines() if path.is_file() else ())
                    if text.strip()
                )
                if line.get("verifier") == verifier and line.get("version") == version
            ]
            if not points:
                continue
            outcome = TrialResult.model_validate_json(
                (execution_root / "result.json").read_text(encoding="utf-8")
            )
            receipt = outcome.receipt
            target = _result_target(hosted, outcome, pins)
            if target is None:
                continue
            execution = client.trials.create_execution(
                target,
                idempotency_key=execution_key(
                    receipt.job_id, receipt.trial_id, receipt.execution_id
                ),
            )
            response = client.trials.add_metric_points(
                target,
                points,
                verifier=verifier,
                version=version,
                execution_id=str(execution["id"]),
            )
            stored += int(response.get("stored") or 0)
    return stored


class HostedTracker:
    """Report a local Job to its hosted client Job while it runs.

    Pass :meth:`observe` as the ``JobStore``'s ``on_event``. Reporting runs on
    one background thread, so the engine never waits on the network, and each
    request is idempotent: ``publish_job`` finishes anything tracking could
    not. A failure is recorded in ``errors`` and never stops the local run.

    Args:
        client: Hosted API addressed to the project that holds the Job.
        store: The store the local Job writes to.
        spec: The local Job.
        plan: The local Job's plan, as the runner computed it.
        hosted_job_id: The hosted Job, created with executor ``client``.
        agents: Each local Agent binding's hosted Agent, as ``agent_pins``.
        heartbeat_seconds: How often running executions report liveness.
    """

    def __init__(
        self,
        client: Client,
        store: JobStore,
        spec: JobSpec,
        plan: JobPlan,
        hosted_job_id: str,
        *,
        agents: Mapping[str, AgentPin],
        heartbeat_seconds: float = 15.0,
    ) -> None:
        self.client = client
        self.store = store
        self.job_id = plan.job_id
        self.hosted_job_id = hosted_job_id
        self.worker_id = f"plural-cli:{plan.job_id}"
        self.errors: list[str] = []
        self._agents = {
            binding.agent_id: agents[binding.content_hash]
            for binding in spec.agents
            if binding.content_hash in agents
        }
        self._seat_definitions = {digest: pin[1] for digest, pin in agents.items()}
        self._local = {trial.trial_id: trial for trial in plan.trials}
        self._heartbeat_seconds = heartbeat_seconds
        self._queue: queue.Queue[ProgressEvent | _KeyRequest | _UsageRequest | None] = queue.Queue()
        self._hosted: dict[_HostedKey, str] | None = None
        self._executions: dict[tuple[str, int], str] = {}
        self._active: set[str] = set()
        self._last_beat = time.monotonic()
        self._thread = threading.Thread(target=self._run, name="plural-tracker", daemon=True)
        self._thread.start()

    def observe(self, event: ProgressEvent) -> None:
        """Queue one local progress event for reporting."""
        self._queue.put(event)

    def close(self, *, cancelled: bool = False) -> list[str]:
        """Report everything queued, then stop.

        ``cancelled`` also cancels the hosted Job, for a local run that was
        interrupted before every Trial finished.

        Returns:
            The reporting errors, if any.
        """
        self._queue.put(None)
        self._thread.join()
        if cancelled:
            try:
                self.client.jobs.cancel(self.hosted_job_id)
            except Exception as exc:  # noqa: BLE001
                self._fail(exc)
        return list(self.errors)

    def gateway_key(self, trial_id: str, execution_id: int, ttl_seconds: int) -> str | None:
        """A gateway key for one local execution's hosted twin, or None if it has none.

        The tracker mints it in turn, after the hosted execution it serves is
        created. A run that cannot mint one keeps its own key for its Harness and
        gives an External Agent no gateway at all.
        """
        request = _KeyRequest((trial_id, execution_id), ttl_seconds, Future())
        self._queue.put(request)
        try:
            return request.reply.result(timeout=_KEY_TIMEOUT_SECONDS)
        except TimeoutError:
            return None

    def gateway_usage(self, trial_id: str, execution_id: int) -> GatewayUsage | None:
        """What the gateway metered on one local execution's key: calls, tokens, and cost.

        Returns:
            The totals, or ``None`` when the execution has no hosted twin or they
            could not be read.
        """
        request = _UsageRequest((trial_id, execution_id), Future())
        self._queue.put(request)
        try:
            return request.reply.result(timeout=_KEY_TIMEOUT_SECONDS)
        except TimeoutError:
            return None

    def _metered(self, request: _UsageRequest) -> GatewayUsage | None:
        hosted = self._executions.get(request.local)
        if hosted is None:
            return None
        try:
            return GatewayUsage.from_json(self.client.trials.gateway_usage(hosted))
        except Exception:  # noqa: BLE001 - unmetered usage is missing, not a failure
            return None

    def _mint(self, request: _KeyRequest) -> str | None:
        hosted = self._executions.get(request.local)
        if hosted is None:
            return None
        try:
            return self.client.trials.gateway_key(hosted, ttl_seconds=request.ttl_seconds)
        except Exception as exc:  # noqa: BLE001
            self._fail(exc)
            return None

    def _run(self) -> None:
        while True:
            try:
                event = self._queue.get(timeout=self._heartbeat_seconds)
            except queue.Empty:
                self._beat()
                continue
            if event is None:
                return
            if isinstance(event, _KeyRequest):
                event.reply.set_result(self._mint(event))
                continue
            if isinstance(event, _UsageRequest):
                event.reply.set_result(self._metered(event))
                continue
            try:
                self._handle(event)
            except Exception as exc:  # noqa: BLE001
                self._fail(exc)
            if time.monotonic() - self._last_beat >= self._heartbeat_seconds:
                self._beat()

    def _target(self, trial_id: str) -> str | None:
        trial = self._local.get(trial_id)
        if trial is None:
            return None
        if self._hosted is None:
            self._hosted = _hosted_trials(self.client, self.hosted_job_id)
        pin = self._agents.get(trial.agent_id) or (trial.agent_name, "")
        return _find_hosted(self._hosted, trial.task_pin.name, pin, trial.attempt)

    def _handle(self, event: ProgressEvent) -> None:
        if event.trial_id is None or event.execution_id is None:
            return
        target = self._target(event.trial_id)
        if target is None:
            raise PublishError(f"No hosted Trial for local Trial {event.trial_id}")
        local = (event.trial_id, event.execution_id)
        if event.type == "provisioning":
            record = self.client.trials.create_execution(
                target,
                idempotency_key=execution_key(self.job_id, *local),
                worker_id=self.worker_id,
            )
            execution_id = str(record["id"])
            _advance(
                self.client,
                execution_id,
                str(record.get("status") or "queued"),
                self.worker_id,
                "provisioning",
            )
            self._executions[local] = execution_id
            self._active.add(execution_id)
        elif event.type == "environment_ready" and local in self._executions:
            _advance(
                self.client, self._executions[local], "provisioning", self.worker_id, "running"
            )
        elif event.type in _FINISHED:
            root = (
                self.store.trial_path(event.trial_id, self.job_id)
                / "executions"
                / str(event.execution_id)
            )
            if not (root / "result.json").exists():
                return
            pin = self._agents.get(self._local[event.trial_id].agent_id)
            published = publish_execution(
                self.client,
                target,
                root,
                worker_id=self.worker_id,
                agent_definition=pin[1] if pin is not None else None,
                seat_definitions=self._seat_definitions,
            )
            self._active.discard(published.execution_id)

    def _beat(self) -> None:
        self._last_beat = time.monotonic()
        if not self._active:
            return
        try:
            self.client.request(
                "POST",
                "/workers/heartbeat",
                json={
                    "worker_id": self.worker_id,
                    "status": "active",
                    "capabilities": {"client": "plural-cli", "plural_version": __version__},
                    "execution_ids": sorted(self._active),
                },
            )
        except Exception as exc:  # noqa: BLE001
            self._fail(exc)

    def _fail(self, exc: Exception) -> None:
        message = str(exc) or type(exc).__name__
        if message not in self.errors and len(self.errors) < 20:
            self.errors.append(message)


__all__ = [
    "AgentPin",
    "HostedTracker",
    "PublishError",
    "Published",
    "agent_pins",
    "execution_key",
    "publish_execution",
    "publish_job",
    "publish_metric_points",
    "publish_rewards",
]
