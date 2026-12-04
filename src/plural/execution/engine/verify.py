"""Run the Verifiers on the collected episode, and keep the reward ledger."""

from __future__ import annotations

import asyncio
import functools
import json
import math
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from plural.common import ErrorCode
from plural.evidence import first_json_mapping
from plural.execution.apps import AppHostSession
from plural.execution.bootstrap import (
    RUNTIME_VERSION_VARIABLE,
    install_plural,
    needs_plural,
    prepare_requirements,
    resolve_distribution,
)
from plural.execution.engine.collect import (
    RESULT_FILES,
    _bounded_artifact_evidence,
    _episode_outcome,
    _episode_records,
    _final_evidence,
    _jsonl_artifact,
    _redact_bytes,
    _with_artifact,
)
from plural.execution.engine.errors import ExecutionFailure
from plural.execution.engine.plan import _Attempt
from plural.execution.engine.score import _agent_aggregates, _aggregate
from plural.execution.policy import verifier_score_sandbox
from plural.execution.seats import unknown_seats
from plural.execution.steps import STEPS_FILE, episode_terminated
from plural.execution.trial_metrics import metric_lines
from plural.harness.episode import EPISODE_FILE
from plural.jobs import (
    JobMode,
    JobResult,
    TrialResult,
    TrialSpec,
    VerifierResult,
)
from plural.metrics import series_by_metric
from plural.rewards import (
    LEDGER_FILE,
    HindsightTrial,
    RewardRecord,
    append_ledger,
    dump_ledger,
    online_records,
    trial_from_artifacts,
)
from plural.sandbox import (
    DownloadedFile,
    ExecRequest,
    FileUpload,
)
from plural.tasks import TaskDefinition
from plural.verifiers import (
    EPISODE_WORKSPACE,
    VERIFIER_INPUT,
    AgentVerifier,
    DeterministicVerifier,
    Episode,
    EpisodeUsage,
    EpisodeWorkspace,
    EvidenceMissing,
    HumanVerifier,
    VerifierDefinition,
    VerifierOutput,
    VerifierRuntime,
    criterion_metrics,
    hindsight_hooks,
    resolve_metrics,
    rubric_score,
)

if TYPE_CHECKING:
    from plural.execution.engine.job import JobRunner
    from plural.execution.engine.trial import TrialRunner


def _verifier_workspace(
    workspace: EpisodeWorkspace,
) -> tuple[dict[str, Any], tuple[DownloadedFile, ...]]:
    """What a Verifier in its own sandbox is told of the workspace, and its files.

    Returns:
        ``episode.workspace`` as the Verifier's input describes it, and the
        files to put beside the input.
    """
    files: dict[str, bytes] = {}
    problem = workspace.problem
    available = workspace.available
    if available:
        try:
            files = workspace.files()
        except (OSError, RuntimeError) as exc:
            available, problem = False, f"the workspace snapshot could not be read: {exc}"
    described = {
        "available": available,
        "problem": problem,
        "skipped": list(workspace.skipped),
        "folder": EPISODE_WORKSPACE,
    }
    return described, tuple(DownloadedFile(path=name, data=data) for name, data in files.items())


def _app_query(
    self: TrialRunner, host: AppHostSession
) -> Callable[[str, str, dict[str, Any]], Any]:
    """A blocking App query for function Verifiers, which run in a worker thread."""
    loop = asyncio.get_running_loop()
    timeouts = {
        (item.app, item.action): item.timeout_seconds for item in self.task.environment.actions
    }

    def query(app: str, action: str, arguments: dict[str, Any]) -> Any:
        future = asyncio.run_coroutine_threadsafe(
            host.query(app, action, arguments, timeout=timeouts.get((app, action), 60.0)),
            loop,
        )
        return future.result()

    return query


def _reward_ledger(
    self: TrialRunner,
    artifacts: Sequence[DownloadedFile],
    *,
    apps: Mapping[str, Any] | None,
    score: float | None,
    hindsight: bool = True,
) -> list[RewardRecord]:
    """Online rewards from the episode, then each Verifier's ``hindsight`` credit.

    A hindsight hook that fails is reported and skipped; rewards never fail
    a Trial or change its score.

    Returns:
        The Trial's reward ledger.
    """
    events = _episode_records(artifacts)
    ledger = online_records(events)
    hooks = hindsight_hooks(self.task.verifiers) if hindsight else ()
    if not hooks or not events:
        return ledger
    trial = HindsightTrial(
        events,
        apps=Episode.from_apps(apps).apps if apps else {},
        score=score,
        rewards=ledger,
        task_id=self.task.task_id,
        trial_id=self.spec.trial_id,
    )
    for verifier in hooks:
        try:
            ledger.extend(verifier.apply(trial))
        except Exception as exc:  # noqa: BLE001 - a reward label never fails a Trial
            self.store.emit(
                self.spec.job_id,
                "log",
                "running",
                trial_id=self.spec.trial_id,
                data={
                    "message": f"Verifier {verifier.name!r} hindsight failed",
                    "verifier": verifier.name,
                    "error": str(exc)[:1000],
                },
            )
    return ledger


def _with_ledger(
    self: TrialRunner,
    artifacts: tuple[DownloadedFile, ...],
    *,
    apps: Mapping[str, Any] | None,
    score: float | None,
    hindsight: bool = True,
) -> tuple[DownloadedFile, ...]:
    """Add the reward ledger to the artifacts, and stream it for training.

    Without ``hindsight``, as for a Trial awaiting review, hindsight hooks
    wait until the review has scored it.

    Returns:
        The artifacts, with ``rewards.jsonl`` when there are any rewards.
    """
    ledger = self._reward_ledger(artifacts, apps=apps, score=score, hindsight=hindsight)
    if ledger:
        artifacts = _with_artifact(
            artifacts, DownloadedFile(path=LEDGER_FILE, data=dump_ledger(ledger))
        )
    self._emit_rewards(ledger)
    return artifacts


def _emit_rewards(self: TrialRunner, ledger: Sequence[RewardRecord]) -> None:
    """Publish reward records as training signal.

    Rewards are recorded on every Trial. Only train-mode Jobs stream them
    as events, because only training consumes them.
    """
    if self.job_spec.mode is not JobMode.TRAIN:
        return
    for record in ledger:
        self.store.emit(
            self.spec.job_id,
            "reward",
            "running",
            trial_id=self.spec.trial_id,
            data=record.model_dump(mode="json"),
        )


async def _run_verifiers(
    self: TrialRunner,
    artifacts: Sequence[DownloadedFile],
    trace_id: str | None,
    *,
    observation: Mapping[str, Any] | None = None,
    apps: Mapping[str, Any] | None = None,
    query: Callable[[str, str, dict[str, Any]], Any] | None = None,
) -> tuple[tuple[VerifierResult, ...], bytes, bytes]:
    results: list[VerifierResult] = []
    stdout = bytearray()
    stderr = bytearray()
    for binding in self.task.verifiers:
        verifier = binding.verifier
        began = datetime.now(timezone.utc)
        if isinstance(verifier, HumanVerifier):
            results.append(
                VerifierResult(
                    verifier_name=verifier.name,
                    verifier_digest=verifier.content_hash,
                    kind="human",
                    status="awaiting_review",
                )
            )
            continue
        if not verifier.scores:
            continue
        if isinstance(verifier, DeterministicVerifier) and verifier.check_fn is not None:
            episode = self._episode(
                artifacts,
                observation=observation,
                apps=apps,
                query=query,
                verifier=verifier.name,
            )
            try:
                scored = await asyncio.to_thread(verifier.invoke, episode)
                parsed = scored.validated_finite()
            except EvidenceMissing as exc:
                raise ExecutionFailure(ErrorCode.EVIDENCE_MISSING, str(exc)) from exc
            except ValueError as exc:
                raise ExecutionFailure(ErrorCode.VERIFIER_FAILED, str(exc)) from exc
            self._check_seats(verifier.name, parsed.seats)
            results.append(
                VerifierResult(
                    verifier_name=verifier.name,
                    verifier_digest=verifier.content_hash,
                    kind="deterministic",
                    status="succeeded",
                    score=parsed.score,
                    scores=parsed.scores,
                    metrics=parsed.metrics,
                    evidence=parsed.evidence,
                    feedback=parsed.feedback,
                    seats=parsed.seats,
                    started_at=began,
                    completed_at=datetime.now(timezone.utc),
                )
            )
            continue
        if isinstance(verifier, AgentVerifier):
            command: tuple[str, ...] = (
                "python",
                "-c",
                _AGENT_VERIFIER_SCRIPT,
            )
            result_path = "agent-verifier-result.json"
            evidence_required = True
        else:
            command = verifier.command
            result_path = verifier.result_path
            evidence_required = verifier.evidence_required
        result, out, err = await self._run_score_command(
            name=verifier.name,
            digest=verifier.content_hash,
            kind=verifier.kind,
            command=command,
            runtime=verifier.runtime,
            result_path=result_path,
            artifacts=artifacts,
            trace_id=trace_id,
            evidence_required=evidence_required,
            verifier=verifier,
            observation=observation,
            apps=apps,
        )
        results.append(
            result.model_copy(
                update={"started_at": began, "completed_at": datetime.now(timezone.utc)}
            )
        )
        stdout.extend(out)
        stderr.extend(err)
    return tuple(results), bytes(stdout), bytes(stderr)


def _check_seats(self: TrialRunner, verifier: str, scored: Mapping[str, float]) -> None:
    unknown = unknown_seats(self.seat_names, scored)
    if unknown:
        raise ExecutionFailure(
            ErrorCode.VERIFIER_FAILED,
            f"Verifier {verifier!r} scored seats the party does not have: "
            f"{', '.join(unknown)}. Its seats are {', '.join(self.seat_names) or 'none'}.",
        )


def _episode(
    self: TrialRunner,
    artifacts: Sequence[DownloadedFile],
    *,
    observation: Mapping[str, Any] | None = None,
    apps: Mapping[str, Any] | None = None,
    query: Callable[[str, str, dict[str, Any]], Any] | None = None,
    verifier: str | None = None,
) -> Episode:
    hosted = bool(self.task.environment.apps)
    # With Apps the Harness's own files never stand in for what the host saw.
    view_observation = dict(observation or {}) or (
        {}
        if hosted
        else first_json_mapping(artifacts, ("final-observation.json", "observation.json"))
    )
    trajectory: list[Any] = list(_episode_records(artifacts))
    for item in () if trajectory else artifacts:
        if item.path in {"trajectory.normalized.json", "trajectory.jsonl", "trajectory.json"}:
            try:
                text = item.data.decode()
                if item.path.endswith(".jsonl"):
                    trajectory = [json.loads(line) for line in text.splitlines() if line.strip()]
                else:
                    parsed = json.loads(text)
                    trajectory = parsed if isinstance(parsed, list) else [parsed]
            except (UnicodeDecodeError, ValueError):
                continue
            break
    outcome = _episode_outcome(artifacts)
    own = (
        [
            record
            for record in online_records(_episode_records(artifacts))
            if record.verifier == verifier
        ]
        if verifier
        else []
    )
    rewards = tuple(record.value for record in own)
    seat_rewards = {
        seat: tuple(record.value for record in own if record.seat == seat)
        for seat in self.seat_names
    }
    if hosted:
        # The Harness reports these; with Apps the host saw what happened.
        terminated, truncated = episode_terminated(_jsonl_artifact(artifacts, STEPS_FILE))
        outcome = outcome.model_copy(
            update={
                "total_reward": math.fsum(rewards),
                "terminated": terminated,
                "truncated": truncated,
            }
        )
    episode = Episode.from_apps(
        apps or {},
        observation=view_observation,
        answer=first_json_mapping(artifacts, RESULT_FILES).get("response"),
        expected=self.task.expected,
        trajectory=trajectory,
        artifacts={item.path: item.path for item in artifacts},
        usage=EpisodeUsage(
            turns=outcome.turns,
            cost_usd=self._cost_usd,
        ),
        outcome=outcome,
        rewards=rewards,
        seats=self.seat_names,
        seat_rewards=seat_rewards,
        metric_series={
            key: tuple(points) for key, points in series_by_metric(metric_lines(artifacts)).items()
        },
        workspace=self._episode_workspace(),
    )
    if not hosted and not episode.apps and not episode.state:
        fallback = first_json_mapping(artifacts, ("final-state.json", "state.json"))
        if fallback:
            episode = episode.model_copy(update={"state": fallback})
    if query is not None:
        for name, snapshot in episode.apps.items():
            snapshot._query = functools.partial(_bound_query, query, name)
    return episode


async def _run_score_command(
    self: TrialRunner,
    *,
    name: str,
    digest: str,
    kind: str,
    command: tuple[str, ...],
    runtime: VerifierRuntime,
    result_path: str,
    artifacts: Sequence[DownloadedFile],
    trace_id: str | None,
    evidence_required: bool,
    verifier: VerifierDefinition | None = None,
    observation: Mapping[str, Any] | None = None,
    apps: Mapping[str, Any] | None = None,
) -> tuple[VerifierResult, bytes, bytes]:
    provider_name, requirements = verifier_score_sandbox(self.task.environment, runtime)
    provider = self.provider_for(provider_name)
    await provider.preflight(requirements)
    distribution = (
        resolve_distribution(self.environ.get(RUNTIME_VERSION_VARIABLE))
        if provider.name != "local" and needs_plural(self.task, None, command)
        else None
    )
    if distribution is not None:
        requirements = await prepare_requirements(provider, requirements, distribution)
    handle = await provider.create(requirements)
    self._active[(provider.name, handle.sandbox_id)] = handle
    try:
        plural_env = (
            await install_plural(provider, handle, distribution, network=requirements.network)
            if distribution is not None
            else {}
        )
        episode = self._episode(
            artifacts,
            observation=observation,
            apps=apps,
            verifier=verifier.name if verifier is not None else None,
        )
        workspace, workspace_files = _verifier_workspace(episode.workspace)
        payload: dict[str, Any] = {
            "task": self.task.public_payload,
            "trace_id": trace_id,
            "artifacts": [item.path for item in artifacts],
            "episode": {**episode.model_dump(mode="json"), "workspace": workspace},
            "environment_view": {
                "observation": episode.observation,
                "state": episode.state,
            },
        }
        if isinstance(verifier, AgentVerifier):
            payload["agent_verifier"] = verifier.model_dump(mode="json")
            payload["judge_input"] = {
                "task": self.task.public_payload,
                "trace_id": trace_id,
                "episode": payload["episode"],
                "environment_view": payload["environment_view"],
                "final": _final_evidence(artifacts),
                "requested_artifacts": _bounded_artifact_evidence(
                    artifacts,
                    tuple(item.path for item in artifacts),
                ),
                "workspace": _bounded_artifact_evidence(
                    workspace_files, tuple(item.path for item in workspace_files)
                ),
            }
        uploads = [
            FileUpload(path=VERIFIER_INPUT, data=json.dumps(payload).encode()),
            *(FileUpload(path=f"artifacts/{item.path}", data=item.data) for item in artifacts),
            *(
                FileUpload(
                    path=f"{Path(VERIFIER_INPUT).parent}/{EPISODE_WORKSPACE}/{item.path}",
                    data=item.data,
                )
                for item in workspace_files
            ),
        ]
        await provider.upload_files(handle, uploads)
        verifier_env = {**self._verifier_env(verifier), **plural_env}
        execution = await provider.exec(
            handle,
            ExecRequest(
                command=command,
                cwd="/workspace",
                env=verifier_env,
                timeout_seconds=runtime.timeout_seconds,
            ),
        )
        declared = {item.name for item in verifier.secrets} if verifier is not None else set()
        verifier_secrets = {
            name: value
            for name, value in verifier_env.items()
            if name.endswith("_API_KEY") or name in declared
        }
        verifier_stdout = _redact_bytes(execution.stdout, verifier_secrets)
        verifier_stderr = _redact_bytes(execution.stderr, verifier_secrets)
        if execution.timed_out:
            raise ExecutionFailure(ErrorCode.TIMEOUT, f"Verifier {name!r} timed out")
        if execution.exit_code != 0:
            detail = verifier_stderr.decode(errors="replace").strip()[-2000:]
            raise ExecutionFailure(
                ErrorCode.VERIFIER_FAILED,
                f"Verifier {name!r} exited with code {execution.exit_code}"
                + (f": {detail}" if detail else ""),
            )
        files = await provider.download_files(handle, (result_path,))
        if len(files) != 1:
            raise ExecutionFailure(
                ErrorCode.EVIDENCE_MISSING, f"Verifier {name!r} result is missing"
            )
        try:
            output = VerifierOutput.model_validate_json(files[0].data).validated_finite()
            if isinstance(verifier, AgentVerifier):
                judged = rubric_score(verifier.criteria, output.scores)
                rated = criterion_metrics(verifier, output.scores)
                output = output.model_copy(
                    update={"score": judged, "metrics": {**rated, **output.metrics}}
                )
            elif verifier is not None:
                output = resolve_metrics(output, verifier.metric_specs, verifier_name=verifier.name)
        except ValueError as exc:
            raise ExecutionFailure(ErrorCode.VERIFIER_FAILED, f"Verifier {name!r}: {exc}") from exc
        self._check_seats(name, output.seats)
        if evidence_required and not output.evidence:
            raise ExecutionFailure(
                ErrorCode.EVIDENCE_MISSING, f"Verifier {name!r} evidence is required"
            )
        return (
            VerifierResult(
                verifier_name=name,
                verifier_digest=digest,
                kind=kind,  # type: ignore[arg-type]
                status="succeeded",
                score=output.score,
                scores=output.scores,
                metrics=output.metrics,
                evidence=output.evidence,
                feedback=output.feedback,
                seats=output.seats,
            ),
            verifier_stdout,
            verifier_stderr,
        )
    finally:
        self._active.pop((provider.name, handle.sandbox_id), None)
        await provider.destroy(handle)


def _verifier_env(self: TrialRunner, verifier: VerifierDefinition | None) -> dict[str, str]:
    declared = {item.name for item in verifier.secrets} if verifier is not None else set()
    values = {name: self.environ[name] for name in declared if self.environ.get(name)}
    if isinstance(verifier, AgentVerifier):
        names = ("PLURAL_GATEWAY_URL", "PLURAL_API_KEY", "PLURAL_PROJECT_ID")
        values.update({name: self.environ[name] for name in names if self.environ.get(name)})
    return values


def _bound_query(
    query: Callable[[str, str, dict[str, Any]], Any],
    app: str,
    action: str,
    arguments: dict[str, Any],
) -> Any:
    return query(app, action, arguments)


def submit_review(
    self: JobRunner,
    trial_id: str,
    verifier_name: str,
    scores: Mapping[str, float],
    *,
    feedback: str = "",
) -> JobResult:
    """Resolve one pending Human Verifier and recompute deterministic aggregates.

    Returns:
        Updated durable Job result.
    """
    aggregate = self.store.read_job_result(self.plan.job_id)
    if aggregate is None:
        raise ValueError("Job has no result")
    trial_spec = next(
        (item for item in self.plan.trials if item.trial_id == trial_id),
        None,
    )
    if trial_spec is None:
        raise ValueError(f"Trial {trial_id!r} is not part of this Job")
    task = next(item for item in self.spec.tasks if item.content_hash == trial_spec.task_digest)
    binding = next(
        (
            item
            for item in task.verifiers
            if item.verifier.name == verifier_name and isinstance(item.verifier, HumanVerifier)
        ),
        None,
    )
    if binding is None or not isinstance(binding.verifier, HumanVerifier):
        raise ValueError(f"pending Human Verifier {verifier_name!r} was not found")
    try:
        review_score = rubric_score(binding.verifier.rubric, scores)
    except ValueError as exc:
        raise ValueError(f"review {exc}") from exc
    source = next(item for item in aggregate.trials if item.receipt.trial_id == trial_id)
    replacements = tuple(
        VerifierResult(
            verifier_name=item.verifier_name,
            verifier_digest=item.verifier_digest,
            kind="human",
            status="succeeded",
            score=review_score,
            scores={str(key): float(value) for key, value in scores.items()},
            feedback=feedback,
        )
        if item.verifier_name == verifier_name and item.status == "awaiting_review"
        else item
        for item in source.verifier_results
    )
    score, aggregate_scores = _aggregate(task, replacements)
    still_pending = any(item.status == "awaiting_review" for item in replacements)
    updated_trial = source.model_copy(
        update={
            "status": "awaiting_review" if still_pending else "succeeded",
            "score": None if still_pending else score,
            "scores": {} if still_pending else aggregate_scores,
            "verifier_results": replacements,
        }
    )
    updated_trials = tuple(
        updated_trial if item.receipt.trial_id == trial_id else item for item in aggregate.trials
    )
    job_status: Literal["succeeded", "failed", "cancelled", "awaiting_review"]
    if any(item.status == "awaiting_review" for item in updated_trials):
        job_status = "awaiting_review"
    elif any(item.status == "failed" for item in updated_trials):
        job_status = "failed"
    elif any(item.status == "cancelled" for item in updated_trials):
        job_status = "cancelled"
    else:
        job_status = "succeeded"
    updated = aggregate.model_copy(
        update={
            "status": job_status,
            "trials": updated_trials,
            "aggregates": _agent_aggregates(self.spec, updated_trials),
        }
    )
    self.store.write_review(
        trial_spec,
        verifier_name,
        {
            "scores": dict(scores),
            "feedback": feedback,
            "score": review_score,
        },
        updated_trial,
    )
    self.store.write_job_result(updated)
    if not still_pending:
        self._review_hindsight(task, trial_spec, updated_trial)
    self.store.emit(
        self.plan.job_id,
        "succeeded" if not still_pending else "awaiting_review",
        updated_trial.status,
        trial_id=trial_id,
        data={"verifier": verifier_name, "score": review_score},
    )
    return updated


def _review_hindsight(
    self: JobRunner, task: TaskDefinition, trial_spec: TrialSpec, trial: TrialResult
) -> None:
    """Run each ``hindsight`` hook once review has scored the Trial.

    A Trial awaiting review had no score when it ran, so hindsight that
    reads ``trial.score`` waits for the review. A hook that fails is
    reported and skipped.
    """
    hooks = hindsight_hooks(task.verifiers)
    if not hooks:
        return
    artifacts = (
        self.store.trial_path(trial_spec)
        / "executions"
        / str(trial.receipt.execution_id)
        / "artifacts"
    )
    if not (artifacts / EPISODE_FILE).is_file():
        return
    view = trial_from_artifacts(artifacts, score=trial.score)
    view.trial_id = trial_spec.trial_id
    for hook in hooks:
        try:
            append_ledger(artifacts / LEDGER_FILE, hook.apply(view))
        except Exception as exc:  # noqa: BLE001 - a reward label never fails a Trial
            self.store.emit(
                self.plan.job_id,
                "log",
                trial.status,
                trial_id=trial_spec.trial_id,
                data={
                    "message": f"Verifier {hook.name!r} hindsight failed",
                    "verifier": hook.name,
                    "error": str(exc)[:1000],
                },
            )


_AGENT_VERIFIER_SCRIPT = r"""
import json, math, os, urllib.error, urllib.request
data = json.load(open(".plural/verifier-input.json"))
spec = data["agent_verifier"]
base = (os.getenv("PLURAL_GATEWAY_URL") or "").rstrip("/")
if not base:
    raise SystemExit("AgentVerifier requires PLURAL_GATEWAY_URL for its model call")
judge_input = data["judge_input"]
prompt = json.dumps({
    "instructions": spec["instructions"],
    "criteria": spec["criteria"],
    "evidence": judge_input,
    "output_contract": {
        "scores": "object mapping each criterion name to a number in its min_score..max_score",
        "evidence": "non-empty list of concise strings citing supplied evidence",
        "feedback": "string",
    },
})
names = [criterion["name"] for criterion in spec["criteria"]]
schema = {
    "type": "object",
    "properties": {
        "scores": {
            "type": "object",
            "properties": {name: {"type": "number"} for name in names},
            "required": names,
            "additionalProperties": False,
        },
        "evidence": {"type": "array", "items": {"type": "string"}, "minItems": 1},
        "feedback": {"type": "string"},
    },
    "required": ["scores", "evidence", "feedback"],
    "additionalProperties": False,
}
body = json.dumps({
    "model": spec["model"],
    "messages": [{"role": "user", "content": prompt}],
    "response_format": {
        "type": "json_schema",
        "json_schema": {"name": "verifier_output", "strict": True, "schema": schema},
    },
}).encode()
headers = {"Content-Type": "application/json"}
key = os.getenv("PLURAL_API_KEY")
if key: headers["Authorization"] = "Bearer " + key
if os.getenv("PLURAL_PROJECT_ID"): headers["X-Plural-Project"] = os.getenv("PLURAL_PROJECT_ID")
req = urllib.request.Request(base + "/chat/completions", data=body, headers=headers)
try:
    response = json.load(urllib.request.urlopen(req))
except urllib.error.HTTPError as exc:
    raise SystemExit(f"AgentVerifier model call failed ({exc.code}): {exc.read()[:1000]!r}")
content = response["choices"][0]["message"]["content"]
result = json.loads(content)
def finite_number(value):
    return not isinstance(value, bool) and isinstance(value, (int, float)) and math.isfinite(value)
if set(result) != {"scores", "evidence", "feedback"}:
    raise ValueError("AgentVerifier output must have exactly scores, evidence, and feedback")
if not isinstance(result["scores"], dict) or any(
    not isinstance(name, str) or not finite_number(value)
    for name, value in result["scores"].items()
):
    raise ValueError("AgentVerifier scores must map names to finite numbers")
if set(result["scores"]) != set(names):
    raise ValueError(f"AgentVerifier scores must name exactly the criteria {sorted(names)!r}")
weighted = total = 0.0
for criterion in spec["criteria"]:
    low, high, weight = criterion["min_score"], criterion["max_score"], criterion["weight"]
    value = result["scores"][criterion["name"]]
    if not low <= value <= high:
        raise ValueError(f"criterion {criterion['name']!r} must be between {low} and {high}")
    weighted += (value - low) / (high - low) * weight
    total += weight
result["score"] = weighted / total
if not isinstance(result["evidence"], list) or not result["evidence"] or any(
    not isinstance(item, str) for item in result["evidence"]
):
    raise ValueError("AgentVerifier evidence must be a non-empty list of strings")
if not isinstance(result["feedback"], str):
    raise ValueError("AgentVerifier feedback must be a string")
json.dump(result, open("agent-verifier-result.json", "w"))
"""


async def _verify(self: TrialRunner, attempt: _Attempt) -> None:
    self.store.emit(
        self.spec.job_id,
        "verifying",
        "verifying",
        trial_id=self.spec.trial_id,
        execution_id=attempt.execution_id,
    )
    # Verifiers run while the Runtime is up, so they can query the Apps.
    async with attempt.phase("verification"):
        (
            attempt.verifier_results,
            attempt.verifier_stdout,
            attempt.verifier_stderr,
        ) = await self._run_verifiers(
            attempt.artifacts,
            attempt.trace_id,
            observation=attempt.environment_observation,
            apps=attempt.app_report,
            query=self._app_query(attempt.host) if attempt.host is not None else None,
        )
