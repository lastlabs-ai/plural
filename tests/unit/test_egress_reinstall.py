"""Enforcing a deny list in the sandbox Plural runs in: idempotent, and again after a restart.

The real setup script runs here with a stand-in ``iptables`` that keeps its
rules in a file, and the real proxy on a free port. A detached run's provider
and the live runner install this way, once per Trial and again after the
sandbox stops and starts overnight.
"""

from __future__ import annotations

import contextlib
import json
import os
import signal
import socket
import stat
import sys
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any

import pytest

from plural.sandbox import SandboxError
from plural.sandbox import egress as egress_module
from plural.sandbox.egress import CHAIN, install_local
from plural.sandbox.network import install_open_network, model_provider_hosts

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX shell and signals")

IPTABLES = """#!{python}
import json, os, sys
path = os.environ["FAKE_IPTABLES_STATE"]
family = os.path.basename(sys.argv[0])
args = sys.argv[1:]
table = "filter"
if args[:1] == ["-t"]:
    table, args = args[1], args[2:]
try:
    state = json.load(open(path))
except (OSError, ValueError):
    state = {{}}
chains = state.setdefault(family, {{}}).setdefault(table, {{"OUTPUT": []}})
with open(path + ".log", "a") as log:
    log.write(family + " " + table + " " + " ".join(args) + "\\n")
verb, chain, rest = args[0], args[1], " ".join(args[2:])
code = 0
if verb == "-L":
    pass
elif verb == "-N":
    if chain in chains:
        code = 1
    else:
        chains[chain] = []
elif verb == "-F":
    chains[chain] = []
elif verb == "-A":
    chains[chain].append(rest)
elif verb == "-I":
    chains[chain].insert(0, " ".join(args[3:]))
elif verb == "-C":
    code = 0 if rest in chains.get(chain, []) else 1
json.dump(state, open(path, "w"))
sys.exit(code)
"""


def _executable(path: Path, text: str) -> None:
    path.write_text(text, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


class _Sandbox:
    """A stand-in for the sandbox: shims on ``PATH``, and the proxy's folder."""

    def __init__(self, root: Path) -> None:
        self.bin = root / "bin"
        self.bin.mkdir()
        self.state = root / "iptables.json"
        self.dir = root / "egress"
        self.port = _free_port()
        for name in ("iptables", "ip6tables"):
            _executable(self.bin / name, IPTABLES.format(python=sys.executable))
        _executable(self.bin / "python3", f'#!/bin/sh\nexec {sys.executable} "$@"\n')
        _executable(self.bin / "setsid", '#!/bin/sh\nexec "$@"\n')
        self.env = {
            **os.environ,
            "PATH": f"{self.bin}{os.pathsep}{os.environ.get('PATH', '')}",
            "FAKE_IPTABLES_STATE": str(self.state),
        }

    async def run(self, command: Sequence[str]) -> tuple[int, bytes]:
        import asyncio

        argv = list(command)
        if argv[:2] == ["sudo", "-n"]:
            argv = argv[2:]
        process = await asyncio.create_subprocess_exec(
            *argv,
            env=self.env,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )
        output, _ = await asyncio.wait_for(process.communicate(), 60)
        return process.returncode or 0, output

    async def install(self, hosts: Sequence[str], uids: Sequence[int]) -> Any:
        return await install_local(
            hosts,
            uids,
            (1500,),
            port=self.port,
            run=self.run,
            egress_dir=str(self.dir),
            owner="",
        )

    def rules(self) -> dict[str, Any]:
        return dict(json.loads(self.state.read_text()))

    def pid(self) -> int:
        return int((self.dir / "proxy.pid").read_text())

    def restart(self) -> None:
        """What an overnight stop and start does: processes and rules are gone, files stay."""
        os.kill(self.pid(), signal.SIGKILL)
        self.state.unlink()

    def stop(self) -> None:
        with contextlib.suppress(OSError, ValueError):
            os.kill(self.pid(), signal.SIGKILL)


@pytest.fixture
def sandbox(tmp_path: Path) -> Iterator[_Sandbox]:
    box = _Sandbox(tmp_path)
    try:
        yield box
    finally:
        box.stop()


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def _listening(port: int) -> bool:
    with socket.socket() as probe:
        return probe.connect_ex(("127.0.0.1", port)) == 0


async def test_installing_twice_keeps_the_proxy_and_rules_and_adds_only_new_users(
    sandbox: _Sandbox,
) -> None:
    first = await sandbox.install(["blocked.invalid"], [1001])
    assert first.changed and first.enforced and first.ipv6 == "filtered"
    pid = sandbox.pid()
    assert _alive(pid) and _listening(sandbox.port)
    rules = sandbox.rules()
    nat = rules["iptables"]["nat"]
    assert nat["OUTPUT"] == [f"-m owner --uid-owner 1001 -j {CHAIN}"]
    assert f"-p tcp --dport 443 -j REDIRECT --to-ports {sandbox.port}" in nat[CHAIN]
    assert rules["iptables"]["filter"][CHAIN][-1] == "-j REJECT"
    assert rules["ip6tables"]["filter"]["OUTPUT"] == [f"-m owner --uid-owner 1001 -j {CHAIN}"]
    assert json.loads((sandbox.dir / "deny.json").read_text()) == ["blocked.invalid"]

    again = await sandbox.install(["blocked.invalid"], [1001])
    assert not again.changed
    assert sandbox.pid() == pid and _alive(pid)
    assert sandbox.rules() == rules

    seats = await sandbox.install(["blocked.invalid"], [1001, 1002])
    assert not seats.changed and sandbox.pid() == pid
    nat = sandbox.rules()["iptables"]["nat"]
    assert nat["OUTPUT"] == [
        f"-m owner --uid-owner 1002 -j {CHAIN}",
        f"-m owner --uid-owner 1001 -j {CHAIN}",
    ]
    assert nat[CHAIN] == rules["iptables"]["nat"][CHAIN]
    assert "1500" not in json.dumps(sandbox.rules())


async def test_after_a_restart_the_same_call_reinstalls_everything(sandbox: _Sandbox) -> None:
    await sandbox.install(["blocked.invalid"], [1001])
    before = sandbox.pid()
    rules = sandbox.rules()

    sandbox.restart()
    assert not sandbox.state.exists()

    after = await sandbox.install(["blocked.invalid"], [1001])
    assert after.changed
    assert sandbox.pid() != before and _alive(sandbox.pid()) and _listening(sandbox.port)
    assert sandbox.rules() == rules


async def test_a_changed_list_restarts_the_proxy_but_keeps_the_rules(sandbox: _Sandbox) -> None:
    await sandbox.install(["blocked.invalid"], [1001])
    before = sandbox.pid()
    log = Path(f"{sandbox.state}.log")
    appended = log.read_text().count(" -A ")

    changed = await sandbox.install(["blocked.invalid", "other.invalid"], [1001])
    assert changed.changed
    assert sandbox.pid() != before and not _alive(before)
    assert json.loads((sandbox.dir / "deny.json").read_text()) == [
        "blocked.invalid",
        "other.invalid",
    ]
    assert log.read_text().count(" -A ") == appended


async def test_it_refuses_root_an_exempt_user_or_a_failed_setup(sandbox: _Sandbox) -> None:
    with pytest.raises(SandboxError, match="never root"):
        await install_local(["a.invalid"], [0], run=sandbox.run)
    with pytest.raises(SandboxError, match="never root"):
        await install_local(["a.invalid"], [], run=sandbox.run)
    with pytest.raises(SandboxError, match="both an Agent user and exempt"):
        await install_local(["a.invalid"], [1001], [1001], run=sandbox.run)

    async def broken(command: Sequence[str]) -> tuple[int, bytes]:
        return 3, b"iptables can't change this sandbox's rules (it needs NET_ADMIN)"

    with pytest.raises(SandboxError, match="NET_ADMIN"):
        await install_local(["a.invalid"], [1001], run=broken)


async def test_the_public_call_expands_groups_and_runs_as_root(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[tuple[str, ...]] = []
    staged: list[list[str]] = []

    async def fake(command: Sequence[str]) -> tuple[int, bytes]:
        seen.append(tuple(command))
        staged.append(json.loads((Path(command[-1]) / "deny.json").read_text()))
        return 0, b"proxy=kept\nrules=kept\nipv6=absent\n"

    monkeypatch.setattr(egress_module, "_run_command", fake)
    done = await install_open_network(
        ["model_providers", "paper-api.alpaca.markets"], [1001], [999]
    )

    assert not done.changed and done.enforced and done.ipv6 == "absent"
    assert done.agent_uids == (1001,) and done.exempt_uids == (999,)
    assert set(model_provider_hosts()) <= set(done.hosts)
    assert staged[0][-1] == "paper-api.alpaca.markets"
    command = seen[0]
    assert command[-5:-3] == ("sh", "-c")
    if os.geteuid() != 0:
        assert command[:2] == ("sudo", "-n")
    assert "for name in 1001; do" in command[-3]
    with pytest.raises(SandboxError, match="empty"):
        await install_open_network([], [1001])
