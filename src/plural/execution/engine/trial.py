"""Run one Trial: each phase of a TrialExecution, in order."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
from collections.abc import Callable, Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from plural.agents import AgentBinding
from plural.changes import ForkPoint
from plural.checkpoints import Checkpoint
from plural.credentials import CredentialValue
from plural.execution.apps import AppHostSession
from plural.execution.engine import collect, execute, plan, policy, score, setup, stream, verify
from plural.execution.engine.collect import RESULT_FILES, _redact_bytes, first_json_mapping
from plural.execution.engine.plan import (
    GatewayKeys,
    GatewayUsageReader,
    LiveSegment,
    ResumePoint,
    _Player,
)
from plural.execution.episode_server import EpisodeServer
from plural.execution.inputs import ResourceResolver
from plural.execution.journal import RunJournal
from plural.execution.policy import ProjectPolicy
from plural.execution.store import JobStore
from plural.jobs import (
    IntegrityFinding,
    JobSpec,
    TrialResult,
    TrialSpec,
)
from plural.local_models import LocalModelIdentity
from plural.sandbox import (
    SandboxHandle,
    SandboxProvider,
)
from plural.tasks import TaskDefinition
from plural.volumes import (
    EventEmitter,
    VolumeSave,
    VolumeSnapshotter,
    VolumeSource,
    VolumeVersion,
    emit_version,
    harness_fingerprint,
)

logger = logging.getLogger(__name__)

_HARNESS_SOURCE = re.compile(r"^(seed|volume@[0-9a-f]{64})$")
HARNESS_WATCH_SECONDS = 2.0
"""How often a running execution looks for changes to ``/memory/harness/``."""


class TrialRunner:
    """Runs one immutable Trial, recording append-only TrialExecutions.

    Internal to the engine: :class:`plural.Job` plans and runs Trials. Formerly ``Trial``.
    """

    _plan = plan._plan
    _checkpoint_bundle = plan._checkpoint_bundle
    _wants_host = plan._wants_host
    _fork_point = plan._fork_point
    _tools_offered = plan._tools_offered
    _history = plan._history
    _players = plan._players
    _seats_isolated = staticmethod(plan._seats_isolated)
    _environment_payload = plan._environment_payload
    _run_request = plan._run_request
    _attachments = plan._attachments

    _authorize = policy._authorize
    _check_model_identity = policy._check_model_identity
    _execution_requirements = policy._execution_requirements
    _execution_environ = policy._execution_environ
    _persona_key = policy._persona_key
    _verifier_secret_values = policy._verifier_secret_values

    _provision = setup._provision
    _setup = setup._setup
    _teardown = setup._teardown
    _restore_inputs = setup._restore_inputs
    _restore_workspace = setup._restore_workspace
    _snapshot_ignore = setup._snapshot_ignore
    _preflight_harness = setup._preflight_harness
    _plural_distribution = setup._plural_distribution
    _stage_environment = setup._stage_environment
    _environment_uploads = setup._environment_uploads

    _begin = execute._begin
    _execute = execute._execute
    _segment_seconds = execute._segment_seconds
    _watch_segment = execute._watch_segment
    _run_player = execute._run_player
    _start_journal = execute._start_journal
    _write_journal = execute._write_journal
    _episode_gateway = execute._episode_gateway
    _heartbeat = execute._heartbeat
    request_segment_end = execute.request_segment_end

    _begin_stream = stream._begin_stream
    _open_stream = stream._open_stream
    _mirror = stream._mirror
    _close_stream = stream._close_stream

    _collect = collect._collect
    _collect_workspace = collect._collect_workspace
    _episode_workspace = collect._episode_workspace
    _with_prefix = collect._with_prefix
    _seat_artifacts = collect._seat_artifacts
    _receipt = collect._receipt

    _verify = verify._verify
    _app_query = verify._app_query
    _reward_ledger = verify._reward_ledger
    _with_ledger = verify._with_ledger
    _emit_rewards = verify._emit_rewards
    _run_verifiers = verify._run_verifiers
    _check_seats = verify._check_seats
    _episode = verify._episode
    _run_score_command = verify._run_score_command
    _verifier_env = verify._verifier_env

    _scored = score._scored
    _failed = score._failed
    _record = score._record
    _fork_fields = score._fork_fields
    _metered = score._metered
    _canary = score._canary
    _carried_turns = score._carried_turns
    _carried_cost = score._carried_cost
    _gates = score._gates
    _seat_results = score._seat_results

    def __init__(
        self,
        spec: TrialSpec,
        *,
        job_spec: JobSpec,
        provider_for: Callable[[str], SandboxProvider],
        store: JobStore,
        environ: Mapping[str, str],
        project_policy: ProjectPolicy,
        resource_resolvers: Mapping[str, ResourceResolver] | None = None,
        credentials: Mapping[str, CredentialValue | str] | None = None,
        episode_server: EpisodeServer | None = None,
        gateway_keys: GatewayKeys | None = None,
        gateway_usage: GatewayUsageReader | None = None,
        model_identity: LocalModelIdentity | None = None,
        resume_from: ResumePoint | None = None,
        budget_usd: float | None = None,
        stream_records: bool = False,
        live: LiveSegment | None = None,
        volume: VolumeSnapshotter | None = None,
        volume_version: str | None = None,
        emit: EventEmitter | None = None,
        agent_user: str | None = None,
    ) -> None:
        self.spec = spec
        self.agent_user = agent_user
        """The Agent's own OS user, for a live run whose Agents share one sandbox."""
        self.volume = volume
        """The Agent's Volume, mounted for an Agent with ``volume: true``."""
        self.volume_version = volume_version
        """The version to mount; the Volume's latest when ``None``."""
        self.volume_save: VolumeSave | None = None
        """What the last execution saved to the Volume at its end."""
        self.emit = emit
        """Posts live events (``version``, ``harness_fallback``) as ``(kind, payload, key)``."""
        self.harness_watch_seconds = HARNESS_WATCH_SECONDS
        self.harness_source: str | None = None
        """For ``harness: self``: which loop ran last, ``seed`` or ``volume@<version>``."""
        self._segment: execute._Segment | None = None
        self.job_spec = job_spec
        self.live = live
        """The live segment this execution runs, for a live Benchmark's runner."""
        self.stream_records = stream_records
        """Whether to mirror each execution's records as they happen, for a tracker."""
        self._stream: (
            tuple[SandboxProvider, SandboxHandle, AppHostSession | None, _Player, dict[str, str]]
            | None
        ) = None
        self._stream_dir: Path | None = None
        self._stream_cursors: dict[str, int] = {}
        self._stream_episode = 0
        self._stream_lock = asyncio.Lock()
        self.resume_from = resume_from
        self.budget_usd = budget_usd
        """At most what this execution may spend on models, on top of its Environment's limit."""
        self._journal: RunJournal | None = None
        self._journal_lock = asyncio.Lock()
        self._live: tuple[SandboxProvider, SandboxHandle, AppHostSession, _Player] | None = None
        self.model_identity = model_identity
        self.identity_findings: list[IntegrityFinding] = []
        self.credentials = dict(credentials or {})
        self.episode_server = episode_server
        self.gateway_keys = gateway_keys
        self.gateway_usage = gateway_usage
        self._gateway_key: str | None = None
        self._job_environ = environ
        self._resource_files: dict[str, bytes] = {}
        self._attached: dict[tuple[str, int], tuple[list[dict[str, Any]], list[str]]] = {}
        self.provider_for = provider_for
        self.store = store
        self.environ = environ
        self.resource_resolvers = resource_resolvers or {}
        self.project_policy = project_policy
        self._active: dict[tuple[str, str], SandboxHandle] = {}
        self.episode_recorded = False
        """Whether the last execution's Harness timed out after the App host ran an action."""
        self.harness_killed = False
        """Whether the last execution's Harness was killed for running past its time."""
        self._cost_usd: float | None = None
        self._hosted = bool(self.task.environment.apps)
        self._scratch: Path | None = None
        self._workspace_report: dict[str, Any] = {}
        self._point: ForkPoint | None = None

    @property
    def task(self) -> TaskDefinition:
        """Pinned Task selected by this Trial."""
        return next(
            item for item in self.job_spec.tasks if item.content_hash == self.spec.task_digest
        )

    @property
    def agent(self) -> AgentBinding:
        """Pinned Agent selected by this Trial."""
        return next(item for item in self.job_spec.agents if item.agent_id == self.spec.agent_id)

    @property
    def checkpoint(self) -> Checkpoint | None:
        """The checkpoint this Trial starts from: its fork's, or its Task's, or none.

        A resumed execution starts from its own latest run checkpoint.
        """
        if self.resume_from is not None:
            return self.resume_from.checkpoint
        if self.job_spec.fork is not None:
            return self.job_spec.fork.checkpoint
        return self.task.checkpoint

    async def cancel(self) -> None:
        """Cancel all active sandboxes."""
        await asyncio.gather(
            *(
                self.provider_for(provider).cancel(handle)
                for (provider, _), handle in tuple(self._active.items())
            ),
            return_exceptions=True,
        )

    async def run(self, retry: int, execution_id: int) -> TrialResult:
        """Run one TrialExecution."""
        attempt = self._plan(retry, execution_id)
        heartbeat = self._begin(attempt)
        volume_in: VolumeVersion | None = None
        self.volume_save = None
        self.harness_source = None
        try:
            await self._authorize(attempt)
            handle = await self._provision(attempt)
            try:
                await self._setup(attempt, handle)
                volume_in = await self._mount_volume()
                watcher = await self._watch_harness()
                try:
                    await self._execute(attempt, handle)
                finally:
                    if watcher is not None:
                        watcher.cancel()
                        with contextlib.suppress(asyncio.CancelledError):
                            await watcher
                    await self._save_volume()
                await self._collect(attempt, handle)
                self._report_harness(attempt)
                await self._verify(attempt)
            finally:
                await self._teardown(attempt, handle)
            result = await self._scored(attempt)
        except BaseException as exc:
            if isinstance(exc, (KeyboardInterrupt, SystemExit)):
                raise
            result = await self._failed(attempt, exc)
        if self.volume_save is not None:
            result = result.model_copy(
                update={"volume_in": volume_in, "volume_out": self.volume_save.version}
            )
        if self.harness_source is not None:
            result = result.model_copy(update={"harness_source": self.harness_source})
        await self._record(attempt, result, heartbeat)
        return result

    @property
    def _uses_volume(self) -> bool:
        return self.volume is not None and self.agent.agent.volume

    async def _mount_volume(self) -> VolumeVersion | None:
        """Put the pinned Volume version in its folder before the Harness starts."""
        if not self._uses_volume:
            return None
        assert self.volume is not None
        return await asyncio.to_thread(self.volume.start, self.volume_version)

    async def _save_volume(self) -> None:
        """Save the Volume's folder as its next version once the Harness has stopped."""
        if not self._uses_volume or not (self.volume and self.volume.available):
            return
        self.volume_save = await self._volume_version("segment_end")

    async def _volume_version(self, source: VolumeSource) -> VolumeSave:
        """Save the Volume's folder now, and emit its ``version`` event when it made one."""
        assert self.volume is not None
        save = await asyncio.to_thread(self.volume.end, execution_id=None, source=source)
        for warning in (f"{path}: {reason}" for path, reason in save.skipped):
            logger.warning("Trial %s Volume: left out %s", self.spec.trial_id, warning)
        if save.refused:
            logger.warning("Trial %s Volume: %s", self.spec.trial_id, save.refused)
        if self.emit is not None:
            try:
                emit_version(save, self.emit, agent_id=self.agent.name, source=source)
            except Exception as exc:  # noqa: BLE001 - an event never fails the Trial
                logger.warning("Trial %s version event: %s", self.spec.trial_id, exc)
        return save

    async def _watch_harness(self) -> asyncio.Task[None] | None:
        """Watch ``/memory/harness/`` while the Harness runs; ``None`` without a Volume."""
        if not self._uses_volume or not (self.volume and self.volume.available):
            return None
        mounted = await asyncio.to_thread(harness_fingerprint, self.volume.root)
        return asyncio.create_task(self._harness_changes(mounted))

    async def _harness_changes(self, mounted: str) -> None:
        """Save a version each time the Agent's own loop changes and then holds still.

        A change saves once the folder looks the same on two polls in a row, so a
        loop written over several calls is saved once it is done.
        """
        assert self.volume is not None
        root = self.volume.root
        saved = seen = mounted
        while True:
            await asyncio.sleep(self.harness_watch_seconds)
            current = await asyncio.to_thread(harness_fingerprint, root)
            if current == seen and current != saved:
                try:
                    await self._volume_version("harness_changed")
                except Exception as exc:  # noqa: BLE001 - the segment-end save still runs
                    logger.warning("Trial %s Volume: %s", self.spec.trial_id, exc)
                saved = current
            seen = current

    def _report_harness(self, attempt: Any) -> None:
        """Read which loop ran from the Harness's result, and emit each fallback.

        Only ``harness: self`` reports these. The values come from the Agent's own
        process, so they are taken only in their expected shapes.
        """
        result = first_json_mapping(getattr(attempt, "artifacts", ()) or (), RESULT_FILES)
        source = result.get("harness_source")
        if isinstance(source, str) and _HARNESS_SOURCE.match(source):
            self.harness_source = source
        fallbacks = result.get("harness_fallback")
        if self.emit is None or not isinstance(fallbacks, list):
            return
        execution_id = getattr(attempt, "execution_id", "")
        secrets = getattr(attempt, "secrets", None) or {}
        for item in fallbacks[:10]:
            if not isinstance(item, dict):
                continue
            failed = item.get("failed_version")
            using = item.get("using")
            payload = {
                "agent_id": self.agent.name,
                "failed_version": failed if isinstance(failed, str) else None,
                "error": _redact_bytes(str(item.get("error") or "").encode(), secrets).decode(
                    errors="replace"
                )[:2000],
                "using": using
                if isinstance(using, str) and _HARNESS_SOURCE.match(using)
                else "seed",
                "at": str(item.get("at") or datetime.now(timezone.utc).isoformat()),
            }
            key = f"{execution_id}:harness_fallback:{payload['failed_version']}"
            try:
                self.emit("harness_fallback", payload, key)
            except Exception as exc:  # noqa: BLE001 - an event never fails the Trial
                logger.warning("Trial %s fallback event: %s", self.spec.trial_id, exc)

    @property
    def seat_names(self) -> tuple[str, ...]:
        """The party's seats, in order; empty for a Trial one Agent works alone."""
        return tuple(item.seat for item in self.spec.seats)
