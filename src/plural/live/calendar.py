"""Exchange calendars: the days a market trades, and when it closes early.

Holidays and early closes are computed by rule, so no data file goes stale.
``XNYS`` is the New York Stock Exchange: closed on New Year's Day, Martin Luther
King Jr. Day, Washington's Birthday, Good Friday, Memorial Day, Juneteenth,
Independence Day, Labor Day, Thanksgiving, and Christmas (each moved to the
nearest weekday as the exchange observes it), and closing at 13:00 on July 3,
the day after Thanksgiving, and December 24 when those are trading days.
Closures the exchange announces at short notice, such as a day of mourning,
are not known in advance.
"""

from __future__ import annotations

from datetime import date, time, timedelta
from functools import cache

XNYS_OPEN = time(9, 30)
XNYS_CLOSE = time(16, 0)
XNYS_EARLY_CLOSE = time(13, 0)
XNYS_TIMEZONE = "America/New_York"


def _easter(year: int) -> date:
    """Western Easter Sunday (the anonymous Gregorian algorithm).

    Returns:
        The date.
    """
    a = year % 19
    b, c = divmod(year, 100)
    d, e = divmod(b, 4)
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = divmod(c, 4)
    m = (32 + 2 * e + 2 * i - h - k) % 7
    n = (a + 11 * h + 22 * m) // 451
    month, day = divmod(h + m - 7 * n + 114, 31)
    return date(year, month, day + 1)


def _nth_weekday(year: int, month: int, weekday: int, n: int) -> date:
    first = date(year, month, 1)
    return first + timedelta(days=(weekday - first.weekday()) % 7 + 7 * (n - 1))


def _last_weekday(year: int, month: int, weekday: int) -> date:
    following = date(year + month // 12, month % 12 + 1, 1)
    last = following - timedelta(days=1)
    return last - timedelta(days=(last.weekday() - weekday) % 7)


def _observed(day: date) -> date:
    """When a holiday is kept: a Saturday one the Friday before, a Sunday one the Monday after.

    Returns:
        The day it is kept.
    """
    if day.weekday() == 5:
        return day - timedelta(days=1)
    if day.weekday() == 6:
        return day + timedelta(days=1)
    return day


@cache
def xnys_holidays(year: int) -> frozenset[date]:
    """The weekdays the New York Stock Exchange is closed in ``year``.

    Returns:
        The dates.
    """
    days = {
        _nth_weekday(year, 1, 0, 3),  # Martin Luther King Jr. Day
        _nth_weekday(year, 2, 0, 3),  # Washington's Birthday
        _easter(year) - timedelta(days=2),  # Good Friday
        _last_weekday(year, 5, 0),  # Memorial Day
        _observed(date(year, 7, 4)),  # Independence Day
        _nth_weekday(year, 9, 0, 1),  # Labor Day
        _nth_weekday(year, 11, 3, 4),  # Thanksgiving
        _observed(date(year, 12, 25)),  # Christmas
    }
    new_year = date(year, 1, 1)
    # A Saturday New Year's Day is not moved back into the year before.
    if new_year.weekday() != 5:
        days.add(_observed(new_year))
    if year >= 2022:
        days.add(_observed(date(year, 6, 19)))  # Juneteenth
    return frozenset(day for day in days if day.weekday() < 5)


def xnys_trades(day: date) -> bool:
    """Whether the New York Stock Exchange trades on ``day``.

    Returns:
        True on a weekday that is not a holiday.
    """
    return day.weekday() < 5 and day not in xnys_holidays(day.year)


def xnys_close(day: date) -> time | None:
    """When the New York Stock Exchange closes on ``day``, in New York time.

    Returns:
        16:00, 13:00 on an early close, or ``None`` when it doesn't trade.
    """
    if not xnys_trades(day):
        return None
    thanksgiving = _nth_weekday(day.year, 11, 3, 4)
    early = (
        (day.month, day.day) == (7, 3)
        or day == thanksgiving + timedelta(days=1)
        or (day.month, day.day) == (12, 24)
    )
    return XNYS_EARLY_CLOSE if early else XNYS_CLOSE


__all__ = [
    "XNYS_CLOSE",
    "XNYS_EARLY_CLOSE",
    "XNYS_OPEN",
    "XNYS_TIMEZONE",
    "xnys_close",
    "xnys_holidays",
    "xnys_trades",
]
