"""Live runs: the schedule, segments, pauses, credentials, and the offline driver end to end."""

from __future__ import annotations

import asyncio
import contextlib
import io
import json
import os
import re
import signal
import subprocess
import sys
import tarfile
import textwrap
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from zoneinfo import ZoneInfo

import pytest
from pydantic import ValidationError

from plural import App, Benchmark, Environment, Runtime, State, Task, action
from plural.credentials import CredentialBinding, CredentialError, describe_unbound, unbound
from plural.environments import ExecutionLimits
from plural.execution.apps import trial_key
from plural.execution.engine.plan import LiveSegment
from plural.execution.journal import CHECKPOINTS_FILE, RUN_FOLDER
from plural.live import LiveCalendar, SimClock, desired_state, gap_message
from plural.live.calendar import xnys_close, xnys_holidays, xnys_trades
from plural.live.offline import NOT_MEASURED, RUN_FILE, OfflineControl, OwnerAction, Wallet, _run_id
from plural.live.runner import LiveRunner, _Lane, pack_checkpoint, unpack_checkpoint
from plural.live.schedule import AgentDesired, DesiredState
from plural.tasks import LiveSettings
from plural.verifiers import Check, CodeVerifier

NY = ZoneInfo("America/New_York")
LIVE: dict[str, Any] = {
    "roster": ["alpha", "beta"],
    "schedule": {
        "timezone": "America/New_York",
        "days": ["mon", "tue", "wed", "thu", "fri"],
        "hours": "09:30-16:00",
        "calendar": "XNYS",
    },
    "segment": "day",
    "budgets": {"daily_usd_per_agent": 5, "total_usd": 500},
}


def _ny(*args: int) -> datetime:
    return datetime(*args, tzinfo=NY)


# The exchange calendar and the schedule.


def test_xnys_holidays_follow_the_exchange_rules() -> None:
    assert {
        date(2026, 1, 1),
        date(2026, 1, 19),
        date(2026, 2, 16),
        date(2026, 4, 3),
        date(2026, 5, 25),
        date(2026, 6, 19),
        date(2026, 7, 3),
        date(2026, 9, 7),
        date(2026, 11, 26),
        date(2026, 12, 25),
    } == set(xnys_holidays(2026))
    # Juneteenth on a Saturday is kept the Friday before; New Year's Day on a
    # Saturday is not moved into the old year.
    assert date(2027, 6, 18) in xnys_holidays(2027)
    assert date(2027, 12, 31) not in xnys_holidays(2027)
    assert not xnys_trades(date(2026, 11, 26))
    assert not xnys_trades(date(2026, 12, 26))
    assert xnys_close(date(2026, 11, 27)) is not None
    assert str(xnys_close(date(2026, 11, 27))) == "13:00:00"
    assert str(xnys_close(date(2026, 12, 24))) == "13:00:00"
    assert str(xnys_close(date(2026, 12, 23))) == "16:00:00"


def test_the_calendar_skips_weekends_holidays_and_honors_early_closes() -> None:
    calendar = LiveCalendar(LiveSettings.model_validate(LIVE).schedule)
    friday_evening = _ny(2026, 12, 18, 17, 0)
    monday = calendar.next_session(friday_evening)
    assert monday.open == _ny(2026, 12, 21, 9, 30)
    # Christmas Eve closes at 13:00, and Christmas is a holiday.
    eve = calendar.next_session(_ny(2026, 12, 24, 8, 0))
    assert (eve.close, eve.early) == (_ny(2026, 12, 24, 13, 0), True)
    after = calendar.next_session(_ny(2026, 12, 24, 13, 0))
    assert after.open == _ny(2026, 12, 28, 9, 30)
    assert calendar.session_at(_ny(2026, 12, 24, 14, 0)) is None
    assert calendar.previous_close(_ny(2026, 12, 28, 9, 0)) == _ny(2026, 12, 24, 13, 0)
    hours = LiveSettings.model_validate({**LIVE, "segment": {"hours": 2}}).segment
    assert calendar.segment_end(_ny(2026, 12, 24, 12, 0), hours) == _ny(2026, 12, 24, 13, 0)
    # The session's times stay right across a daylight saving change.
    march = calendar.next_session(_ny(2027, 3, 13, 12, 0))
    assert march.open.astimezone(NY).hour == 9 and march.open.utcoffset() == timedelta(0)


def test_the_desired_state_puts_stop_credits_market_and_each_agent_in_order() -> None:
    live = LiveSettings.model_validate(LIVE)
    calendar = LiveCalendar(live.schedule)
    open_ = _ny(2026, 12, 21, 10, 0)
    closed = _ny(2026, 12, 21, 18, 0)
    assert desired_state(live, calendar, open_).state == "running"
    night = desired_state(live, calendar, closed)
    assert (night.state, night.reason, night.next_open) == (
        "closed",
        "market_closed",
        _ny(2026, 12, 22, 9, 30),
    )
    paused = desired_state(live, calendar, open_, owner_paused={"alpha"}, budget_paused={"beta"})
    assert paused.state == "paused" and paused.reason is None
    assert paused.agent("alpha").reason == "by_owner"
    assert paused.agent("beta").reason == "budget_reached"
    low = desired_state(live, calendar, open_, low_balance=True, owner_paused={"*"})
    assert (low.state, low.reason, low.measure_every_seconds) == ("paused", "low_balance", 1800)
    out = desired_state(live, calendar, open_, low_balance=True, out_of_credits=True)
    assert (out.state, out.reason) == ("closed", "low_balance")
    assert desired_state(live, calendar, open_, stopped=True, out_of_credits=True).state == (
        "stopped"
    )


def test_a_resumed_segment_is_told_the_gap() -> None:
    message = gap_message(_ny(2026, 12, 18, 16, 0), _ny(2026, 12, 21, 9, 30), "market_closed", NY)
    assert message == "You were paused from 16:00 Fri to 09:30 Mon (market closed)."
    same_day = gap_message(_ny(2026, 12, 21, 11, 0), _ny(2026, 12, 21, 12, 15), "by_owner", NY)
    assert same_day == "You were paused from 11:00 to 12:15 (paused by the run's owner)."


def test_a_sim_clock_runs_fast_and_jumps_over_idle_time() -> None:
    clock = SimClock(_ny(2026, 12, 18, 15, 59), speed=3600)
    asyncio.run(clock.sleep(60))
    assert clock.now() >= _ny(2026, 12, 18, 16, 0)
    started = time.monotonic()
    asyncio.run(clock.idle_until(_ny(2026, 12, 21, 9, 20)))
    assert time.monotonic() - started < 0.5
    assert clock.now() >= _ny(2026, 12, 21, 9, 20)
    assert clock.real_seconds(3600) == 1.0
    with pytest.raises(ValueError, match="time zone"):
        SimClock(datetime(2026, 12, 18))


def test_a_held_sim_clock_stands_still_while_a_segment_starts_and_winds_down() -> None:
    clock = SimClock(_ny(2026, 12, 18, 10, 0), speed=3600, hold_segments=True)
    clock.hold()
    clock.hold()
    held = clock.now()
    time.sleep(0.05)
    clock.release()
    assert clock.now() == held
    clock.release()
    time.sleep(0.05)
    assert clock.now() >= held + timedelta(seconds=150)
    clock.advance(60)
    clock.hold()
    moved = clock.now()
    time.sleep(0.05)
    assert clock.now() == moved
    # Without hold_segments, holding changes nothing.
    free = SimClock(_ny(2026, 12, 18, 10, 0), speed=3600)
    free.hold()
    before = free.now()
    time.sleep(0.05)
    assert free.now() > before


# The overnight decision, on a fake clock: the run stops after the close and wakes
# before the open, keeping holidays and early closes.


def test_the_run_closes_after_the_close_and_wakes_at_the_next_open() -> None:
    live = LiveSettings.model_validate(LIVE)
    clock = SimClock(_ny(2026, 12, 24, 12, 59), speed=1)
    control = OfflineControl(live, clock, days=None)
    report: dict[str, Any] = {}
    assert asyncio.run(control.heartbeat(report)).state == "running"
    clock.advance(120)
    night = asyncio.run(control.heartbeat(report))
    assert (night.state, night.next_open) == ("closed", _ny(2026, 12, 28, 9, 30))
    asyncio.run(clock.idle_until(night.next_open - timedelta(minutes=10)))
    assert asyncio.run(control.heartbeat(report)).state == "closed"
    clock.advance(600)
    assert asyncio.run(control.heartbeat(report)).state == "running"


def test_the_offline_control_drains_the_reserve_then_stops_measuring() -> None:
    live = LiveSettings.model_validate(LIVE)
    start = _ny(2026, 12, 21, 10, 0)
    clock = SimClock(start, speed=1)
    wallet = Wallet(
        usd=2.5,
        reserve_usd=2.0,
        measure_usd_per_hour=1.0,
        changes=[(start + timedelta(minutes=30), -1.0), (start + timedelta(hours=4), 10.0)],
    )
    control = OfflineControl(live, clock, days=None, wallet=wallet)
    assert asyncio.run(control.heartbeat({})).state == "running"
    clock.advance(1800)
    low = asyncio.run(control.heartbeat({}))
    assert (low.state, low.reason) == ("paused", "low_balance")
    clock.advance(2 * 3600)
    out = asyncio.run(control.heartbeat({}))
    assert out.state == "closed" and control.unmeasured[-1][2] == NOT_MEASURED
    clock.advance(2 * 3600)
    assert asyncio.run(control.heartbeat({})).state == "running"
    gap = control.unmeasured[-1]
    assert gap[1] is not None and gap[1] > gap[0]


def test_the_offline_control_applies_owner_actions_and_daily_budgets() -> None:
    live = LiveSettings.model_validate(LIVE)
    start = _ny(2026, 12, 21, 10, 0)
    clock = SimClock(start, speed=1)
    control = OfflineControl(
        live,
        clock,
        days=2,
        credentials={"alpha": {"BROKER_KEY": "old-value-123"}},
        owner=[
            OwnerAction(at=start + timedelta(minutes=5), action="pause", agent="alpha"),
            OwnerAction(at=start + timedelta(minutes=10), action="resume", agent="alpha"),
            OwnerAction(
                at=start + timedelta(minutes=10),
                action="rebind",
                agent="alpha",
                credentials={"BROKER_KEY": "new-value-456"},
            ),
        ],
    )
    clock.advance(300)
    assert asyncio.run(control.heartbeat({})).agent("alpha").reason == "by_owner"
    clock.advance(300)
    desired = asyncio.run(control.heartbeat({}))
    assert desired.agent("alpha").state == "running" and desired.bindings_version == 1
    values = asyncio.run(control.credentials("alpha"))
    assert values["BROKER_KEY"].value == "new-value-456"
    day = start.date()
    assert asyncio.run(control.environ("beta", day)) == {
        "PLURAL_BUDGET_LIMIT_USD": "5",
        "PLURAL_BUDGET_SPENT_USD": "0.000000",
    }
    control.spent("beta", day, 5.0)
    assert asyncio.run(control.heartbeat({})).agent("beta").reason == "budget_reached"
    # The next market day, the budget is fresh.
    asyncio.run(clock.idle_until(_ny(2026, 12, 22, 9, 30)))
    assert asyncio.run(control.heartbeat({})).agent("beta").state == "running"
    asyncio.run(clock.idle_until(_ny(2026, 12, 22, 16, 0)))
    assert asyncio.run(control.heartbeat({})).state == "stopped"


# Credentials: bound by name, never written down.


def test_a_credential_binding_names_a_hosted_credential() -> None:
    binding = CredentialBinding.parse("claude-native:ALPACA_KEY=ALPACA_ARENA_01")
    assert (binding.agent, binding.name, binding.hosted) == (
        "claude-native",
        "ALPACA_KEY",
        "ALPACA_ARENA_01",
    )
    for bad in ("claude-native:ALPACA_KEY", "ALPACA_KEY=X", "a:alpaca_key=X", "a:K=pk-live-1"):
        with pytest.raises(CredentialError, match="AGENT:NAME=HOSTED_NAME"):
            CredentialBinding.parse(bad)


def test_an_unbound_credential_is_named() -> None:
    bindings = [CredentialBinding.parse("alpha:BROKER_KEY=ALPHA_BROKER")]
    missing = unbound(["alpha", "beta"], ["BROKER_KEY", "NEWS_KEY"], bindings)
    assert missing == {"alpha": ["NEWS_KEY"], "beta": ["BROKER_KEY", "NEWS_KEY"]}
    message = describe_unbound(missing)
    assert "alpha: NEWS_KEY" in message and "beta: BROKER_KEY, NEWS_KEY" in message
    assert describe_unbound({}) == ""


def test_live_credentials_are_names() -> None:
    assert LiveSettings.model_validate({**LIVE, "credentials": ["NEWS_KEY"]}).credentials == (
        "NEWS_KEY",
    )
    with pytest.raises(ValidationError):
        LiveSettings.model_validate({**LIVE, "credentials": ["sk-live-abc"]})
    assert "credentials" not in LiveSettings.model_validate(LIVE).model_dump()


# Apps whose State lives outside: refreshed, never reset or restored.


class Book(State):
    cash: float = 100.0
    price: float = 0.0


class Broker(App[Book]):
    external_state = True

    @action
    def hold(self) -> str:
        """Do nothing."""
        return "held"

    def refresh(self) -> None:
        self.state.price += 1.0


def _task(*apps: App[Any], limits: ExecutionLimits | None = None) -> Task:
    return Task(
        name="trade",
        instructions="Trade.",
        environment=Environment(
            name="market",
            version="1.0.0",
            apps=list(apps),
            runtime=Runtime.local(),
            limits=limits or ExecutionLimits(max_seconds=None),
        ),
        verifiers=(
            CodeVerifier(
                name="solved",
                run="python verifier.py",
                checks=(Check(name="correct", description="Correct.", pass_fail=True),),
            ),
        ),
    )


def test_only_a_live_benchmark_takes_an_app_with_outside_state() -> None:
    (app,) = _task(Broker())._environment_definition().apps
    assert app.external_state and not app.reproducible
    Benchmark(name="arena", version="1.0.0", tasks=(_task(Broker()),), live=LIVE)
    with pytest.raises(ValidationError, match="external_state"):
        Benchmark(
            name="arena",
            version="1.0.0",
            tasks=(_task(Broker(), limits=ExecutionLimits()),),
        )


def test_an_app_with_outside_state_is_refreshed_on_reset_and_never_restored() -> None:
    environment = Environment(apps=[Broker()], runtime=Runtime.local())
    environment.reset()
    try:
        host = environment._host
        assert host is not None
        app = host.apps["broker"]
        # Reset reads the outside world instead of resetting the App's State.
        assert app.state.price == 1.0
        assert app.restore_status() is not None
    finally:
        environment.close()


def test_a_segment_end_measures_saves_and_truncates_every_later_step() -> None:
    environment = Environment(apps=[Broker()], runtime=Runtime.local())
    environment.reset()
    try:
        host = environment._host
        assert host is not None
        host.go_live(origin=time.time())
        reply = host.end_segment("Stop now.")
        assert "step" in reply and host.segment_over
        observation, _, terminated, truncated, _ = environment.step("hold")
        assert truncated and not terminated
    finally:
        environment.close()


# Volumes around each segment.


def test_a_volume_saves_a_version_each_segment_and_never_a_credential(tmp_path: Path) -> None:
    from plural.live.volumes import local_volume
    from plural.volumes import version_event

    folder = tmp_path / "memory"
    volume = local_volume(
        tmp_path / "store", volume_id="alpha-memory", folder=folder, secret_values=[SECRET]
    )
    assert volume.start(None) is None
    (folder / "notes.md").write_text("bought AAPL")
    (folder / "leak.txt").write_text(f"key={SECRET}")
    first = volume.end(execution_id="1", source="segment_end")
    assert first.changed and first.version is not None
    assert [path for path, _ in first.skipped] == ["leak.txt"]
    event = version_event(first, agent_id="alpha", source="segment_end")
    assert event is not None
    payload, key = event
    assert payload["diff_summary"]["added"] == ["notes.md"] and key.startswith("alpha-memory:")
    # The next segment starts from that version, without the file that held the key.
    started = volume.start(None)
    assert started is not None and started.version == first.version.version
    assert sorted(path.name for path in folder.iterdir()) == ["notes.md"]
    unchanged = volume.end(execution_id="2", source="segment_end")
    assert (
        not unchanged.changed
        and version_event(unchanged, agent_id="alpha", source="segment_end") is None
    )
    assert SECRET.encode() not in b"".join(
        path.read_bytes() for path in (tmp_path / "store").rglob("*") if path.is_file()
    )


def test_one_agents_trials_share_its_volume_without_wiping_each_other(tmp_path: Path) -> None:
    from plural.live.volumes import local_volume

    folder = tmp_path / "memory"
    volume = local_volume(tmp_path / "store", volume_id="alpha-memory", folder=folder)
    volume.start(None)
    (folder / "trading.md").write_text("one Task's notes")
    # A second Trial of the same Agent starts mid-segment: it joins the folder as it stands.
    volume.start(None)
    assert (folder / "trading.md").read_text() == "one Task's notes"
    (folder / "research.md").write_text("the other Task's notes")
    first = volume.end(execution_id="1", source="segment_end")
    assert first.version is not None and volume.users == 1
    # The Trial still running keeps its folder; its save follows the first in one line.
    assert (folder / "research.md").is_file()
    (folder / "trading.md").write_text("more")
    second = volume.end(execution_id="2", source="segment_end")
    assert second.parent == first.version.version and volume.users == 0
    # The next segment, with no other holding it, mounts the latest version afresh.
    started = volume.start(None)
    assert second.version is not None and started == second.version
    assert sorted(path.name for path in folder.iterdir()) == ["research.md", "trading.md"]


# Checkpoints between sandboxes.


def test_a_checkpoint_archive_leaves_out_a_line_still_being_written(tmp_path: Path) -> None:
    trial = tmp_path / "trial"
    (trial / "run").mkdir(parents=True)
    (trial / "run" / "steps.jsonl").write_bytes(b'{"step": 1}\n{"step": 2')
    (trial / "live.json").write_text('{"segments": 1}')
    data = pack_checkpoint(trial)
    restored = tmp_path / "restored"
    (restored / "run").mkdir(parents=True)
    (restored / "run" / "stale.jsonl").write_text("old")
    unpack_checkpoint(data, restored)
    assert (restored / "run" / "steps.jsonl").read_text() == '{"step": 1}\n'
    assert not (restored / "run" / "stale.jsonl").exists()
    assert json.loads((restored / "live.json").read_text()) == {"segments": 1}


def test_a_checkpoint_archive_holds_only_the_journal_and_the_record(tmp_path: Path) -> None:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        info = tarfile.TarInfo("../escape.txt")
        info.size = 1
        archive.addfile(info, io.BytesIO(b"x"))
    with pytest.raises(ValueError, match="checkpoint archive holds"):
        unpack_checkpoint(buffer.getvalue(), tmp_path)


def test_an_ordinary_job_runner_refuses_a_live_benchmark() -> None:
    from plural import Agent, Job
    from plural.execution.engine import JobRunner
    from plural.execution.engine.errors import ExecutionFailure

    benchmark = Benchmark(name="arena", version="1.0.0", tasks=(_task(Broker()),), live=LIVE)
    agents = [Agent(name=name, model="openai/gpt-5.6-luna") for name in ("alpha", "beta")]
    job = Job(benchmark, agents=agents)
    with pytest.raises(ExecutionFailure, match="live"):
        asyncio.run(JobRunner(job.spec, environ={}).run())


# The offline driver, end to end: a fake model, the local Runtime, a simulated clock.

SECRET = "sk-broker-SECRETVALUE-7731"

_APP = textwrap.dedent(
    '''
    import os
    from pathlib import Path

    from plural import App, State, action

    FEED = Path(__file__).with_name("feed.txt")
    KEYS = Path(__KEYS__)


    class Book(State):
        cash: float = 100.0
        shares: int = 0
        price: float = 0.0
        reads: int = 0


    class Market(App[Book]):
        """A broker account the Agent trades in; it lives outside, so it is only read."""

        external_state = True
        credentials = ("BROKER_KEY",)

        @action
        def buy(self) -> str:
            """Buy one share at the current price."""
            self.state.shares += 1
            self.state.cash -= self.state.price
            return f"bought one at {self.state.price}"

        def refresh(self) -> None:
            key = os.environ.get("BROKER_KEY", "")
            # A careless App: the run must not keep what it prints.
            print(f"refreshing with {key}", flush=True)
            if not key:
                raise RuntimeError("no BROKER_KEY")
            self.state.reads += 1
            with KEYS.open("a") as handle:
                handle.write(self.trial_key + "\\n")
            self.state.price = float(FEED.read_text()) if FEED.is_file() else 10.0
    '''
)

_VERIFY = textwrap.dedent(
    """
    from plural import VerifierOutput


    def check(episode):
        return VerifierOutput(checks={"ok": True})


    def value(step):
        book = step.apps["market"].state
        return {"equity_usd": book.cash + book.shares * book.price}
    """
)

_DRIVER = textwrap.dedent(
    """
    import asyncio
    import json
    import sys
    import threading
    from datetime import datetime
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from pathlib import Path

    from market_app import Market
    from market_verify import check, value
    from plural import Agent, Benchmark, Check, CodeVerifier, Environment, Job, Runtime, Task
    from plural.environments import ExecutionLimits
    from plural.live import OwnerAction, SimClock, Wallet, run_offline_async

    config = json.loads(sys.argv[1])
    state_dir = Path(config["state_dir"])
    requests = state_dir.parent / "requests.jsonl"


    class Model(BaseHTTPRequestHandler):
        def _send(self, body):
            payload = json.dumps(body).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def do_GET(self):
            self._send({"data": [{"id": "m"}]})

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            with requests.open("a") as handle:
                handle.write(json.dumps(body) + "\\n")
            messages = body.get("messages") or []
            tools = [tool["function"]["name"] for tool in body.get("tools") or []]
            buy = next((name for name in tools if name.endswith("buy")), None)
            if config.get("hang") and sum(m["role"] == "tool" for m in messages) >= 1:
                print("HANGING", flush=True)
                import time
                time.sleep(600)
            if config.get("busy"):
                import time
                time.sleep(config["busy"])
            if buy and messages and (config.get("busy") or messages[-1]["role"] != "tool"):
                call = {"id": f"call_{len(messages)}", "type": "function",
                        "function": {"name": buy, "arguments": "{}"}}
                message = {"role": "assistant", "content": "", "tool_calls": [call]}
            else:
                message = {"role": "assistant", "content": "Holding."}
            self._send({"model": "m", "choices": [{"message": message}],
                        "usage": {"prompt_tokens": 9, "completion_tokens": 3}})

        def log_message(self, *args):
            return


    server = ThreadingHTTPServer(("127.0.0.1", 0), Model)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    task = Task(
        name="trade",
        instructions="Trade carefully.",
        environment=Environment(
            name="market",
            version="1.0.0",
            apps=[Market()],
            runtime=Runtime.local(),
            limits=ExecutionLimits(max_seconds=None, max_turns=None),
        ),
        verifiers=[
            CodeVerifier(name="ok", run=check, checks=[Check(name="ok", pass_fail=True)]),
            CodeVerifier(
                name="books",
                measure=value,
                measure_every={"wall": "30m"},
                checks=[Check(name="equity_usd", number="USD", over_time="final")],
            ),
        ],
    )
    live = {
        "roster": ["trader"],
        "schedule": {
            "timezone": "America/New_York",
            "days": ["mon", "tue", "wed", "thu", "fri"],
            "hours": "09:30-16:00",
            "calendar": "XNYS",
        },
        "segment": "day",
        "budgets": {"daily_usd_per_agent": 5, "total_usd": 100},
    }
    benchmark = Benchmark(name="arena", version="1.0.0", tasks=(task,), live=live)
    agent = Agent(
        name="trader",
        model="m",
        endpoint=f"http://127.0.0.1:{server.server_port}/v1",
        instructions="Trade.",
        credentials={"BROKER_KEY": {"scopes": ["paper"]}},
    )
    job = Job(benchmark, agents=[agent], allow_local_models=True)
    if config.get("run_id"):
        job.spec = job.spec.model_copy(update={"run_id": config["run_id"]})
    start = datetime.fromisoformat(config["start"])
    wallet = None
    if config.get("wallet"):
        item = config["wallet"]
        wallet = Wallet(
            usd=item["usd"],
            reserve_usd=item.get("reserve_usd", 2.0),
            changes=[(datetime.fromisoformat(at), usd) for at, usd in item.get("changes", [])],
        )
    owner = [
        OwnerAction(at=datetime.fromisoformat(item["at"]), action=item["action"],
                    agent=item.get("agent"), credentials=item.get("credentials", {}))
        for item in config.get("owner", [])
    ]
    result = asyncio.run(
        run_offline_async(
            job.spec,
            days=config["days"],
            clock=SimClock(start, speed=config.get("speed", 3600), hold_segments=True),
            state_dir=state_dir,
            credentials=config.get("credentials"),
            owner=owner,
            wallet=wallet,
            volumes=True,
            environ=job._credential_environ(),
            heartbeat_seconds=config.get("heartbeat", 60),
            checkpoint_seconds=config.get("checkpoint", 300),
        )
    )
    summary = {
        "restarted": result.restarted,
        "segments": [
            {
                "kind": item.kind,
                "ended": item.ended,
                "opened": item.opened.isoformat(),
                "closed": item.closed.isoformat(),
                "execution_id": item.execution_id,
                "status": item.result.status,
                "stop_reason": item.result.stop_reason,
                "error": item.result.error_message,
                "credentials": item.credentials,
                "volume_version": item.volume_version,
            }
            for item in result.segments["trader"]
        ],
        "unmeasured": [[str(a), str(b), why] for a, b, why in result.unmeasured],
    }
    print("RESULT " + json.dumps(summary), flush=True)
    server.shutdown()
    """
)


def _workdir(tmp_path: Path) -> tuple[Path, dict[str, str]]:
    project = tmp_path / "project"
    project.mkdir(exist_ok=True)
    keys = repr(str(tmp_path / "keys.txt"))
    (project / "market_app.py").write_text(_APP.replace("__KEYS__", keys), encoding="utf-8")
    (project / "market_verify.py").write_text(_VERIFY, encoding="utf-8")
    (project / "drive.py").write_text(_DRIVER, encoding="utf-8")
    sandboxes = tmp_path / "sandboxes"
    sandboxes.mkdir(exist_ok=True)
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("PLURAL_", "OPENAI_", "ANTHROPIC_")) and key != "BROKER_KEY"
    }
    env.update(
        TMPDIR=str(sandboxes),
        PLURAL_CONFIG_HOME=str(tmp_path / "config"),
        PYTHONUNBUFFERED="1",
        PYTHONPATH=str(project),
    )
    return project, env


def _drive(
    tmp_path: Path, config: dict[str, Any], *, timeout: float = 240
) -> tuple[dict[str, Any], str]:
    project, env = _workdir(tmp_path)
    config = {"state_dir": str(tmp_path / "state"), **config}
    run = subprocess.run(
        [sys.executable, str(project / "drive.py"), json.dumps(config)],
        cwd=project,
        env=env,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )
    output = run.stdout + run.stderr
    line = next((item for item in run.stdout.splitlines() if item.startswith("RESULT ")), None)
    assert run.returncode == 0 and line is not None, output[-6000:]
    return json.loads(line.removeprefix("RESULT ")), output


def _events(tmp_path: Path) -> list[dict[str, Any]]:
    path = tmp_path / "state" / "live-events.jsonl"
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def _requests(tmp_path: Path) -> list[dict[str, Any]]:
    path = tmp_path / "requests.jsonl"
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def _files_holding(root: Path, text: str) -> list[Path]:
    found = []
    needle = text.encode()
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        data = path.read_bytes()
        if path.suffix == ".gz":
            with tarfile.open(path, "r:gz") as archive:
                for member in archive.getmembers():
                    extracted = archive.extractfile(member)
                    if extracted is not None and needle in extracted.read():
                        found.append(path / member.name)
            continue
        if needle in data:
            found.append(path)
    return found


CREDENTIALS = {"trader": {"BROKER_KEY": SECRET}}


@pytest.mark.slow
@pytest.mark.timeout(1800)
def test_an_offline_run_trades_each_session_and_resumes_after_the_night(tmp_path: Path) -> None:
    summary, output = _drive(
        tmp_path,
        {"start": "2026-12-23T09:00:00-05:00", "days": 2, "credentials": CREDENTIALS},
    )
    agent = [item for item in summary["segments"] if item["kind"] == "agent"]
    # Wednesday the 23rd, then Thursday the 24th (an early close); Christmas is skipped.
    assert len(agent) >= 2, summary
    opened = [datetime.fromisoformat(item["opened"]).astimezone(NY) for item in agent]
    assert opened[0].date() == date(2026, 12, 23) and opened[-1].date() == date(2026, 12, 24)
    assert all(item["status"] != "failed" for item in agent), summary
    # Every segment recorded the credential's fingerprint, and the Volume a version.
    assert all(item["credentials"].get("BROKER_KEY", "").startswith("sha256:") for item in agent)
    events = _events(tmp_path)
    kinds = {item["kind"] for item in events}
    assert {"status", "measurement"} <= kinds, kinds
    measured = [item for item in events if item["kind"] == "measurement"]
    assert all(item["payload"]["metric"] == "equity_usd" for item in measured)
    # The resumed segment's first message says how long the Agent was paused.
    requests = _requests(tmp_path)
    told = [
        message["content"]
        for body in requests
        for message in body["messages"]
        if message["role"] == "user" and "You were paused from" in str(message["content"])
    ]
    assert any("16:00 Wed to 09:30 Thu (market closed)" in text for text in told), told
    # The credential reached the App and nowhere else: not the model, not a file the
    # run kept, not an event, not a checkpoint, not the Volume, not a sandbox file.
    assert SECRET not in json.dumps(requests)
    assert SECRET not in json.dumps(events)
    assert _files_holding(tmp_path / "state", SECRET) == []
    assert _files_holding(tmp_path / "sandboxes", SECRET) == []
    assert SECRET not in output


def test_a_trial_key_is_opaque_and_drawn_from_the_run_roster_entry_and_task() -> None:
    live: dict[str, Any] = {
        "run_id": "a" * 32,
        "job_id": "job",
        "trial_id": "t1",
        "agent": "trader",
        "task": "trade",
        "live": True,
    }
    key = trial_key(**live)
    assert re.fullmatch(r"tk_[0-9a-f]{32}", key)
    assert "trader" not in key and "trade" not in key
    # The same whatever execution or Trial record carries it in the run.
    assert trial_key(**{**live, "job_id": "job2", "trial_id": "t2"}) == key
    others = [
        trial_key(**{**live, "agent": "rival"}),
        trial_key(**{**live, "task": "hedge"}),
        trial_key(**{**live, "run_id": "b" * 32}),
    ]
    assert len({key, *others}) == 4
    job = {**live, "live": False}
    assert trial_key(**job) not in {key, trial_key(**{**job, "trial_id": "t2"})}
    assert trial_key(**{**job, "agent": "rival", "task": "hedge"}) == trial_key(**job)


def test_a_segment_ended_for_a_pause_keeps_that_reason_once_the_pause_is_over() -> None:
    runner = object.__new__(LiveRunner)
    runner.clock = SimClock(_ny(2026, 12, 23, 11, 0), speed=1)
    runner._changed = asyncio.Event()
    lane = _Lane(agent="trader", task=cast(Any, None), trial=cast(Any, None))
    segment = LiveSegment(seconds=60)
    result = cast(Any, SimpleNamespace(stop_reason=None, status="completed"))

    def wants(agent: str, reason: str | None = None) -> DesiredState:
        return DesiredState(
            state="running", agents={"trader": AgentDesired(state=agent, reason=reason)}
        )

    async def play() -> str:
        runner.desired = wants("paused", "low_balance")
        wanted = await runner._end_when_wanted(lane, "agent", segment, _ny(2026, 12, 23, 16, 0))
        # The top-up lands while the segment is still winding down.
        runner.desired = wants("running")
        return runner._why_ended(lane, "agent", segment, result, wanted)

    assert asyncio.run(play()) == "low_balance"
    assert segment.end.is_set() and segment.reason == "low_balance"


def test_an_offline_run_keeps_its_run_id_in_its_state_folder(tmp_path: Path) -> None:
    first = _run_id(tmp_path / "state")
    assert _run_id(tmp_path / "state") == first
    assert json.loads((tmp_path / "state" / RUN_FILE).read_text()) == {"run_id": first}
    assert _run_id(tmp_path / "other") != first


@pytest.mark.slow
@pytest.mark.timeout(1800)
def test_each_app_keeps_one_trial_key_across_segments_and_a_restart_from_scratch(
    tmp_path: Path,
) -> None:
    config = {
        "start": "2026-12-23T09:00:00-05:00",
        "days": 2,
        "credentials": CREDENTIALS,
        "run_id": "7" * 32,
    }
    summary, _ = _drive(tmp_path, config)
    agent = [item for item in summary["segments"] if item["kind"] == "agent"]
    assert len(agent) >= 2, summary
    keys = (tmp_path / "keys.txt").read_text().split()
    # Every segment's App read the one key, at its first refresh.
    assert len(keys) >= len(agent) and len(set(keys)) == 1, keys
    key = keys[0]
    assert re.fullmatch(r"tk_[0-9a-f]{32}", key)
    # Only the App holds it: never what the model saw, nor an event.
    assert key not in json.dumps(_requests(tmp_path))
    assert key not in json.dumps(_events(tmp_path))
    # The same live run started over with no state and no checkpoint keeps the key.
    _drive(tmp_path, {**config, "days": 1, "state_dir": str(tmp_path / "fresh")})
    assert set((tmp_path / "keys.txt").read_text().split()) == {key}


def test_a_live_run_will_not_start_with_an_unbound_credential(tmp_path: Path) -> None:
    project, env = _workdir(tmp_path)
    config = {"state_dir": str(tmp_path / "state"), "start": "2026-12-23T09:00:00-05:00", "days": 1}
    run = subprocess.run(
        [sys.executable, str(project / "drive.py"), json.dumps(config)],
        cwd=project,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert run.returncode != 0
    assert "trader: BROKER_KEY" in run.stderr, run.stderr[-3000:]


@pytest.mark.slow
@pytest.mark.timeout(1800)
def test_draining_below_the_reserve_pauses_every_agent_and_a_top_up_resumes(
    tmp_path: Path,
) -> None:
    summary, _ = _drive(
        tmp_path,
        {
            "start": "2026-12-23T09:25:00-05:00",
            "days": 1,
            "credentials": CREDENTIALS,
            "busy": 0.1,
            "speed": 900,
            "wallet": {
                "usd": 10.0,
                "changes": [
                    ["2026-12-23T11:00:00-05:00", -9.0],
                    ["2026-12-23T13:00:00-05:00", 20.0],
                ],
            },
        },
        timeout=300,
    )
    segments = summary["segments"]
    kinds = [(item["kind"], item["ended"]) for item in segments]
    # The Agent works until the balance drops below the reserve, is measured while
    # paused, and works again once the account is topped up.
    assert ("agent", "low_balance") in kinds, kinds
    assert ("measure", "segment_end") in kinds, kinds
    after = [
        item
        for item in segments
        if item["kind"] == "agent"
        and datetime.fromisoformat(item["opened"]).astimezone(NY).hour >= 13
    ]
    assert after, kinds
    states = [
        (item["payload"]["state"], item["payload"]["reason"])
        for item in _events(tmp_path)
        if item["kind"] == "status"
    ]
    assert ("paused", "low_balance") in states, states
    told = [
        message["content"]
        for body in _requests(tmp_path)
        for message in body["messages"]
        if message["role"] == "user" and "ran low on credits" in str(message["content"])
    ]
    assert told
    assert summary["unmeasured"] == []


def _tree(pid: int) -> list[int]:
    listing = subprocess.run(
        ["ps", "-A", "-o", "pid=,ppid="], capture_output=True, text=True, check=False
    ).stdout
    children: dict[int, list[int]] = {}
    for line in listing.splitlines():
        parts = line.split()
        if len(parts) == 2:
            children.setdefault(int(parts[1]), []).append(int(parts[0]))
    found, queue = [], [pid]
    while queue:
        item = queue.pop()
        found.append(item)
        queue.extend(children.get(item, ()))
    return found


def _marks_a_step(archive_path: Path) -> bool:
    """Whether a saved checkpoint archive holds a run checkpoint after some step."""
    try:
        with tarfile.open(archive_path, "r:gz") as archive:
            member = archive.extractfile(f"{RUN_FOLDER}/{CHECKPOINTS_FILE}")
            return member is not None and bool(member.read().strip())
    except (OSError, KeyError, tarfile.TarError):
        return False


@pytest.mark.skipif(os.name != "posix", reason="process groups and signals")
@pytest.mark.slow
@pytest.mark.timeout(1800)
def test_a_runner_killed_mid_segment_restarts_from_its_checkpoint(tmp_path: Path) -> None:
    project, env = _workdir(tmp_path)
    first = {
        "state_dir": str(tmp_path / "state"),
        "start": "2026-12-23T10:00:00-05:00",
        "days": 1,
        "credentials": CREDENTIALS,
        "hang": True,
        "speed": 60,
        "checkpoint": 60,
    }
    process = subprocess.Popen(
        [sys.executable, str(project / "drive.py"), json.dumps(first)],
        cwd=project,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        start_new_session=True,
    )
    checkpoint = tmp_path / "state" / "checkpoints" / "trader" / "trade.tar.gz"
    try:
        assert process.stdout is not None
        for line in process.stdout:
            if "HANGING" in line:
                break
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline and not _marks_a_step(checkpoint):
            time.sleep(0.2)
        assert _marks_a_step(checkpoint), "no checkpoint was saved mid-segment"
    finally:
        for pid in reversed(_tree(process.pid)):
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.kill(pid, signal.SIGKILL)
        process.wait(timeout=30)
    before = len(_requests(tmp_path))
    summary, _ = _drive(
        tmp_path,
        {"start": "2026-12-23T10:30:00-05:00", "days": 1, "credentials": CREDENTIALS},
    )
    assert summary["restarted"]
    first_segment = summary["segments"][0]
    assert first_segment["kind"] == "agent" and first_segment["execution_id"] > 0
    resumed = _requests(tmp_path)[before]
    # The restarted Agent carries on from its checkpoint: its context holds the
    # action it took before the runner died, and it is told why it was paused.
    assert any(message["role"] == "tool" for message in resumed["messages"]), resumed
    assert any(
        "the runner restarted" in str(message.get("content"))
        for message in resumed["messages"]
        if message["role"] == "user"
    )


@pytest.mark.slow
@pytest.mark.timeout(1800)
def test_a_rebinding_applies_at_the_next_segment_with_its_fingerprint_only(
    tmp_path: Path,
) -> None:
    replacement = "sk-broker-REPLACED-0042"
    summary, _ = _drive(
        tmp_path,
        {
            "start": "2026-12-23T09:00:00-05:00",
            "days": 2,
            "credentials": CREDENTIALS,
            "owner": [
                {
                    "at": "2026-12-23T18:00:00-05:00",
                    "action": "rebind",
                    "agent": "trader",
                    "credentials": {"BROKER_KEY": replacement},
                }
            ],
        },
    )
    agent = [item for item in summary["segments"] if item["kind"] == "agent"]
    prints = [item["credentials"]["BROKER_KEY"] for item in agent]
    assert prints[0] != prints[-1]
    rebound = [
        item["payload"]["detail"]
        for item in _events(tmp_path)
        if item["kind"] == "status" and "rebound" in str(item["payload"].get("detail"))
    ]
    assert rebound == [f"BROKER_KEY rebound ({prints[-1]})"]
    assert replacement not in json.dumps(_events(tmp_path))
    assert _files_holding(tmp_path / "state", replacement) == []


@pytest.mark.slow
@pytest.mark.timeout(1800)
def test_a_paused_agent_is_measured_and_resumes_when_its_owner_says(tmp_path: Path) -> None:
    summary, _ = _drive(
        tmp_path,
        {
            "start": "2026-12-23T09:25:00-05:00",
            "days": 1,
            "credentials": CREDENTIALS,
            "busy": 0.1,
            "speed": 900,
            "owner": [
                {"at": "2026-12-23T11:00:00-05:00", "action": "pause"},
                {"at": "2026-12-23T13:00:00-05:00", "action": "resume"},
            ],
        },
        timeout=300,
    )
    kinds = [(item["kind"], item["ended"]) for item in summary["segments"]]
    assert ("agent", "by_owner") in kinds and ("measure", "segment_end") in kinds, kinds
    states = [
        (item["payload"]["state"], item["payload"]["reason"])
        for item in _events(tmp_path)
        if item["kind"] == "status"
    ]
    assert ("paused", "by_owner") in states, states
    told = [
        message["content"]
        for body in _requests(tmp_path)
        for message in body["messages"]
        if message["role"] == "user" and "paused by the run's owner" in str(message["content"])
    ]
    assert told
