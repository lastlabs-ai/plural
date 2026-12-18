"""The deny-list rules on this machine's own kernel, as root, with no network needed.

An Agent's user connects to a reserved test address on port 443. The nat rules
redirect it to the egress proxy on loopback, and the filter rules must let it
reach the proxy: on 18 Dec 2026 every live run on Daytona failed here, because
the filter table still saw the connection's first route and reset it.

Needs root and iptables, so it is skipped elsewhere; CI runs it with sudo.
"""

from __future__ import annotations

import asyncio
import os
import pwd
import shutil
import subprocess
from collections.abc import Iterator

import pytest

from plural.sandbox.egress import CHAIN, PROXY_PORT
from plural.sandbox.network import install_open_network

pytestmark = pytest.mark.skipif(
    os.geteuid() != 0 or shutil.which("iptables") is None,
    reason="needs root and iptables; CI runs it with sudo",
)

USER = "plural-egress-test"
TEST_NET = "192.0.2.1"  # RFC 5737: never routed, so nothing leaves this machine.


def _as_user(port: int) -> str:
    probe = (
        "import socket\n"
        "try:\n"
        f"    socket.create_connection(('{TEST_NET}', {port}), 5).close(); print('connected')\n"
        "except OSError as exc:\n"
        "    print(type(exc).__name__)\n"
    )
    result = subprocess.run(
        ["su", "-s", "/bin/sh", USER, "-c", f'python3 -c "{probe}"'],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    return result.stdout.strip() or result.stderr.strip()


@pytest.fixture
def agent_uid() -> Iterator[int]:
    subprocess.run(["useradd", "-M", USER], check=False, capture_output=True)
    uid = pwd.getpwnam(USER).pw_uid
    yield uid
    for table in (["iptables"], ["iptables", "-t", "nat"]):
        subprocess.run(
            [*table, "-D", "OUTPUT", "-m", "owner", "--uid-owner", str(uid), "-j", CHAIN],
            check=False,
            capture_output=True,
        )
    subprocess.run(["pkill", "-f", "egress_proxy.py"], check=False)
    subprocess.run(["userdel", USER], check=False, capture_output=True)


def test_an_agents_web_connection_reaches_the_proxy_and_others_are_refused(
    agent_uid: int,
) -> None:
    enforcement = asyncio.run(
        install_open_network(deny=["model_providers"], agent_uids=[agent_uid])
    )
    assert enforcement.enforced
    # Port 443 is redirected to the proxy, which answers on loopback.
    assert _as_user(443) == "connected"
    # Any other port is refused outright, never sent out.
    assert _as_user(8443) == "ConnectionRefusedError"
    # Installing again keeps what is there, and the Agent still gets through.
    again = asyncio.run(install_open_network(deny=["model_providers"], agent_uids=[agent_uid]))
    assert not again.changed
    assert _as_user(443) == "connected"
    assert PROXY_PORT == 15001
