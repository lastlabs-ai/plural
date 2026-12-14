"""The live-trading example: an alpaca App with a fake and a paper broker, offline.

Nothing here reaches the network. The fake broker is a seeded simulation, and the
paper broker talks to an ``httpx.MockTransport`` that plays Alpaca's paper API.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import threading
from collections.abc import Iterator
from datetime import date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import httpx
import pytest

from plural.environments.env import Environment
from plural.project import Project
from plural.project.resources import ResourceRef, Workspace
from plural.verifiers import CodeVerifier, Episode

ROOT = Path(__file__).resolve().parents[2]
EXAMPLE = ROOT / "examples" / "live-trading"
CLI = Path(sys.executable).with_name("plural")
sys.path.insert(0, str(EXAMPLE / "environments" / "alpaca"))

import alpaca_broker as brokers  # noqa: E402

KEY_ID = "PKTESTKEYID0000"
SECRET = "s3cr3t-Secret-Key-Value-9f8e7d"


@pytest.fixture
def workspace(tmp_path: Path) -> Workspace:
    root = tmp_path / "live-trading"
    shutil.copytree(EXAMPLE, root, ignore=shutil.ignore_patterns(".plural", "__pycache__"))
    return Workspace(Project.at(root))


def _start(
    workspace: Workspace, task_name: str, *, seed: int = 7, transport: Any = None
) -> Environment:
    task = workspace.load(ResourceRef("task", task_name)).value
    environment = workspace.load(ResourceRef("environment", "alpaca")).value
    if transport is not None:
        for app in environment.apps:
            app._transport = transport
    environment.reset(initial_state=task.initial_state, seed=seed, verifiers=list(task.verifiers))
    return environment


def _do(environment: Environment, action: str, **arguments: Any) -> str:
    host = environment._host
    assert host is not None
    envelope = host.step(action, arguments)
    return str((envelope["observation"] or {}).get("text") or envelope["info"].get("error"))


# The fake broker.


def _fake(seed: int) -> brokers.FakeBroker:
    return brokers.FakeBroker(brokers.SimBook(cash=100_000.0), seed=seed, start=date(2026, 1, 5))


def test_the_fake_broker_gives_the_same_market_for_the_same_seed() -> None:
    first, again, other = _fake(7), _fake(7), _fake(8)
    for broker in (first, again, other):
        broker.advance(500)
    for symbol in brokers.SIM_STOCKS:
        assert first.bars(symbol, "1Hour", 40) == again.bars(symbol, "1Hour", 40)
        assert first.quote(symbol) == again.quote(symbol)
        assert first.bars(symbol, "1Day", 30) != other.bars(symbol, "1Day", 30)
    # A price doesn't depend on which stocks were asked for first.
    late = _fake(7)
    late.advance(500)
    assert late.price("INDX") == first.price("INDX")


def test_the_fake_broker_keeps_market_days_and_history() -> None:
    broker = _fake(3)
    assert broker.clock().now == "2026-01-05 09:30 ET"
    days = broker.bars("ACME", "1Day", 61)
    # Sixty days of history before the first, weekdays only, then today so far.
    assert len(days) == 61 and days[-1].at.startswith("2026-01-05")
    assert all(date.fromisoformat(bar.at[:10]).weekday() < 5 for bar in days)
    broker.advance(390 * 2 + 15)
    assert broker.clock().now == "2026-01-07 09:45 ET"
    hours = broker.bars("ACME", "1Hour", 7)
    assert [bar.at[11:16] for bar in hours] == [
        "10:30",
        "11:30",
        "12:30",
        "13:30",
        "14:30",
        "15:30",
        "09:30",
    ]
    assert all(bar.low <= min(bar.open, bar.close) <= bar.high for bar in hours)


def test_the_fake_broker_fills_limit_orders_later_and_expires_them_at_the_close() -> None:
    broker = _fake(7)
    price = broker.price("CRWN")
    low = broker.submit("CRWN", "buy", 10, "limit", round(price * 0.5, 2))
    near = broker.submit("CRWN", "buy", 10, "limit", round(price * 1.001, 2))
    assert near.status == "filled" and low.status == "open"
    events = broker.advance(390)
    assert f"Order {low.id} expired at the close." in events
    assert broker.account().positions[0].qty == 10
    assert broker.book.cash == pytest.approx(100_000 - 10 * near.filled_avg_price)


# Guardrails.


def _account(cash: float, held: dict[str, float], price: float) -> brokers.Account:
    positions = tuple(
        brokers.Position(symbol, qty, price, qty * price, 0.0) for symbol, qty in held.items()
    )
    equity = cash + sum(item.market_value for item in positions)
    return brokers.Account(cash=cash, equity=equity, positions=positions, as_of="now")


def _check(app_module: Any, **overrides: Any) -> str | None:
    arguments: dict[str, Any] = {
        "symbol": "ACME",
        "side": "buy",
        "qty": 10,
        "price": 100.0,
        "account": _account(10_000, {}, 100.0),
        "open_orders": (),
        "max_position_pct": 0.25,
        "max_position_usd": None,
        "allow_short": False,
        **overrides,
    }
    result: str | None = app_module["check_order"](**arguments)
    return result


@pytest.fixture
def app_module(workspace: Workspace) -> Any:
    environment = workspace.load(ResourceRef("environment", "alpaca")).value
    return type(environment.apps[0]).place_order.__globals__["check_order"].__globals__


def test_guardrails_refuse_margin_shorts_and_oversized_positions(app_module: Any) -> None:
    assert _check(app_module) is None
    assert "no margin" in str(_check(app_module, qty=101))
    pending = brokers.Order("o1", "BOLT", "buy", 50, "limit", 100.0, "new")
    # Cash set aside for an open buy can't pay for another.
    assert "no margin" in str(_check(app_module, qty=60, open_orders=(pending,)))
    assert "no short selling" in str(_check(app_module, side="sell", qty=1))
    held = _account(5_000, {"ACME": 20}, 100.0)
    assert _check(app_module, side="sell", qty=20, account=held) is None
    assert "no short selling" in str(_check(app_module, side="sell", qty=21, account=held))
    assert _check(app_module, side="sell", qty=21, account=held, allow_short=True) is None
    # 25% of $10,000 is $2,500: 25 shares at $100, not 26.
    assert _check(app_module, qty=25) is None
    refusal = str(_check(app_module, qty=26))
    assert "position limit" in refusal and "$2,500.00" in refusal
    assert "$1,000.00" in str(_check(app_module, qty=11, max_position_usd=1_000))
    # Selling down a position over the limit is always allowed.
    over = _account(0, {"ACME": 90}, 100.0)
    assert _check(app_module, side="sell", qty=10, account=over) is None


def test_a_refused_order_is_an_observation_and_reaches_no_broker(workspace: Workspace) -> None:
    environment = _start(workspace, "make-money-sim")
    try:
        before = environment._host.apps["alpaca"].state.model_dump()  # type: ignore[union-attr]
        for arguments in (
            {"symbol": "ACME", "side": "buy", "qty": 900},
            {"symbol": "BOLT", "side": "sell", "qty": 5},
            {"symbol": "INDX", "side": "buy", "qty": 63},
        ):
            assert _do(environment, "place_order", **arguments).startswith("Refused:")
        after = environment._host.apps["alpaca"].state  # type: ignore[union-attr]
        assert after.book == before["book"] and after.book["orders"] == []
        # A ticker this market doesn't have is the action's error; the episode goes on.
        assert "No stock ZZZZ" in _do(environment, "quote", symbol="ZZZZ")
        assert _do(environment, "place_order", symbol="ACME", side="buy", qty=10).startswith(
            "Placed."
        )
    finally:
        environment.close()


# refresh() and the Verifier.


def test_refresh_reads_the_account_into_state_and_the_verifier_measures_it(
    workspace: Workspace,
) -> None:
    environment = _start(workspace, "make-money-sim")
    host = environment._host
    assert host is not None
    try:
        app = host.apps["alpaca"]
        assert (app.state.equity, app.state.cash) == (100_000.0, 100_000.0)
        _do(environment, "place_order", symbol="BOLT", side="buy", qty=200)
        _do(environment, "wait", minutes=390)
        # The book moved on; State holds what the last read found, until refresh reads again.
        app.state.equity = 0.0
        host._measure_wall(host._wall_hooks())
        points = host.report()["metrics"]
        assert points[0]["values"]["portfolio_usd"] == 100_000.0
        assert points[-1]["values"]["portfolio_usd"] == app.state.equity != 0.0
        assert points[-1]["source"] == "environment" and "at" in points[-1]
        assert set(app.state.positions) == {"BOLT"} and app.state.cash < 100_000
        episode = Episode(
            apps={"alpaca": {"initial": host.initial["alpaca"], "final": host._snapshot(app)}}
        )
    finally:
        environment.close()
    verifier = workspace.load(ResourceRef("verifier", "portfolio")).value
    assert isinstance(verifier, CodeVerifier)
    output = verifier.invoke(episode)
    expected = round((app.state.equity - 100_000) / 100_000 * 100, 3)
    assert output.checks["return_pct"] == expected
    spec = {item.name: item for item in verifier.checks}["portfolio_usd"]
    assert (spec.over_time, spec.unit, verifier.measure_every.wall_seconds) == (  # type: ignore[union-attr]
        "final",
        "USD",
        60.0,
    )


def test_the_sim_episode_ends_after_its_market_days(workspace: Workspace) -> None:
    environment = _start(workspace, "bollinger-rsi-sim")
    host = environment._host
    assert host is not None
    try:
        for _ in range(4):
            assert not host.step("wait", {"minutes": 390}).get("terminated")
        last = host.step("wait", {"minutes": 390})
        assert last.get("terminated")
        assert "last market day" in last["observation"]["text"]
    finally:
        environment.close()


# The paper broker, against a stand-in for Alpaca's paper API.


class FakeAlpaca:
    """Answers Alpaca's paper REST API, and records every request it gets."""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.orders: list[dict[str, Any]] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path = request.url.path
        if path == "/v2/account":
            return httpx.Response(200, json={"cash": "20000", "equity": "25000"})
        if path == "/v2/positions":
            return httpx.Response(
                200,
                json=[
                    {
                        "symbol": "SPY",
                        "qty": "10",
                        "avg_entry_price": "480",
                        "market_value": "5000",
                        "unrealized_pl": "200",
                    }
                ],
            )
        if path == "/v2/orders" and request.method == "GET":
            return httpx.Response(200, json=self.orders)
        if path == "/v2/orders" and request.method == "POST":
            body = json.loads(request.content)
            order = {**body, "id": "a1b2", "status": "accepted", "filled_qty": "0"}
            self.orders.append(order)
            return httpx.Response(200, json=order)
        if path.endswith("/quotes/latest"):
            return httpx.Response(200, json={"quote": {"bp": 99.9, "ap": 100.1, "t": "t"}})
        if path == "/v2/clock":
            # An error that echoes the key: the App must never pass it on.
            return httpx.Response(403, json={"message": f"key {KEY_ID}:{SECRET} is not allowed"})
        return httpx.Response(404, json={"message": "not found"})


@pytest.fixture
def alpaca(monkeypatch: pytest.MonkeyPatch) -> FakeAlpaca:
    monkeypatch.setenv("ALPACA_KEY", f"{KEY_ID}:{SECRET}")
    return FakeAlpaca()


def test_the_paper_broker_sends_the_key_in_headers_to_the_paper_endpoint_only(
    workspace: Workspace, alpaca: FakeAlpaca
) -> None:
    environment = _start(workspace, "make-money", transport=httpx.MockTransport(alpaca))
    try:
        state = environment._host.apps["alpaca"].state  # type: ignore[union-attr]
        assert (state.equity, state.cash, set(state.positions)) == (25_000.0, 20_000.0, {"SPY"})
        placed = _do(environment, "place_order", symbol="aapl", side="buy", qty=10)
        assert placed.startswith("Placed.") and "a1b2" in placed
        # 25% of $25,000 is $6,250: 60 more shares at $100.10 fit alone, but not on top
        # of the 10 still waiting to fill.
        assert _do(environment, "place_order", symbol="AAPL", side="buy", qty=60).startswith(
            "Refused: position limit"
        )
    finally:
        environment.close()
    assert alpaca.orders == [
        {
            "symbol": "AAPL",
            "qty": "10",
            "side": "buy",
            "type": "market",
            "time_in_force": "day",
            "id": "a1b2",
            "status": "accepted",
            "filled_qty": "0",
        }
    ]
    hosts = {request.url.host for request in alpaca.requests}
    assert hosts == {"paper-api.alpaca.markets", "data.alpaca.markets"}
    for request in alpaca.requests:
        assert request.url.scheme == "https"
        assert request.headers["APCA-API-KEY-ID"] == KEY_ID
        assert request.headers["APCA-API-SECRET-KEY"] == SECRET
        assert SECRET not in str(request.url) and SECRET not in request.content.decode()


@pytest.mark.parametrize(
    "url",
    [
        "https://api.alpaca.markets",
        "http://paper-api.alpaca.markets",
        "https://paper-api.alpaca.markets.evil.example",
        "https://user@paper-api.alpaca.markets",
        "https://paper-api.alpaca.markets:8443",
        "https://paper-api.alpaca.markets/v2",
    ],
)
def test_the_paper_broker_refuses_any_url_but_the_paper_endpoint(url: str) -> None:
    with pytest.raises(ValueError, match="only trades on Alpaca's paper endpoint"):
        brokers.PaperBroker(f"{KEY_ID}:{SECRET}", base_url=url)
    with pytest.raises(ValueError, match="only trades on Alpaca's paper endpoint"):
        brokers.PaperBroker(f"{KEY_ID}:{SECRET}", data_url=url)
    brokers.check_paper("https://paper-api.alpaca.markets/")


def test_the_credential_never_appears_in_what_the_app_returns_or_records(
    workspace: Workspace, alpaca: FakeAlpaca
) -> None:
    environment = _start(workspace, "make-money", transport=httpx.MockTransport(alpaca))
    host = environment._host
    assert host is not None
    seen: list[str] = []
    try:
        for action, arguments in (
            ("market_clock", {}),
            ("account", {}),
            ("positions", {}),
            ("quote", {"symbol": "SPY"}),
            ("place_order", {"symbol": "SPY", "side": "buy", "qty": 1}),
        ):
            seen.append(json.dumps(host.step(action, arguments), default=str))
        assert "Alpaca refused GET /v2/clock (403)" in seen[0]
        broker = host.apps["alpaca"]._broker
        seen += [repr(broker), json.dumps(host.report(), default=str)]
        seen.append(json.dumps(host.apps["alpaca"].snapshot(), default=str))
    finally:
        environment.close()
    for text in seen:
        assert SECRET not in text and KEY_ID not in text
    with pytest.raises(brokers.BrokerError) as refused:
        brokers.parse_credential(SECRET)
    assert SECRET not in str(refused.value)


def test_paper_without_a_credential_is_refused_before_any_request(
    workspace: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("ALPACA_KEY", raising=False)
    calls: list[httpx.Request] = []
    transport = httpx.MockTransport(lambda request: calls.append(request) or httpx.Response(500))
    with pytest.raises(Exception, match="needs the ALPACA_KEY credential"):
        _start(workspace, "make-money", transport=transport)
    assert calls == []


def test_a_paper_account_is_never_restored(workspace: Workspace, alpaca: FakeAlpaca) -> None:
    environment = _start(workspace, "make-money", transport=httpx.MockTransport(alpaca))
    try:
        app = environment._host.apps["alpaca"]  # type: ignore[union-attr]
        ok, reason = app.restore_status()
        assert not ok and "refreshed from the broker" in str(reason)
        with pytest.raises(ValueError, match="never put back"):
            app.restore(app.snapshot())
    finally:
        environment.close()


# The project.


def test_the_project_validates_and_the_arenas_are_live(workspace: Workspace) -> None:
    result = subprocess.run(
        [str(CLI), "validate", "--no-probes"],
        cwd=workspace.project.root,
        text=True,
        capture_output=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    for name, task in (("arena", "make-money"), ("arena-bands", "bollinger-rsi")):
        benchmark = workspace.load(ResourceRef("benchmark", name)).value
        live = benchmark.live
        assert live is not None and benchmark.primary_metric == "portfolio_usd"
        assert [item.name for item in benchmark.tasks] == [task]
        assert live.roster == ("claude-native", "gpt-native")
        assert live.schedule is not None and live.schedule.hours == "09:30-16:00"
        assert live.schedule.days == ("mon", "tue", "wed", "thu", "fri")
        assert live.segment == "day" and live.public_delay_minutes == 15
        assert live.budgets.daily_usd_per_agent == 5
    assert workspace.load(ResourceRef("benchmark", "arena-sim")).value.live is None


def test_no_project_file_holds_a_credential_value() -> None:
    for path in EXAMPLE.rglob("*"):
        if path.is_file() and "__pycache__" not in path.parts:
            text = path.read_text(encoding="utf-8")
            # Alpaca's paper key ids start PK; nothing in the project looks like one.
            assert "APCA-API-SECRET-KEY:" not in text
            assert not any(
                word.startswith("PK") and len(word) >= 16 and word.isalnum()
                for word in text.split()
            ), path


# An offline Job, end to end, with a scripted model.

SCRIPT: list[tuple[str, dict[str, Any]]] = [
    ("account", {}),
    ("bars", {"symbol": "INDX", "timeframe": "1Day", "limit": 20}),
    ("place_order", {"symbol": "INDX", "side": "buy", "qty": 50}),
    ("place_order", {"symbol": "BOLT", "side": "sell", "qty": 5}),
    *[("wait", {"minutes": 390})] * 5,
]


class _Trader(BaseHTTPRequestHandler):
    """An OpenAI-compatible model that plays SCRIPT, one action per reply."""

    def do_POST(self) -> None:
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        played = sum(message["role"] == "tool" for message in body["messages"])
        message: dict[str, Any] = {"role": "assistant", "content": "Done for the week."}
        if played < len(SCRIPT):
            name, arguments = SCRIPT[played]
            message = {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {
                        "id": f"call_{played}",
                        "type": "function",
                        "function": {"name": name, "arguments": json.dumps(arguments)},
                    }
                ],
            }
        payload = json.dumps(
            {
                "choices": [{"message": message}],
                "usage": {"prompt_tokens": 9, "completion_tokens": 3},
            }
        ).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *_args: object) -> None:
        return


@pytest.fixture
def trader_model() -> Iterator[str]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Trader)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}/v1"
    finally:
        server.shutdown()


@pytest.mark.slow
def test_an_offline_job_trades_the_simulated_market_end_to_end(
    workspace: Workspace, trader_model: str, tmp_path: Path
) -> None:
    root = workspace.project.root
    agent = root / "agents" / "scripted"
    agent.mkdir()
    (agent / "agent.yaml").write_text(
        "name: scripted\nversion: 1.0.0\nmodel: test/trader\ninstructions: Trade.\n"
        f"endpoint: {trader_model}\nendpoint_key: TRADER_MODEL_KEY\n",
        encoding="utf-8",
    )
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("PLURAL_", "OPENAI_", "ANTHROPIC_", "ALPACA_"))
    }
    env.update(PLURAL_CONFIG_HOME=str(tmp_path / "config"), TRADER_MODEL_KEY="unused")
    result = subprocess.run(
        [str(CLI), "run", "--task", "make-money-sim", "-a", "scripted", "--yes", "--json"],
        cwd=root,
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    job = json.loads(result.stdout)
    assert job["status"] == "succeeded"
    (trial,) = job["trials"]
    (artifacts,) = (root / ".plural" / "jobs").glob("*/trials/*/executions/0/artifacts")
    state = json.loads((artifacts / "state.json").read_text(encoding="utf-8"))
    assert set(state["positions"]) == {"INDX"} and state["positions"]["INDX"]["qty"] == 50
    # The episode ended at the fifth day's close.
    assert state["book"]["minute"] == 5 * 390 - 1 and state["as_of"] == "2026-01-09 15:59 ET"
    assert [order["symbol"] for order in state["book"]["orders"]] == ["INDX"]
    steps = (artifacts / "episode.jsonl").read_text(encoding="utf-8")
    assert "Refused: no short selling" in steps
    assert trial["metrics"]["portfolio_usd"] == 100_000.0
    assert trial["metrics"]["return_pct"] == round((state["equity"] - 100_000) / 1_000, 3)
