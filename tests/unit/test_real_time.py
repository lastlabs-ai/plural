"""Real time: an Environment with wake, its built-in wait, wake_me and need, and Events."""

from __future__ import annotations

import time
from typing import Any

import pytest

from plural import App, Environment, Event, Runtime, State, action
from plural.environments.definition import EnvironmentDefinition


class Desk(State):
    filled: list[str] = []


class Broker(App[Desk]):
    """Reports fills; the test adds them to State as the broker would."""

    @action(read_only=True, every="1s")
    def fills(self) -> list[Event]:
        """Orders that filled."""
        return [Event(f"Filled {item}", key=item) for item in self.state.filled]

    @action
    def quote(self, symbol: str) -> str:
        """A price."""
        return f"{symbol}: $1"


def _environment(**wake: Any) -> Environment:
    return Environment(
        apps=[Broker()],
        runtime=Runtime.local(),
        autonomous=True,
        wake={"timezone": "America/New_York", **wake},
    )


def test_a_real_time_environment_offers_wait_wake_me_and_need() -> None:
    definition = _environment(every="30m").definition()
    names = [item.name for item in definition.actions]
    assert names[-3:] == ["wait", "wake_me", "need"]
    assert definition.autonomous
    same = EnvironmentDefinition.model_validate(definition.model_dump(mode="json"))
    assert same.wake is not None and same.wake.every_seconds == 1800


def test_wake_without_one_hashes_as_before() -> None:
    plain = Environment(apps=[Broker()], runtime=Runtime.local()).definition()
    assert "wake" not in plain.model_dump(mode="json")


def test_wake_and_a_clock_are_refused_together() -> None:
    with pytest.raises(ValueError, match="both clock and wake"):
        Environment(
            apps=[Broker()], runtime=Runtime.local(), clock={"unit": "day"}, wake={}
        ).definition()


def test_an_every_action_must_be_read_only() -> None:
    with pytest.raises(ValueError, match="read_only"):
        action(every="30s")


def test_events_reach_the_inbox_once_and_wake_the_agent() -> None:
    environment = _environment()
    environment.reset(seed=1)
    host = environment._host
    assert host is not None
    host.close()  # Drive the background action by hand here.
    host.finished = False
    app = host.apps["broker"]
    app.state.filled = ["order-1"]
    assert not host.woken()
    assert host.deliver(Broker.fills(app), source="broker.fills") == 1
    assert host.deliver(Broker.fills(app), source="broker.fills") == 0
    assert host.woken()
    observation = environment.step("wait")[0]
    assert "You woke: 1 new event" in observation["text"]
    assert "Filled order-1" in observation["text"]
    assert host.inbox == []


def test_wake_me_wakes_the_agent_with_its_note() -> None:
    environment = _environment()
    environment.reset(seed=1)
    host = environment._host
    assert host is not None
    observation = environment.step("wake_me", minutes=5, note="recheck SPY")[0]
    assert "recheck SPY" in observation["text"]
    planned = host.plan_wait({})
    assert planned["deadline"] == pytest.approx(time.time() + 300, abs=5)
    assert not host.woken()
    host.set_wall(time.time() + 301, 1.0)
    assert host.woken()
    observation = environment.step("wait")[0]
    assert "your reminder" in observation["text"]
    assert "Your reminder: recheck SPY" in observation["text"]
    assert host.follow_ups == []


def test_the_schedule_wakes_the_agent() -> None:
    environment = _environment(every="30m")
    environment.reset(seed=1)
    host = environment._host
    assert host is not None
    start = host.wall_time()
    host.plan_wait({})
    host.set_wall(start + 30 * 60 + 1, 1.0)
    assert host.woken()
    assert "your scheduled check-in" in environment.step("wait")[0]["text"]


def test_need_is_kept_for_the_owner() -> None:
    environment = _environment()
    environment.reset(seed=1)
    host = environment._host
    assert host is not None
    observation = environment.step("need", what="Options data", why="To hedge")[0]
    assert "owner" in observation["text"]
    assert host.needs[0]["what"] == "Options data"


def test_a_bad_wait_is_an_error_the_agent_sees() -> None:
    environment = _environment()
    environment.reset(seed=1)
    info = environment.step("wait", until="25:00")[4]
    assert "clock time" in info["error"]


def test_blank_arguments_a_strict_model_fills_in_are_left_out() -> None:
    # Seen on 23 Dec 2026: GPT-5.6 Terra, whose tool calls fill every parameter, sent
    # wait(minutes=30, until="") all day; each failed, and it spent its budget retrying.
    environment = _environment()
    environment.reset(seed=1)
    host = environment._host
    assert host is not None
    start = host.wall_time()
    planned = host.plan_wait({"minutes": 30, "until": ""})
    assert planned["deadline"] == pytest.approx(start + 30 * 60, abs=1)
    assert host.plan_wait({"minutes": 0, "until": "23:59"})["deadline"] is not None
    observation, _, _, _, info = environment.step("wake_me", note="recheck SPY", minutes=10, at="")
    assert "error" not in info
    assert "I'll wake you" in observation["text"]
    fresh = _environment()
    fresh.reset(seed=1)
    assert "clock time" in fresh.step("wait", minutes=0, until="25:00")[4]["error"]


DESK = '''
import os
from pathlib import Path

from plural import App, Environment, Event, State, action


class Book(State):
    cash: int = 100


class Broker(App[Book]):
    @action(read_only=True, every="1s")
    def fills(self) -> list[Event]:
        """Orders that filled."""
        path = Path(os.environ["PLURAL_TEST_FILL"])
        return [Event(path.read_text(), key="fill-1")] if path.exists() else []

    @action
    def quote(self, symbol: str) -> str:
        """A price."""
        return f"{symbol}: $1"


class Desk(Environment):
    pass
'''


@pytest.fixture
def desk(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> Any:
    import json

    from plural.apps import daemon
    from plural.environments.env import load_reference

    root = tmp_path / "environment"
    (root / ".plural" / "apps").mkdir(parents=True)
    (root / "desk.py").write_text(DESK)
    broker = load_reference("desk.py:Broker", root)
    environment = load_reference("desk.py:Desk", root)(
        apps=[broker()],
        runtime=Runtime.local(),
        name="desk",
        source=root,
        autonomous=True,
        wake={"timezone": "America/New_York"},
    )
    (root / ".plural/apps/environment.json").write_text(environment.definition().model_dump_json())
    (root / ".plural/apps/task.json").write_text(json.dumps({"task": {"name": "t"}}))
    monkeypatch.setenv("PLURAL_TEST_FILL", str(tmp_path / "fill.txt"))
    yield root
    daemon.call("stop", root=root)


def _step(root: Any, name: str, arguments: dict[str, Any]) -> tuple[Any, float]:
    import json
    import subprocess
    import sys

    started = time.monotonic()
    completed = subprocess.run(
        [sys.executable, "-m", "plural.apps.daemon", "step", name],
        input=json.dumps(arguments),
        capture_output=True,
        text=True,
        cwd=root,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    return json.loads(completed.stdout), time.monotonic() - started


def test_a_real_wait_sleeps_off_the_lock_until_an_event_wakes_it(desk: Any) -> None:
    import threading

    from plural.apps import daemon

    daemon.call("reset", root=desk)
    woke: dict[str, Any] = {}
    sleeper = threading.Thread(target=lambda: woke.update(result=_step(desk, "wait", {})))
    sleeper.start()
    time.sleep(2.0)
    assert sleeper.is_alive()
    # The host still answers other calls while the Agent sleeps.
    quoted, took = _step(desk, "quote", {"symbol": "SPY"})
    assert quoted["rendered"] == "SPY: $1" and took < 5
    (desk.parent / "fill.txt").write_text("Filled: bought 2 MSFT")
    sleeper.join(timeout=15)
    assert not sleeper.is_alive()
    observation, took = woke["result"]
    assert "1 new event" in observation["rendered"]
    assert "Filled: bought 2 MSFT" in observation["rendered"]


def test_a_real_wait_wakes_at_the_minutes_asked(desk: Any) -> None:
    from plural.apps import daemon

    daemon.call("reset", root=desk)
    observation, took = _step(desk, "wait", {"minutes": 0.05})
    assert 2 <= took < 12
    assert "the time you asked for" in observation["rendered"]
