"""The OS user each roster Agent of a live run plays as, in the run's sandbox.

Every roster entry gets a user of its own, so one Agent can't read, change, or
signal another's workspace, ``/memory``, or processes. The name comes from the
entry's place in the roster, which the Benchmark pins, so a restarted sandbox
maps every Agent to the same user and its restored files stay its own.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence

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


def make_users(names: Iterable[str]) -> dict[str, int]:
    """Make each user, if missing, in the sandbox this process runs in, and return its UID.

    Each is unprivileged: one that could ``sudo`` is refused, since it could
    read every other Agent's files. Runs through ``sudo -n`` unless root.

    Returns:
        User name to UID.

    Raises:
        SandboxError: When the users can't be made, such as without passwordless sudo.
    """
    import os
    import pwd
    import subprocess

    from plural.sandbox.daytona import _CREATE_SEAT_USERS
    from plural.sandbox.models import SandboxError

    wanted = list(dict.fromkeys(names))
    if not wanted:
        return {}
    sudo = () if os.geteuid() == 0 else ("sudo", "-n")
    result = subprocess.run(
        (*sudo, "sh", "-c", _CREATE_SEAT_USERS, "plural", *wanted),
        capture_output=True,
        timeout=120,
        check=False,
    )
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).decode(errors="replace").strip()[-300:]
        raise SandboxError(f"Could not make the live run's OS users: {detail}")
    try:
        return {name: pwd.getpwnam(name).pw_uid for name in wanted}
    except KeyError as exc:
        raise SandboxError(f"The sandbox has no user {exc.args[0]}") from None


__all__ = ["LIVE_USER", "make_users", "roster_users"]
