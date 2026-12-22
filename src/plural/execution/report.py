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

import contextlib
import json
import math
import queue
import shutil
import threading
import time
from collections import deque
from collections.abc import Callable, Collection, Iterator, Mapping
from concurrent.futures import Future
from concurrent.futures import TimeoutError as FutureTimeout
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote

from plural import __version__
from plural.execution.engine.collect import _stored_record
from plural.execution.journal import METRIC_FAILURES_FILE, live_folder
from plural.execution.metering import GatewayUsage
from plural.execution.steps import (
    STEPS_FILE,
    episode_terminated,
    host_matched,
    host_unverified,
    step_number,
)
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
from plural.rewards import LEDGER_FILE, event_id, read_ledger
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
    records: list[dict[str, Any]],
    *,
    stream_id: str,
    execution_id: str,
    opener: dict[int, str] | None = None,
) -> list[dict[str, Any]]:
    """Map episode records onto hosted progress events, keeping causal links.

    An Environment step's parent is the model call that opened its turn.
    ``opener`` holds each turn's opening model call; pass the same dict for
    each part of one episode read in order, and the parents match the whole
    episode's.
    """
    events: list[dict[str, Any]] = []
    opener = {} if opener is None else opener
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
                "type": result.type,
                "status": result.status,
                "score": result.score,
                "checks": dict(result.checks),
                **({"seats": dict(result.seats)} if result.seats else {}),
                **({"seat_scores": dict(result.seat_scores)} if result.seat_scores else {}),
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


def _outcome(artifacts: Path) -> dict[str, Any]:
    """How the episode ended.

    The stop reason is the Harness's, from ``result.json``. With Apps, whether
    the Environment ended comes from the App host's ``steps.jsonl``, since the
    Harness is the code under test.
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
        key: reported[key] for key in ("stop_reason", "terminated", "truncated") if key in reported
    }
    steps = _host_steps(artifacts)
    if steps is not None:
        outcome["terminated"], outcome["truncated"] = episode_terminated(steps)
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
    sent: Collection[str] = (),
) -> Published:
    """Report one local execution directory as an execution of hosted ``trial_id``.

    A receipt records the Agent binding's digest; the hosted pin is the Agent
    definition's. Pass ``agent_definition`` so the two can be compared, and for a
    Trial several Agents share, ``seat_definitions``: each binding's digest to its
    Agent definition's, which the hosted seats are planned with. ``sent`` names
    the events already posted while the execution ran, which are not sent again.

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
    if sent:
        skip = set(sent)
        events = [event for event in events if event["ingest_key"] not in skip]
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
        **_outcome(artifacts_root),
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
        # A party whose seat failed was still graded; the other seats keep their scores.
        **({"verifier_results": verifier_results} if verifier_results else {}),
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


LIVE_KINDS = ("measurement", "status", "version", "harness_fallback")
"""The event kinds a live run adds. The hosted service fans them out to the live
run's stream; ``model_call`` and ``action`` reach it as one-line summaries."""
_LIVE_COMPONENTS = {
    "measurement": "environment",
    "status": "runtime",
    "version": "agent",
    "harness_fallback": "harness",
}
LIVE_EVENTS_PER_SECOND = 20.0
"""At most how many streamed records one execution posts per second, by default."""
_LIVE_BACKLOG = 5000
"""Streamed records one execution may have waiting; the rest go when it finishes."""


def _live_message(kind: str, payload: Mapping[str, Any]) -> str:
    if kind == "measurement":
        value = payload.get("value")
        return f"{payload.get('metric')}: {'not measured' if value is None else value}"
    if kind == "status":
        reason = payload.get("reason")
        return f"{payload.get('state')}{f' ({reason})' if reason else ''}"
    if kind == "version":
        return f"version {str(payload.get('version') or '')[:12]}"
    if kind == "harness_fallback":
        return f"Harness fell back to {payload.get('using')}"
    return kind


def live_event(
    kind: str,
    payload: dict[str, Any],
    *,
    stream_id: str,
    execution_id: str,
    ingest_key: str,
    timestamp: str,
) -> dict[str, Any]:
    """One live run event for a hosted Trial's stream, as ``POST /events/batch`` takes it.

    Args:
        kind: One of :data:`LIVE_KINDS`.
        payload: The kind's payload, with exactly the keys the live API documents.
        stream_id: The hosted Trial.
        execution_id: The hosted Trial execution.
        ingest_key: The event's idempotency key; posting it again records it once.
        timestamp: When it happened, as ISO 8601.

    Returns:
        The event, ready for :meth:`HostedTracker.emit`.

    Raises:
        ValueError: When ``kind`` is not a live kind.
    """
    if kind not in LIVE_KINDS:
        raise ValueError(f"Unknown live event kind {kind!r}; expected one of {LIVE_KINDS}")
    return {
        "stream_type": "trial",
        "stream_id": stream_id,
        "ingest_key": ingest_key,
        "timestamp": timestamp,
        "kind": kind,
        "phase": "agent_execution",
        "message": _live_message(kind, payload),
        "payload": payload,
        "execution_id": execution_id,
        "component": _LIVE_COMPONENTS[kind],
    }


def _wall_time(value: Any) -> str | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return datetime.fromtimestamp(float(value), tz=timezone.utc).isoformat()


@dataclass(frozen=True)
class _Seat:
    """Who a streamed execution's measurements are about."""

    agent: str
    task: str
    units: Mapping[tuple[str, str], str | None]
    """Each Verifier's metric's unit, by Verifier and metric name."""
    running: Mapping[str, tuple[str, ...]]
    """Each Verifier's running metrics, which a failed measurement leaves without a point."""


class _LiveTail:
    """Follow one running execution's live folder and map each new record onto events.

    The Job mirrors the Harness's ``episode.jsonl`` and the App host's records
    into the folder as they happen (see :func:`plural.execution.journal.live_folder`).
    Each read takes the complete lines added since the last one and gives the
    events the finished execution's upload would give for them, with the same
    ingest keys, causal parents, and content: a step with Apps takes the host's
    account, as :func:`plural.execution.steps.merge_host_steps` does, and waits
    until the host has recorded it. A record it cannot place exactly is left to
    the finished upload, and the tail stops reading records. It never stops
    reading measurements, which the App host takes on its own.
    """

    def __init__(self, root: Path, *, stream_id: str, execution_id: str, seat: _Seat) -> None:
        self.root = root
        self.stream_id = stream_id
        self.execution_id = execution_id
        self.seat = seat
        self.sent: set[str] = set()
        self.pending: deque[dict[str, Any]] = deque()
        self.stopped = False
        self.tokens = 0.0
        """How many queued events may be posted now, under the per-second cap."""
        self.failures = 0
        """Posts that failed in a row."""
        self._offsets: dict[str, int] = {}
        self._host: bool | None = None
        self._inherited = 0
        self._inherited_numbers: set[int] = set()
        self._steps: dict[int, dict[str, Any]] = {}
        self._claimed: set[int] = set()
        self._held: dict[int, tuple[int, dict[str, Any]]] = {}
        self._position = 0
        self._opener: dict[int, str] = {}

    def read(self) -> int:
        """Queue the events for every record added since the last read.

        Returns:
            How many events it queued.
        """
        before = len(self.pending)
        # Measurements come from the App host on its own, and keep flowing even
        # once the episode's records stop, as they must for a live chart.
        with contextlib.suppress(OSError, ValueError, KeyError, TypeError):
            for row in self._lines(METRICS_FILE):
                self._point(row)
            for row in self._lines(METRIC_FAILURES_FILE):
                self._failure(row)
        if not self.stopped:
            try:
                self._read()
            except (OSError, ValueError, KeyError, TypeError):
                self.stopped = True
        while len(self.pending) > _LIVE_BACKLOG:
            self.pending.pop()
        return len(self.pending) - before

    def _read(self) -> None:
        episode_exists = (self.root / EPISODE_FILE).exists()
        steps_exist = (self.root / STEPS_FILE).exists()
        for row in self._lines(STEPS_FILE):
            self._host_step(row)
            if self.stopped:
                return
        if not episode_exists:
            return
        if self._host is None:
            self._host = steps_exist
        for row in self._lines(EPISODE_FILE):
            self._record(row)
            if self.stopped:
                return

    def _lines(self, name: str) -> list[dict[str, Any]]:
        path = self.root / name
        offset = self._offsets.get(name, 0)
        try:
            with path.open("rb") as handle:
                handle.seek(offset)
                data = handle.read()
        except FileNotFoundError:
            return []
        end = data.rfind(b"\n") + 1
        self._offsets[name] = offset + end
        rows = []
        for line in data[:end].splitlines():
            if not line.strip():
                continue
            value = json.loads(line)
            if isinstance(value, dict):
                rows.append(value)
        return rows

    def _host_step(self, row: dict[str, Any]) -> None:
        number = step_number(row)
        if row.get("inherited"):
            self._inherited += 1
            if number is not None:
                self._inherited_numbers.add(number)
            return
        if number is None:
            return
        if number in self._steps or number in self._inherited_numbers:
            # Two host steps with one number: the finished upload keeps the last.
            self.stopped = True
            return
        self._steps[number] = row
        held = self._held.pop(number, None)
        if held is not None:
            self._emit(held[0], host_matched(held[1], row))

    def _record(self, row: dict[str, Any]) -> None:
        self._position += 1
        if not self._host:
            self._emit(None, row)
            return
        position = self._inherited + self._position
        if row.get("kind") != "environment.step":
            self._emit(position, row)
            return
        number = step_number(row)
        if number is not None and number in self._inherited_numbers:
            self.stopped = True
            return
        if number is None or number in self._claimed:
            self._emit(position, host_unverified(row))
            return
        self._claimed.add(number)
        host = self._steps.get(number)
        if host is None:
            self._held[number] = (position, row)
        else:
            self._emit(position, host_matched(row, host))

    def _emit(self, position: int | None, record: dict[str, Any]) -> None:
        if position is not None:
            record = {**record, "sequence": position, "event_id": event_id(position)}
        record, _ = _stored_record(record)
        if record.get("schema") != EPISODE_SCHEMA:
            return
        self.pending.extend(
            episode_events(
                [record],
                stream_id=self.stream_id,
                execution_id=self.execution_id,
                opener=self._opener,
            )
        )

    def _measurement(
        self, metric: str, at: str, value: Any, *, error: str | None = None, verifier: str = ""
    ) -> None:
        number = value if isinstance(value, (int, float)) and not isinstance(value, bool) else None
        payload = {
            "agent_id": self.seat.agent,
            "task_id": self.seat.task,
            "trial_id": self.stream_id,
            "metric": metric,
            "value": float(number) if number is not None else None,
            "unit": self.seat.units.get((verifier, metric)),
            "at": at,
            "ok": error is None,
            "error": error,
        }
        self.pending.append(
            live_event(
                "measurement",
                payload,
                stream_id=self.stream_id,
                execution_id=self.execution_id,
                ingest_key=f"{self.execution_id}:measure:{metric}:{at}",
                timestamp=at,
            )
        )

    def _point(self, row: dict[str, Any]) -> None:
        at = _wall_time(row.get("at"))
        values = row.get("values")
        if at is None or row.get("inherited") or not isinstance(values, dict):
            return
        verifier = str(row.get("verifier") or "")
        for metric, value in values.items():
            self._measurement(str(metric), at, value, verifier=verifier)

    def _failure(self, row: dict[str, Any]) -> None:
        at = _wall_time(row.get("at"))
        if at is None:
            return
        verifier = str(row.get("verifier") or "")
        error = str(row.get("error") or "The measurement failed.")[:2000]
        for metric in self.seat.running.get(verifier) or (verifier,):
            self._measurement(metric, at, None, error=error, verifier=verifier)

    def take(self, limit: int) -> list[dict[str, Any]]:
        """Remove and return up to ``limit`` queued events, oldest first."""
        return [self.pending.popleft() for _ in range(min(limit, len(self.pending)))]

    def remove(self) -> None:
        """Delete the folder; the finished execution's files hold everything in it."""
        shutil.rmtree(self.root, ignore_errors=True)
        with contextlib.suppress(OSError):
            self.root.parent.rmdir()


@dataclass(frozen=True)
class _Emit:
    """An event another part of Plural asked the tracker to post."""

    event: dict[str, Any]


@dataclass(frozen=True)
class _LiveEmit:
    """A live event about a local execution, posted once its hosted twin is known."""

    kind: str
    payload: dict[str, Any]
    trial_id: str
    execution_id: int
    ingest_key: str | None
    timestamp: str


_IDLE = object()
"""What the tracker's thread acts on when nothing was queued in time."""


class HostedTracker:
    """Report a local Job to its hosted client Job while it runs.

    Pass :meth:`observe` as the ``JobStore``'s ``on_event``. Reporting runs on
    one background thread, so the engine never waits on the network, and each
    request is idempotent: ``publish_job`` finishes anything tracking could
    not. A failure is recorded in ``errors`` and never stops the local run.

    While an execution runs, the tracker streams its model calls, actions, and
    wall-clock measurements: every ``tail_seconds`` it reads what the Job
    mirrored into the execution's live folder (run the Job with
    ``stream_records=True``) and posts at most ``events_per_second`` of them.
    They carry the ingest keys the finished execution's upload uses, and that
    upload skips the ones already sent, so nothing is recorded twice.

    Args:
        client: Hosted API addressed to the project that holds the Job.
        store: The store the local Job writes to.
        spec: The local Job.
        plan: The local Job's plan, as the runner computed it.
        hosted_job_id: The hosted Job, created with executor ``client``.
        agents: Each local Agent binding's hosted Agent, as ``agent_pins``.
        heartbeat_seconds: How often running executions report liveness.
        tail_seconds: How often running executions' records are streamed.
        events_per_second: At most how many streamed records one execution
            posts per second; the rest wait, and go when it finishes at the latest.
        on_error: Called with each new reporting error as it happens, such as
            a live run's sandbox writing it to its log. Errors are always kept
            in ``errors`` too.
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
        tail_seconds: float = 1.0,
        events_per_second: float = LIVE_EVENTS_PER_SECOND,
        on_error: Callable[[str], None] | None = None,
    ) -> None:
        if not events_per_second > 0 or not math.isfinite(events_per_second):
            raise ValueError("events_per_second must be a positive number")
        self.client = client
        self.store = store
        self.job_id = plan.job_id
        self.hosted_job_id = hosted_job_id
        self.worker_id = f"plural-cli:{plan.job_id}"
        self.errors: list[str] = []
        self._on_error = on_error
        self._agents = {
            binding.agent_id: agents[binding.content_hash]
            for binding in spec.agents
            if binding.content_hash in agents
        }
        self._seat_definitions = {digest: pin[1] for digest, pin in agents.items()}
        self._local = {trial.trial_id: trial for trial in plan.trials}
        self._heartbeat_seconds = heartbeat_seconds
        self._tail_seconds = tail_seconds
        self._events_per_second = events_per_second
        self._queue: queue.Queue[
            ProgressEvent | _KeyRequest | _UsageRequest | _Emit | _LiveEmit | None
        ] = queue.Queue()
        self._live_numbers: dict[tuple[str, str], int] = {}
        self._waiting: dict[str, list[_LiveEmit]] = {}
        self._hosted: dict[_HostedKey, str] | None = None
        self._executions: dict[tuple[str, int], str] = {}
        self._active: set[str] = set()
        self._last_beat = time.monotonic()
        self._last_tail = time.monotonic()
        self._tails: dict[tuple[str, int], _LiveTail] = {}
        self._outbox: list[dict[str, Any]] = []
        self._units: dict[tuple[str, str], str | None] = {}
        self._running: dict[str, tuple[str, ...]] = {}
        for task in spec.tasks:
            for verifier in task.verifiers:
                specs = verifier.metric_specs
                for metric in specs:
                    self._units[(verifier.name, metric.name)] = metric.unit
                running = tuple(metric.name for metric in specs if metric.kind == "running")
                if running:
                    self._running[verifier.name] = running
        self._thread = threading.Thread(target=self._run, name="plural-tracker", daemon=True)
        self._thread.start()

    def observe(self, event: ProgressEvent) -> None:
        """Queue one local progress event for reporting."""
        self._queue.put(event)

    def emit(self, event: dict[str, Any]) -> None:
        """Queue one hosted event, such as a :func:`live_event`, for posting.

        Safe to call from any thread. It is posted within ``tail_seconds``,
        with any streamed records; a failure lands in ``errors``.
        """
        self._queue.put(_Emit(dict(event)))

    def emit_live(
        self,
        kind: str,
        payload: dict[str, Any],
        *,
        trial_id: str,
        execution_id: int,
        ingest_key: str | None = None,
        timestamp: str | None = None,
    ) -> None:
        """Queue a :func:`live_event` about a local execution, such as a live run's ``status``.

        The tracker addresses it to the execution's hosted Trial and execution.
        Without ``ingest_key`` it is numbered in its hosted execution, as
        ``{execution}:{kind}:{n}``. Safe to call from any thread.
        """
        self._queue.put(
            _LiveEmit(
                kind,
                dict(payload),
                trial_id,
                execution_id,
                ingest_key,
                timestamp or datetime.now(timezone.utc).isoformat(),
            )
        )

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
        except FutureTimeout:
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
        except FutureTimeout:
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
            streaming = bool(self._tails or self._outbox)
            event: object
            try:
                event = self._queue.get(
                    timeout=min(self._heartbeat_seconds, self._tail_seconds)
                    if streaming
                    else self._heartbeat_seconds
                )
            except queue.Empty:
                event = _IDLE
            if event is None:
                self._post(self._outbox)
                self._outbox = []
                return
            if isinstance(event, _KeyRequest):
                event.reply.set_result(self._mint(event))
            elif isinstance(event, _UsageRequest):
                event.reply.set_result(self._metered(event))
            elif isinstance(event, _Emit):
                self._outbox.append(event.event)
            elif isinstance(event, _LiveEmit):
                try:
                    self._live(event)
                except Exception as exc:  # noqa: BLE001
                    self._fail(exc)
            elif isinstance(event, ProgressEvent):
                try:
                    self._handle(event)
                except Exception as exc:  # noqa: BLE001
                    self._fail(exc)
            if time.monotonic() - self._last_tail >= self._tail_seconds:
                self._stream()
            if (event is _IDLE and not streaming) or (
                time.monotonic() - self._last_beat >= self._heartbeat_seconds
            ):
                self._beat()

    def _stream(self) -> None:
        """Post what was emitted, and each running execution's new records, within its cap."""
        now = time.monotonic()
        elapsed = now - self._last_tail
        self._last_tail = now
        outbox, self._outbox = self._outbox, []
        self._post(outbox)
        for tail in list(self._tails.values()):
            tail.read()
            tail.tokens = min(
                self._events_per_second, tail.tokens + elapsed * self._events_per_second
            )
            taken = tail.take(int(tail.tokens))
            tail.tokens -= len(taken)
            self._post_tail(tail, taken)

    def _post_tail(self, tail: _LiveTail, events: list[dict[str, Any]]) -> None:
        if not events:
            return
        if self._post(events):
            tail.sent.update(str(event["ingest_key"]) for event in events)
            tail.failures = 0
            return
        tail.failures += 1
        if tail.failures >= 3:
            # The finished upload still sends its records.
            tail.stopped = True
            tail.pending.clear()
        else:
            tail.pending.extendleft(reversed(events))

    def _post(self, events: list[dict[str, Any]]) -> bool:
        try:
            for batch in _batches(events):
                self.client.request("POST", "/events/batch", json={"events": batch})
        except Exception as exc:  # noqa: BLE001
            self._fail(exc)
            return False
        return True

    def _live(self, event: _LiveEmit) -> None:
        target = self._target(event.trial_id)
        if target is None:
            raise PublishError(f"No hosted Trial for local Trial {event.trial_id}")
        execution = self._executions.get((event.trial_id, event.execution_id))
        key = event.ingest_key
        if execution is None:
            # An event about an execution that has not started yet, such as a
            # rebinding announced before a segment, goes on the latest one, keyed
            # by its time so a restarted runner never reuses the key.
            known = [
                hosted
                for (trial, number), hosted in self._executions.items()
                if trial == event.trial_id and number <= event.execution_id
            ]
            if not known:
                # No hosted execution to put it on yet: it waits for the first one.
                waiting = self._waiting.setdefault(event.trial_id, [])
                if len(waiting) < _LIVE_BACKLOG:
                    waiting.append(event)
                return
            execution = known[-1]
            key = key or f"{execution}:{event.kind}:at:{event.timestamp}"
        if key is None:
            number = self._live_numbers.get((execution, event.kind), 0) + 1
            self._live_numbers[(execution, event.kind)] = number
            key = f"{execution}:{event.kind}:{number}"
        self._outbox.append(
            live_event(
                event.kind,
                event.payload,
                stream_id=target,
                execution_id=execution,
                ingest_key=key,
                timestamp=event.timestamp,
            )
        )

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
            for waiting in self._waiting.pop(event.trial_id, []):
                self._live(waiting)
            self._active.add(execution_id)
            trial = self._local[event.trial_id]
            pin = self._agents.get(trial.agent_id)
            tail = _LiveTail(
                live_folder(self.store.trial_path(event.trial_id, self.job_id), event.execution_id),
                stream_id=target,
                execution_id=execution_id,
                seat=_Seat(
                    agent=pin[0] if pin is not None else trial.agent_name,
                    task=trial.task_pin.name,
                    units=self._units,
                    running=self._running,
                ),
            )
            tail.tokens = self._events_per_second
            self._tails[local] = tail
        elif event.type == "environment_ready" and local in self._executions:
            _advance(
                self.client, self._executions[local], "provisioning", self.worker_id, "running"
            )
        elif event.type in _FINISHED:
            streamed = self._tails.pop(local, None)
            try:
                self._finish(event, target, streamed)
            finally:
                if streamed is not None:
                    streamed.remove()

    def _finish(self, event: ProgressEvent, target: str, tail: _LiveTail | None) -> None:
        """Publish one finished execution, without the records already streamed.

        Its last measurements go first, past the cap: the upload carries its
        model calls and actions, but no measurement events.
        """
        assert event.trial_id is not None
        if tail is not None:
            tail.read()
            measured = [item for item in tail.pending if item["kind"] in LIVE_KINDS]
            tail.pending.clear()
            if measured and self._post(measured):
                tail.sent.update(str(item["ingest_key"]) for item in measured)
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
            sent=tail.sent if tail is not None else (),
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
            if self._on_error is not None:
                # Reporting a failure never fails the run.
                with contextlib.suppress(Exception):
                    self._on_error(message)


__all__ = [
    "LIVE_EVENTS_PER_SECOND",
    "LIVE_KINDS",
    "AgentPin",
    "HostedTracker",
    "PublishError",
    "Published",
    "agent_pins",
    "execution_key",
    "live_event",
    "publish_execution",
    "publish_job",
    "publish_metric_points",
    "publish_rewards",
]
