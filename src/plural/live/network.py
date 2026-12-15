"""The live run's deny list, installed in its sandbox before any Harness runs.

A live run's sandbox is a detached one with the open internet, so the hosts
its Environments deny are refused to the Agent's users by owner rules in the
sandbox itself. Each sandbox start installs them; the call is idempotent.
"""

from __future__ import annotations

import importlib
import logging
from typing import Any

logger = logging.getLogger(__name__)


async def install_open_network(plan: Any) -> bool:
    """Install the plan's deny list for the sandbox's Agent users.

    Uses ``plural.sandbox.network`` and ``plural.project.detach.sandbox_denylist``
    when this Plural has them; without them there is nothing to install.

    Returns:
        Whether a deny list was installed.
    """
    try:
        network = importlib.import_module("plural.sandbox.network")
        detach = importlib.import_module("plural.project.detach")
        denylist = detach.sandbox_denylist
    except (ImportError, AttributeError):
        logger.info("This Plural has no sandbox deny lists; the live sandbox runs without one.")
        return False
    deny = list(denylist(plan) or ())
    if not deny:
        return False
    agent_uids, exempt_uids = network.open_network_users(seats=0)
    await network.install_open_network(deny=deny, agent_uids=agent_uids, exempt_uids=exempt_uids)
    return True


__all__ = ["install_open_network"]
