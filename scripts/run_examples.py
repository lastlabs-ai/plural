"""Run every example in examples/ offline, each through the tests that exercise it."""

from __future__ import annotations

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


def main() -> int:
    """Fail on an example without tests, then run them all, slow ones included.

    Returns:
        Pytest's exit code.
    """
    found = {path.name for path in (ROOT / "examples").iterdir() if path.is_dir()}
    if found != set(EXAMPLES):
        print(f"examples/ has {sorted(found)}, but this script runs {sorted(EXAMPLES)}")
        return 1
    targets = [*SHARED, *(target for group in EXAMPLES.values() for target in group)]
    command = [sys.executable, "-m", "pytest", "-q", "-n", "auto", "-m", "not live", *targets]
    return subprocess.run(command, cwd=ROOT, check=False).returncode


if __name__ == "__main__":
    raise SystemExit(main())
