"""Rewrite .test_durations, which pytest-split reads to balance CI's shards.

Run it when tests are added, removed, or much slower or faster than before:

    uv run python scripts/update_test_durations.py

A stale file never skips a test. pytest-split gives a test it has no time for the
average time, so the shards only become less even.
"""

from __future__ import annotations

import subprocess
import sys

from run_examples import MARKERS, ROOT, targets

PYTEST = [sys.executable, "-m", "pytest", "-q", "-n", "auto", "--store-durations"]


def main() -> int:
    """Time the test job's tests, then the examples' tests, into one file.

    Returns:
        The first nonzero pytest exit code, or 0.
    """
    runs = [
        # The test job; --clean-durations drops tests that no longer exist.
        [*PYTEST, "--clean-durations", "-m", "not live and not slow"],
        # The examples job, slow tests included; merged into the same file.
        [*PYTEST, "-m", MARKERS, *targets()],
    ]
    for command in runs:
        code = subprocess.run(command, cwd=ROOT, check=False).returncode
        if code:
            return code
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
