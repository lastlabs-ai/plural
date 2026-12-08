"""Collect what the episode left: artifacts, the host's report and transcripts."""

from __future__ import annotations

import contextlib
import json
import math
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, cast

from plural.agents import AgentBinding
from plural.apps.host import STATES_FILE
from plural.apps.workspace import BUNDLE_FILE
from plural.atif import ATIF_FILE, episode_to_atif
from plural.common import ErrorCode, HarnessPackage, content_hash
from plural.execution.apps import (
    AppHostTampered,
    HostReport,
)
from plural.execution.engine.errors import ExecutionFailure
from plural.execution.engine.plan import _Attempt, _Player
from plural.execution.seats import (
    SEAT_ARTIFACTS,
    seat_files,
    seat_steps,
)
from plural.execution.steps import STEPS_FILE, dump_jsonl, merge_host_steps
from plural.harness.episode import EPISODE_FILE
from plural.jobs import (
    ArtifactReference,
    JobMode,
    PhaseTiming,
    TITORecord,
    TrialReceipt,
)
from plural.metrics import METRICS_FILE
from plural.parts import BLOBS, keep, stored, stored_messages
from plural.rewards import LEDGER_FILE
from plural.sandbox import (
    DownloadedFile,
    SandboxHandle,
    SandboxProvider,
)
from plural.sim import PERSONAS_FILE
from plural.trajectory import normalize_trajectory
from plural.transcript import TRAJECTORY_FILE, episode_to_messages
from plural.verifiers import (
    STOP_REASONS,
    Episode,
    EpisodeOutcome,
    EpisodeWorkspace,
)

if TYPE_CHECKING:
    from plural.execution.engine.trial import TrialRunner


_MAX_JUDGE_ARTIFACT_BYTES = 32_000
_MAX_JUDGE_ARTIFACT_TOTAL_BYTES = 128_000


def first_json_mapping(files: Sequence[Any], names: Sequence[str]) -> dict[str, Any]:
    """Parse the first matching JSON object from downloaded files.

    Args:
        files: Downloaded Trial artifacts.
        names: Preferred file names, in order.

    Returns:
        The first matching JSON object, or an empty mapping.
    """
    wanted = set(names)
    for item in files:
        path = getattr(item, "path", "")
        if path not in wanted and not any(str(path).endswith(name) for name in names):
            continue
        data = getattr(item, "data", b"")
        try:
            payload = data.decode() if isinstance(data, bytes) else str(data)
            value = json.loads(payload)
        except (UnicodeDecodeError, ValueError):
            continue
        if isinstance(value, dict):
            return value
    return {}


def _bounded_artifact_evidence(
    artifacts: Sequence[DownloadedFile],
    requested: Sequence[str],
) -> tuple[dict[str, Any], ...]:
    """Return bounded UTF-8 evidence for explicitly requested artifact paths."""
    indexed = {item.path: item for item in artifacts}
    remaining = _MAX_JUDGE_ARTIFACT_TOTAL_BYTES
    output: list[dict[str, Any]] = []
    for path in requested:
        artifact = indexed.get(path)
        if artifact is None:
            output.append({"name": path, "available": False})
            continue
        limit = min(_MAX_JUDGE_ARTIFACT_BYTES, remaining)
        chunk = artifact.data[:limit]
        row: dict[str, Any] = {
            "name": path,
            "available": True,
            "digest": artifact.digest,
            "size_bytes": len(artifact.data),
        }
        try:
            row["content"] = chunk.decode("utf-8")
            row["truncated"] = len(chunk) < len(artifact.data)
            remaining -= len(chunk)
        except UnicodeDecodeError:
            row["readable"] = False
        output.append(row)
    return tuple(output)


def _redact_bytes(value: bytes, secrets: Mapping[str, str]) -> bytes:
    output = value
    for secret in secrets.values():
        if secret:
            output = output.replace(secret.encode(), b"***")
    return output


async def _optional_json(
    provider: Any,
    handle: Any,
    path: str,
    *,
    root: str,
) -> dict[str, Any]:
    try:
        files = await provider.download_files(handle, (path,), root=root)
    except (FileNotFoundError, KeyError, OSError):
        return {}
    if not files:
        return {}
    try:
        value = json.loads(files[0].data)
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _artifact_reference(file: DownloadedFile, media_type: str) -> ArtifactReference:
    return ArtifactReference(
        name=file.path,
        digest=file.digest,
        media_type=media_type,
        size_bytes=len(file.data),
    )


def _json_artifact(path: str, value: Any) -> DownloadedFile:
    return DownloadedFile(
        path=path,
        data=(json.dumps(value, sort_keys=True, separators=(",", ":")) + "\n").encode(),
    )


def _with_artifact(
    artifacts: Sequence[DownloadedFile],
    artifact: DownloadedFile,
) -> tuple[DownloadedFile, ...]:
    return (*tuple(item for item in artifacts if item.path != artifact.path), artifact)


async def _host_file(provider: SandboxProvider, handle: SandboxHandle, path: str) -> bytes:
    """Read a file from the App host's own folder.

    A Runtime whose file API can't open that folder reads it as its privileged user.
    """
    private = getattr(provider, "read_private_file", None)
    if private is not None:
        return cast("bytes", await private(handle, path))
    folder, _, name = path.rpartition("/")
    downloaded = await provider.download_files(handle, [name], root=folder or "/")
    return downloaded[0].data


_JOB_ARTIFACTS = frozenset(
    {
        LEDGER_FILE,
        METRICS_FILE,
        STATES_FILE,
        STEPS_FILE,
        "apps.json",
        "workspace.json",
        BUNDLE_FILE,
    }
)
RESULT_FILES = ("result.json", "final-result.json", "output.json")
"""Added to a Trial's own budgets to get the longest its sandbox may live."""
_HOST_VIEWS = frozenset(
    {"state.json", "final-state.json", "observation.json", "final-observation.json", "view.json"}
)


def _redact_json(value: Any, secrets: Mapping[str, str]) -> Any:
    hidden = sorted({item for item in secrets.values() if item}, key=len, reverse=True)
    if not hidden:
        return value

    def redact(item: Any) -> Any:
        if isinstance(item, str):
            for secret in hidden:
                item = item.replace(secret, "***")
            return item
        if isinstance(item, Mapping):
            return {key: redact(entry) for key, entry in item.items()}
        if isinstance(item, (list, tuple)):
            return [redact(entry) for entry in item]
        return item

    return redact(value)


def _with_host_steps(
    artifacts: Sequence[DownloadedFile], report: HostReport
) -> tuple[DownloadedFile, ...]:
    """Take every App step from the App host's report rather than the Harness.

    Returns:
        The artifacts with the host's ``steps.jsonl``, ``states.jsonl``, and
        ``metrics.jsonl``, and
        ``episode.jsonl`` rebuilt so each App step carries the host's account.
    """
    result = tuple(artifacts)
    if report.states:
        result = _with_artifact(
            result, DownloadedFile(path=STATES_FILE, data=dump_jsonl(report.states))
        )
    if report.metrics:
        result = _with_artifact(
            result, DownloadedFile(path=METRICS_FILE, data=dump_jsonl(report.metrics))
        )
    if report.personas:
        result = _with_artifact(
            result, DownloadedFile(path=PERSONAS_FILE, data=dump_jsonl(report.personas))
        )
    # Even empty: without it, readers fall back to the Harness's own result.json.
    result = _with_artifact(result, DownloadedFile(path=STEPS_FILE, data=dump_jsonl(report.steps)))
    records = _episode_records(result)
    if records or report.steps:
        merged = merge_host_steps(records, report.steps)
        result = _with_artifact(result, DownloadedFile(path=EPISODE_FILE, data=dump_jsonl(merged)))
    return _with_blobs(result)


def _with_blobs(artifacts: Sequence[DownloadedFile]) -> tuple[DownloadedFile, ...]:
    """Keep every image and file part in the steps and the episode by its hash.

    Each part's bytes move to ``blobs/<sha256>`` and the local blob cache, which
    a Fork restores its context from.

    Returns:
        The artifacts, with the parts' bytes stripped and the blobs added.
    """
    found: dict[str, bytes] = {}
    result = tuple(artifacts)
    for item in artifacts:
        if item.path not in (STEPS_FILE, EPISODE_FILE):
            continue
        try:
            lines = [json.loads(line) for line in item.data.decode().splitlines() if line.strip()]
        except (UnicodeDecodeError, json.JSONDecodeError):
            continue
        rows = []
        for row in lines:
            if isinstance(row, dict):
                row, dropped = _stored_record(row)
                found.update(dropped)
            rows.append(row)
        result = _with_artifact(result, DownloadedFile(path=item.path, data=dump_jsonl(rows)))
    for digest, raw in found.items():
        result = _with_artifact(result, DownloadedFile(path=f"{BLOBS}/{digest}", data=raw))
    with contextlib.suppress(OSError, ValueError):
        keep(found)
    return result


def _stored_record(record: dict[str, Any]) -> tuple[dict[str, Any], dict[str, bytes]]:
    found: dict[str, bytes] = {}
    result = dict(record)
    if "observation" in result:
        result["observation"], dropped = stored(result["observation"])
        found.update(dropped)
    if isinstance(result.get("messages"), list):
        result["messages"], dropped = stored_messages(result["messages"])
        found.update(dropped)
    return result, found


def _final_evidence(artifacts: Sequence[DownloadedFile]) -> dict[str, Any] | None:
    """Return one bounded final Harness output for a judging Verifier."""
    final = next(
        (item for name in RESULT_FILES for item in artifacts if item.path == name),
        None,
    )
    if final is None:
        return None
    return _bounded_artifact_evidence((final,), (final.path,))[0]


def _trajectory_source(artifacts: Sequence[DownloadedFile]) -> DownloadedFile | None:
    """The Harness's own trajectory, preferring its ATIF document."""
    for name in (ATIF_FILE, "trajectory.json", "trajectory.jsonl"):
        found = next((item for item in artifacts if Path(item.path).name == name), None)
        if found is not None:
            return found
    return None


def _normalized_trajectory_artifact(
    artifacts: Sequence[DownloadedFile],
) -> DownloadedFile | None:
    source = _trajectory_source(artifacts)
    if source is None:
        return None
    try:
        normalized = normalize_trajectory(source.data)
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
        return None
    return _json_artifact("trajectory.normalized.json", normalized.model_dump(mode="json"))


def _episode_records(artifacts: Sequence[DownloadedFile]) -> list[dict[str, Any]]:
    """Return the framework-recorded ``episode.jsonl`` records, if any."""
    source = next((item for item in artifacts if item.path == EPISODE_FILE), None)
    if source is None:
        return []
    records: list[dict[str, Any]] = []
    try:
        for line in source.data.decode().splitlines():
            if line.strip():
                parsed = json.loads(line)
                if isinstance(parsed, dict):
                    records.append(parsed)
    except (UnicodeDecodeError, json.JSONDecodeError):
        return []
    return records


def _jsonl_artifact(artifacts: Sequence[DownloadedFile], path: str) -> list[dict[str, Any]]:
    source = next((item for item in artifacts if item.path == path), None)
    if source is None:
        return []
    rows: list[dict[str, Any]] = []
    for line in source.data.decode(errors="replace").splitlines():
        with contextlib.suppress(json.JSONDecodeError):
            parsed = json.loads(line)
            if isinstance(parsed, dict):
                rows.append(parsed)
    return rows


def _transcript(artifacts: Sequence[DownloadedFile]) -> dict[str, Any] | None:
    """The chat transcript built from ``episode.jsonl``.

    ``None`` when the Harness wrote its own ``trajectory.json`` or the episode
    recorded neither a model call nor a step.
    """
    if any(item.path == TRAJECTORY_FILE for item in artifacts):
        return None
    records = _episode_records(artifacts)
    if not any(record.get("kind") in {"model.call", "environment.step"} for record in records):
        return None
    return episode_to_messages(records)


def _episode_outcome(artifacts: Sequence[DownloadedFile]) -> EpisodeOutcome:
    """Read how the episode ended from the Harness result."""
    result = first_json_mapping(artifacts, RESULT_FILES)
    if not result:
        return EpisodeOutcome()
    reported = str(result.get("stop_reason") or "")
    return EpisodeOutcome(
        # A third-party Harness may report anything; an unknown reason reads as
        # unreported here and is rejected outright at the hosted API boundary.
        stop_reason=cast(Any, reported if reported in STOP_REASONS else ""),
        terminated=bool(result.get("terminated")),
        truncated=bool(result.get("truncated")),
        turns=int(result.get("turns") or 0),
    )


def _answer(artifacts: Sequence[DownloadedFile]) -> Any:
    for name in RESULT_FILES:
        data = next((item.data for item in artifacts if item.path == name), None)
        if data is None:
            continue
        try:
            value = json.loads(data)
        except (UnicodeDecodeError, json.JSONDecodeError):
            continue
        if isinstance(value, Mapping):
            return value.get("answer", value.get("response"))
    return None


def _trajectory_cost(artifacts: Sequence[DownloadedFile]) -> float | None:
    source = _trajectory_source(artifacts)
    if source is None:
        return None
    try:
        trajectory = normalize_trajectory(source.data)
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
        return None
    values = []
    for event in trajectory.events:
        if event.kind != "cost":
            continue
        for key in ("cost_usd", "total_cost", "cost"):
            value = event.payload.get(key)
            if isinstance(value, (int, float)) and math.isfinite(value) and value >= 0:
                values.append(float(value))
                break
    return sum(values) if values else None


def _validate_tito(
    package: HarnessPackage,
    artifacts: Sequence[DownloadedFile],
) -> ArtifactReference:
    path = package.definition.tito_path
    if not package.definition.supports_tito or path is None:
        raise ExecutionFailure(
            ErrorCode.TITO_UNSUPPORTED,
            f"Harness {package.definition.name!r} cannot provide exact TITO capture",
        )
    artifact = next((item for item in artifacts if item.path == path), None)
    if artifact is None:
        raise ExecutionFailure(ErrorCode.EVIDENCE_MISSING, f"TITO artifact {path!r} is missing")
    try:
        rows = [
            TITORecord.model_validate(json.loads(line))
            for line in artifact.data.decode().splitlines()
            if line.strip()
        ]
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
        raise ExecutionFailure(ErrorCode.ARTIFACT_FAILED, f"invalid TITO artifact: {exc}") from exc
    if not rows:
        raise ExecutionFailure(ErrorCode.ARTIFACT_FAILED, "TITO artifact contains no records")
    return _artifact_reference(artifact, "application/x-ndjson; profile=plural-tito-v1")


def _joined(players: Sequence[_Player], stream: Literal["stdout", "stderr"]) -> bytes:
    if len(players) == 1:
        return bytes(getattr(players[0], stream))
    return b"".join(
        f"=== seat {player.seat} ===\n".encode() + bytes(getattr(player, stream))
        for player in players
        if getattr(player, stream)
    )


async def _collect_workspace(
    self: TrialRunner,
    provider: SandboxProvider,
    handle: SandboxHandle,
    report: HostReport,
    artifacts: tuple[DownloadedFile, ...],
) -> tuple[DownloadedFile, ...]:
    """Download the workspace snapshots the host bundled, for checkpoints and Verifiers.

    Returns:
        The artifacts, with ``workspace.json`` and ``workspace.bundle``.
    """
    snapshots = dict(report.workspace or {})
    if not snapshots:
        return artifacts
    bundle_path = str(snapshots.pop("bundle", "") or "")
    self._workspace_report = snapshots
    if bundle_path:
        try:
            data = await _host_file(provider, handle, bundle_path)
        except Exception as exc:  # noqa: BLE001 - a Runtime's SDK raises its own errors
            snapshots["available"] = False
            snapshots["problem"] = f"the workspace bundle could not be collected: {exc}"
        else:
            artifacts = _with_artifact(artifacts, DownloadedFile(path=BUNDLE_FILE, data=data))
            if self._scratch is None:
                self._scratch = Path(tempfile.mkdtemp(prefix="plural-trial-"))
            (self._scratch / BUNDLE_FILE).write_bytes(data)
    return _with_artifact(artifacts, _json_artifact("workspace.json", snapshots))


def _episode_workspace(self: TrialRunner) -> EpisodeWorkspace:
    """The final workspace for Verifiers, from the snapshot taken after the Harness stopped."""
    report = self._workspace_report
    bundle = self._scratch / BUNDLE_FILE if self._scratch is not None else None
    final = report.get("final") if report else None
    if not report or bundle is None or not bundle.is_file() or not final:
        problem = (report or {}).get("problem") or "the Trial took no workspace snapshot"
        return EpisodeWorkspace(available=False, problem=str(problem))
    skipped = [str(item.get("path")) for item in report.get("skipped") or ()]
    return EpisodeWorkspace.from_bundle(bundle, str(final), skipped=skipped)


def _with_prefix(self: TrialRunner, report: HostReport) -> HostReport:
    """A fork's host report with the original's steps before the checkpoint, inherited.

    The host recorded only the fork's own steps; the prefix's rewards and metric
    points are copied, and ``reward`` / ``measure`` never ran on them again.
    """
    checkpoint = self.checkpoint
    if checkpoint is None or not checkpoint.prefix_steps:
        return report
    inherited = [{**item, "inherited": True} for item in checkpoint.prefix_steps]
    states = [{**item, "inherited": True} for item in checkpoint.prefix_states]
    metrics = [{**item, "inherited": True} for item in checkpoint.prefix_metrics]
    return HostReport(
        apps=report.apps,
        steps=[*inherited, *report.steps],
        states=[*states, *report.states],
        observation=report.observation,
        view=report.view,
        metrics=[*metrics, *report.metrics],
        metric_failures=report.metric_failures,
        workspace=report.workspace,
        clock=report.clock,
        personas=[
            *(
                {**item, "inherited": True}
                for item in checkpoint.personas
                if self.resume_from is not None and int(item.get("step") or 0) <= checkpoint.step
            ),
            *report.personas,
        ],
        run_checkpoints=[
            *(self.resume_from.markers if self.resume_from is not None else ()),
            *report.run_checkpoints,
        ],
    )


def _with_transcripts(
    self: TrialRunner,
    artifacts: tuple[DownloadedFile, ...],
    execution_id: int,
    *,
    binding: AgentBinding,
    model: Any,
) -> tuple[tuple[DownloadedFile, ...], float | None]:
    """Add the chat transcript and ATIF trajectory a Harness's episode yields.

    Returns:
        The artifacts, and the model cost they record.
    """
    transcript = _transcript(artifacts)
    if transcript is not None:
        artifacts = _with_artifact(artifacts, _json_artifact(TRAJECTORY_FILE, transcript))
    atif = self._atif(artifacts, execution_id, binding=binding, model=model)
    if atif is not None:
        artifacts = _with_artifact(artifacts, _json_artifact(ATIF_FILE, atif))
        return artifacts, atif["final_metrics"].get("total_cost_usd")
    normalized_trajectory = _normalized_trajectory_artifact(artifacts)
    if normalized_trajectory is not None:
        artifacts = _with_artifact(artifacts, normalized_trajectory)
    return artifacts, _trajectory_cost(artifacts)


def _seat_artifacts(
    self: TrialRunner, player: _Player, report: HostReport, execution_id: int
) -> tuple[DownloadedFile, ...]:
    """One seat's output, its App steps as the host recorded them, and its transcript.

    Returns:
        The seat's artifacts, at paths relative to its own folder.
    """
    seat = str(player.seat)
    own = _with_host_steps(player.artifacts, HostReport(steps=seat_steps(report.steps, seat)))
    assignment = next(item for item in self.spec.seats if item.seat == seat)
    own, player.cost_usd = self._with_transcripts(
        own, execution_id, binding=player.binding, model=assignment.model
    )
    player.artifacts = own
    return own


def _atif(
    self: TrialRunner,
    artifacts: Sequence[DownloadedFile],
    execution_id: int,
    *,
    binding: AgentBinding | None = None,
    model: Any = None,
) -> dict[str, Any] | None:
    """The ATIF trajectory of this execution, built from its ``episode.jsonl``.

    ``None`` when the Harness wrote its own ``atif-trajectory.json`` or recorded
    no episode.
    """
    if any(item.path == ATIF_FILE for item in artifacts):
        return None
    records = _episode_records(artifacts)
    if not records:
        return None
    binding = binding or self.agent
    resolution = model or self.spec.model
    return episode_to_atif(
        records,
        agent_name=binding.name,
        agent_version=binding.agent.revision,
        model_name=resolution.catalog_model_id,
        session_id=self.spec.trial_id,
        trajectory_id=f"{self.spec.job_id}:{self.spec.trial_id}:{execution_id}",
        extra={
            "plural": {
                "job_id": self.spec.job_id,
                "trial_id": self.spec.trial_id,
                "execution_id": execution_id,
                "task": self.task.task_id,
                "harness": self.spec.harness.name if self.spec.harness else "native",
            }
        },
    )


def _receipt(
    self: TrialRunner,
    *,
    execution_id: int,
    retry: int,
    started: datetime,
    artifacts: Sequence[DownloadedFile],
    trace_id: str | None,
    tito: ArtifactReference | None,
    timings: dict[str, float],
    cost_usd: float | None,
    phases: Sequence[PhaseTiming] = (),
) -> TrialReceipt:
    agent = self.agent
    return TrialReceipt(
        trial_id=self.spec.trial_id,
        job_id=self.spec.job_id,
        execution_id=execution_id,
        retry_count=retry,
        attempt=self.spec.attempt,
        task_digest=self.task.content_hash,
        task_pin=self.spec.task_pin,
        benchmark=self.spec.benchmark,
        model=self.spec.model,
        environment_digest=self.task.environment.content_hash,
        verifier_digests=self.spec.verifier_digests,
        agent_digest=agent.content_hash,
        harness_digest=self.spec.harness.digest if self.spec.harness else "",
        harness_grant=self.spec.harness_grant,
        mode=self.job_spec.mode,
        runtime_provider=self.task.environment.runtime.provider,
        placement=self.task.environment.runtime.placement,
        runtime_identity=content_hash(self.task.environment.runtime),
        artifact_hashes={item.path: item.digest for item in artifacts},
        tito_artifact=tito,
        trace_id=trace_id,
        started_at=started,
        completed_at=datetime.now(timezone.utc),
        timings=timings,
        phases=tuple(sorted(phases, key=lambda item: item.started_at)),
        cost_usd=cost_usd,
    )


async def _collect(self: TrialRunner, attempt: _Attempt, handle: SandboxHandle) -> None:
    agent, players, provider, secrets = (
        attempt.agent,
        attempt.players,
        attempt.provider,
        attempt.secrets,
    )
    execution_id, host = attempt.execution_id, attempt.host
    collection_started = datetime.now(timezone.utc)
    attempt.stdout = _redact_bytes(_joined(players, "stdout"), secrets)
    attempt.stderr = _redact_bytes(_joined(players, "stderr"), secrets)
    attempt.trace_id = next(
        (item.execution.trace_id for item in players if item.execution is not None),
        None,
    )
    job_only = _JOB_ARTIFACTS | (_HOST_VIEWS if self._hosted else frozenset())
    for player in players:
        if player.execution is None:
            continue
        if player.binding.external is not None:
            player.artifacts = player.files
            continue
        paths = tuple(
            dict.fromkeys((*player.execution.output_paths, *player.execution.artifact_paths))
        )
        player.artifacts = tuple(
            item
            for item in await provider.download_artifacts(
                handle, paths, root=player.workspace, user=player.user
            )
            # Only the Job writes these; a Harness file by the same name is dropped.
            if item.path not in job_only
        )
    attempt.artifacts = () if self.seat_names else players[0].artifacts
    if host is not None:
        if self._journal is not None:
            with contextlib.suppress(Exception):
                await self._write_journal()
        self._live = None
        try:
            attempt.host_report = await host.finish()
        except AppHostTampered as exc:
            attempt.host_signed = False
            raise ExecutionFailure(ErrorCode.ENVIRONMENT_FAILED, str(exc)) from exc
        attempt.host_signed = True
        host_report = attempt.host_report = self._with_prefix(attempt.host_report)
        attempt.app_report = host_report.apps
        attempt.environment_observation = host_report.observation
        attempt.environment_view_doc = host_report.view
        # An App's error or a reward hook's exception can quote a secret; what
        # is stored is masked, while the Verifiers below read the live report.
        stored = HostReport.parse(_redact_json(asdict(host_report), secrets))
        attempt.artifacts = _with_host_steps(attempt.artifacts, stored)
        attempt.artifacts = await self._collect_workspace(
            provider, handle, host_report, attempt.artifacts
        )
        if self.seat_names:
            for player in players:
                attempt.artifacts = (
                    *attempt.artifacts,
                    *seat_files(
                        str(player.seat),
                        self._seat_artifacts(player, stored, execution_id),
                    ),
                )
    else:
        attempt.artifacts = _with_blobs(attempt.artifacts)
        attempt.environment_observation = await _optional_json(
            provider, handle, "observation.json", root="/workspace/harness"
        )
        attempt.environment_view_doc = await _optional_json(
            provider, handle, "view.json", root="/workspace/harness"
        )
    if attempt.app_report:
        attempt.artifacts = _with_artifact(
            attempt.artifacts,
            _json_artifact("apps.json", _redact_json(attempt.app_report, secrets)),
        )
        state = Episode.from_apps(attempt.app_report).state
        if state:
            attempt.artifacts = _with_artifact(
                attempt.artifacts, _json_artifact("state.json", _redact_json(state, secrets))
            )
    if attempt.environment_observation:
        attempt.artifacts = _with_artifact(
            attempt.artifacts,
            _json_artifact(
                "observation.json", _redact_json(attempt.environment_observation, secrets)
            ),
        )
    if attempt.environment_view_doc:
        attempt.artifacts = _with_artifact(
            attempt.artifacts,
            _json_artifact("view.json", _redact_json(attempt.environment_view_doc, secrets)),
        )
    if self.seat_names:
        # Each seat's transcript and cost are its own, under seats/<seat>/.
        costs = [item.cost_usd for item in players if item.cost_usd is not None]
        attempt.cost_usd = math.fsum(costs) if costs else None
    else:
        attempt.artifacts, attempt.cost_usd = self._with_transcripts(
            attempt.artifacts, execution_id, binding=agent, model=self.spec.model
        )
    self._cost_usd = attempt.cost_usd
    attempt.phases.append(
        PhaseTiming(
            name="artifact_collection",
            started_at=collection_started,
            completed_at=datetime.now(timezone.utc),
        )
    )

    if self.job_spec.mode is JobMode.TRAIN:
        if self.seat_names:
            references = [
                _validate_tito(item.package, item.artifacts)
                for item in players
                if item.execution is not None
            ]
            first = next(item for item in players if item.execution is not None)
            attempt.tito = references[0].model_copy(
                update={"name": f"{SEAT_ARTIFACTS}/{first.seat}/{references[0].name}"}
            )
        else:
            attempt.tito = _validate_tito(attempt.package, attempt.artifacts)
