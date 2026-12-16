from __future__ import annotations

import json
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from plural import App, Environment, Runtime, State, action
from plural.apps import daemon
from plural.apps.host import AppHost
from plural.harness.interface import HarnessEnvironment, SeatTurn


class Ledger(State):
    cash: int = 100


class Market(App[Ledger]):
    @action(timeout_seconds=0.3)
    def negotiate(self, seconds: float) -> str:
        """Spend, then wait on a slow counterparty."""
        self.state.cash -= 10
        time.sleep(seconds)
        return "deal"

    @action(timeout_seconds=0.3)
    def stubborn(self) -> str:
        """A slow action that tries to swallow every exception."""
        try:
            time.sleep(5)
        except Exception:
            return "kept going"
        return "finished"

    @action(timeout_seconds=5)
    def patient(self, seconds: float) -> str:
        """A long action that declares a longer timeout."""
        time.sleep(seconds)
        return "done"


def _host() -> AppHost:
    host = AppHost(Environment(apps=[Market()], runtime=Runtime.local()))
    host.reset()
    return host


def test_an_action_past_its_timeout_is_stopped_and_undone() -> None:
    host = _host()
    started = time.monotonic()
    envelope = host.step("negotiate", {"seconds": 5})
    assert time.monotonic() - started < 2
    assert envelope["info"]["timed_out"] is True
    assert "0.3 s timeout" in envelope["info"]["error"]
    assert "changed nothing" in envelope["info"]["error"]
    assert "timeout_seconds" in host.agent_view(envelope)["info"]["error"]
    assert host.apps["market"].state.cash == 100
    assert host.step("negotiate", {"seconds": 0})["observation"] == {"text": "deal"}
    assert host.apps["market"].state.cash == 90


def test_an_app_cannot_swallow_its_timeout() -> None:
    envelope = _host().step("stubborn", {})
    assert envelope["info"]["timed_out"] is True


def test_a_declared_longer_timeout_is_honoured() -> None:
    envelope = _host().step("patient", {"seconds": 0.5})
    assert "error" not in envelope["info"]
    assert envelope["observation"] == {"text": "done"}


def test_off_the_main_thread_the_next_action_waits_for_the_one_left_behind() -> None:
    host = _host()
    result: dict[str, Any] = {}

    def act() -> None:
        started = time.monotonic()
        result["timed_out"] = host.step("negotiate", {"seconds": 1})
        result["first"] = time.monotonic() - started
        started = time.monotonic()
        result["next"] = host.step("negotiate", {"seconds": 0})
        result["waited"] = time.monotonic() - started

    worker = threading.Thread(target=act)
    worker.start()
    worker.join(10)
    assert result["timed_out"]["info"]["timed_out"] is True
    assert result["first"] < 0.9
    # The abandoned action finished, was undone, and only then did the next one run.
    assert result["waited"] > 0.3
    assert result["next"]["observation"] == {"text": "deal"}
    assert host.apps["market"].state.cash == 90


SOURCE = '''
import time

from plural import App, Environment, State, action


class Ledger(State):
    cash: int = 100


class Market(App[Ledger]):
    @action(timeout_seconds=1)
    def negotiate(self, seconds: float) -> str:
        """Wait on a slow counterparty."""
        self.state.cash -= 10
        time.sleep(seconds)
        return "deal"

    @action
    def post(self, text: str) -> str:
        """Post to the board."""
        return f"posted {text}"


class Desk(Environment):
    pass
'''


@pytest.fixture
def workspace(tmp_path: Path) -> Iterator[Path]:
    from plural.environments.env import load_reference

    root = tmp_path / "environment"
    (root / ".plural" / "apps").mkdir(parents=True)
    (root / "desk.py").write_text(SOURCE)
    market = load_reference("desk.py:Market", root)
    desk = load_reference("desk.py:Desk", root)
    environment = desk(apps=[market()], runtime=Runtime.local(), name="desk", source=root)
    (root / ".plural/apps/environment.json").write_text(environment.definition().model_dump_json())
    (root / ".plural/apps/task.json").write_text(json.dumps({"task": {"name": "t"}}))
    yield root
    daemon.call("stop", root=root)


def _step(root: Path, action_name: str, arguments: dict[str, Any]) -> tuple[Any, float]:
    started = time.monotonic()
    completed = subprocess.run(
        [sys.executable, "-m", "plural.apps.daemon", "step", action_name],
        input=json.dumps(arguments),
        capture_output=True,
        text=True,
        cwd=root,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    return json.loads(completed.stdout), time.monotonic() - started


def test_the_app_host_stops_a_slow_action_for_any_harness(workspace: Path) -> None:
    daemon.call("reset", root=workspace)
    slow, took = _step(workspace, "negotiate", {"seconds": 30})
    assert took < 10
    assert slow["info"]["error"].startswith("negotiate ran past its 1 s timeout")
    assert "timed_out" not in slow["info"]
    # The host is free again at once, not after the abandoned 30 s.
    posted, took = _step(workspace, "post", {"text": "hi"})
    assert posted["rendered"] == "posted hi"
    assert took < 5
    report = daemon.call("finish", root=workspace)
    assert report["apps"]["market"]["final"]["cash"] == 100
    assert report["steps"][0]["info"]["timed_out"] is True


def test_wait_for_turn_gives_up_after_its_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    environment = HarnessEnvironment({"turn_command": ["true"]})
    view = SeatTurn(seat="seat_1", your_turn=False, waiting_for=("seat_2",))
    monkeypatch.setattr(environment, "turn", lambda: view)
    started = time.monotonic()
    with pytest.raises(TimeoutError, match="Seat seat_1 waited 0.1 s .* waiting for seat_2"):
        environment.wait_for_turn(poll_seconds=0.01, timeout_seconds=0.1)
    assert time.monotonic() - started < 2


def test_a_harness_gives_up_on_a_host_that_never_answers(tmp_path: Path) -> None:
    # A host stuck behind another seat's lock must not hold this Harness forever.
    hung = [sys.executable, "-c", "import time; time.sleep(30)"]
    environment = HarnessEnvironment(
        {
            "workspace": str(tmp_path),
            "action_command": hung,
            "turn_command": hung,
            "reset_command": hung,
        }
    )
    environment.action_timeout_seconds = 0.3
    started = time.monotonic()
    with pytest.raises(TimeoutError, match="didn't answer the action within 0.3 s"):
        environment.reset()
    with pytest.raises(TimeoutError, match="whose turn it is"):
        environment.turn()
    assert time.monotonic() - started < 10
    assert HarnessEnvironment({}).action_timeout_seconds == 600
