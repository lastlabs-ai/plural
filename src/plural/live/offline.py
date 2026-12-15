"""Run a live Benchmark on this machine with a simulated clock: several market days in seconds.

For tests and examples only. A live run never runs on a laptop; the hosted
runner does the same thing in a sandbox. This driver goes through the same
segment loop (:class:`~plural.live.runner.LiveRunner`), pauses and resumes,
offline budgets, Volume versions, measurement, and live events, with a local
control in place of the backend and a file in place of the hosted stream::

    from plural.live import SimClock, run_offline

    result = run_offline(
        "examples/live-trading",
        "arena",
        days=3,
        clock=SimClock(datetime(2027, 1, 4, 9, 0, tzinfo=ZoneInfo("America/New_York"))),
    )
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Literal

from plural.budget import BUDGET_LIMIT_VARIABLE, BUDGET_SPENT_VARIABLE
from plural.credentials import CredentialValue
from plural.jobs import JobSpec
from plural.live.clock import Clock, SimClock
from plural.live.runner import FolderCheckpoints, LiveResult, LiveRunner, Segment
from plural.live.schedule import DesiredState, LiveCalendar, desired_state
from plural.live.volumes import SEED_FOLDER, SharedVolume, local_volume, seed_volume
from plural.metrics import METRICS_FILE
from plural.tasks import LiveSettings

BUDGET_LIMIT = BUDGET_LIMIT_VARIABLE
BUDGET_SPENT = BUDGET_SPENT_VARIABLE
EVENTS_FILE = "live-events.jsonl"
NOT_MEASURED = "not measured: out of credits"


@dataclass(frozen=True)
class OwnerAction:
    """Something the run's owner does at a moment of the run: pause, resume, stop, or rebind."""

    at: datetime
    action: Literal["pause", "resume", "stop", "rebind"]
    agent: str | None = None
    """The Agent; ``None`` for every Agent."""
    credentials: Mapping[str, str] = field(default_factory=dict)
    """For ``rebind``: the Agent's new credential values, by name."""


@dataclass
class Wallet:
    """The account's balance, for testing what happens when credits run low.

    ``measure_usd_per_hour`` is what a measurement-only sandbox costs while
    the run is paused for credits; it is drawn from the balance until the
    balance reaches zero, and then the run stops measuring.
    """

    usd: float
    reserve_usd: float = 2.0
    measure_usd_per_hour: float = 0.0
    changes: Sequence[tuple[datetime, float]] = ()


class OfflineControl:
    """The backend's part, played locally: schedule, budgets, owner, credits, credentials."""

    def __init__(
        self,
        live: LiveSettings,
        clock: Clock,
        *,
        days: int | None,
        credentials: Mapping[str, Mapping[str, str]] | None = None,
        owner: Iterable[OwnerAction] = (),
        wallet: Wallet | None = None,
    ) -> None:
        self.live = live
        self.clock = clock
        self.calendar = LiveCalendar(live.schedule)
        self._credentials = {agent: dict(values) for agent, values in (credentials or {}).items()}
        self._owner = sorted(owner, key=lambda item: item.at)
        self._applied = 0
        self.wallet = wallet
        self._changes = sorted(wallet.changes) if wallet is not None else []
        self.owner_paused: set[str] = set()
        self.stopped = False
        self.bindings_version = 0
        self.spend: dict[tuple[str, date], float] = {}
        self.unmeasured: list[tuple[datetime, datetime | None, str]] = []
        self._last: datetime | None = None
        self.end: datetime | None = None
        if days is not None:
            moment = clock.now()
            for _ in range(days):
                session = self.calendar.next_session(moment)
                self.end = session.close
                moment = session.close
        self.history: list[DesiredState] = []

    async def heartbeat(self, report: Mapping[str, Any]) -> DesiredState:
        """Apply what is due (owner actions, top-ups, the reserve) and say what to do.

        Returns:
            The run's desired state now.
        """
        now = self.clock.now()
        while self._applied < len(self._owner) and self._owner[self._applied].at <= now:
            self._apply(self._owner[self._applied])
            self._applied += 1
        if self.wallet is not None:
            self._draw(now)
        day = self.calendar.market_day(now)
        exhausted = {
            agent
            for (agent, spent_on), usd in self.spend.items()
            if spent_on == day and usd >= self.live.budgets.daily_usd_per_agent
        }
        exhausted |= set(report.get("budget_reached") or ())
        wallet = self.wallet
        low = wallet is not None and wallet.usd < wallet.reserve_usd
        out = wallet is not None and wallet.usd <= 0
        desired = desired_state(
            self.live,
            self.calendar,
            now,
            stopped=self.stopped or (self.end is not None and now >= self.end),
            owner_paused=self.owner_paused,
            budget_paused=exhausted,
            low_balance=low,
            out_of_credits=out,
            bindings_version=self.bindings_version,
        )
        if (
            desired.state == "closed"
            and desired.next_open is not None
            and self.end is not None
            and desired.next_open >= self.end
        ):
            desired = desired.model_copy(update={"next_open": self.end})
        self.history.append(desired)
        return desired

    def _apply(self, action: OwnerAction) -> None:
        target = action.agent or "*"
        if action.action == "pause":
            self.owner_paused.add(target)
        elif action.action == "resume":
            if target == "*":
                self.owner_paused.clear()
            else:
                self.owner_paused.discard(target)
                self.owner_paused.discard("*")
        elif action.action == "stop":
            self.stopped = True
        elif action.action == "rebind":
            agents = [action.agent] if action.agent else list(self.live.roster)
            for agent in agents:
                self._credentials.setdefault(agent, {}).update(action.credentials)
            self.bindings_version += 1

    def _draw(self, now: datetime) -> None:
        wallet = self.wallet
        assert wallet is not None
        while self._changes and self._changes[0][0] <= now:
            wallet.usd += self._changes.pop(0)[1]
        last, self._last = self._last, now
        low = 0 < wallet.usd < wallet.reserve_usd
        if last is not None and low and self.calendar.session_at(now) is not None:
            hours = max(0.0, (now - last).total_seconds() / 3600)
            wallet.usd = max(0.0, wallet.usd - hours * wallet.measure_usd_per_hour)
        open_gap = bool(self.unmeasured) and self.unmeasured[-1][1] is None
        if wallet.usd <= 0 and not open_gap:
            self.unmeasured.append((now, None, NOT_MEASURED))
        elif wallet.usd > 0 and open_gap:
            start, _, why = self.unmeasured[-1]
            self.unmeasured[-1] = (start, now, why)

    async def credentials(self, agent: str) -> dict[str, CredentialValue]:
        """The values bound to ``agent``'s credentials.

        Returns:
            Each value, by credential name.
        """
        return {
            name: CredentialValue(value, source="hosted")
            for name, value in self._credentials.get(agent, {}).items()
        }

    async def environ(self, agent: str, day: date) -> dict[str, str]:
        """The Agent's offline budget for market day ``day``.

        Returns:
            ``PLURAL_BUDGET_LIMIT_USD`` and ``PLURAL_BUDGET_SPENT_USD``.
        """
        spent = self.spend.get((agent, day), 0.0)
        return {
            BUDGET_LIMIT: f"{self.live.budgets.daily_usd_per_agent:g}",
            BUDGET_SPENT: f"{spent:.6f}",
        }

    def spent(self, agent: str, day: date, usd: float) -> None:
        """Count a segment's spend against the day's budget and the wallet."""
        self.spend[(agent, day)] = self.spend.get((agent, day), 0.0) + usd
        if self.wallet is not None:
            self.wallet.usd -= usd


class FileSink:
    """Live events as JSON lines in a file, and kept in memory.

    Measurements come from each segment's recorded metric points when it
    ends; hosted, the tracker streams them as they happen instead.
    """

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.events: list[dict[str, Any]] = []
        self._seen: set[str] = set()
        self._numbers: dict[tuple[str, int, str], int] = {}

    def emit(
        self,
        kind: str,
        payload: dict[str, Any],
        *,
        trial_id: str,
        execution_id: int,
        ingest_key: str | None = None,
    ) -> None:
        """Append one event, once per ingest key."""
        if ingest_key is None:
            number = self._numbers.get((trial_id, execution_id, kind), 0) + 1
            self._numbers[(trial_id, execution_id, kind)] = number
            ingest_key = f"{trial_id}:{execution_id}:{kind}:{number}"
        if ingest_key in self._seen:
            return
        self._seen.add(ingest_key)
        event = {
            "kind": kind,
            "ingest_key": ingest_key,
            "trial_id": trial_id,
            "execution_id": execution_id,
            "payload": payload,
        }
        self.events.append(event)
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(event, sort_keys=True) + "\n")

    def segment_done(self, segment: Segment, trial_dir: Path) -> None:
        """Emit the segment's measurements from its recorded metric points."""
        points = trial_dir / "executions" / str(segment.execution_id) / "artifacts" / METRICS_FILE
        if not points.is_file():
            return
        for line in points.read_text(encoding="utf-8").splitlines():
            row = json.loads(line) if line.strip() else None
            if not isinstance(row, dict) or row.get("inherited"):
                continue
            at = row.get("at")
            values = row.get("values")
            if not isinstance(at, int | float) or not isinstance(values, dict):
                continue
            moment = datetime.fromtimestamp(float(at), tz=timezone.utc).isoformat()
            for metric, value in values.items():
                number = (
                    float(value)
                    if isinstance(value, int | float) and not isinstance(value, bool)
                    else None
                )
                self.emit(
                    "measurement",
                    {
                        "agent_id": segment.agent,
                        "task_id": segment.task,
                        "trial_id": segment.trial_id,
                        "metric": str(metric),
                        "value": number,
                        "unit": None,
                        "at": moment,
                        "ok": True,
                        "error": None,
                    },
                    trial_id=segment.trial_id,
                    execution_id=segment.execution_id,
                    ingest_key=f"{segment.trial_id}:{segment.execution_id}:measure:{metric}:{moment}",
                )


@dataclass
class OfflineResult(LiveResult):
    """What an offline live run did."""

    state_dir: Path = field(default_factory=Path)
    unmeasured: list[tuple[datetime, datetime | None, str]] = field(default_factory=list)
    """Stretches the run was not measured, such as once the reserve was spent."""
    desired: list[DesiredState] = field(default_factory=list)
    """Every desired state the control answered, in order."""


async def run_offline_async(
    spec: JobSpec,
    *,
    days: int | None = 1,
    clock: Clock | None = None,
    state_dir: Path,
    credentials: Mapping[str, Mapping[str, str]] | None = None,
    owner: Iterable[OwnerAction] = (),
    wallet: Wallet | None = None,
    volumes: bool | Iterable[str] = False,
    memory: Path | None = None,
    heartbeat_seconds: float = 60.0,
    environ: Mapping[str, str] | None = None,
    **options: Any,
) -> OfflineResult:
    """Run a live Benchmark's Job offline, with a simulated clock.

    Args:
        spec: A Job of a live Benchmark, such as :func:`live_job_spec` builds.
        days: Stop after this many sessions have closed; ``None`` runs until stopped.
        clock: The clock; by default a :class:`~plural.live.clock.SimClock` at an hour a second.
        state_dir: Where the Job store, checkpoints, Volumes, and events go.
            Running again with the same folder picks up from its checkpoints,
            as a hosted runner does after a restart.
        credentials: Each roster Agent's credential values, by name.
        owner: What the owner does, and when.
        wallet: A balance to drain, for testing the credit reserve.
        volumes: Give every Agent (True), or the named ones, a Volume.
        memory: A folder each Volume starts from when it has no version yet;
            :func:`run_offline` passes the project's ``memory/``.
        heartbeat_seconds: How often the runner asks the control, in run time.
        environ: The Job's environment, such as a model endpoint for the Agents.
        **options: As for :class:`~plural.execution.engine.JobRunner`.

    Returns:
        Every segment, every live event, and what went unmeasured.
    """
    from plural.execution.store import JobStore

    live = spec.live
    if live is None:
        raise ValueError("run_offline runs a live Benchmark")
    clock = clock or SimClock(datetime.now(timezone.utc), speed=3600.0)
    state_dir = Path(state_dir)
    state_dir.mkdir(parents=True, exist_ok=True)
    control = OfflineControl(
        live, clock, days=days, credentials=credentials, owner=owner, wallet=wallet
    )
    sink = FileSink(state_dir / EVENTS_FILE)
    wanted = set(live.roster) if volumes is True else set(volumes or ())
    secrets = [value for values in (credentials or {}).values() for value in values.values()]
    agent_volumes: dict[str, SharedVolume] = {
        agent: local_volume(
            state_dir / "volumes",
            volume_id=f"{agent}-memory",
            folder=state_dir / "memory" / agent,
            secret_values=secrets,
        )
        for agent in sorted(wanted)
    }
    if memory is not None:
        for volume in agent_volumes.values():
            seed_volume(volume, memory)
    runner = LiveRunner(
        spec,
        control=control,
        sink=sink,
        checkpoints=FolderCheckpoints(state_dir / "checkpoints"),
        clock=clock,
        heartbeat_seconds=heartbeat_seconds,
        volumes=agent_volumes,
        store=options.pop("store", None) or JobStore(state_dir / "jobs"),
        environ=dict(environ or {}),
        key_check=None,
        **options,
    )
    result = await runner.run_live()
    return OfflineResult(
        segments=result.segments,
        events=list(sink.events),
        restarted=result.restarted,
        state_dir=state_dir,
        unmeasured=list(control.unmeasured),
        desired=list(control.history),
    )


def live_job_spec(project: str | Path, benchmark: str, *, run_id: str | None = None) -> JobSpec:
    """The Job a live Benchmark in a project runs: every roster Agent on every Task.

    Returns:
        The Job's spec, for the run ``run_id`` (a new run when None).
    """
    from plural.project.live import live_spec

    return live_spec(Path(project), benchmark, run_id=run_id)


RUN_FILE = "run.json"
"""In an offline run's state folder: the run's nonce, so the run keeps its Job, its
Trials, and their App keys from one call to the next."""


def _run_id(folder: Path) -> str:
    import uuid

    path = folder / RUN_FILE
    if path.is_file():
        return str(json.loads(path.read_text(encoding="utf-8"))["run_id"])
    folder.mkdir(parents=True, exist_ok=True)
    run_id = uuid.uuid4().hex
    path.write_text(json.dumps({"run_id": run_id}) + "\n", encoding="utf-8")
    return run_id


def run_offline(
    project: str | Path,
    benchmark: str,
    *,
    days: int | None = 1,
    clock: Clock | None = None,
    state_dir: str | Path | None = None,
    **options: Any,
) -> OfflineResult:
    """Run a project's live Benchmark offline: several market days in seconds.

    Not a CLI verb: a live run never runs on a laptop. Tests and examples call
    this to go through the same segment loop as the hosted runner. See
    :func:`run_offline_async` for every option.

    Returns:
        Every segment, every live event, and what went unmeasured.
    """
    folder = (
        Path(state_dir) if state_dir is not None else Path(project) / ".plural" / "live" / benchmark
    )
    spec = live_job_spec(project, benchmark, run_id=_run_id(folder))
    options.setdefault("memory", Path(project) / SEED_FOLDER)
    return asyncio.run(run_offline_async(spec, days=days, clock=clock, state_dir=folder, **options))


def next_session_start(live: LiveSettings, moment: datetime) -> datetime:
    """When the session at or after ``moment`` opens, for starting a :class:`SimClock` there.

    Returns:
        The open, or ``moment`` while a session is open.
    """
    session = LiveCalendar(live.schedule).next_session(moment)
    return max(session.open, moment)


__all__ = [
    "BUDGET_LIMIT",
    "BUDGET_SPENT",
    "EVENTS_FILE",
    "NOT_MEASURED",
    "RUN_FILE",
    "FileSink",
    "OfflineControl",
    "OfflineResult",
    "OwnerAction",
    "Wallet",
    "live_job_spec",
    "next_session_start",
    "run_offline",
    "run_offline_async",
]
