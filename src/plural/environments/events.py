"""Events: what an App tells a sleeping Agent in a real-time Environment."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Event:
    """Something that happened in the world, for the Agent's inbox.

    An App action with ``every=`` returns events, and the App host delivers
    them when the Agent wakes. An event with ``wakes`` set (the default) wakes
    a sleeping Agent; the others wait for its next wake. Two events with the
    same ``key`` are one event: give the fill's or the article's id, so an
    action that sees it again doesn't repeat it.

    Examples:
        >>> Event("Filled: bought 2 MSFT at $461.28", key="order-93f0").wakes
        True
    """

    text: str
    key: str | None = None
    wakes: bool = True


__all__ = ["Event"]
