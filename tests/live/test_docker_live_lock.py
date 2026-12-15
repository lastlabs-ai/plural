"""In a real container, an Agent's user can't read the runner's files or another Agent's."""

from __future__ import annotations

import os
import shlex
import subprocess

import pytest

from plural.project import detach
from plural.sandbox.daytona import _CREATE_SEAT_USERS

pytestmark = [
    pytest.mark.live,
    pytest.mark.docker,
    pytest.mark.skipif(
        os.environ.get("PLURAL_RUN_DOCKER_TESTS") != "1",
        reason="set PLURAL_RUN_DOCKER_TESTS=1 to opt in",
    ),
]

_REFUSED = [
    "cat /proc/$runner_pid/environ",
    "ls /home/runner",
    "cat /home/runner/plural-project/.plural/jobs/job/steps.jsonl",
    "ls /workspace/detached",
    "cat /workspace/detached/run.log",
    "cat /workspace/detached/project.tgz",
    "cat /workspace/detached/sync.tgz",
    "ls /workspace/detached/config",
    "ls /tmp/agent-0/workspace",
    "ls /memory/agent-0",
]


def test_an_agent_user_reads_nothing_of_the_runner_or_another_agent() -> None:
    lock = detach.LOCK.format(remote=detach.REMOTE)
    tries = "\n".join(
        f"if runuser -u seat-1 -- sh -c {shlex.quote(line)} >/dev/null 2>&1; then "
        f'echo "LEAK: {line}"; fi'
        for line in _REFUSED
    )
    script = f"""set -e
useradd --create-home runner
mkdir -p /workspace/detached && chown runner /workspace/detached
sh -c {shlex.quote(_CREATE_SEAT_USERS)} plural seat-0 seat-1
runuser -u runner -- sh -c {shlex.quote(lock)}
runuser -u runner -- sh -c 'cd /workspace/detached && echo log > run.log && echo p > project.tgz \\
  && echo s > sync.tgz && echo key > config/credentials.json \\
  && mkdir -p ~/plural-project/.plural/jobs/job \\
  && echo step > ~/plural-project/.plural/jobs/job/steps.jsonl'
runuser -u runner -- env PLURAL_API_KEY=runner-secret sleep 60 &
sleep 1
runner_pid=$(pgrep -u runner sleep)
for seat in 0 1; do
  mkdir -p /tmp/agent-$seat/workspace /memory/agent-$seat
  echo private > /tmp/agent-$seat/workspace/notes; echo private > /memory/agent-$seat/notes
  chown -R seat-$seat /tmp/agent-$seat /memory/agent-$seat
  chmod 700 /tmp/agent-$seat /memory/agent-$seat
done
set +e
{tries}
runuser -u seat-1 -- cat /memory/agent-1/notes >/dev/null || echo "BROKEN: own memory"
echo done
"""
    result = subprocess.run(
        ["docker", "run", "--rm", "python:3.12-slim", "sh", "-c", script],
        capture_output=True,
        text=True,
        timeout=300,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip().splitlines()[-1] == "done"
    assert "LEAK" not in result.stdout and "BROKEN" not in result.stdout, result.stdout
