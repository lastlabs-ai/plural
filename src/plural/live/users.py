"""The OS user each roster Agent of a live run plays as, in the run's sandbox.

Every roster entry gets a user of its own, so one Agent can't read, change, or
signal another's workspace, ``/memory``, or processes. The name comes from the
entry's place in the roster, which the Benchmark pins, so a restarted sandbox
maps every Agent to the same user and its restored files stay its own.
"""

from __future__ import annotations

from collections.abc import Sequence

LIVE_USER = "live-{index}"
"""A roster entry's user, by its index in ``live.roster``."""


def roster_users(roster: Sequence[str]) -> dict[str, str]:
    """Each roster Agent's OS user.

    Returns:
        Agent name to user name, in roster order.

    Raises:
        ValueError: When an Agent is on the roster twice.
    """
    if len(set(roster)) != len(roster):
        raise ValueError("A live roster names each Agent once.")
    return {agent: LIVE_USER.format(index=index) for index, agent in enumerate(roster)}


__all__ = ["LIVE_USER", "roster_users"]
