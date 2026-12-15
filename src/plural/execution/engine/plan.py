"""Plan a TrialExecution: its Harness package, its players, and what it starts from."""

from __future__ import annotations

import asyncio
import contextlib
import copy
import secrets as token_source
import time
from collections.abc import AsyncIterator, Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from plural.agents import AgentBinding
from plural.agents.tool_overrides import apply_tool_overrides
from plural.changes import ForkPoint, apply_change
from plural.checkpoints import Checkpoint, history_rule, transcript_text
from plural.common import ErrorCode, HarnessPackage
from plural.credentials import CredentialUse
from plural.environments.definition import episode_seconds, party_seats
from plural.execution.apps import (
    AppHostSession,
    HostReport,
    environment_payload,
    trial_seed,
)
from plural.execution.bootstrap import PluralDistribution
from plural.execution.engine.errors import ExecutionFailure
from plural.execution.external import ExternalRun
from plural.execution.metering import GatewayUsage
from plural.execution.policy import sandbox_requirements_for
from plural.execution.seats import (
    seat_stage,
    seat_workspace,
)
from plural.harness.attach import attachments, task_files
from plural.harness.builtins import (
    BUILTIN_HARNESS_NAMES,
    FileOptions,
    file_options,
    package_tools,
)
from plural.harness.packages import (
    BUILTIN_PROFILES,
    WORKSPACE_TOOLS,
    external_v1,
    native_actions_v1,
    native_chat_v1,
    native_workspace_v1,
)
from plural.harness.protocol import HarnessResume, HarnessRunRequest
from plural.jobs import (
    ArtifactReference,
    ForkRecord,
    JobMode,
    PhaseName,
    PhaseTiming,
    ResumeRecord,
    SeatResult,
    VerifierResult,
)
from plural.parts import restored_messages
from plural.sandbox import (
    CapabilityError,
    DownloadedFile,
    SandboxHandle,
    SandboxProvider,
    SandboxRequirements,
)
from plural.tasks import TaskDefinition
from plural.toolkits import toolkit_payload, toolkit_tools

if TYPE_CHECKING:
    from plural.execution.engine.trial import TrialRunner


def _package_for(agent: AgentBinding, task: TaskDefinition) -> HarnessPackage:
    if agent.external is not None:
        return external_v1()
    if agent.harness_package is not None:
        return agent.harness_package
    if agent.harness is None:
        if not task.environment.apps:
            # A bare Environment: the native loop brings its own workspace tools.
            return native_workspace_v1()
        return native_actions_v1() if task.environment.actions else native_chat_v1()
    factory = BUILTIN_PROFILES.get(agent.harness.name)
    if factory is None:
        raise ExecutionFailure(
            ErrorCode.CONFIGURATION,
            f"Agent {agent.name!r} has no executable Harness package",
        )
    package = factory()
    if package.definition.revision != agent.harness.revision:
        raise ExecutionFailure(ErrorCode.CONFIGURATION, "built-in Harness revision mismatch")
    return package


def _requirements(task: TaskDefinition, package: HarnessPackage) -> SandboxRequirements:
    environment = task.environment
    requirements = sandbox_requirements_for(
        environment,
        harness_digest=package.source.digest or package.content_hash,
    )
    if package.source.kind != "oci":
        return requirements
    runtime = environment.runtime
    if runtime.image or runtime.snapshot or runtime.declarative_image or runtime.build_context:
        raise CapabilityError(
            "OCI Harness composition with a separate Environment image is unsupported"
        )
    if package.source.digest is None:
        raise ValueError("OCI Harness requires a digest")
    reference = (
        package.source.uri
        if "@sha256:" in package.source.uri
        else f"{package.source.uri}@{package.source.digest}"
    )
    return requirements.model_copy(update={"image": reference})


def _runtime_image(requirements: SandboxRequirements) -> SandboxRequirements:
    """Requirements without the execution identity, which also names the Harness."""
    return requirements.model_copy(update={"execution_identity": ""})


def sandbox_lifetime(task: TaskDefinition, episode: float | None = None) -> float:
    """The longest a Trial's sandbox may live: its budgets plus a margin.

    Setup, the episode, and verification each have their own limit, so the
    sandbox outlives none of them, and a provider that can stop a sandbox on
    its own stops one whose Job died. ``episode`` is a live segment's length,
    which takes the place of the episode's ``max_seconds``.

    Returns:
        Seconds.
    """
    runtime = task.environment.runtime
    return (
        (episode_seconds(task.environment.limits) if episode is None else episode)
        + runtime.timeout_seconds
        + runtime.build_timeout_seconds
        + LIFETIME_MARGIN_SECONDS
    )


GatewayKeys = Callable[[str, int, int], "str | None"]
"""Mints a gateway key for a local Trial's execution, given its time to live in seconds."""
GatewayUsageReader = Callable[[str, int], "GatewayUsage | None"]
"""Reached during setup to install Plural when the image does not already have it."""
LIFETIME_MARGIN_SECONDS = 1_800


def _carried_limits(limits: Mapping[str, Any], record: ResumeRecord) -> dict[str, Any]:
    """An interrupted execution's limits less what it used before its checkpoint.

    Returns:
        The limits the resumed execution runs under.
    """
    carried = dict(limits)
    if carried.get("max_cost_usd") is not None and record.carried_cost_usd:
        carried["max_cost_usd"] = max(0.0, float(carried["max_cost_usd"]) - record.carried_cost_usd)
    if carried.get("max_seconds") is not None and record.carried_seconds:
        carried["max_seconds"] = max(1.0, float(carried["max_seconds"]) - record.carried_seconds)
    return carried


@dataclass(eq=False)
class _Player:
    """One Harness in a Trial: the only one, or the one in a seat."""

    seat: str | None
    binding: AgentBinding
    package: HarnessPackage
    token: str | None = None
    user: str | None = None
    env: dict[str, str] = field(default_factory=dict)
    source: Path | None = None
    execution: Any = None
    files: tuple[DownloadedFile, ...] = ()
    """What an External Agent's episode left, which no Runtime holds."""
    run: ExternalRun | None = None
    artifacts: tuple[DownloadedFile, ...] = ()
    stdout: bytes = b""
    stderr: bytes = b""
    error: str | None = None
    cost_usd: float | None = None

    @property
    def workspace(self) -> str:
        """The folder the Harness runs in and writes its output to."""
        return "/workspace/harness" if self.seat is None else seat_workspace(self.seat)

    @property
    def stage(self) -> str:
        """Where its package is uploaded: its folder, or a stage its seat's user copies."""
        return "/workspace/harness" if self.seat is None else seat_stage(self.seat)


@dataclass(frozen=True)
class ResumePoint:
    """Where an interrupted Trial continues: its latest run checkpoint, and what it spent."""

    checkpoint: Checkpoint
    record: ResumeRecord
    markers: tuple[dict[str, Any], ...] = ()
    """The run checkpoints through this one, kept in the resumed execution's journal."""
    bundle: Path | None = None
    """The workspace snapshots the checkpoint restores its files from."""
    workspace: dict[str, Any] = field(default_factory=dict)
    """Those snapshots' report, kept with the bundle in the resumed execution's journal."""


LIVE_STOP_GRACE_SECONDS = 60.0
"""How long a live segment's Harness has to stop after the segment ends before it is stopped."""


HELD_CLOCK_ALLOWANCE_SECONDS = 900.0
"""Real seconds a segment on a clock that stands still may run past its length:
the time other segments of the run hold the clock while they start or wind down."""


@dataclass(eq=False)
class LiveSegment:
    """One segment of a live Trial: an execution that runs until it is told to end.

    The runner sets :attr:`end` to end it early, such as for a pause; it ends
    on its own after ``seconds``, unless :attr:`on_clock`. Either way the App
    host takes the close measurement, marks a run checkpoint between actions,
    and cuts every later step short with ``message``, and the Harness is
    stopped if it hasn't stopped ``grace_seconds`` later. A segment that ends
    that way is not the Agent's failure.
    """

    seconds: float
    """Real seconds the segment lasts at most."""
    measure_only: bool = False
    """Run the App host and its measurements with no Harness, as while paused."""
    gap: str = ""
    """What the Agent is told first in a resumed segment, such as how long it was paused."""
    speed: float = 1.0
    """Wall seconds per real second on the run's clock; above 1 for a simulated market."""
    origin: float | None = None
    """The wall time the segment starts at, in seconds since the epoch; the real time if None."""
    measure_every_seconds: float | None = None
    """One wall period for every measurement, such as 1800 while paused for credits."""
    message: str = "This session is over. Stop now; you will continue next session."
    reason: str = "market_closed"
    """Why it ends, as a live status reason; the runner sets it before an early end."""
    grace_seconds: float = LIVE_STOP_GRACE_SECONDS
    end: asyncio.Event = field(default_factory=asyncio.Event)
    ended: bool = False
    """Whether the App host was told the segment is over."""
    stopped: bool = False
    """Whether the Harness ran past its grace and was stopped."""
    started: Callable[[], None] | None = None
    """Called when the segment starts running, its sandbox and App host ready."""
    closing: Callable[[], None] | None = None
    """Called when the segment ends, before it winds down."""
    on_clock: bool = False
    """The runner ends the segment on the run's clock, which may stand still while
    other segments start; real deadlines then allow :data:`HELD_CLOCK_ALLOWANCE_SECONDS`."""
    wall: Callable[[], tuple[float, float]] | None = None
    """The run's time now, in seconds since the epoch, and its speed: 0 while it
    stands still. The App host follows it each time :attr:`clock_moved` is set."""
    clock_moved: asyncio.Event = field(default_factory=asyncio.Event)
    """Set by the runner whenever the run's clock may have stopped or started."""


@dataclass(eq=False)
class _Attempt:
    """One TrialExecution as it runs: what each phase leaves for the next.

    A failed execution is recorded from whatever its phases had reached.
    """

    retry: int
    execution_id: int
    task: TaskDefinition
    agent: AgentBinding
    package: HarnessPackage
    players: list[_Player]
    provider: SandboxProvider
    seed: int
    started: datetime
    clock: float
    secrets: dict[str, str] = field(default_factory=dict)
    host_env: dict[str, str] = field(default_factory=dict)
    app_secrets: dict[str, str] = field(default_factory=dict)
    control: str = ""
    requirements: SandboxRequirements | None = None
    distribution: PluralDistribution | None = None
    stdout: bytes = b""
    stderr: bytes = b""
    verifier_stdout: bytes = b""
    verifier_stderr: bytes = b""
    artifacts: tuple[DownloadedFile, ...] = ()
    environment_observation: dict[str, Any] = field(default_factory=dict)
    environment_view_doc: dict[str, Any] = field(default_factory=dict)
    app_report: dict[str, Any] = field(default_factory=dict)
    host_report: HostReport = field(default_factory=HostReport)
    host: AppHostSession | None = None
    app_isolation: Literal["os_user", "none"] | None = None
    seat_isolation: Literal["os_user", "none"] | None = None
    seats_out: tuple[SeatResult, ...] = ()
    trace_id: str | None = None
    verifier_results: tuple[VerifierResult, ...] = ()
    credential_uses: tuple[CredentialUse, ...] = ()
    tito: ArtifactReference | None = None
    cost_usd: float | None = None
    phases: list[PhaseTiming] = field(default_factory=list)
    sandbox: SandboxHandle | None = None
    sandbox_requirements: SandboxRequirements | None = None
    conformance: tuple[str, tuple[str, ...]] = ("missing", ())
    open_network_conformance: str = "missing"
    egress_enforced: bool | None = None
    host_signed: bool | None = None

    @contextlib.asynccontextmanager
    async def phase(self, name: PhaseName) -> AsyncIterator[None]:
        began = datetime.now(timezone.utc)
        try:
            yield
        finally:
            self.phases.append(
                PhaseTiming(name=name, started_at=began, completed_at=datetime.now(timezone.utc))
            )


def _plan(self: TrialRunner, retry: int, execution_id: int) -> _Attempt:
    task = self.task
    agent = self.agent
    package = _package_for(agent, task)
    players = self._players(task, agent, package)
    provider = self.provider_for(task.environment.runtime.provider)
    seed = trial_seed(task.content_hash, self.spec.attempt)
    return _Attempt(
        retry=retry,
        execution_id=execution_id,
        task=task,
        agent=agent,
        package=package,
        players=players,
        provider=provider,
        seed=seed,
        started=datetime.now(timezone.utc),
        clock=time.monotonic(),
    )


def _checkpoint_bundle(self: TrialRunner) -> Path | None:
    """Where the starting checkpoint's workspace snapshots are, on the Job's side."""
    if self.resume_from is not None:
        path = str(self.resume_from.bundle) if self.resume_from.bundle else None
    elif self.job_spec.fork is not None:
        path = self.job_spec.fork.bundle
    else:
        path = self.task.checkpoint_bundle
    return Path(path) if path and Path(path).is_file() else None


def _wants_host(self: TrialRunner) -> bool:
    """Whether an App host runs: always with Apps, and for a bare Environment on
    every Runtime, so Harness tools and workspace snapshots are recorded and signed.
    An External Agent's tools are its own, so its bare episode has none.
    """
    return bool(self.task.environment.apps) or self.agent.external is None


def _fork_point(self: TrialRunner) -> ForkPoint | None:
    """A diagnostic fork's change, made once, or ``None`` for a fork that changes the Agent.

    Raises:
        ExecutionFailure: When the change is unknown or its payload doesn't fit.
    """
    fork = self.spec.fork
    job_fork = self.job_spec.fork
    checkpoint = self.checkpoint
    if fork is None or fork.change is None or job_fork is None or job_fork.change is None:
        return None
    if checkpoint is None:
        return None
    if self._point is None:
        context = checkpoint.context(fork.seat)
        given = job_fork.change.payload
        point = ForkPoint(
            payload=dict(given) if isinstance(given, dict) else {"text": given},
            messages=[dict(item) for item in context.messages],
            observation=checkpoint.observation,
            rendered=checkpoint.rendered,
            environment=environment_payload(self.task, hosted=self._hosted),
            compactions=[dict(item) for item in context.compaction or () if isinstance(item, dict)],
        )
        try:
            self._point = apply_change(job_fork.change.name, point)
        except ValueError as exc:
            raise ExecutionFailure(ErrorCode.CONFIGURATION, str(exc)) from None
    return self._point


def _tools_offered(self: TrialRunner, player: _Player) -> tuple[str, ...]:
    """Every tool a player's Agent is offered: the Environment's actions and its Harness's."""
    actions = {item.name for item in self.task.environment.actions}
    point = self._fork_point()
    if point is not None:
        actions |= set(point.oracles)
    if player.binding.external is not None:
        return tuple(sorted(actions))
    own, _ = package_tools(player.package)
    name = player.package.definition.name
    built_in = name.startswith("native.") or name in BUILTIN_HARNESS_NAMES
    kits = file_options(player.binding.harness_config).toolkits if built_in else ()
    if name.startswith("native.") and player.binding.agent.volume and self.volume is not None:
        own = (*own, *(tool.name for tool in WORKSPACE_TOOLS if tool.name not in actions))
    return tuple(sorted({*actions, *own, *(tool.name for tool in toolkit_tools(kits))}))


def _history(self: TrialRunner, player: _Player) -> tuple[HarnessResume | None, ForkRecord | None]:
    """How the starting checkpoint's history reaches one player, by §4.2's rule.

    Returns:
        What its Harness is told, and what the Trial records; ``None`` for both
        when the episode starts from a reset.
    """
    checkpoint = self.checkpoint
    if checkpoint is None:
        return None, None
    context = checkpoint.context(player.seat)
    fork = self.spec.fork
    point = self._fork_point() if fork is not None and fork.seat == player.seat else None
    if point is not None:
        context = context.model_copy(update={"messages": tuple(point.messages)})
    external = player.binding.external is not None
    supports = (
        player.binding.external.supports_resume
        if player.binding.external is not None
        else package_tools(player.package)[1]
    )
    history, warnings = history_rule(
        context,
        self._tools_offered(player),
        supports_resume=supports,
        external=external,
        agent_name=player.binding.name,
        step=checkpoint.step,
    )
    if point is not None and point.fresh:
        history = "none"
        warnings = [
            *warnings,
            f"The context change started {player.binding.name} with no history.",
        ]
    resume = HarnessResume(
        history=history,
        step=checkpoint.step,
        turn=context.turn,
        messages=tuple(restored_messages(context.messages)) if history == "native" else (),
        transcript=transcript_text(context) if history == "transcript" else "",
        observation=point.observation if point is not None else checkpoint.observation,
        rendered=point.rendered if point is not None else checkpoint.rendered,
        summary=context.summary,
        memory=context.memory,
        note=point.note if point is not None else "",
        gap=self.live.gap if self.live is not None else "",
    )
    record = ForkRecord(
        of_trial_id=checkpoint.trial_id,
        step=checkpoint.step,
        role=fork.role if fork is not None else None,
        history=history,
        checkpoint_digest=checkpoint.digest,
        warnings=tuple(dict.fromkeys([*warnings, *checkpoint.warnings])),
        seat=fork.seat if fork is not None else None,
        change=fork.change if fork is not None else None,
        from_checkpoint=None if fork is not None else self.task.from_checkpoint,
        of_hosted_trial_id=self.job_spec.fork.hosted_trial_id
        if self.job_spec.fork is not None
        else None,
        volume=checkpoint.volume,
    )
    return resume, record


def _players(
    self: TrialRunner, task: TaskDefinition, agent: AgentBinding, package: HarnessPackage
) -> list[_Player]:
    """The Harnesses this Trial runs: one, or one per seat with its own seat token."""
    if task.party is None and self.seat_names:
        raise ExecutionFailure(
            ErrorCode.CONFIGURATION,
            f"Trial has seats, but Task {task.task_id!r}'s Environment has no party.",
        )
    if task.party is None:
        return [_Player(seat=None, binding=agent, package=package)]
    reason = (
        task.party.check(len(self.seat_names))
        if self.seat_names == party_seats(len(self.seat_names))
        else f"Trial seats {list(self.seat_names)} are not seat_1 to seat_N"
    )
    if reason is not None:
        raise ExecutionFailure(ErrorCode.CONFIGURATION, f"Task {task.task_id!r}: {reason}.")
    agents = {item.agent_id: item for item in self.job_spec.agents}
    players: list[_Player] = []
    for assignment in self.spec.seats:
        binding = agents[assignment.agent_id]
        players.append(
            _Player(
                seat=assignment.seat,
                binding=binding,
                package=package if binding is agent else _package_for(binding, task),
                token=token_source.token_urlsafe(32),
            )
        )
    return players


def _seats_isolated(task: TaskDefinition) -> bool:
    party = task.environment.party
    return party is None or party.isolation == "isolated"


def _environment_payload(
    self: TrialRunner, task: TaskDefinition, binding: AgentBinding | None = None
) -> dict[str, Any]:
    """The Environment as a Harness is told it.

    A diagnostic change's edits come first, then the Agent's own tool
    overrides, so a candidate Agent's descriptions hold in a fork too.
    """
    point = self._fork_point()
    payload = (
        copy.deepcopy(point.environment)
        if point is not None
        else environment_payload(task, hosted=self._hosted)
    )
    if binding is not None and binding.agent.tool_overrides:
        payload["actions"] = apply_tool_overrides(
            payload.get("actions") or [], binding.agent.tool_overrides
        )
    if binding is not None and binding.agent.volume and self.volume is not None:
        payload["memory"] = str(self.volume.root)
        current = self.volume.current
        payload["volume_version"] = current.version if current is not None else None
    if self.resume_from is not None:
        payload["limits"] = _carried_limits(payload.get("limits") or {}, self.resume_from.record)
    if self.budget_usd is not None:
        limits = dict(payload.get("limits") or {})
        given = limits.get("max_cost_usd")
        limits["max_cost_usd"] = (
            self.budget_usd if given is None else min(float(given), self.budget_usd)
        )
        payload["limits"] = limits
    return payload


def _attachments(self: TrialRunner, options: FileOptions) -> tuple[list[dict[str, Any]], list[str]]:
    """The Task's files as ``files: attach`` sends them, built once per Trial and options.

    Returns:
        The parts, and the files no model reads.
    """
    key = (options.pdf_as, options.dpi)
    if key not in self._attached:
        try:
            self._attached[key] = attachments(task_files(self._resource_files), options)
        except ValueError as exc:
            raise ExecutionFailure(ErrorCode.CONFIGURATION, str(exc)) from None
    return self._attached[key]


def _run_request(self: TrialRunner, task: TaskDefinition, player: _Player) -> HarnessRunRequest:
    """What one Harness is told: the Task as its seat sees it, and its own Agent."""
    binding = player.binding
    assignment = next((item for item in self.spec.seats if item.seat == player.seat), None)
    grant = assignment.harness_grant if assignment is not None else self.spec.harness_grant
    model = assignment.model if assignment is not None else self.spec.model
    payload = (
        task.public_payload
        if player.seat is None
        else task.seat_payload(player.seat, self.seat_names)
    )
    native = player.package.definition.name.startswith("native.")
    options = file_options(binding.harness_config) if native else None
    if options is not None and options.files == "attach":
        parts, skipped = self._attachments(options)
        payload = {**payload, "attachments": parts, "not_attached": skipped}
    return HarnessRunRequest(
        request_id=self.spec.trial_id
        if player.seat is None
        else f"{self.spec.trial_id}:{player.seat}",
        task=payload,
        agent={
            "agent_id": binding.agent_id,
            "name": binding.name,
            "model": binding.model,
            "instructions": binding.agent.instructions,
            "routing": binding.routing.model_dump(mode="json", exclude_none=True),
            "harness": player.package.definition.name,
            "harness_config": binding.harness_config,
            **(
                {"toolkits": toolkit_payload(options.toolkits)}
                if options is not None and options.toolkits
                else {}
            ),
            **(
                {"context": binding.agent.context.model_dump(mode="json")}
                if binding.agent.context is not None
                else {}
            ),
        },
        model_resolution=model.model_dump(mode="json"),
        environment=self._environment_payload(task, binding),
        mode=self.job_spec.mode.value,
        resume=self._history(player)[0],
        capture_tito=self.job_spec.mode is JobMode.TRAIN,
        workspace=player.workspace,
        granted_capabilities=tuple(sorted(item.value for item in grant.granted)) if grant else (),
        denied_capabilities=tuple(sorted(item.value for item in grant.denied)) if grant else (),
        capability_denials=grant.capability_denials if grant else (),
    )
