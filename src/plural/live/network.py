"""The live run's deny list, installed in its sandbox before any Harness runs.

A live run's sandbox is a detached one with the open internet, so the hosts
its Environments deny are refused to every Agent's user by owner rules in the
sandbox itself. Each sandbox start and resume installs them again before any
segment runs; the call is idempotent.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable

from plural.project.detach import sandbox_denylist
from plural.project.runs import RunPlan
from plural.sandbox import network
from plural.sandbox.egress import NetworkEnforcement

logger = logging.getLogger(__name__)


async def install_open_network(
    plan: RunPlan, agent_uids: Iterable[int] = ()
) -> NetworkEnforcement | None:
    """Install the plan's deny list for the sandbox's Agent users and ``agent_uids``.

    Args:
        plan: The live run's plan; its open Environments' deny lists are the sandbox's.
        agent_uids: Each roster Agent's own user, besides the sandbox's ``agent``.

    Returns:
        What is in place, or ``None`` when no Environment denies a host.
    """
    deny = list(sandbox_denylist(plan))
    if not deny:
        logger.info("No Environment of this live run denies a host; nothing to install.")
        return None
    agents, exempt = network.open_network_users(seats=0)
    return await network.install_open_network(
        deny=deny, agent_uids=[*agents, *agent_uids], exempt_uids=exempt
    )


__all__ = ["install_open_network"]
