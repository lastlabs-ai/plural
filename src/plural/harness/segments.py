"""Ending a live segment: the runner asks, and the Harness wraps up.

A live run splits an Agent's work into segments. The Environment ends some of
them itself. When the runner ends one instead, such as at a scheduled close or
an owner's pause, it writes a request to the file named in
``PLURAL_SEGMENT_END_FILE``. A Harness checks it between turns, stops acting,
writes down what it learned within ``grace_seconds``, and returns with the stop
reason ``segment_ended``. After the grace period the runner stops it anyway.
"""

from __future__ import annotations

import contextlib
import json
import os
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

SEGMENT_END_VARIABLE = "PLURAL_SEGMENT_END_FILE"
"""The file a runner writes to end the segment, relative to the Harness's working folder."""

SEGMENT_END_FILE = ".plural/segment-end.json"
"""Where the engine puts that file, in each player's workspace."""

DEFAULT_GRACE_SECONDS = 120.0

SEGMENT_STARTED_VARIABLE = "PLURAL_SEGMENT_STARTED_AT"
"""When a live segment started on the run's clock, as ISO 8601 UTC; a simulated
market's clock runs ahead of the real one."""


def segment_started_at(environ: Mapping[str, str] | None = None) -> datetime | None:
    """When this live segment started on the run's clock.

    Returns:
        The time, with a time zone, or ``None`` outside a live segment.
    """
    value = (os.environ if environ is None else environ).get(SEGMENT_STARTED_VARIABLE)
    if not value:
        return None
    with contextlib.suppress(ValueError):
        started = datetime.fromisoformat(value)
        return started if started.tzinfo else started.replace(tzinfo=timezone.utc)
    return None


@dataclass(frozen=True)
class SegmentEnding:
    """A runner's request that the Harness end its segment."""

    reason: str
    """Why, such as ``market_closed``, ``by_owner``, or ``budget_reached``."""
    grace_seconds: float
    """How long the Harness has to wrap up before it is stopped."""
    requested_at: str
    """When the runner asked, as ISO 8601 UTC."""


def segment_end_request(reason: str, *, grace_seconds: float = DEFAULT_GRACE_SECONDS) -> bytes:
    """The bytes a runner writes to ask a Harness to end its segment.

    Args:
        reason: Why the segment ends.
        grace_seconds: How long the Harness has to wrap up.

    Returns:
        The JSON document.

    Raises:
        ValueError: When the reason is empty or the grace period is negative.
    """
    if not reason.strip():
        raise ValueError("a segment end needs a reason")
    if grace_seconds < 0:
        raise ValueError("grace_seconds must not be negative")
    document = {
        "reason": reason,
        "grace_seconds": float(grace_seconds),
        "requested_at": datetime.now(timezone.utc).isoformat(),
    }
    return (json.dumps(document, sort_keys=True) + "\n").encode()


def request_segment_end(
    path: Path, reason: str, *, grace_seconds: float = DEFAULT_GRACE_SECONDS
) -> None:
    """Ask the Harness that reads ``path`` to end its segment, writing it atomically.

    Args:
        path: The file the Harness reads.
        reason: Why the segment ends.
        grace_seconds: How long the Harness has to wrap up.
    """
    data = segment_end_request(reason, grace_seconds=grace_seconds)
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_name(path.name + ".partial")
    partial.write_bytes(data)
    partial.chmod(0o644)
    partial.replace(path)


def segment_end_path() -> Path | None:
    """The file this Harness reads for a segment end, or ``None`` outside a live run.

    Returns:
        The absolute path, resolved against the working folder.
    """
    named = os.environ.get(SEGMENT_END_VARIABLE)
    if not named:
        return None
    return Path(named) if Path(named).is_absolute() else Path.cwd() / named


def segment_ending(path: Path | None = None) -> SegmentEnding | None:
    """Whether the runner has asked this Harness to end its segment.

    Args:
        path: The file to read; by default the one ``PLURAL_SEGMENT_END_FILE`` names.

    Returns:
        The request, or ``None`` when there is none or it can't be read.
    """
    target = path if path is not None else segment_end_path()
    if target is None:
        return None
    with contextlib.suppress(OSError, ValueError, TypeError):
        document = json.loads(target.read_text(encoding="utf-8"))
        if isinstance(document, dict) and str(document.get("reason") or "").strip():
            return SegmentEnding(
                reason=str(document["reason"]),
                grace_seconds=max(0.0, float(document.get("grace_seconds") or 0.0)),
                requested_at=str(document.get("requested_at") or ""),
            )
    return None


__all__ = [
    "DEFAULT_GRACE_SECONDS",
    "SEGMENT_END_FILE",
    "SEGMENT_END_VARIABLE",
    "SegmentEnding",
    "request_segment_end",
    "segment_end_path",
    "segment_end_request",
    "segment_ending",
]
