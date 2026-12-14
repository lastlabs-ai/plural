"""Run each player's Harness and keep the execution's journal and heartbeat."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from plural.common import ErrorCode, HarnessProtocol
from plural.config import resolve_gateway_url
from plural.environments.definition import episode_seconds
from plural.execution.apps import AppHostSession
from plural.execution.engine.collect import _host_file, _redact_bytes
from plural.execution.engine.errors import ExecutionFailure, _classify
from plural.execution.engine.plan import _Attempt, _Player
from plural.execution.external import ExternalAgentRunner
from plural.execution.journal import RunJournal
from plural.external.protocol import EpisodeGateway, signing_key
from plural.harness.episode import EPISODE_FILE
from plural.harness.native_runner import (
    CREDIT_PAUSE_VARIABLE,
    DEFAULT_CREDIT_PAUSE_SECONDS,
    STOP_VARIABLE,
)
from plural.harness.runner import (
    HarnessExecution,
    HarnessExecutionError,
    HarnessRunner,
    is_native_runner,
)
from plural.harness.segments import (
    DEFAULT_GRACE_SECONDS,
    SEGMENT_END_VARIABLE,
    segment_end_request,
)
from plural.sandbox import (
    DownloadedFile,
    FileUpload,
    SandboxHandle,
    SandboxProvider,
)
from plural.tasks import TaskDefinition

if TYPE_CHECKING:
    from plural.execution.engine.trial import TrialRunner

logger = logging.getLogger(__name__)


"""With Apps, only the App host says what the State, observation, and view were."""


async def _episode_recorded(host: AppHostSession) -> bool:
    """Whether the App host ran any action, so a retry would let the Harness try again.

    Returns:
        True when it did, or when it cannot say.
    """
    try:
        return bool((await host.finish()).steps)
    except Exception:  # noqa: BLE001 - an unreadable host may have run steps
        return True


async def _run_player(
    self: TrialRunner,
    provider: SandboxProvider,
    handle: SandboxHandle,
    task: TaskDefinition,
    player: _Player,
    secrets: dict[str, str],
) -> HarnessExecution:
    """Run one player's part of the episode: its Harness, or its External Agent."""
    request = self._run_request(task, player)
    external = player.binding.external
    if external is None:
        env = _stop_env(task, player.package.definition, player.env)
        if self._segment is not None:
            env[SEGMENT_END_VARIABLE] = self._segment.file
        return await HarnessRunner(provider).run(
            handle,
            player.package.definition,
            request,
            env=env,
            timeout_seconds=_harness_timeout(task, player.package.definition, player.env),
            user=player.user,
            setup=False,
            private=player.seat is not None and self._seats_isolated(task),
        )
    if self.episode_server is None:
        raise ExecutionFailure(
            ErrorCode.CONFIGURATION,
            f"Agent {player.binding.name!r} is external, and this Job serves no episodes.",
        )
    value = self.environ.get(external.signing_key, "")
    secrets[external.signing_key] = value
    run = await ExternalAgentRunner(provider, self.episode_server).run(
        handle,
        player.binding,
        request,
        key=signing_key(value),
        env=player.env,
        user=player.user,
        files=self._resource_files,
        gateway=self._episode_gateway(),
        timeout_seconds=episode_seconds(task.environment.limits),
        on_token=lambda token: secrets.__setitem__("PLURAL_EPISODE_TOKEN", token),
    )
    player.run = run
    player.files = tuple(
        DownloadedFile(path=item.path, data=_redact_bytes(item.data, secrets))
        for item in run.artifacts
    )
    return run.execution


def _start_journal(self: TrialRunner, task: TaskDefinition, execution_id: int) -> None:
    """Begin the run journal of an execution whose Environment checkpoints as it runs."""
    if task.environment.checkpoint_every is None:
        return
    journal = RunJournal.of(self.store.trial_path(self.spec))
    resume = self.resume_from
    if resume is None:
        journal.start(execution_id)
    else:
        checkpoint = resume.checkpoint
        bundle = resume.bundle
        journal.start(
            execution_id,
            prefix={
                "steps": checkpoint.prefix_steps,
                "states": checkpoint.prefix_states,
                "metrics": checkpoint.prefix_metrics,
                "personas": [
                    item
                    for item in checkpoint.personas
                    if int(item.get("step") or 0) <= checkpoint.step
                ],
                "checkpoints": resume.markers,
            },
            resumed_from=resume.record.from_execution_id,
            workspace=(resume.workspace, bundle.read_bytes())
            if bundle is not None and bundle.is_file()
            else None,
        )
    self._journal = journal


async def _write_journal(self: TrialRunner) -> None:
    """Append what the host recorded since the last poll; at a run checkpoint,
    keep the Agent's episode record too, for its context."""
    journal = self._journal
    live = self._live
    if journal is None:
        return
    if live is None:
        journal.touch()
        return
    provider, handle, host, player = live
    # The heartbeat and the final write both poll; one at a time, so no point is kept twice.
    async with self._journal_lock:
        progress = await host.request("progress", timeout=60, since=journal.cursors())
        if not isinstance(progress, Mapping):
            journal.touch()
            return
        added = journal.append(progress)
        snapshots = progress.get("workspace")
        if added and isinstance(snapshots, Mapping) and snapshots.get("bundle"):
            report = {key: value for key, value in snapshots.items() if key != "bundle"}
            # Without its files a checkpoint would restore the Apps but not the workspace.
            with contextlib.suppress(Exception):
                journal.workspace(
                    report, await _host_file(provider, handle, str(snapshots["bundle"]))
                )
    if added:
        with contextlib.suppress(Exception):
            files = await provider.download_files(handle, (EPISODE_FILE,), root=player.workspace)
            if files:
                journal.episode(files[0].data)


def _episode_gateway(self: TrialRunner) -> EpisodeGateway | None:
    """Where an External Agent may call models: only with this execution's own key."""
    if self._gateway_key is None:
        return None
    url = resolve_gateway_url(None, self._job_environ)
    return EpisodeGateway(url=url, key=self._gateway_key)


async def _heartbeat(self: TrialRunner, execution_id: int) -> None:
    while True:
        await asyncio.sleep(5)
        if self._journal is not None:
            try:
                await self._write_journal()
            except Exception as exc:  # noqa: BLE001 - the journal never fails the Trial
                logger.warning("Trial %s journal: %s", self.spec.trial_id, exc)
        self.store.emit(
            self.spec.job_id,
            "heartbeat",
            "running",
            trial_id=self.spec.trial_id,
            execution_id=execution_id,
        )


@dataclass
class _Segment:
    """The Harnesses running now, so the runner can ask them to end the segment."""

    provider: SandboxProvider
    handle: SandboxHandle
    players: list[_Player]
    file: str
    """The request's path in each player's workspace, unique to this execution."""
    enforcer: asyncio.Task[None] | None = field(default=None, repr=False)


async def request_segment_end(
    self: TrialRunner, reason: str, *, grace_seconds: float = DEFAULT_GRACE_SECONDS
) -> bool:
    """Ask the running Harness to end its segment, and stop it after ``grace_seconds``.

    A live run's runner calls this when it ends a segment the Environment won't end
    itself, such as at a scheduled close or an owner's pause. The Harness sees the
    request through ``PLURAL_SEGMENT_END_FILE``, wraps up, and returns with the stop
    reason ``segment_ended``. Then the execution finishes as usual: the Volume is
    saved and the Trial recorded.

    Args:
        reason: Why the segment ends, such as ``market_closed`` or ``by_owner``.
        grace_seconds: How long the Harness has before its processes are stopped.

    Returns:
        True when a Harness was running and was asked; False otherwise.
    """
    segment = self._segment
    if segment is None:
        return False
    data = segment_end_request(reason, grace_seconds=grace_seconds)
    for player in segment.players:
        await segment.provider.upload_files(
            segment.handle,
            (FileUpload(path=segment.file, data=data, mode=0o644),),
            root=player.workspace,
        )
    if segment.enforcer is None:
        segment.enforcer = asyncio.create_task(_stop_after(self, segment, grace_seconds))
    return True


async def _stop_after(self: TrialRunner, segment: _Segment, grace_seconds: float) -> None:
    await asyncio.sleep(grace_seconds)
    if self._segment is segment:
        logger.warning(
            "Trial %s: the Harness did not end its segment within %gs; stopping it.",
            self.spec.trial_id,
            grace_seconds,
        )
        with contextlib.suppress(Exception):
            await segment.provider.stop_user_processes(
                segment.handle, [player.user for player in segment.players]
            )


STOP_GRACE_SECONDS = 30.0
"""How long past its own deadline the native runner has to stop before it is killed."""


def _harness_timeout(
    task: TaskDefinition, definition: HarnessProtocol, env: Mapping[str, str]
) -> float:
    """Seconds a Harness may run before it is killed.

    The episode's ``max_seconds`` governs the Harness, however long it is; the
    Runtime's ``timeout_seconds`` governs every other command. Another Harness
    is killed at ``max_seconds``. The native runner stops itself at that
    deadline, timed from when it starts, so it gets a grace period to end the
    episode and write its files; a Trial it ends that way is still scored.
    """
    limits = task.environment.limits
    allowed = episode_seconds(limits) + (
        STOP_GRACE_SECONDS if is_native_runner(definition) else 0.0
    )
    return allowed + _credit_pause(definition, env)


def _stop_env(
    task: TaskDefinition, definition: HarnessProtocol, env: Mapping[str, str]
) -> dict[str, str]:
    """A Harness's environment, told how many seconds the episode has.

    The native runner stops at that deadline and is killed a grace period
    later, so the kill never cuts it off mid-episode.
    """
    del definition
    stop = max(1.0, episode_seconds(task.environment.limits))
    return {**env, STOP_VARIABLE: f"{stop:g}"}


def _credit_pause(definition: HarnessProtocol, env: Mapping[str, str]) -> float:
    """Extra time for a Harness that waits for credits without spending its own.

    The native runner leaves time spent waiting for credits out of the
    episode's max_seconds, so the Runtime's limit must allow for it. Other
    Harnesses keep their limit, and fail when the account runs out.
    """
    if not is_native_runner(definition):
        return 0.0
    if not env.get("PLURAL_GATEWAY_URL") or env.get("PLURAL_AGENT_ENDPOINT"):
        return 0.0
    return float(env.get(CREDIT_PAUSE_VARIABLE) or DEFAULT_CREDIT_PAUSE_SECONDS)


def _begin(self: TrialRunner, attempt: _Attempt) -> asyncio.Task[None]:
    self.episode_recorded = False
    self.harness_killed = False
    self._cost_usd = None
    self.identity_findings = []
    self._live = None
    self._journal = None
    with contextlib.suppress(OSError):
        self._start_journal(attempt.task, attempt.execution_id)
    heartbeat = asyncio.create_task(self._heartbeat(attempt.execution_id))
    self.store.emit(
        self.spec.job_id,
        "provisioning",
        "provisioning",
        trial_id=self.spec.trial_id,
        execution_id=attempt.execution_id,
        data={"provider": attempt.provider.name, "placement": self.spec.placement},
    )
    return heartbeat


async def _execute(self: TrialRunner, attempt: _Attempt, handle: SandboxHandle) -> None:
    task, players, provider, secrets = (
        attempt.task,
        attempt.players,
        attempt.provider,
        attempt.secrets,
    )
    self._segment = _Segment(
        provider, handle, list(players), f".plural/segment-end-{attempt.execution_id}.json"
    )
    try:
        async with attempt.phase("agent_execution"):
            outcomes = await asyncio.gather(
                *(self._run_player(provider, handle, task, player, secrets) for player in players),
                return_exceptions=True,
            )
    finally:
        segment, self._segment = self._segment, None
        if segment is not None and segment.enforcer is not None:
            segment.enforcer.cancel()
    failure: BaseException | None = None
    for player, outcome in zip(players, outcomes, strict=True):
        if isinstance(outcome, BaseException):
            if not isinstance(outcome, Exception):
                raise outcome
            if not self.seat_names:
                failure = outcome
                break
            # One seat's Harness failing ends its part, not the others'.
            player.error = _redact_bytes(str(outcome).encode(), secrets).decode(errors="replace")[
                :1000
            ]
            if isinstance(outcome, HarnessExecutionError):
                player.stdout, player.stderr = outcome.stdout, outcome.stderr
            continue
        player.execution = outcome
        player.stdout, player.stderr = outcome.stdout, outcome.stderr
    if failure is None and all(player.execution is None for player in players):
        failure = next(item for item in outcomes if isinstance(item, BaseException))
    # Whatever a Harness left running must neither act during verification
    # nor swap a declared file for a symlink while it is downloaded.
    with contextlib.suppress(Exception):
        await provider.stop_user_processes(handle, [item.user for item in players])
    if failure is not None:
        if _classify(failure) is ErrorCode.TIMEOUT:
            self.harness_killed = True
            if attempt.host is not None:
                self.episode_recorded = await _episode_recorded(attempt.host)
        raise failure
