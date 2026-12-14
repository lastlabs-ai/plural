"""The clock a live run keeps: the real one, or a simulated one that runs faster."""

from __future__ import annotations

import asyncio
import time
from datetime import datetime, timedelta, timezone
from typing import Protocol


class Clock(Protocol):
    """Where a live run reads the time and waits for it."""

    @property
    def speed(self) -> float:
        """Run seconds per real second: 1 for the real clock."""
        ...

    def now(self) -> datetime:
        """The time it is on this clock, with a time zone."""
        ...

    async def sleep(self, seconds: float) -> None:
        """Wait ``seconds`` of this clock's time."""
        ...

    async def idle_until(self, moment: datetime) -> None:
        """Wait until ``moment`` while nothing runs, such as overnight."""
        ...

    def real_seconds(self, seconds: float) -> float:
        """Real seconds that ``seconds`` of this clock's time take."""
        ...


class SystemClock:
    """The real time."""

    speed = 1.0

    def now(self) -> datetime:
        """The time it is on this clock.

        Returns:
            The time, with a time zone.
        """
        return datetime.now(timezone.utc)

    async def sleep(self, seconds: float) -> None:
        """Wait ``seconds`` of this clock's time."""
        await asyncio.sleep(max(0.0, seconds))

    async def idle_until(self, moment: datetime) -> None:
        """Wait until ``moment``."""
        await self.sleep((moment - self.now()).total_seconds())

    def real_seconds(self, seconds: float) -> float:
        """Real seconds that ``seconds`` of this clock's time take.

        Returns:
            The real seconds.
        """
        return seconds


class SimClock:
    """A simulated clock for the offline driver: ``speed`` run seconds per real second.

    While the run is idle, such as overnight with every Agent paused for the
    market, :meth:`idle_until` jumps straight to the moment instead of waiting,
    so several market days take seconds.

    Args:
        start: The time the clock starts at, with a time zone.
        speed: Run seconds per real second; 3600 runs an hour a second.
        skip_idle: Jump over idle time. Off, the clock waits it out at ``speed``.
    """

    def __init__(self, start: datetime, *, speed: float = 3600.0, skip_idle: bool = True) -> None:
        if start.tzinfo is None:
            raise ValueError("SimClock's start must carry a time zone")
        if not speed > 0:
            raise ValueError("SimClock's speed must be positive")
        self.speed = float(speed)
        self.skip_idle = skip_idle
        self._start = start.astimezone(timezone.utc)
        self._real = time.monotonic()
        self._jumped = 0.0

    def now(self) -> datetime:
        """The time it is on this clock.

        Returns:
            The time, with a time zone.
        """
        elapsed = (time.monotonic() - self._real) * self.speed + self._jumped
        return self._start + timedelta(seconds=elapsed)

    async def sleep(self, seconds: float) -> None:
        """Wait ``seconds`` of this clock's time."""
        await asyncio.sleep(max(0.0, seconds) / self.speed)

    async def idle_until(self, moment: datetime) -> None:
        """Wait until ``moment``."""
        remaining = (moment - self.now()).total_seconds()
        if remaining <= 0:
            return
        if self.skip_idle:
            self._jumped += remaining
            await asyncio.sleep(0)
            return
        await self.sleep(remaining)

    def advance(self, seconds: float) -> None:
        """Move the clock ``seconds`` forward at once."""
        self._jumped += max(0.0, seconds)

    def real_seconds(self, seconds: float) -> float:
        """Real seconds that ``seconds`` of this clock's time take.

        Returns:
            The real seconds.
        """
        return max(0.0, seconds) / self.speed


__all__ = ["Clock", "SimClock", "SystemClock"]
