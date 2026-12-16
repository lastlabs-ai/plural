"""The live-trading example's offline rehearsal, as a test.

The short one plays the shared arena for four simulated days with a scripted model and
restarts the runner halfway. It runs too fast for measurements to keep to the minute,
so it leaves that check out. The long one, at a minute a second with short sessions,
plays both arenas and checks everything the script checks.

Both run real processes against a sped-up wall clock, so the order of events depends
on how busy the machine is. They are ``slow`` and run nightly, never on a PR.
"""

from __future__ import annotations

import argparse
import importlib.util
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "examples/live-trading/scripts/rehearse_offline.py"


def _script() -> ModuleType:
    spec = importlib.util.spec_from_file_location("rehearse_offline", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _rehearse(arena: str, out: Path, *, speed: float, hours: str = "09:30-16:00") -> dict[str, Any]:
    args = argparse.Namespace(
        days=4,
        speed=speed,
        hours=hours,
        start="2027-01-04T09:00:00",
        endpoint=None,
        model=None,
        restart_after=2,
    )
    report: dict[str, Any] = _script().rehearse(arena, out / arena, args)
    return report


@pytest.mark.slow
@pytest.mark.timeout(1800)
def test_a_short_rehearsal_shows_what_a_live_run_must(tmp_path: Path) -> None:
    report = _rehearse("arena-shared-sim", tmp_path, speed=1500.0)
    improvement = report["self_improvement"]

    assert improvement["started_from_memory"]
    assert improvement["journal_each_segment"], improvement["journal_entries"]
    assert improvement["playbook_changed"] and improvement["harness_changed"]
    assert improvement["ran_own_loop"]
    assert improvement["clean_fallback"], improvement["fallbacks"]
    assert improvement["budget_reached"] and improvement["within_budget"]
    assert "budget_exhausted" in improvement["stop_reasons"]
    assert report["version_events"]["ok"]
    assert report["pause_resume"]["ok"]
    assert report["pauses"]["ok"], report["pauses"]
    # The runner restarted after two days, and each Trial kept its one ledger.
    assert report["restarts"] == 1
    assert report["ledger"]["ok"]
    assert set(report["ledger"]["ledger_ids"].values()) == {report["ledger"]["lanes"]}


@pytest.mark.slow
@pytest.mark.timeout(1800)
@pytest.mark.parametrize("arena", ["arena-sim", "arena-shared-sim"])
def test_the_full_rehearsal_passes_every_check(tmp_path: Path, arena: str) -> None:
    report = _rehearse(arena, tmp_path, speed=60.0, hours="09:30-11:00")
    failed = [
        name
        for name, section in report.items()
        if isinstance(section, dict) and not section.get("ok", True)
    ]
    assert report["ok"], failed
