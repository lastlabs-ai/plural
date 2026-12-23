"""Live Benchmarks: the ``live:`` settings, their refusals, and wall-clock measurement."""

from __future__ import annotations

import shutil
import time
from pathlib import Path
from typing import Any

import pytest
import yaml
from pydantic import ValidationError

from plural import Agent, App, Benchmark, Environment, Job, Runtime, State, Task, action
from plural.apps import RESERVED_ACTION_NAMES
from plural.benchmarks import EvaluationTrack
from plural.environments import ExecutionLimits
from plural.environments.definition import EnvironmentDefinition, Every
from plural.tasks import LiveSettings
from plural.verifiers import Check, CodeVerifier, Step

ROOT = Path(__file__).resolve().parents[2]
QUOTING = ROOT / "examples" / "quoting"

LIVE: dict[str, Any] = {
    "roster": ["claude-native", "gpt-self"],
    "schedule": {
        "timezone": "America/New_York",
        "days": ["mon", "tue", "wed", "thu", "fri"],
        "hours": "09:30-16:00",
    },
    "segment": "day",
    "budgets": {"daily_usd_per_agent": 5, "total_usd": 500},
    "public_delay_minutes": 15,
}


# Wall-clock measurement.


class Account(State):
    value: float = 0.0
    reads: int = 0


class Broker:
    """The outside world: a counter the App can only read."""

    reads = 0

    @classmethod
    def read(cls) -> int:
        cls.reads += 1
        return cls.reads


class Portfolio(App[Account]):
    """Reads its value from the broker on each refresh."""

    @action
    def hold(self) -> str:
        """Do nothing."""
        return "held"

    def refresh(self) -> None:
        count = Broker.read()
        self.state.reads = count
        self.state.value = 100.0 + count


def _value(step: Step) -> dict[str, float]:
    return {"portfolio_usd": step.apps["portfolio"].state.value}


VALUE = (Check(name="portfolio_usd", number="USD", over_time="final"),)


def _wall_verifier(every: Any) -> CodeVerifier:
    return CodeVerifier(name="books", measure=_value, measure_every=every, checks=VALUE)


def _points_after(environment: Environment, count: int, timeout: float) -> list[dict[str, Any]]:
    assert environment._host is not None
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        points = list(environment._host.report()["metrics"])
        if len(points) >= count:
            return points
        time.sleep(0.05)
    return list(environment._host.report()["metrics"])


def test_refresh_runs_before_each_wall_clock_measurement_while_the_agent_is_idle() -> None:
    Broker.reads = 0
    environment = Environment(apps=[Portfolio()], runtime=Runtime.local())
    environment.reset(verifiers=[_wall_verifier({"wall": "1s"})])
    try:
        # Nothing acts: the Harness could be stopped, and the host keeps measuring.
        points = _points_after(environment, 4, timeout=6.0)
    finally:
        environment.close()
    assert len(points) >= 3
    values = [point["values"]["portfolio_usd"] for point in points]
    assert values == [100.0 + count for count in range(1, len(points) + 1)]
    times = [point["at"] for point in points]
    assert times == sorted(times)
    # The first point is taken at reset; the ticks after it fall on whole seconds,
    # so the first tick may come sooner than a period later, and each after it is one.
    ticks = times[1:]
    assert all(later - earlier >= 0.9 for earlier, later in zip(ticks, ticks[1:], strict=False))
    assert all(point["source"] == "environment" for point in points)
    assert all(point["verifier"] == "books" for point in points)


def test_the_wall_clock_stops_when_the_host_closes_and_when_the_episode_finishes() -> None:
    environment = Environment(apps=[Portfolio()], runtime=Runtime.local())
    environment.reset(verifiers=[_wall_verifier({"wall_seconds": 0.1})])
    host = environment._host
    assert host is not None
    thread = host._wall_thread
    assert thread is not None and thread.is_alive()
    host.finish()
    thread.join(timeout=2.0)
    assert not thread.is_alive()
    count = len(host.report()["metrics"])
    time.sleep(0.3)
    assert len(host.report()["metrics"]) == count
    environment.close()

    environment.reset(verifiers=[_wall_verifier({"wall_seconds": 0.1})])
    assert environment._host is not None
    thread = environment._host._wall_thread
    environment.close()
    assert thread is not None and not thread.is_alive()


def test_a_failed_refresh_is_recorded_and_takes_no_point() -> None:
    class Down(Portfolio):
        def refresh(self) -> None:
            raise ConnectionError("broker unreachable")

    environment = Environment(apps=[Down(name="portfolio")], runtime=Runtime.local())
    environment.reset(verifiers=[_wall_verifier({"wall_seconds": 0.1})])
    assert environment._host is not None
    try:
        time.sleep(0.35)
        report = environment._host.report()
    finally:
        environment.close()
    assert report["metrics"] == []
    assert report["metric_failures"]
    assert "refresh failed" in report["metric_failures"][0]["error"]


def test_a_wall_clock_tick_waits_for_an_action_in_progress() -> None:
    environment = Environment(apps=[Portfolio()], runtime=Runtime.local())
    environment.reset(verifiers=[_wall_verifier({"wall_seconds": 0.05})])
    host = environment._host
    assert host is not None
    try:
        with host.lock:
            before = len(host._metrics)
            time.sleep(0.3)
            assert len(host._metrics) == before
        assert _points_after(environment, before + 1, timeout=2.0)[before:]
    finally:
        environment.close()


def test_an_app_without_a_wall_clock_period_starts_no_thread() -> None:
    environment = Environment(apps=[Portfolio()], runtime=Runtime.local())
    environment.reset(verifiers=[_wall_verifier({"steps": 1})])
    assert environment._host is not None
    assert environment._host._wall_thread is None
    environment.close()


# The wall period and the refresh hook.


@pytest.mark.parametrize(
    ("given", "seconds"), [("30s", 30.0), ("15m", 900.0), ("1h", 3600.0), ("1.5h", 5400.0)]
)
def test_every_wall_normalizes_to_wall_seconds(given: str, seconds: float) -> None:
    every = Every.model_validate({"wall": given})
    assert every.wall_seconds == seconds
    assert every.model_dump(exclude_none=True) == {"wall_seconds": seconds}


@pytest.mark.parametrize("given", ["15", "15d", "0m", "m", 15])
def test_every_wall_needs_a_positive_duration_with_a_unit(given: Any) -> None:
    with pytest.raises(ValidationError, match="wall takes a duration"):
        Every.model_validate({"wall": given})


def test_every_takes_one_period() -> None:
    with pytest.raises(ValidationError, match="exactly one of sim_time, steps, or wall"):
        Every.model_validate({"wall": "1m", "steps": 2})
    with pytest.raises(ValidationError, match="once"):
        Every.model_validate({"wall": "1m", "wall_seconds": 30})
    assert Every.model_validate({"wall": "1m", "wall_seconds": 60}).wall_seconds == 60
    # A period without wall time serializes, and so hashes, as it did before.
    assert Every(steps=2).model_dump() == {"sim_time": None, "steps": 2}


def test_a_verifier_reads_measure_every_wall_from_yaml_shape() -> None:
    verifier = CodeVerifier.model_validate(
        {
            "name": "books",
            "measure": {"python": "verify.py:measure", "every": {"wall": "15m"}},
            "checks": [{"name": "portfolio_usd", "number": "USD", "over_time": "final"}],
        }
    )
    assert verifier.measure_every == Every(wall_seconds=900)


def test_checkpoint_every_wall_is_refused() -> None:
    plain = Environment(apps=[Portfolio()], runtime=Runtime.local()).definition()
    with pytest.raises(ValidationError, match="checkpoint_every.wall"):
        EnvironmentDefinition.model_validate(
            {**plain.model_dump(mode="json"), "checkpoint_every": {"wall": "1h"}}
        )


def test_refresh_is_a_reserved_action_name() -> None:
    assert "refresh" in RESERVED_ACTION_NAMES
    with pytest.raises(TypeError, match="'refresh' is an App hook"):

        class Bad(App[Account]):
            @action
            def refresh(self) -> str:  # type: ignore[override]
                return "no"

    assert App().refresh() is None


# The live: settings.


def _task(name: str, *, limits: ExecutionLimits | None = None, **environment: Any) -> Task:
    return Task(
        name=name,
        instructions=f"Trade {name}.",
        environment=Environment(
            name="market",
            version="1.0.0",
            runtime=Runtime.docker(),
            limits=limits or ExecutionLimits(),
            **environment,
        ),
        verifiers=(
            CodeVerifier(
                name="solved",
                run="python verifier.py",
                checks=(Check(name="correct", description="Correct.", pass_fail=True),),
            ),
        ),
    )


ENDLESS = ExecutionLimits(max_seconds=None)


def _benchmark(**fields: Any) -> Benchmark:
    tasks = fields.pop("tasks", (_task("profit", limits=ENDLESS), _task("bands")))
    return Benchmark(name="arena", version="1.0.0", tasks=tasks, **fields)


def test_a_live_benchmark_validates() -> None:
    benchmark = _benchmark(live=LIVE)
    live = benchmark.live
    assert live is not None
    assert live.roster == ("claude-native", "gpt-self")
    assert live.schedule is not None and live.schedule.hours == "09:30-16:00"
    assert live.budgets.daily_usd_per_agent == 5
    assert benchmark._definition().live == live
    assert benchmark.content_hash != _benchmark(tasks=(_task("bands"),)).content_hash
    assert LiveSettings.model_validate({**LIVE, "segment": {"hours": 4}}).segment != "day"


def test_a_benchmark_that_is_not_live_hashes_as_before() -> None:
    plain = _benchmark(tasks=(_task("bands"),))
    assert "live" not in plain.model_dump(exclude={"tasks"})
    assert "live" not in plain._definition().model_dump(mode="json")


def test_a_live_benchmark_refuses_heldout_tasks() -> None:
    with pytest.raises(ValidationError, match="A live Benchmark cannot hold Tasks out"):
        _benchmark(live=LIVE, heldout=("bands",))


def test_a_live_benchmark_refuses_more_than_one_attempt() -> None:
    track = EvaluationTrack(id="open", name="Open", kind="agents", attempts=2)
    with pytest.raises(ValidationError, match="Set attempts: 1 on open@1.0.0"):
        _benchmark(live=LIVE, tracks=(track,))
    benchmark = _benchmark(live=LIVE, tasks=(_task("bands"),))
    agent = Agent(name="claude-native", model="openai/gpt-5.6-luna")
    assert Job(benchmark, agents=[agent]).spec.attempts == 1
    with pytest.raises(ValueError, match="is live, so each roster Agent runs each Task once"):
        Job(benchmark, agents=[agent], attempts=2)


def test_a_live_benchmark_refuses_a_task_several_agents_share() -> None:
    shared = _task("duel", apps=[Portfolio()], party={"min": 2, "max": 2})
    with pytest.raises(ValidationError, match="several Agents share: duel"):
        _benchmark(live=LIVE, tasks=(shared,))


def test_only_a_live_benchmark_may_leave_max_seconds_out() -> None:
    with pytest.raises(ValidationError, match="only a Task in a live Benchmark may leave out"):
        _benchmark()
    assert _benchmark(live=LIVE).tasks[0]._environment_definition().limits.max_seconds is None
    # Everywhere else limits behave as before: the default is still 600 seconds.
    assert ExecutionLimits().max_seconds == 600
    agent = Agent(name="claude-native", model="openai/gpt-5.6-luna")
    with pytest.raises(ValueError, match="this Job would never finish"):
        Job(_task("profit", limits=ENDLESS), agents=[agent])


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"roster": []}, "at least 1"),
        ({"roster": ["a", "a"]}, "roster lists a more than once"),
        ({"roster": ["a@1.0.0"]}, "without a version"),
        ({"schedule": {"timezone": "Mars/Olympus"}}, "not an IANA time zone"),
        ({"schedule": {"timezone": "UTC", "hours": "16:00-09:30"}}, "start before it ends"),
        ({"schedule": {"timezone": "UTC", "hours": "9-5"}}, "HH:MM-HH:MM"),
        ({"schedule": {"timezone": "UTC", "days": ["mon", "mon"]}}, "a day twice"),
        ({"segment": "week"}, "segment"),
        ({"segment": {"hours": 30}}, "less than or equal to 24"),
        ({"budgets": {"total_usd": 5}}, "daily_usd_per_agent"),
        ({"public_delay_minutes": -1}, "greater than or equal to 0"),
    ],
)
def test_live_settings_are_validated(change: dict[str, Any], message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        LiveSettings.model_validate({**LIVE, **change})


# live: in a project's benchmark.yaml.


@pytest.fixture
def live_project(tmp_path: Path) -> Path:
    project = tmp_path / "quoting"
    shutil.copytree(QUOTING, project, ignore=shutil.ignore_patterns(".plural", "__pycache__"))
    _edit(project, heldout=[], live={**LIVE, "roster": ["quote-bot"]})
    return project


def _edit(project: Path, **fields: Any) -> None:
    path = project / "benchmarks/quoting/benchmark.yaml"
    manifest = yaml.safe_load(path.read_text())
    manifest.update(fields)
    path.write_text(yaml.safe_dump(manifest, sort_keys=False), encoding="utf-8")


def test_a_project_live_benchmark_loads(live_project: Path) -> None:
    from plural.project import Project, Workspace

    benchmark = Workspace(Project.at(live_project)).get("benchmark", "quoting")
    assert benchmark.live is not None
    assert benchmark.live.roster == ("quote-bot",)


@pytest.mark.parametrize(
    ("fields", "message"),
    [
        ({"heldout": ["quote-001"]}, "cannot hold Tasks out"),
        (
            {"tracks": [{"id": "open", "name": "Open", "kind": "agents", "attempts": 2}]},
            "Set attempts: 1",
        ),
        ({"live": {**LIVE, "roster": ["nobody"]}}, "live.roster"),
    ],
)
def test_a_project_live_benchmark_is_refused(
    live_project: Path, fields: dict[str, Any], message: str
) -> None:
    from plural.project import Project, Workspace
    from plural.project.layout import ProjectError

    _edit(live_project, **fields)
    with pytest.raises(ProjectError, match=message):
        Workspace(Project.at(live_project)).get("benchmark", "quoting")


def test_every_agent_of_a_run_is_measured_on_the_same_whole_periods() -> None:
    # Seen on 23 Dec 2026: each Agent's portfolio was measured a minute after its own
    # start, so the chart's five lines moved one at a time; ticks now fall on the minute.
    Broker.reads = 0
    first = Environment(apps=[Portfolio()], runtime=Runtime.local())
    second = Environment(apps=[Portfolio()], runtime=Runtime.local())
    first.reset(verifiers=[_wall_verifier({"wall": "1s"})])
    time.sleep(0.37)
    second.reset(verifiers=[_wall_verifier({"wall": "1s"})])
    try:
        points = [_points_after(item, 3, timeout=6.0) for item in (first, second)]
    finally:
        first.close()
        second.close()
    for item in points:
        # The first point is each one's reading at reset; every tick after is on the second.
        assert len(item) >= 3
        assert all(point["at"] % 1.0 < 0.1 for point in item[1:])
