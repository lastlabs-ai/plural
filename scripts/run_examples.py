"""Run every example in examples/ offline, each through the tests that exercise it."""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = {
    "first-project": ("tests/unit/test_documentation.py::test_support_tutorial_integration",),
    "quoting": ("tests/unit/test_quoting_example.py",),
    "bare-files": ("tests/unit/test_native_workspace.py",),
    "drawings": ("tests/unit/test_drawings_grid.py", "tests/unit/test_toolkits.py"),
    "vending-sim": ("tests/unit/test_vending_example.py",),
    "negotiation": ("tests/unit/test_negotiation_example.py",),
    "bring-your-own-agent": ("tests/unit/test_byoa_example.py",),
    "live-trading": ("tests/unit/test_live_trading_example.py",),
}
# Every example also validates and plans the same Job from Python and the CLI.
SHARED = (
    "tests/unit/test_documentation.py::test_example_projects_validate_and_dry_run",
    "tests/unit/test_documentation.py::test_python_sdk_and_cli_plan_the_same_job",
)
# Slow tests included: CI runs these, and the nightly job runs the rest.
MARKERS = "not live"


def targets() -> list[str]:
    """Return every pytest target the examples run, shared ones first."""
    return [*SHARED, *(target for group in EXAMPLES.values() for target in group)]


def shard(value: str) -> tuple[int, int]:
    """Parse ``i/n`` into a 1-based shard index and a shard count.

    Args:
        value: The shard, such as ``2/3``.

    Returns:
        The index and the count.

    Raises:
        argparse.ArgumentTypeError: The value is not ``i/n`` with 1 <= i <= n.
    """
    index, _, count = value.partition("/")
    if not (index.isdigit() and count.isdigit() and 1 <= int(index) <= int(count)):
        raise argparse.ArgumentTypeError(f"expected i/n with 1 <= i <= n, not {value!r}")
    return int(index), int(count)


def main(argv: list[str] | None = None) -> int:
    """Fail on an example without tests, then run them all, slow ones included.

    With ``--shard i/n``, run only the i-th of n groups that pytest-split balances
    by the durations in ``.test_durations``. The n groups together run every test.

    Args:
        argv: Command-line arguments; defaults to ``sys.argv[1:]``.

    Returns:
        Pytest's exit code.
    """
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--shard", type=shard, help="run group i of n, such as 1/3")
    args = parser.parse_args(argv)
    found = {path.name for path in (ROOT / "examples").iterdir() if path.is_dir()}
    if found != set(EXAMPLES):
        print(f"examples/ has {sorted(found)}, but this script runs {sorted(EXAMPLES)}")
        return 1
    command = [sys.executable, "-m", "pytest", "-q", "-n", "auto", "-m", MARKERS, *targets()]
    if args.shard:
        index, count = args.shard
        command += [
            f"--splits={count}",
            f"--group={index}",
            "--splitting-algorithm=least_duration",
        ]
    return subprocess.run(command, cwd=ROOT, check=False).returncode


if __name__ == "__main__":
    raise SystemExit(main())
