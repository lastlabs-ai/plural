"""When a live run's Agents run: sessions, segments, and the state each Agent should be in.

The backend's supervisor and the offline driver both call :func:`desired_state`,
so a run behaves the same hosted and in a test.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from typing import Any, Literal
from zoneinfo import ZoneInfo

from pydantic import Field

from plural.common import FrozenModel
from plural.live.calendar import xnys_close, xnys_trades
from plural.tasks import WEEKDAYS, LiveSchedule, LiveSegmentHours, LiveSettings

PauseReason = Literal["market_closed", "budget_reached", "low_balance", "by_owner"]
PAUSE_REASONS: tuple[PauseReason, ...] = (
    "market_closed",
    "budget_reached",
    "low_balance",
    "by_owner",
)
LOW_BALANCE_MEASURE_SECONDS = 1800.0
"""How often a run paused for credits measures: every 30 minutes."""
_SEARCH_DAYS = 400


@dataclass(frozen=True)
class Session:
    """One stretch of time the Agents run: a market day, or a whole day without a schedule."""

    open: datetime
    close: datetime
    early: bool = False
    """Whether the exchange closes early this day."""

    def __contains__(self, moment: datetime) -> bool:
        return self.open <= moment < self.close


class LiveCalendar:
    """The sessions a live Benchmark's schedule allows, with its exchange calendar applied.

    Without a schedule, every UTC day is one session from 00:00 to 24:00.
    """

    def __init__(self, schedule: LiveSchedule | None) -> None:
        self.schedule = schedule
        self.zone = ZoneInfo(schedule.timezone) if schedule is not None else timezone.utc
        hours = schedule.hours if schedule is not None else "00:00-24:00"
        start, end = hours.split("-")
        self._start = _minutes(start)
        self._end = _minutes(end)

    def market_day(self, moment: datetime) -> date:
        """The calendar day ``moment`` falls on in the schedule's time zone.

        Returns:
            The date; a daily budget runs from one market day to the next.
        """
        return _aware(moment).astimezone(self.zone).date()

    def session_on(self, day: date) -> Session | None:
        """The session on ``day``, or ``None`` when the Agents don't run that day.

        Returns:
            The session, cut short by an early close.
        """
        schedule = self.schedule
        if schedule is not None and WEEKDAYS[day.weekday()] not in schedule.days:
            return None
        end = self._end
        early = False
        if schedule is not None and schedule.calendar == "XNYS":
            if not xnys_trades(day):
                return None
            close = xnys_close(day)
            assert close is not None
            if close.hour * 60 + close.minute < end:
                end = close.hour * 60 + close.minute
                early = True
        if end <= self._start:
            return None
        midnight = datetime.combine(day, time(0), tzinfo=self.zone)
        return Session(
            open=_at(midnight, self._start, self.zone),
            close=_at(midnight, end, self.zone),
            early=early,
        )

    def session_at(self, moment: datetime) -> Session | None:
        """The session ``moment`` falls in, or ``None`` while the Agents are off.

        Returns:
            The session.
        """
        moment = _aware(moment)
        session = self.session_on(self.market_day(moment))
        return session if session is not None and moment in session else None

    def next_session(self, moment: datetime) -> Session:
        """The session ``moment`` falls in, or else the next one to open.

        Returns:
            The session.

        Raises:
            ValueError: When no session opens within a year, such as a schedule
                whose days the calendar never trades.
        """
        moment = _aware(moment)
        day = self.market_day(moment)
        for offset in range(_SEARCH_DAYS):
            session = self.session_on(day + timedelta(days=offset))
            if session is not None and session.close > moment:
                return session
        raise ValueError("the schedule allows no session within a year")

    def previous_close(self, moment: datetime) -> datetime | None:
        """When the last session before ``moment`` closed, if one did within a year.

        Returns:
            The close.
        """
        moment = _aware(moment)
        day = self.market_day(moment)
        for offset in range(_SEARCH_DAYS):
            session = self.session_on(day - timedelta(days=offset))
            if session is not None and session.close <= moment:
                return session.close
        return None

    def segment_end(self, start: datetime, segment: Literal["day"] | LiveSegmentHours) -> datetime:
        """When a segment that starts at ``start`` ends.

        A ``day`` segment ends at the session's close. One of ``hours`` ends
        that many hours in, or at the close if that comes first.

        Returns:
            The end.
        """
        start = _aware(start)
        session = self.next_session(start)
        if segment == "day":
            return session.close
        return min(session.close, max(start, session.open) + timedelta(hours=segment.hours))


def _minutes(text: str) -> int:
    hours, minutes = text.split(":")
    return int(hours) * 60 + int(minutes)


def _at(midnight: datetime, minutes: int, zone: ZoneInfo | timezone) -> datetime:
    """``minutes`` after local midnight, correct across a DST change.

    Returns:
        The moment, in UTC.
    """
    day = midnight.date() + timedelta(days=minutes // 1440)
    rest = minutes % 1440
    local = datetime.combine(day, time(rest // 60, rest % 60), tzinfo=zone)
    return local.astimezone(timezone.utc)


def _aware(moment: datetime) -> datetime:
    if moment.tzinfo is None:
        raise ValueError("a live run's times must carry a time zone")
    return moment.astimezone(timezone.utc)


AgentState = Literal["running", "paused", "stopped"]
RunState = Literal["running", "paused", "closed", "stopped"]


class AgentDesired(FrozenModel):
    """What one roster Agent should be doing."""

    state: AgentState
    reason: PauseReason | None = None


class DesiredState(FrozenModel):
    """What the run should be doing now: the heartbeat's answer to the runner.

    ``closed`` means the market is closed: every Agent finishes its segment,
    the runner saves each checkpoint and exits, and the sandbox stops until
    shortly before the next open. A ``paused`` Agent runs a measurement-only
    segment: the App host measures, and no Harness runs.
    """

    state: RunState
    reason: PauseReason | None = None
    agents: dict[str, AgentDesired] = Field(default_factory=dict)
    measure_every_seconds: float | None = None
    """One measurement period for every paused Agent, set only while paused for credits."""
    session_close: datetime | None = None
    """When the current session closes, while one is open."""
    next_open: datetime | None = None
    """When the next session opens, while the market is closed."""
    bindings_version: int = 0
    """Bumped on each rebinding; the runner fetches credentials again at its next segment."""
    now: datetime | None = None

    def agent(self, name: str) -> AgentDesired:
        """What ``name`` should be doing.

        Returns:
            Its own entry, or the whole run's state when it has none.
        """
        found = self.agents.get(name)
        if found is not None:
            return found
        if self.state == "running":
            return AgentDesired(state="running")
        if self.state == "stopped":
            return AgentDesired(state="stopped")
        return AgentDesired(state="paused", reason=self.reason)


def desired_state(
    live: LiveSettings,
    calendar: LiveCalendar,
    now: datetime,
    *,
    stopped: bool = False,
    owner_paused: Collection[str] = (),
    budget_paused: Collection[str] = (),
    low_balance: bool = False,
    out_of_credits: bool = False,
    bindings_version: int = 0,
) -> DesiredState:
    """What a live run should be doing at ``now``.

    Order of precedence: stopped; out of credits (the reserve is spent, so
    nothing runs); market closed; low balance (every Agent pauses and is
    measured every 30 minutes); then each Agent on its own, paused by its
    owner (``"*"`` pauses all) or at its daily budget.

    Returns:
        The desired state, with one entry per roster Agent.
    """
    now = _aware(now)
    roster = live.roster
    session = calendar.session_at(now)
    upcoming = calendar.next_session(now) if session is None else None

    def every(state: AgentState, reason: PauseReason | None) -> dict[str, AgentDesired]:
        return {name: AgentDesired(state=state, reason=reason) for name in roster}

    common: dict[str, Any] = {
        "bindings_version": bindings_version,
        "now": now,
        "session_close": session.close if session is not None else None,
        "next_open": upcoming.open if upcoming is not None else None,
    }
    if stopped:
        return DesiredState(state="stopped", agents=every("stopped", None), **common)
    if out_of_credits:
        return DesiredState(
            state="closed",
            reason="low_balance",
            agents=every("paused", "low_balance"),
            **common,
        )
    if session is None:
        return DesiredState(
            state="closed",
            reason="market_closed",
            agents=every("paused", "market_closed"),
            **common,
        )
    if low_balance:
        return DesiredState(
            state="paused",
            reason="low_balance",
            agents=every("paused", "low_balance"),
            measure_every_seconds=LOW_BALANCE_MEASURE_SECONDS,
            **common,
        )
    everyone = "*" in owner_paused
    agents: dict[str, AgentDesired] = {}
    for name in roster:
        if everyone or name in owner_paused:
            agents[name] = AgentDesired(state="paused", reason="by_owner")
        elif name in budget_paused:
            agents[name] = AgentDesired(state="paused", reason="budget_reached")
        else:
            agents[name] = AgentDesired(state="running")
    running = any(item.state == "running" for item in agents.values())
    reasons = {item.reason for item in agents.values() if item.reason is not None}
    return DesiredState(
        state="running" if running else "paused",
        reason=None if running or len(reasons) != 1 else next(iter(reasons)),
        agents=agents,
        **common,
    )


_REASON_TEXT: Mapping[str, str] = {
    "market_closed": "market closed",
    "budget_reached": "your daily budget was reached",
    "low_balance": "the account ran low on credits",
    "by_owner": "paused by the run's owner",
    "restarted": "the runner restarted",
}


def gap_message(
    paused_at: datetime,
    resumed_at: datetime,
    reason: str | None,
    zone: ZoneInfo | timezone,
) -> str:
    """The first line a resumed segment tells the Agent.

    Returns:
        Such as "You were paused from 16:00 Fri to 09:30 Mon (market closed)."
    """
    start = _aware(paused_at).astimezone(zone)
    end = _aware(resumed_at).astimezone(zone)
    same_day = start.date() == end.date()
    left = start.strftime("%H:%M") if same_day else start.strftime("%H:%M %a")
    right = end.strftime("%H:%M") if same_day else end.strftime("%H:%M %a")
    if (end - start) >= timedelta(days=6):
        left = start.strftime("%H:%M %a %b %-d")
        right = end.strftime("%H:%M %a %b %-d")
    why = _REASON_TEXT.get(reason or "", reason or "")
    return f"You were paused from {left} to {right}" + (f" ({why})." if why else ".")


__all__ = [
    "LOW_BALANCE_MEASURE_SECONDS",
    "PAUSE_REASONS",
    "AgentDesired",
    "DesiredState",
    "LiveCalendar",
    "PauseReason",
    "Session",
    "desired_state",
    "gap_message",
]
