"""The deny-list rules and proxy, in a real Linux container with iptables.

Docker's own provider drops NET_ADMIN, so this test starts a container by hand
with it, installs the rules exactly as a Daytona sandbox does, and probes as
the Agent's user and the App host's user.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest

from plural.sandbox import egress_proxy
from plural.sandbox.egress import setup_script

pytestmark = [
    pytest.mark.live,
    pytest.mark.docker,
    pytest.mark.skipif(
        os.environ.get("PLURAL_RUN_DOCKER_TESTS") != "1" or shutil.which("docker") is None,
        reason="set PLURAL_RUN_DOCKER_TESTS=1 with Docker running to opt in",
    ),
]

ALLOWED = "pypi.org"
DENIED = "example.com"
STAGE = "/tmp/plural-egress-test"
PROBE = (
    "import socket, ssl, sys\n"
    "host = sys.argv[1]\n"
    "try:\n"
    "    raw = socket.create_connection((host, 443), timeout=10)\n"
    "    ssl.create_default_context().wrap_socket(raw, server_hostname=host).close()\n"
    "except Exception as exc:\n"
    "    print(type(exc).__name__, exc)\n"
    "    sys.exit(1)\n"
)


def _docker(*args: str, stdin: bytes | None = None) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        ["docker", *args], input=stdin, capture_output=True, timeout=600, check=False
    )


@pytest.fixture
def container() -> Iterator[str]:
    name = f"plural-egress-{uuid.uuid4().hex[:8]}"
    started = _docker(
        "run", "-d", "--rm", "--name", name, "--cap-add", "NET_ADMIN",
        "python:3.12-slim", "sleep", "900",
    )  # fmt: skip
    assert started.returncode == 0, started.stderr.decode()
    try:
        yield name
    finally:
        _docker("rm", "-f", name)


def _sh(name: str, script: str, *, user: str = "root") -> subprocess.CompletedProcess[bytes]:
    return _docker("exec", "-u", user, name, "sh", "-c", script)


def _reaches(name: str, user: str, host: str) -> bool:
    return _docker("exec", "-u", user, name, "python3", "-c", PROBE, host).returncode == 0


def test_the_agent_reaches_the_web_but_not_the_denied_host_and_the_app_host_reaches_both(
    container: str, tmp_path: Path
) -> None:
    prepared = _sh(
        container,
        "useradd -m agent && useradd -m apphost && "
        f"apt-get update -qq && apt-get install -y -qq iptables >/dev/null && mkdir -p {STAGE}",
    )
    assert prepared.returncode == 0, prepared.stderr.decode()
    (tmp_path / "deny.json").write_text(json.dumps([DENIED]))
    for path in (Path(egress_proxy.__file__), tmp_path / "deny.json"):
        copied = _docker("cp", str(path), f"{container}:{STAGE}/{path.name}")
        assert copied.returncode == 0, copied.stderr.decode()

    installed = _docker(
        "exec", container, "sh", "-c", setup_script(["agent"]), "plural", STAGE
    )  # fmt: skip
    assert installed.returncode == 0, installed.stderr.decode()

    assert _reaches(container, "agent", ALLOWED)
    assert not _reaches(container, "agent", DENIED)
    assert _reaches(container, "apphost", DENIED)
    assert _reaches(container, "root", DENIED)
    other_port = "import socket; socket.create_connection(('1.1.1.1', 853), timeout=10).close()"
    assert _docker("exec", "-u", "agent", container, "python3", "-c", other_port).returncode
    assert not _docker("exec", "-u", "apphost", container, "python3", "-c", other_port).returncode
    owned = _sh(container, "stat -c %U /opt/plural-egress/deny.json")
    assert owned.stdout.decode().strip() == "root"
    assert _sh(container, "echo x > /opt/plural-egress/deny.json", user="agent").returncode
