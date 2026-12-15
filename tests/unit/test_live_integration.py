"""A live run's parts working together: the run's clock, budgets, users, and the network."""

from __future__ import annotations

import asyncio
import json
import os
import stat
import subprocess
import time
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from zoneinfo import ZoneInfo

import pytest

from plural import App, Environment, Runtime, State, action
from plural.agents import AgentBinding, AgentDefinition
from plural.budget import (
    BUDGET_LIMIT_VARIABLE,
    BUDGET_PRICES_VARIABLE,
    BUDGET_SPENT_VARIABLE,
    catalog_prices,
)
from plural.execution.engine.plan import LiveSegment
from plural.execution.engine.policy import _harness_environment
from plural.harness.packages import native_chat_v1
from plural.live import SimClock
from plural.live.runner import LiveRunner, _Hold, _Lane
from plural.live.schedule import DesiredState
from plural.sandbox.models import SandboxError

NY = ZoneInfo("America/New_York")


class Ledger(State):
    cash: float = 100.0


class Desk(App[Ledger]):
    @action
    def hold(self) -> str:
        """Do nothing."""
        return "held"


# The run's clock.


def test_a_held_clock_reports_it_and_a_system_clock_never_holds() -> None:
    from plural.live.clock import SystemClock

    clock = SimClock(datetime(2026, 12, 23, 9, 30, tzinfo=NY), hold_segments=True)
    assert clock.can_hold and not clock.held
    clock.hold()
    assert clock.held
    clock.release()
    assert not clock.held
    assert not SimClock(datetime(2026, 12, 23, tzinfo=NY)).can_hold
    assert not SystemClock().can_hold and not SystemClock().held


def test_a_segment_ends_on_the_runs_clock_however_long_another_holds_it() -> None:
    runner = object.__new__(LiveRunner)
    runner.clock = SimClock(
        datetime(2026, 12, 23, 11, 0, tzinfo=NY), speed=3600.0, hold_segments=True
    )
    runner._changed = asyncio.Event()
    runner._ending = {}
    runner.desired = DesiredState(state="running")
    lane = _Lane(agent="trader", task=cast(Any, None), trial=cast(Any, None))
    segment = LiveSegment(seconds=0.1)
    end_at = runner.clock.now() + timedelta(minutes=6)

    async def play() -> tuple[bool, str | None]:
        # Another segment holds the clock while it starts: 0.3 real seconds pass,
        # three times this segment's length, and none of it is the run's time.
        runner.clock.hold()
        watcher = asyncio.create_task(runner._end_when_wanted(lane, "agent", segment, end_at))
        await asyncio.sleep(0.3)
        early = segment.end.is_set()
        runner.clock.release()
        return early, await asyncio.wait_for(watcher, timeout=5)

    early, wanted = asyncio.run(play())
    assert not early and segment.end.is_set() and wanted is None
    assert runner.clock.now() >= end_at


def test_every_running_segment_is_told_when_the_runs_clock_stops_or_starts() -> None:
    runner = object.__new__(LiveRunner)
    runner.clock = SimClock(datetime(2026, 12, 23, 11, 0, tzinfo=NY), hold_segments=True)
    first, second = LiveSegment(seconds=60), LiveSegment(seconds=60)
    runner._ending = {"t1": first, "t2": second}
    hold = _Hold(runner.clock, runner._clock_moved)
    hold.hold()
    assert first.clock_moved.is_set() and second.clock_moved.is_set()
    assert runner._wall()[1] == 0.0
    first.clock_moved.clear()
    hold.release()
    assert first.clock_moved.is_set()
    at, speed = runner._wall()
    assert speed == runner.clock.speed and at == pytest.approx(runner.clock.now().timestamp())


def test_the_app_host_keeps_the_runs_time_and_stands_still_with_it() -> None:
    environment = Environment(apps=[Desk()], runtime=Runtime.local())
    environment.reset()
    try:
        host = environment._host
        assert host is not None
        origin = datetime(2026, 12, 23, 10, 0, tzinfo=NY).timestamp()
        host.go_live(speed=600.0, origin=origin)
        held = host.set_wall(origin + 60, 0.0)["at"]
        time.sleep(0.05)
        assert host.wall_time() == held == origin + 60
        host.set_wall(origin + 60, 600.0)
        time.sleep(0.05)
        assert host.wall_time() > origin + 60 + 10
        with pytest.raises(ValueError):
            host.set_wall(origin, -1.0)
    finally:
        environment.close()


# Budgets.


def test_a_harness_is_told_its_live_budget_and_the_models_prices() -> None:
    binding = AgentBinding(agent=AgentDefinition(name="trader", model="openai/gpt-5.6-luna"))
    environ = {
        BUDGET_LIMIT_VARIABLE: "5",
        BUDGET_SPENT_VARIABLE: "1.250000",
        BUDGET_PRICES_VARIABLE: '{"prompt": 1e-06, "completion": 2e-06}',
        "PLURAL_BUDGET_UNRELATED": "no",
    }
    env, secrets = _harness_environment(binding, native_chat_v1(), environ)
    for name in (BUDGET_LIMIT_VARIABLE, BUDGET_SPENT_VARIABLE, BUDGET_PRICES_VARIABLE):
        assert env[name] == environ[name] and name not in secrets
    assert "PLURAL_BUDGET_UNRELATED" not in env


def test_catalog_prices_price_a_catalog_model_and_nothing_else() -> None:
    from plural.catalog.models import ModelCatalog

    priced = next(spec for spec in ModelCatalog().models() if spec.pricing is not None)
    value = catalog_prices(priced.id)
    assert value is not None
    prices = json.loads(value)
    assert prices["prompt"] >= 0 and prices["completion"] >= 0
    assert catalog_prices("nobody/no-such-model") is None


# Each Agent's own OS user.


def test_each_agents_user_is_made_unprivileged_or_the_run_does_not_start(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from plural.live import users

    ran: list[tuple[str, ...]] = []

    def refuse(command: tuple[str, ...], **_: Any) -> Any:
        ran.append(command)
        return SimpleNamespace(returncode=1, stdout=b"", stderr=b"live-0 can sudo")

    monkeypatch.setattr(subprocess, "run", refuse)
    with pytest.raises(SandboxError, match="can sudo"):
        users.make_users(["live-0", "live-1"])
    assert ran[0][-2:] == ("live-0", "live-1")
    assert "sudo -n true" in ran[0][-4]
    assert users.make_users([]) == {}


async def test_the_deny_list_covers_every_agents_own_user(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from plural.live import network as live_network
    from plural.sandbox import network

    calls: list[tuple[list[str], list[int], list[int]]] = []

    async def install(*, deny: Any, agent_uids: Any, exempt_uids: Any) -> str:
        calls.append((list(deny), list(agent_uids), list(exempt_uids)))
        return "installed"

    monkeypatch.setattr(network, "open_network_users", lambda seats=0: ([1001], [999]))
    monkeypatch.setattr(network, "install_open_network", install)
    monkeypatch.setattr(live_network, "sandbox_denylist", lambda plan: ("api.openai.com",))
    done = await live_network.install_open_network(cast(Any, None), [2001, 2002])
    assert done == "installed"
    assert calls == [(["api.openai.com"], [1001, 2001, 2002], [999])]
    monkeypatch.setattr(live_network, "sandbox_denylist", lambda plan: ())
    assert await live_network.install_open_network(cast(Any, None), [2001]) is None
    assert len(calls) == 1


def test_an_agents_volume_is_its_users_alone(tmp_path: Path) -> None:
    from plural.live.volumes import local_volume

    folder = tmp_path / "memory" / "trader"
    volume = local_volume(
        tmp_path / "store", volume_id="trader-memory", folder=folder, owner_uid=os.getuid()
    )
    volume.start(None)
    assert stat.S_IMODE(folder.stat().st_mode) == 0o700
    assert folder.stat().st_uid == os.getuid()


def test_a_projects_memory_folder_is_each_volumes_first_version(tmp_path: Path) -> None:
    from plural.live.volumes import local_volume, seed_volume

    seed = tmp_path / "project" / "memory"
    seed.mkdir(parents=True)
    (seed / "playbook.md").write_text("Buy low.\n")
    volume = local_volume(tmp_path / "store", volume_id="v", folder=tmp_path / "m")
    first = seed_volume(volume, seed)
    assert first is not None and volume.users == 0
    assert volume.start(None) == first
    assert (tmp_path / "m" / "playbook.md").read_text() == "Buy low.\n"
    volume.end(execution_id=None, source="segment_end")
    # Once the Volume has a version, the folder never replaces it.
    (seed / "playbook.md").write_text("Something else.\n")
    assert seed_volume(volume, seed) is None
    assert (
        seed_volume(
            local_volume(tmp_path / "s2", volume_id="w", folder=tmp_path / "n"), tmp_path / "none"
        )
        is None
    )
