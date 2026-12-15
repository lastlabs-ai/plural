"""The live runner: every roster Agent's Trials, each a loop of segments, until the run stops.

Each roster Agent runs each Task of a live Benchmark as one Trial. The Trial
runs as a loop of executions, called segments. Each one restores the previous
segment's run checkpoint (the workspace, App State, and the Agent's context),
runs until the session closes, the segment's hours are up, or the run asks it
to pause, then saves its checkpoint and is published like any execution.

The runner asks its control, on each heartbeat, what the run should be doing
(:class:`~plural.live.schedule.DesiredState`). A paused Agent runs a
measurement-only segment: the App host measures, and no Harness runs. When the
market closes, every Agent finishes its segment and the runner either exits,
so the sandbox can stop overnight (hosted), or waits for the next open (the
offline driver, whose simulated clock jumps over the night).

The hosted runner and the offline driver share this loop; they differ only in
their control, their event sink, and where checkpoints are kept.
"""

from __future__ import annotations

import asyncio
import contextlib
import io
import json
import logging
import shutil
import tarfile
import tempfile
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Literal, Protocol

from plural.apps.workspace import BUNDLE_FILE
from plural.budget import BUDGET_EXHAUSTED, BUDGET_PRICES_VARIABLE, catalog_prices
from plural.checkpoints import build_checkpoint
from plural.common import ErrorCode
from plural.credentials import (
    CredentialBinding,
    CredentialValue,
    describe_unbound,
    fingerprint,
    live_required,
    unbound,
)
from plural.execution.engine.errors import ExecutionFailure
from plural.execution.engine.job import JobRunner
from plural.execution.engine.plan import LiveSegment, ResumePoint
from plural.execution.engine.trial import TrialRunner
from plural.execution.journal import RUN_FOLDER, RunJournal
from plural.jobs import JobSpec, ResumeRecord, TrialResult, TrialSpec
from plural.live.clock import Clock, SystemClock
from plural.live.schedule import DesiredState, LiveCalendar, gap_message
from plural.tasks import LiveSettings, TaskDefinition
from plural.volumes import EventEmitter, VolumeSnapshotter

logger = logging.getLogger(__name__)

LANE_FILE = "live.json"
"""A live Trial's own record, beside its journal: segments so far and when it last paused."""
RETRY_SECONDS = 300.0
"""How long, in run time, a Trial waits after a failed segment; doubled each time in a row."""
RETRY_MAX_SECONDS = 3600.0
HARNESS_RELOAD = "harness_reload"
"""A self-versioning Harness reloaded its code: its next segment starts at once."""
_ON_CLOCK_POLL_SECONDS = 1.0

SegmentKind = Literal["agent", "measure"]


class LiveControl(Protocol):
    """Where the runner learns what to do: the backend (hosted), or a policy (offline)."""

    async def heartbeat(self, report: Mapping[str, Any]) -> DesiredState:
        """Report each Agent's state; get back the run's desired state."""
        ...

    async def credentials(self, agent: str) -> dict[str, CredentialValue]:
        """The values bound to ``agent``'s credentials, for the App host only."""
        ...

    async def environ(self, agent: str, day: date) -> dict[str, str]:
        """Extra environment for ``agent``'s segment on market day ``day``, such as its budget."""
        ...

    def spent(self, agent: str, day: date, usd: float) -> None:
        """Record what one of ``agent``'s segments spent on market day ``day``."""
        ...


class LiveSink(Protocol):
    """Where live events go: the hosted Job's stream, or a local file."""

    def emit(
        self,
        kind: str,
        payload: dict[str, Any],
        *,
        trial_id: str,
        execution_id: int,
        ingest_key: str | None = None,
    ) -> None:
        """Send one event; without ``ingest_key`` the sink numbers it in its execution."""
        ...

    def segment_done(self, segment: Segment, trial_dir: Path) -> None:
        """Called once each segment is recorded."""
        ...


class CheckpointStore(Protocol):
    """Where each live Trial's latest checkpoint is kept between sandboxes."""

    async def save(self, agent: str, task: str, data: bytes) -> None:
        """Keep ``agent``'s checkpoint of Task ``task``, replacing the last one."""
        ...

    async def load(self, agent: str, task: str) -> bytes | None:
        """The checkpoint last kept, or ``None``."""
        ...


class FolderCheckpoints:
    """Checkpoints as files in a folder: ``<root>/<agent>/<task>.tar.gz``."""

    def __init__(self, root: Path) -> None:
        self.root = Path(root)

    def _path(self, agent: str, task: str) -> Path:
        return self.root / agent / f"{task}.tar.gz"

    async def save(self, agent: str, task: str, data: bytes) -> None:
        """Write the checkpoint, replacing the last one at once."""
        path = self._path(agent, task)
        path.parent.mkdir(parents=True, exist_ok=True)
        partial = path.with_suffix(".partial")
        partial.write_bytes(data)
        partial.replace(path)

    async def load(self, agent: str, task: str) -> bytes | None:
        """The checkpoint last written.

        Returns:
            Its bytes, or ``None``.
        """
        path = self._path(agent, task)
        return path.read_bytes() if path.is_file() else None


def pack_checkpoint(trial_dir: Path) -> bytes:
    """A live Trial's checkpoint as one archive: its journal and its own record.

    Taken while a segment runs, a JSON lines file may end in a line still being
    written; the archive leaves that line out.

    Returns:
        A gzipped tar of ``run/`` and ``live.json``.
    """
    buffer = io.BytesIO()
    files = [trial_dir / LANE_FILE, *sorted((trial_dir / RUN_FOLDER).rglob("*"))]
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        for path in files:
            if not path.is_file() or path.is_symlink():
                continue
            data = path.read_bytes()
            if path.suffix == ".jsonl" and data and not data.endswith(b"\n"):
                data = data[: data.rfind(b"\n") + 1]
            info = tarfile.TarInfo(path.relative_to(trial_dir).as_posix())
            info.size = len(data)
            info.mode = 0o600
            archive.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


def unpack_checkpoint(data: bytes, trial_dir: Path) -> None:
    """Put a checkpoint archive back into a Trial's folder, replacing what was there.

    Raises:
        ValueError: When the archive holds anything but the journal and the record.
    """
    trial_dir.mkdir(parents=True, exist_ok=True)
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as archive:
        members = archive.getmembers()
        for member in members:
            top = Path(member.name).parts[0] if member.name else ""
            if (
                top not in {RUN_FOLDER, LANE_FILE}
                or member.issym()
                or member.islnk()
                or ".." in Path(member.name).parts
                or Path(member.name).is_absolute()
            ):
                raise ValueError(f"checkpoint archive holds {member.name!r}")
        shutil.rmtree(trial_dir / RUN_FOLDER, ignore_errors=True)
        archive.extractall(trial_dir, members=members, filter="data")


@dataclass
class Segment:
    """One finished segment of a live Trial."""

    agent: str
    task: str
    trial_id: str
    execution_id: int
    kind: SegmentKind
    opened: datetime
    closed: datetime
    ended: str
    """Why it ended: ``segment_end``, a pause reason, ``stopped``, or ``finished``."""
    result: TrialResult
    credentials: dict[str, str] = field(default_factory=dict)
    """Each credential's fingerprint, never its value."""
    volume_version: str | None = None


class _Hold:
    """One segment's hold on the run's clock: at most one at a time.

    ``moved`` is called whenever the clock may have started or stopped, so
    every running segment's App host can follow it.
    """

    def __init__(self, clock: Clock, moved: Callable[[], None]) -> None:
        self.clock = clock
        self.moved = moved
        self.held = False

    def hold(self) -> None:
        if not self.held:
            self.held = True
            self.clock.hold()
            self.moved()

    def release(self) -> None:
        if self.held:
            self.held = False
            self.clock.release()
            self.moved()


@dataclass
class _Lane:
    """One live Trial: one roster Agent on one Task."""

    agent: str
    task: TaskDefinition
    trial: TrialSpec
    segments: int = 0
    next_execution: int = 1
    paused_at: datetime | None = None
    paused_reason: str | None = None
    state: str = "starting"
    execution_id: int | None = None
    rest_until: datetime | None = None
    """An Agent that stopped on its own rests, measured, until this segment's end."""
    finished: bool = False
    done: bool = False
    clean: bool = True
    """Whether its last segment ended cleanly; a restart after one that didn't says so."""
    fingerprints: dict[str, str] = field(default_factory=dict)
    volume_version: str | None = None
    budget_day: date | None = None
    """The market day its budget ran out, so it stays paused until the next."""
    saved_at: datetime | None = None
    """When its checkpoint was last saved mid-segment."""
    failures: int = 0
    """Segments in a row that failed; each one waits twice as long to try again."""
    retry_at: datetime | None = None

    def record(self) -> dict[str, Any]:
        return {
            "segments": self.segments,
            "next_execution": self.next_execution,
            "paused_at": self.paused_at.isoformat() if self.paused_at else None,
            "paused_reason": self.paused_reason,
            "finished": self.finished,
            "clean": self.clean,
            "fingerprints": self.fingerprints,
            "volume_version": self.volume_version,
            "budget_day": self.budget_day.isoformat() if self.budget_day else None,
            "saved_at": self.saved_at.isoformat() if self.saved_at else None,
        }

    def load(self, data: Mapping[str, Any]) -> None:
        self.segments = int(data.get("segments") or 0)
        self.next_execution = max(self.next_execution, int(data.get("next_execution") or 1))
        paused = data.get("paused_at")
        self.paused_at = datetime.fromisoformat(paused) if isinstance(paused, str) else None
        self.paused_reason = data.get("paused_reason")
        self.finished = bool(data.get("finished"))
        self.clean = bool(data.get("clean", True))
        self.fingerprints = dict(data.get("fingerprints") or {})
        self.volume_version = data.get("volume_version")
        day = data.get("budget_day")
        self.budget_day = date.fromisoformat(day) if isinstance(day, str) else None
        saved = data.get("saved_at")
        self.saved_at = datetime.fromisoformat(saved) if isinstance(saved, str) else None


@dataclass
class LiveResult:
    """What a live run did while this runner ran it."""

    segments: dict[str, list[Segment]]
    """Each roster Agent's segments, in order."""
    events: list[dict[str, Any]] = field(default_factory=list)
    """The live events emitted, when the sink keeps them."""
    restarted: bool = False
    """Whether this runner picked the run up from checkpoints a previous runner left."""


class LiveRunner(JobRunner):
    """Run a live Benchmark's Job as segments, under a control that says what to do.

    Args:
        spec: A Job of a live Benchmark.
        control: Says what the run should be doing, and supplies credentials.
        sink: Where live events go.
        checkpoints: Where each Trial's checkpoint is kept between runners.
        clock: The run's clock; a :class:`~plural.live.clock.SimClock` offline.
        exit_when_closed: Exit once the market closes and every Agent has saved
            its checkpoint, so a hosted sandbox can stop overnight.
        heartbeat_seconds: How often, in the run's time, to ask the control.
        volumes: Each Agent's Volume, by Agent name, mounted for each of its
            segments and saved at its end; one Volume serves all its Trials.
        agent_users: Each Agent's own OS user, by Agent name, whose Harness
            runs as it; the sandbox's one Agent user when left out.
        checkpoint_seconds: How often, in the run's time, to save a running
            Trial's checkpoint; each segment's end saves one too.
        **options: As for :class:`~plural.execution.engine.JobRunner`.
    """

    def __init__(
        self,
        spec: JobSpec,
        *,
        control: LiveControl,
        sink: LiveSink,
        checkpoints: CheckpointStore,
        clock: Clock | None = None,
        exit_when_closed: bool = False,
        heartbeat_seconds: float = 15.0,
        volumes: Mapping[str, VolumeSnapshotter] | None = None,
        agent_users: Mapping[str, str] | None = None,
        checkpoint_seconds: float = 300.0,
        **options: Any,
    ) -> None:
        super().__init__(spec, **options)
        self.checkpoint_seconds = checkpoint_seconds
        self._saved_at: datetime | None = None
        live = spec.live
        if live is None:
            raise ValueError("LiveRunner runs a live Benchmark's Job")
        self.live: LiveSettings = live
        self.control = control
        self.sink = sink
        self.checkpoints = checkpoints
        self.clock: Clock = clock or SystemClock()
        self.exit_when_closed = exit_when_closed
        self.heartbeat_seconds = heartbeat_seconds
        self.volumes = dict(volumes or {})
        self.agent_users = dict(agent_users or {})
        self.calendar = LiveCalendar(live.schedule)
        self.desired = DesiredState(state="paused")
        self._changed = asyncio.Event()
        self._lane_event: asyncio.Event | None = None
        self._segments: dict[str, list[Segment]] = {name: [] for name in live.roster}
        self._ending: dict[str, LiveSegment] = {}
        """Each running segment, by Trial."""
        self._paused: dict[str, tuple[str | None, str | None]] = {}
        """Each paused Trial's last ``paused`` status, reason and detail, so it isn't repeated."""
        self._budget_reached: set[str] = set()
        self._bindings_version = -1
        required = live_required((task.environment for task in spec.tasks), self.live.credentials)
        self._credential_names = set(required)
        # No credential reaches the runner's environment, so none can fall through
        # to a Harness or be read by any Agent's process: values come from the control.
        self.environ = {
            key: value for key, value in self.environ.items() if key not in self._credential_names
        }

    # The run.

    async def run_live(self) -> LiveResult:
        """Run the live Benchmark until the control stops it, or the market closes.

        Returns:
            Every segment this runner ran.

        Raises:
            ExecutionFailure: When an Agent would hand a credential to its Harness.
        """
        self._refuse_leaks()
        await self._refuse_unbound()
        self.store.initialize(self.spec, self.plan)
        lanes = [self._lane_for(trial) for trial in self.plan.trials]
        restarted = False
        for lane in lanes:
            restarted = await self._restore_lane(lane) or restarted
        self.desired = await self.control.heartbeat(self._report(lanes))
        workers = [asyncio.create_task(self._run_lane(lane)) for lane in lanes]
        try:
            while not all(lane.done for lane in lanes):
                failed = next((task for task in workers if task.done() and task.exception()), None)
                if failed is not None:
                    raise failed.exception() or RuntimeError("a live Trial failed")
                idle = all(lane.done or lane.state == "closed" for lane in lanes)
                if idle and self.desired.state == "closed":
                    if self.exit_when_closed:
                        break
                    if self.desired.next_open is not None:
                        await self.clock.idle_until(self.desired.next_open)
                    else:
                        await self._beat()
                else:
                    await self._beat()
                self.desired = await self.control.heartbeat(self._report(lanes))
                self._notify()
                await self._save_running(lanes)
        finally:
            self.desired = self.desired.model_copy(update={"state": "stopped"})
            self._notify()
            for segment in self._ending.values():
                segment.end.set()
            done, pending = await asyncio.wait(workers, timeout=300)
            for task in pending:
                task.cancel()
            for task in done:
                if not task.cancelled() and task.exception() is not None:
                    logger.warning("live Trial ended with %s", task.exception())
        return LiveResult(segments=self._segments, restarted=restarted)

    def _lane_for(self, trial: TrialSpec) -> _Lane:
        task = next(item for item in self.spec.tasks if item.content_hash == trial.task_digest)
        agent = next(item for item in self.spec.agents if item.agent_id == trial.agent_id)
        return _Lane(agent=agent.name, task=task, trial=trial)

    def _refuse_leaks(self) -> None:
        """Refuse an Agent whose own secrets would carry a credential to its Harness.

        Raises:
            ExecutionFailure: When one does.
        """
        for binding in self.spec.agents:
            shared = sorted(set(binding.agent.secrets) & self._credential_names)
            if shared:
                raise ExecutionFailure(
                    ErrorCode.CONFIGURATION,
                    f"Agent {binding.name!r} lists {', '.join(shared)} among its secrets, which "
                    "would hand an App's credential to its Harness. A credential reaches only "
                    "the App host; remove it from the Agent's secrets.",
                )

    async def _refuse_unbound(self) -> None:
        """Refuse to start until every roster Agent has every required credential bound.

        Raises:
            ExecutionFailure: Naming each Agent's unbound credentials.
        """
        have: list[CredentialBinding] = []
        for agent in self.live.roster:
            values = await self.control.credentials(agent)
            have.extend(
                CredentialBinding(agent=agent, name=name, hosted=name)
                for name, value in values.items()
                if value.value
            )
        missing = unbound(self.live.roster, self._credential_names, have)
        if missing:
            raise ExecutionFailure(ErrorCode.AUTHENTICATION, describe_unbound(missing))

    async def _restore_lane(self, lane: _Lane) -> bool:
        """Bring back a Trial's checkpoint from the store, as a runner that restarts does.

        Returns:
            Whether there was one.
        """
        data = await self.checkpoints.load(lane.agent, lane.task.task_id)
        if data is None:
            return False
        trial_dir = self.store.trial_path(lane.trial)
        unpack_checkpoint(data, trial_dir)
        record = trial_dir / LANE_FILE
        if record.is_file():
            lane.load(json.loads(record.read_text(encoding="utf-8")))
        if not lane.clean:
            # It died mid-segment: paused from its last saved checkpoint until now.
            lane.paused_reason = "restarted"
            lane.paused_at = lane.saved_at or lane.paused_at
        return True

    def _report(self, lanes: list[_Lane]) -> dict[str, Any]:
        return {
            "agents": {
                lane.agent: {
                    "state": lane.state,
                    "segment": lane.segments,
                    "execution_id": lane.execution_id,
                    "reason": lane.paused_reason,
                    "task": lane.task.task_id,
                }
                for lane in lanes
            },
            "budget_reached": sorted(self._budget_reached),
        }

    async def _save_running(self, lanes: list[_Lane]) -> None:
        """Save each running Trial's checkpoint every ``checkpoint_seconds`` of run time.

        A runner that dies mid-segment is restarted from these, so it loses
        at most that much of the segment.
        """
        now = self.clock.now()
        if self._saved_at is not None and (
            (now - self._saved_at).total_seconds() < self.checkpoint_seconds
        ):
            return
        self._saved_at = now
        for lane in lanes:
            if lane.state not in ("running", "measuring"):
                continue
            trial_dir = self.store.trial_path(lane.trial)
            lane.saved_at = now
            self._write_lane(lane)
            try:
                data = await asyncio.to_thread(pack_checkpoint, trial_dir)
                await self.checkpoints.save(lane.agent, lane.task.task_id, data)
            except Exception as exc:  # noqa: BLE001 - the next save tries again
                logger.warning("live checkpoint for %s not saved: %s", lane.agent, exc)

    async def _beat(self) -> None:
        """Wait one heartbeat, or less when a Trial changes state."""
        with contextlib.suppress(asyncio.TimeoutError):
            await asyncio.wait_for(
                self._lane_changed(), timeout=self.clock.real_seconds(self.heartbeat_seconds)
            )

    async def _lane_changed(self) -> None:
        self._lane_event = asyncio.Event()
        await self._lane_event.wait()

    def _notify(self) -> None:
        self._changed.set()
        self._changed = asyncio.Event()

    def _lane_moved(self) -> None:
        if self._lane_event is not None:
            self._lane_event.set()

    # One Trial.

    async def _run_lane(self, lane: _Lane) -> None:
        while True:
            desired = self.desired
            mine = desired.agent(lane.agent)
            if desired.state == "stopped" or mine.state == "stopped" or lane.finished:
                lane.state = "stopped"
                lane.done = True
                self._lane_moved()
                return
            if desired.state == "closed":
                if lane.state != "closed":
                    lane.state = "closed"
                    if lane.paused_at is None or lane.paused_reason is None:
                        lane.paused_at = lane.paused_at or self.clock.now()
                        lane.paused_reason = desired.reason or "market_closed"
                    self._lane_moved()
                await self._changed.wait()
                continue
            now = self.clock.now()
            day = self.calendar.market_day(now)
            if lane.budget_day is not None and lane.budget_day != day:
                lane.budget_day = None
                self._budget_reached.discard(lane.agent)
                if mine.reason == "budget_reached":
                    # That word predates the new day's budget: ask the control again first.
                    self._lane_moved()
                    await self._changed.wait()
                    continue
            kind: SegmentKind = "agent" if mine.state == "running" else "measure"
            if lane.budget_day == day or (lane.rest_until is not None and now < lane.rest_until):
                kind = "measure"
            if lane.retry_at is not None and now < lane.retry_at:
                with contextlib.suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(
                        self._changed.wait(),
                        timeout=self.clock.real_seconds((lane.retry_at - now).total_seconds()),
                    )
                continue
            reason = mine.reason or ("budget_reached" if lane.budget_day == day else None)
            await self._segment(lane, kind, desired, reason)

    def _ends(self, lane: _Lane, kind: SegmentKind) -> bool:
        """Whether the run now wants something else of this Trial than its running segment.

        Returns:
            True when the segment should end.
        """
        desired = self.desired
        mine = desired.agent(lane.agent)
        if desired.state in ("closed", "stopped") or mine.state == "stopped":
            return True
        wanted: SegmentKind = "agent" if mine.state == "running" else "measure"
        resting = lane.rest_until is not None and self.clock.now() < lane.rest_until
        if lane.budget_day is not None or resting:
            wanted = "measure"
        return wanted != kind

    async def _end_when_wanted(
        self, lane: _Lane, kind: SegmentKind, segment: LiveSegment, end_at: datetime
    ) -> str | None:
        """End the segment once the run wants something else of the Trial, or at ``end_at``.

        ``end_at`` is on the run's clock, which may stand still while another
        segment starts or winds down, so the segment ends when the run's time
        is up rather than after a count of real seconds.

        Returns:
            Why, as the run stood when it ended the segment, or None if it ended on time.
        """
        while not segment.end.is_set():
            left = (end_at - self.clock.now()).total_seconds()
            if left <= 0:
                segment.end.set()
                return None
            if self._ends(lane, kind):
                desired = self.desired
                mine = desired.agent(lane.agent)
                segment.reason = (
                    "stopped"
                    if "stopped" in (desired.state, mine.state)
                    else mine.reason or desired.reason or "by_owner"
                )
                wanted = self._wanted(lane, kind, ended=True)
                segment.end.set()
                return wanted
            wait = min(self.clock.real_seconds(left), _ON_CLOCK_POLL_SECONDS)
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(self._changed.wait(), timeout=max(wait, 0.01))
        return None

    def _clock_moved(self) -> None:
        for segment in self._ending.values():
            segment.clock_moved.set()

    def _wall(self) -> tuple[float, float]:
        """The run's time now, and how fast it moves.

        Returns:
            Seconds since the epoch, and the speed: 0 while the clock stands still.
        """
        return self.clock.now().timestamp(), 0.0 if self.clock.held else self.clock.speed

    def _emitter(self, lane: _Lane, execution_id: int) -> EventEmitter:
        """How a segment posts its own events, ``version`` and ``harness_fallback``.

        Returns:
            An emitter onto the sink, stamping each event with the run's time.
        """

        def emit(kind: str, payload: dict[str, Any], ingest_key: str) -> None:
            if "at" in payload:
                payload = {**payload, "at": self.clock.now().astimezone(timezone.utc).isoformat()}
            self.sink.emit(
                kind,
                payload,
                trial_id=lane.trial.trial_id,
                execution_id=execution_id,
                ingest_key=ingest_key,
            )

        return emit

    async def _segment(
        self, lane: _Lane, kind: SegmentKind, desired: DesiredState, reason: str | None
    ) -> None:
        hold = _Hold(self.clock, self._clock_moved)
        hold.hold()
        try:
            await self._held_segment(lane, kind, desired, reason, hold)
        finally:
            hold.release()

    async def _held_segment(
        self,
        lane: _Lane,
        kind: SegmentKind,
        desired: DesiredState,
        reason: str | None,
        hold: _Hold,
    ) -> None:
        opened = self.clock.now()
        end_at = self.calendar.segment_end(opened, self.live.segment)
        if desired.session_close is not None:
            end_at = min(end_at, desired.session_close)
        if lane.rest_until is not None and kind == "measure" and opened < lane.rest_until:
            end_at = min(end_at, lane.rest_until)
        seconds = self.clock.real_seconds((end_at - opened).total_seconds())
        if seconds <= 0:
            hold.release()
            await self._changed.wait()
            return
        gap = ""
        if (
            kind == "agent"
            and lane.paused_at is not None
            and (opened - lane.paused_at).total_seconds() >= 60
        ):
            gap = gap_message(lane.paused_at, opened, lane.paused_reason, self.calendar.zone)
        segment = LiveSegment(
            seconds=seconds,
            measure_only=kind == "measure",
            gap=gap,
            speed=self.clock.speed,
            origin=opened.timestamp(),
            measure_every_seconds=desired.measure_every_seconds if kind == "measure" else None,
            grace_seconds=min(60.0, max(1.0, seconds)),
            started=hold.release,
            closing=hold.hold,
            on_clock=self.clock.can_hold,
            wall=self._wall,
        )
        day = self.calendar.market_day(opened)
        if kind == "agent":
            lane.rest_until = None
            await self._bind_credentials(lane)
            volume = self.volumes.get(lane.agent)
            if volume is not None:
                held = [
                    item.value if isinstance(item, CredentialValue) else item
                    for item in self.credentials[lane.agent].values()
                ]
                volume.secret_values = tuple(
                    dict.fromkeys([*volume.secret_values, *filter(None, held)])
                )
        environ = {
            **self.environ,
            **(await self._budget_environ(lane, day) if kind == "agent" else {}),
        }
        execution_id = max(lane.next_execution, self.store.next_execution_id(lane.trial))
        lane.next_execution = execution_id + 1
        lane.execution_id = execution_id
        lane.state = "running" if kind == "agent" else "measuring"
        lane.clean = False
        self._write_lane(lane)
        detail = None
        if kind == "measure" and reason is None and lane.rest_until is not None:
            detail = f"It stopped on its own; measured until {self._local(lane.rest_until)}."
        self._status(
            lane,
            execution_id,
            "running" if kind == "agent" else "paused",
            reason,
            opened,
            detail,
        )
        self._lane_moved()
        runner = TrialRunner(
            lane.trial,
            job_spec=self.spec,
            provider_for=self._provider_for,
            store=self.store,
            environ=environ,
            resource_resolvers=self.resource_resolvers,
            project_policy=self.project_policy,
            credentials=self._agent_credentials(lane.trial),
            episode_server=self._episode_server,
            gateway_keys=self.gateway_keys,
            gateway_usage=self.gateway_usage,
            model_identity=self._model_identity(lane.trial),
            resume_from=self._resume_point(lane),
            stream_records=self.stream_records,
            live=segment,
            # One Volume per Agent, shared by its Trials: it mounts its own latest.
            volume=self.volumes.get(lane.agent) if kind == "agent" else None,
            emit=self._emitter(lane, execution_id),
            agent_user=self.agent_users.get(lane.agent),
        )
        self._trials.add(runner)
        self._ending[lane.trial.trial_id] = segment
        watcher = asyncio.create_task(self._end_when_wanted(lane, kind, segment, end_at))
        try:
            result = await runner.run(0, execution_id)
        finally:
            hold.hold()
            watcher.cancel()
            self._trials.discard(runner)
            self._ending.pop(lane.trial.trial_id, None)
        wanted = None
        with contextlib.suppress(asyncio.CancelledError):
            wanted = await watcher
        closed = self.clock.now()
        ended = self._why_ended(lane, kind, segment, result, wanted)
        save = runner.volume_save
        if save is not None and save.version is not None:
            lane.volume_version = save.version.version
        if kind == "agent":
            self.control.spent(lane.agent, day, float(result.receipt.cost_usd or 0.0))
            if result.stop_reason == BUDGET_EXHAUSTED:
                lane.budget_day = day
                self._budget_reached.add(lane.agent)
            elif result.stop_reason == "environment_terminated":
                lane.finished = True
            elif result.stop_reason == HARNESS_RELOAD:
                pass
            elif not segment.ended and closed < end_at and result.status != "failed":
                # The Agent stopped on its own: measured, it rests until the segment's end.
                lane.rest_until = end_at
        if kind == "agent" or lane.paused_at is None:
            # An Agent that stopped on its own rests until the segment's end, and is
            # paused from then. One still winding down past the end (the close, say)
            # stopped acting at the end.
            lane.paused_at = lane.rest_until if lane.rest_until is not None else min(closed, end_at)
        if ended not in {"segment_end", "finished"} and (
            kind == "agent" or lane.paused_reason is None
        ):
            # A measured pause keeps the reason it began with, such as the budget.
            lane.paused_reason = ended
        elif kind == "agent":
            lane.paused_reason = None
        lane.segments += 1
        lane.clean = True
        lane.state = "idle"
        self._write_lane(lane)
        record = Segment(
            agent=lane.agent,
            task=lane.task.task_id,
            trial_id=lane.trial.trial_id,
            execution_id=execution_id,
            kind=kind,
            opened=opened,
            closed=closed,
            ended=ended,
            result=result,
            credentials={item.name: item.fingerprint for item in result.credentials},
            volume_version=lane.volume_version,
        )
        self._segments[lane.agent].append(record)
        trial_dir = self.store.trial_path(lane.trial)
        try:
            await self.checkpoints.save(lane.agent, lane.task.task_id, pack_checkpoint(trial_dir))
        except Exception as exc:  # noqa: BLE001 - the next segment saves again
            logger.warning("live checkpoint for %s not saved: %s", lane.agent, exc)
        self.sink.segment_done(record, trial_dir)
        if ended == "failed":
            lane.failures += 1
            wait = min(RETRY_SECONDS * 2 ** (lane.failures - 1), RETRY_MAX_SECONDS)
            lane.retry_at = closed + timedelta(seconds=wait)
            detail = f"The segment failed; trying again at {self._local(lane.retry_at)}."
            self._status(lane, execution_id, "paused", None, closed, detail)
        else:
            lane.failures = 0
            if kind == "agent" and ended != "segment_end":
                stopped = ended in {"finished", "stopped"}
                self._status(
                    lane,
                    execution_id,
                    "stopped" if stopped else "paused",
                    None if stopped else ended,
                    closed,
                )
        if self.progress is not None:
            self.progress(lane.trial, result)
        self._lane_moved()

    def _why_ended(
        self,
        lane: _Lane,
        kind: SegmentKind,
        segment: LiveSegment,
        result: TrialResult,
        wanted: str | None = None,
    ) -> str:
        if result.stop_reason == BUDGET_EXHAUSTED:
            return "budget_reached"
        if result.stop_reason == "environment_terminated":
            return "finished"
        if result.status == "failed" and not segment.ended:
            return "failed"
        if wanted is not None:
            # Why the run ended it then: by the time the segment has wound down,
            # a pause may already be over.
            return wanted
        return self._wanted(lane, kind, ended=segment.end.is_set())

    def _wanted(self, lane: _Lane, kind: SegmentKind, *, ended: bool) -> str:
        desired = self.desired
        if desired.state == "stopped":
            return "stopped"
        if desired.state == "closed":
            return desired.reason or "market_closed"
        mine = desired.agent(lane.agent)
        if mine.state == "stopped":
            return "stopped"
        if kind == "agent" and ended and mine.state == "paused":
            return mine.reason or desired.reason or "by_owner"
        if kind == "agent" and ended and lane.budget_day is not None:
            return "budget_reached"
        return "segment_end"

    async def _budget_environ(self, lane: _Lane, day: date) -> dict[str, str]:
        """What the Agent's Harness is told of its budget for market day ``day``.

        Returns:
            The control's limit and spend, and the model's catalog prices.
        """
        values = dict(await self.control.environ(lane.agent, day))
        if BUDGET_PRICES_VARIABLE not in values and not self.environ.get(BUDGET_PRICES_VARIABLE):
            agent = next(item for item in self.spec.agents if item.name == lane.agent)
            prices = catalog_prices(agent.agent.model)
            if prices is not None:
                values[BUDGET_PRICES_VARIABLE] = prices
        return values

    async def _bind_credentials(self, lane: _Lane) -> None:
        """Fetch the Agent's credential values for its next segment, and say when one changed.

        A rebinding applies here, at the next segment, and is recorded as a
        ``status`` event with each changed credential's name and fingerprint.
        """
        values = await self.control.credentials(lane.agent)
        values = {name: value for name, value in values.items() if name in self._credential_names}
        self.credentials[lane.agent] = values
        prints = {name: fingerprint(value.value) for name, value in values.items()}
        changed = {
            name: value
            for name, value in prints.items()
            if lane.fingerprints.get(name) not in (None, value)
        }
        lane.fingerprints = prints
        if changed:
            detail = ", ".join(
                f"{name} rebound ({value})" for name, value in sorted(changed.items())
            )
            self._status(lane, lane.next_execution, "running", None, self.clock.now(), detail)

    def _status(
        self,
        lane: _Lane,
        execution_id: int,
        state: str,
        reason: str | None,
        at: datetime,
        detail: str | None = None,
    ) -> None:
        if state == "paused":
            if self._paused.get(lane.trial.trial_id) == (reason, detail):
                return
            self._paused[lane.trial.trial_id] = (reason, detail)
        else:
            self._paused.pop(lane.trial.trial_id, None)
        self.sink.emit(
            "status",
            {
                "agent_id": lane.agent,
                "state": state,
                "reason": reason,
                "at": at.astimezone(timezone.utc).isoformat(),
                "detail": detail,
            },
            trial_id=lane.trial.trial_id,
            execution_id=execution_id,
        )

    def _local(self, moment: datetime) -> str:
        return moment.astimezone(self.calendar.zone).strftime("%H:%M")

    def _write_lane(self, lane: _Lane) -> None:
        trial_dir = self.store.trial_path(lane.trial)
        trial_dir.mkdir(parents=True, exist_ok=True)
        (trial_dir / LANE_FILE).write_text(json.dumps(lane.record()), encoding="utf-8")

    def _resume_point(self, lane: _Lane) -> ResumePoint | None:
        """Where the Trial's next segment starts: its latest run checkpoint, or a fresh start.

        Returns:
            The resume point, or ``None`` before the first checkpoint.
        """
        trial_dir = self.store.trial_path(lane.trial)
        journal = RunJournal.of(trial_dir)
        if not journal.exists:
            return None
        marker = journal.latest()
        if marker is None:
            return None
        state = journal.state()
        step = int(marker["step"])
        agent = next(item for item in self.spec.agents if item.agent_id == lane.trial.agent_id)
        try:
            checkpoint = build_checkpoint(
                journal.root,
                step,
                trial_id=lane.trial.trial_id,
                job_id=lane.trial.job_id,
                instructions=agent.agent.instructions,
                seats=tuple(item.seat for item in lane.trial.seats),
                task_digest=lane.task.content_hash,
                agent_digest=agent.content_hash,
            )
        except ValueError as exc:
            logger.warning("live Trial %s starts afresh: %s", lane.trial.trial_id, exc)
            return None
        record = ResumeRecord(
            from_execution_id=int(state.get("execution_id") or 0),
            step=step,
            sim_time=marker.get("sim_time"),
            checkpoint_digest=checkpoint.digest,
            carried_cost_usd=journal.spent_through(step),
            carried_turns=int(marker.get("turn") or checkpoint.turns),
            carried_seconds=float(marker.get("t") or checkpoint.elapsed),
        )
        bundle: Path | None = None
        report: dict[str, Any] = {}
        held = journal.workspace_files()
        if held is not None and checkpoint.workspace.available:
            report, data = held
            bundle = Path(tempfile.mkdtemp(prefix="plural-live-")) / BUNDLE_FILE
            bundle.write_bytes(data)
        return ResumePoint(
            checkpoint=checkpoint,
            record=record,
            markers=tuple(item for item in journal.checkpoints() if int(item["step"]) <= step),
            bundle=bundle,
            workspace=report,
        )


__all__ = [
    "LANE_FILE",
    "CheckpointStore",
    "FolderCheckpoints",
    "LiveControl",
    "LiveResult",
    "LiveRunner",
    "LiveSink",
    "Segment",
    "pack_checkpoint",
    "unpack_checkpoint",
]
