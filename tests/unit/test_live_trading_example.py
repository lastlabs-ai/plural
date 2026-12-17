"""The live-trading example: an alpaca App with a fake and a paper broker, offline.

Nothing here reaches the network. The fake broker is a seeded simulation, and the
paper broker talks to an ``httpx.MockTransport`` that plays Alpaca's paper API.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import threading
from collections.abc import Iterator
from dataclasses import asdict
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
    workspace: Workspace,
    task_name: str,
    *,
    seed: int = 7,
    transport: Any = None,
    allocation: float | None = None,
    state: dict[str, Any] | None = None,
    trial_key: str | None = None,
) -> Environment:
    task = workspace.load(ResourceRef("task", task_name)).value
    # A workspace keeps what it loaded; each Trial needs an Environment of its own.
    fresh = Workspace(Project.at(workspace.project.root))
    environment = fresh.load(ResourceRef("environment", "alpaca")).value
    for app in environment.apps:
        # Shared simulated accounts live in the test's own folder, never the system's.
        app.sim_dir = str(workspace.project.root / ".sim")
        app._transport = transport
        if trial_key is not None:
            app.trial_key = trial_key
        if allocation is not None:
            app.allocation_usd = allocation
    initial = {"alpaca": {**task.initial_state["alpaca"], **(state or {})}}
    environment.reset(initial_state=initial, seed=seed, verifiers=list(task.verifiers))
    return environment


def _do(environment: Environment, action: str, **arguments: Any) -> str:
    host = environment._host
    assert host is not None
    envelope = host.step(action, arguments)
    return str((envelope["observation"] or {}).get("text") or envelope["info"].get("error"))


# The fake broker.


def _fake(seed: int, store: Any = None, owner: str | None = None) -> brokers.FakeBroker:
    book = store or brokers.StateBook(asdict(brokers.SimBook(cash=100_000.0)))
    return brokers.FakeBroker(book, seed=seed, start=date(2026, 1, 5), owner=owner)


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
    assert f"Order {low.id} expired at the close: buy 10 CRWN." in events
    assert broker.account().positions[0].qty == 10
    assert broker.store.book["cash"] == pytest.approx(100_000 - 10 * near.filled_avg_price)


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
    assert output.checks == {"traded": True}
    assert "1 of the Agent's orders filled" in output.evidence
    specs = {item.name: item for item in verifier.checks}
    spec = specs["portfolio_usd"]
    assert (spec.over_time, spec.unit, verifier.measure_every.wall_seconds) == (  # type: ignore[union-attr]
        "final",
        "USD",
        60.0,
    )
    assert specs["traded"].gate and specs["traded"].over_time is None


def test_doing_nothing_never_passes_the_traded_gate(workspace: Workspace) -> None:
    # A do-nothing Agent ranks on its unchanged value, but fails the gate, and so do
    # orders that never fill.
    verifier = workspace.load(ResourceRef("verifier", "portfolio")).value
    assert isinstance(verifier, CodeVerifier)
    for task in ("make-money-sim", "make-money-shared-sim"):
        environment = _start(workspace, task)
        host = environment._host
        assert host is not None
        try:
            _do(
                environment,
                "place_order",
                symbol="ACME",
                side="buy",
                qty=1,
                type="limit",
                limit_price=1.0,
            )
            _do(environment, "wait", minutes=60)
            app = host.apps["alpaca"]
            episode = Episode(
                apps={"alpaca": {"initial": host.initial["alpaca"], "final": host._snapshot(app)}}
            )
        finally:
            environment.close()
        assert verifier.invoke(episode).checks == {"traded": False}, task


def test_the_sim_episode_ends_after_its_market_days(workspace: Workspace) -> None:
    environment = _start(workspace, "bollinger-rsi-shared-sim")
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


# One account, shared.


def _app(environment: Environment) -> Any:
    host = environment._host
    assert host is not None
    return host.apps["alpaca"]


def _fills(path: Path, prefix: str) -> list[dict[str, Any]]:
    book = json.loads(path.read_text(encoding="utf-8"))
    return [
        order
        for order in book["orders"]
        if order["client_order_id"].startswith(prefix) and order["filled_qty"]
    ]


def test_two_agents_trade_one_stock_in_a_shared_account_and_each_keeps_its_own_value(
    workspace: Workspace,
) -> None:
    first = _start(workspace, "make-money-shared-sim")
    second = _start(workspace, "bollinger-rsi-shared-sim")
    try:
        a, b = _app(first), _app(second)
        assert a.state.ledger_id != b.state.ledger_id
        assert (a.state.equity, b.state.equity) == (10_000.0, 10_000.0)
        assert "It started with $10,000.00" in _do(first, "account")
        for environment, side, qty in ((first, "buy", 10), (second, "buy", 15), (first, "sell", 4)):
            placed = _do(environment, "place_order", symbol="ACME", side=side, qty=qty)
            assert placed.startswith("Placed."), placed
        _do(first, "wait", minutes=30)
        _do(second, "wait", minutes=90)
        path = workspace.project.root / ".sim" / "plural-live-trading" / "arena-shared-sim.json"
        book = json.loads(path.read_text(encoding="utf-8"))
        # The broker holds all of it; each ledger holds only what its own orders filled.
        assert book["holdings"]["ACME"]["qty"] == 21
        assert {name: item.qty for name, item in a.state.positions.items()} == {"ACME": 6}
        assert {name: item.qty for name, item in b.state.positions.items()} == {"ACME": 15}
        for app in (a, b):
            mine = _fills(path, app.state.ledger_id)
            spent = sum(
                (1 if order["side"] == "buy" else -1)
                * order["filled_qty"]
                * order["filled_avg_price"]
                for order in mine
            )
            held = app.state.positions["ACME"].qty
            price = app._broker.price("ACME")
            assert app.state.cash == pytest.approx(10_000 - spent, abs=0.01)
            assert app.state.equity == pytest.approx(10_000 - spent + held * price, abs=0.02)
        # The two Trials are at different times, so they value ACME at different prices.
        assert a.state.as_of != b.state.as_of
    finally:
        first.close()
        second.close()


def test_an_agent_sees_and_cancels_only_its_own_orders(workspace: Workspace) -> None:
    first = _start(workspace, "make-money-shared-sim")
    second = _start(workspace, "make-money-shared-sim")
    try:
        mine = _do(
            first, "place_order", symbol="BOLT", side="buy", qty=5, type="limit", limit_price=1.0
        )
        theirs = _do(second, "place_order", symbol="CRWN", side="buy", qty=2)
        their_id = theirs.split()[2].rstrip(":")
        listed = _do(first, "list_orders", status="all")
        assert "BOLT" in listed and "CRWN" not in listed and their_id not in listed
        assert _do(first, "positions") == "You hold no positions."
        assert _do(second, "list_orders") == "No open orders."
        refused = _do(second, "cancel_order", order_id=mine.split()[2].rstrip(":"))
        assert refused.startswith("Refused: you have no open order")
        assert "BOLT" in _do(first, "list_orders")
        assert _do(first, "cancel_order", order_id=mine.split()[2].rstrip(":")).startswith(
            "Canceled."
        )
    finally:
        first.close()
        second.close()


def test_a_shared_ledger_spends_only_its_own_cash_and_never_shorts(
    workspace: Workspace,
) -> None:
    other = _start(workspace, "make-money-shared-sim")
    # Even a Task that allows short selling can't, in a shared account.
    environment = _start(workspace, "make-money-shared-sim", state={"allow_short": True})
    try:
        assert _do(other, "place_order", symbol="DYNA", side="buy", qty=20).startswith("Placed.")
        # The account holds DYNA and has about $1,000,000 in cash; this ledger has neither.
        refusal = _do(environment, "place_order", symbol="DYNA", side="sell", qty=1)
        assert refusal.startswith("Refused: no short selling. You hold 0 DYNA")
        refusal = _do(environment, "place_order", symbol="INDX", side="buy", qty=27)
        assert refusal.startswith("Refused: no margin") and "$10,000.00 in cash" in refusal
        assert _app(environment).state.allow_short is False
        assert _app(environment).state.fills == 0
    finally:
        other.close()
        environment.close()


def test_a_wash_trade_is_refused_with_a_plain_observation(workspace: Workspace) -> None:
    seller = _start(workspace, "make-money-shared-sim")
    buyer = _start(workspace, "make-money-shared-sim")
    try:
        _do(seller, "place_order", symbol="ACME", side="buy", qty=10)
        price = _app(seller)._broker.price("ACME")
        resting = round(price * 1.05, 2)
        assert _do(
            seller,
            "place_order",
            symbol="ACME",
            side="sell",
            qty=10,
            type="limit",
            limit_price=resting,
        ).startswith("Placed.")
        refusal = _do(buyer, "place_order", symbol="ACME", side="buy", qty=5)
        assert refusal.startswith("Refused by the broker: potential wash trade.")
        assert "open sell order for ACME" in refusal and "another Agent's" in refusal
        crossing = _do(
            buyer,
            "place_order",
            symbol="ACME",
            side="buy",
            qty=5,
            type="limit",
            limit_price=resting,
        )
        assert "potential wash trade" in crossing
        # A limit that can't reach the other order goes through.
        assert _do(
            buyer,
            "place_order",
            symbol="ACME",
            side="buy",
            qty=5,
            type="limit",
            limit_price=round(price * 0.95, 2),
        ).startswith("Placed.")
        assert _app(buyer).state.positions == {} and _app(buyer).state.equity == 10_000.0
    finally:
        seller.close()
        buyer.close()


def test_a_large_limit_order_fills_in_parts_and_a_cancel_keeps_what_filled(
    workspace: Workspace,
) -> None:
    other = _start(workspace, "make-money-shared-sim")
    environment = _start(workspace, "make-money-shared-sim", allocation=200_000)
    try:
        app = _app(environment)
        broker = app._broker
        price = broker.price("BOLT")
        limit = round(price * 1.02, 2)
        placed = _do(
            environment,
            "place_order",
            symbol="BOLT",
            side="buy",
            qty=1_000,
            type="limit",
            limit_price=limit,
        )
        assert "partially filled" in placed, placed
        first = app.state.positions["BOLT"].qty
        assert 0 < first < 1_000
        # The rest stays set aside: the ledger can't spend it on another buy.
        free = app.state.cash - (1_000 - first) * limit
        refusal = _do(
            environment,
            "place_order",
            symbol="ACME",
            side="buy",
            qty=int(free // broker.price("ACME")) + 2,
        )
        assert refusal.startswith("Refused: no margin"), refusal
        events = _do(environment, "wait", minutes=1)
        assert "partly filled" in events or "filled:" in events
        order_id = placed.split()[2].rstrip(":")
        filled = app.state.positions["BOLT"].qty
        if filled < 1_000:
            assert _do(environment, "cancel_order", order_id=order_id).startswith("Canceled.")
        (order,) = (row for row in app._broker.history(app.state.ledger_id) if row.id == order_id)
        assert order.filled_qty == filled == app.state.positions["BOLT"].qty
        assert app.state.cash == pytest.approx(
            200_000 - order.filled_qty * order.filled_avg_price, abs=0.01
        )
        # Nothing the other ledger did, and nothing still unfilled, counts.
        assert _app(other).state.equity == 10_000.0
        assert _app(other).state.positions == {}
    finally:
        other.close()
        environment.close()


def test_a_ledger_counts_partial_and_canceled_fills_and_only_its_own() -> None:
    orders = [
        brokers.Order("1", "ACME", "buy", 100, "limit", 10.0, "canceled", 40, 10.0, "t1", "pl-a-1"),
        brokers.Order(
            "2", "ACME", "sell", 30, "limit", 12.0, "partially_filled", 10, 12.0, "t2", "pl-a-2"
        ),
        brokers.Order("3", "BOLT", "buy", 5, "market", None, "rejected", 0, None, "t3", "pl-a-3"),
    ]
    ledger = brokers.ledger_account(orders, allocation=1_000.0, prices={"ACME": 11.0}, as_of="now")
    # 40 bought at $10, 10 sold at $12: 30 left, at an average cost of $10.
    assert ledger.cash == 1_000 - 400 + 120
    (position,) = ledger.positions
    assert (position.qty, position.avg_entry_price, position.market_value) == (30, 10.0, 330.0)
    assert ledger.equity == 720 + 330
    with pytest.raises(brokers.BrokerError, match="No price for ACME"):
        brokers.ledger_account(orders, allocation=1_000.0, prices={}, as_of="now")


_WORKER = """
import sys
from datetime import date
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import alpaca_broker as brokers
book = brokers.SharedBook(Path(sys.argv[2]), cash=1_000_000.0)
owner = sys.argv[3]
broker = brokers.FakeBroker(book, seed=1, start=date(2026, 1, 5), owner=owner)
for index in range(40):
    broker.submit("INDX", "buy", 1, "market", None, f"{owner}-{index}")
"""


def test_a_shared_simulated_account_takes_every_order_from_several_processes(
    tmp_path: Path,
) -> None:
    path = tmp_path / "accounts" / "one.json"
    folder = str(EXAMPLE / "environments" / "alpaca")
    workers = [
        subprocess.Popen([sys.executable, "-c", _WORKER, folder, str(path), f"pl-{name}"])
        for name in ("a", "b", "c")
    ]
    assert [worker.wait(timeout=120) for worker in workers] == [0, 0, 0]
    book = json.loads(path.read_text(encoding="utf-8"))
    # No order was lost to a race: each process's 40 are there, and the books agree.
    assert book["next_id"] == 121 and len(book["orders"]) == 120
    assert book["holdings"]["INDX"]["qty"] == 120
    for name in ("a", "b", "c"):
        broker = brokers.FakeBroker(
            brokers.SharedBook(path, cash=0.0), seed=1, start=date(2026, 1, 5)
        )
        mine = broker.history(f"pl-{name}")
        assert len(mine) == 40 and all(order.status == "filled" for order in mine)
    spent = sum(order["filled_avg_price"] for order in book["orders"])
    assert book["cash"] == pytest.approx(1_000_000 - spent, abs=0.01)


def test_a_finished_trial_leaves_no_open_orders_in_a_shared_account(
    workspace: Workspace,
) -> None:
    environment = _start(workspace, "make-money-shared-sim")
    _do(environment, "place_order", symbol="CRWN", side="buy", qty=1, type="limit", limit_price=1.0)
    ledger = _app(environment).state.ledger_id
    environment.close()
    path = workspace.project.root / ".sim" / "plural-live-trading" / "arena-shared-sim.json"
    book = json.loads(path.read_text(encoding="utf-8"))
    (order,) = (row for row in book["orders"] if row["client_order_id"].startswith(ledger))
    assert order["status"] == "expired"


# The paper broker, against a stand-in for Alpaca's paper API.


class FakeAlpaca:
    """Answers Alpaca's paper REST API, and records every request it gets."""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.orders: list[dict[str, Any]] = []
        self.refuse_as_wash_trade = False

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
            params = request.url.params
            rows = sorted(self.orders, key=lambda row: str(row.get("submitted_at", "")))
            if params.get("after"):
                rows = [row for row in rows if str(row.get("submitted_at")) > params["after"]]
            if params.get("direction") != "asc":
                rows.reverse()
            return httpx.Response(200, json=rows[: int(params.get("limit", 50))])
        if path == "/v2/orders" and request.method == "POST":
            if self.refuse_as_wash_trade:
                return httpx.Response(
                    403,
                    json={
                        "code": 40310000,
                        "message": "potential wash trade detected. use complex orders",
                    },
                )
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
    (sent,) = alpaca.orders
    tag = sent.pop("client_order_id")
    assert tag.startswith(f"{state.ledger_id}-") and state.ledger_id.startswith("pl-")
    assert sent == {
        "symbol": "AAPL",
        "qty": "10",
        "side": "buy",
        "type": "market",
        "time_in_force": "day",
        "id": "a1b2",
        "status": "accepted",
        "filled_qty": "0",
    }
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


def _alpaca_order(
    tag: str, symbol: str, side: str, qty: int, filled: int, price: float, status: str, at: str
) -> dict[str, Any]:
    return {
        "id": f"id-{tag}",
        "client_order_id": tag,
        "symbol": symbol,
        "side": side,
        "qty": str(qty),
        "type": "limit",
        "limit_price": str(price),
        "status": status,
        "filled_qty": str(filled),
        "filled_avg_price": str(price) if filled else None,
        "submitted_at": at,
    }


def _ledger_orders(ledger: str) -> list[dict[str, Any]]:
    at = "2026-12-15T14:3{}:00.123456789Z"
    return [
        _alpaca_order("pl-someoneelse-0", "SPY", "buy", 3, 3, 460.0, "filled", at.format(0)),
        _alpaca_order(f"{ledger}-1", "SPY", "buy", 4, 4, 480.0, "filled", at.format(1)),
        _alpaca_order("pl-someoneelse-1", "SPY", "buy", 6, 6, 470.0, "filled", at.format(2)),
        _alpaca_order(f"{ledger}-2", "AAPL", "buy", 10, 2, 99.0, "canceled", at.format(3)),
        _alpaca_order(f"{ledger}-3", "SPY", "sell", 2, 0, 600.0, "new", at.format(4)),
    ]


def test_a_shared_paper_ledger_is_valued_from_its_own_fills_only(
    workspace: Workspace, alpaca: FakeAlpaca, monkeypatch: pytest.MonkeyPatch
) -> None:
    environment = _start(workspace, "make-money-shared", transport=httpx.MockTransport(alpaca))
    try:
        app = _app(environment)
        ledger = app.state.ledger_id
        # The account's $25,000 and its 10 SPY belong to the whole account, not this ledger.
        assert (app.state.equity, app.state.cash, app.state.positions) == (10_000.0, 10_000.0, {})
        alpaca.orders = _ledger_orders(ledger)
        # Small pages, so the ledger has to read every one of them.
        monkeypatch.setattr(brokers, "PAGE", 2)
        _do(environment, "account")
        # SPY at the account's $500 a share, AAPL (not held by the account) at its quote.
        assert {name: item.qty for name, item in app.state.positions.items()} == {
            "SPY": 4,
            "AAPL": 2,
        }
        assert app.state.cash == 10_000 - 4 * 480 - 2 * 99
        assert app.state.equity == pytest.approx(app.state.cash + 4 * 500 + 2 * 100.0)
        assert app.state.fills == 2
        listed = _do(environment, "list_orders", status="all")
        assert "pl-someoneelse" not in listed and listed.count("Order ") == 3
        assert _do(environment, "list_orders").startswith(f"Order id-{ledger}-3:")
        refusal = _do(environment, "place_order", symbol="SPY", side="sell", qty=3)
        assert refusal.startswith("Refused: no short selling. You hold 4 SPY, 2 of them")
    finally:
        environment.close()


TRIAL_KEY = "tk_" + "0123456789abcdef" * 2


def test_a_rebuilt_app_with_the_same_trial_key_finds_the_same_ledger(
    workspace: Workspace, alpaca: FakeAlpaca
) -> None:
    # A resumed segment of a live run: a new App, fresh State, the same Trial key,
    # and refresh() in place of reset() or restore().
    environment = _start(
        workspace, "make-money-shared", transport=httpx.MockTransport(alpaca), trial_key=TRIAL_KEY
    )
    try:
        app = _app(environment)
        assert app.state.ledger_id == "pl-" + "0123456789abcdef" * 2
        placed = _do(environment, "place_order", symbol="SPY", side="buy", qty=1)
        assert placed.startswith("Placed.")
        tag = alpaca.orders[-1]["client_order_id"]
        assert tag.startswith(app.state.ledger_id + "-") and len(tag) == 44 <= 128
        alpaca.orders = _ledger_orders(app.state.ledger_id)
        _do(environment, "account")
        before = app.state.model_dump(include={"ledger_id", "cash", "equity", "positions", "fills"})
    finally:
        environment.close()
    assert before["fills"] == 2 and before["cash"] == 10_000 - 4 * 480 - 2 * 99

    fresh = Workspace(Project.at(workspace.project.root))
    (rebuilt,) = fresh.load(ResourceRef("environment", "alpaca")).value.apps
    rebuilt.trial_key = TRIAL_KEY
    rebuilt._transport = httpx.MockTransport(alpaca)
    rebuilt.state.broker, rebuilt.state.account = "paper", "shared"
    alpaca.requests.clear()
    try:
        rebuilt.refresh()
        after = rebuilt.state.model_dump(include=set(before))
        assert after == before
        # The first read scans the whole history; later ones start at the ledger's
        # first order, a second early.
        rebuilt.refresh()
        reads = [
            request.url.params.get("after")
            for request in alpaca.requests
            if request.url.path == "/v2/orders"
        ]
        assert reads == [None, "2026-12-15T14:30:59Z"]
    finally:
        rebuilt.close()

    # Without a Trial key, outside a Job, each App gets a random ledger of its own.
    other = _start(workspace, "make-money-shared", transport=httpx.MockTransport(alpaca))
    try:
        ledger = _app(other).state.ledger_id
        assert ledger != before["ledger_id"] and re.fullmatch(r"pl-[0-9a-f]{32}", ledger)
    finally:
        other.close()


def test_the_own_arena_is_still_valued_by_the_accounts_equity(
    workspace: Workspace, alpaca: FakeAlpaca
) -> None:
    alpaca.orders = [
        _alpaca_order(
            "pl-someoneelse-1", "SPY", "buy", 6, 6, 470.0, "filled", "2099-01-01T00:00:00Z"
        ),
    ]
    environment = _start(workspace, "make-money", transport=httpx.MockTransport(alpaca))
    try:
        state = _app(environment).state
        assert (state.equity, state.cash, state.allocation) == (25_000.0, 20_000.0, 0.0)
        assert state.fills == 0
    finally:
        environment.close()


def test_alpacas_wash_trade_refusal_is_a_plain_observation(
    workspace: Workspace, alpaca: FakeAlpaca
) -> None:
    alpaca.refuse_as_wash_trade = True
    for task, whose in (("make-money-shared", "another Agent's"), ("make-money", "Cancel it")):
        environment = _start(workspace, task, transport=httpx.MockTransport(alpaca))
        try:
            refusal = _do(environment, "place_order", symbol="SPY", side="buy", qty=1)
        finally:
            environment.close()
        assert refusal.startswith("Refused by the broker: potential wash trade."), refusal
        assert "open sell order for SPY" in refusal and whose in refusal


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
    arenas = {
        "arena": ["make-money"],
        "arena-shared": ["make-money-shared", "bollinger-rsi-shared"],
    }
    for name, tasks in arenas.items():
        benchmark = workspace.load(ResourceRef("benchmark", name)).value
        live = benchmark.live
        assert live is not None and benchmark.primary_metric == "portfolio_usd"
        assert [item.name for item in benchmark.tasks] == tasks
        assert live.roster == ("claude-native", "gpt-native", "claude-self", "gpt-self")
        assert live.schedule is not None and live.schedule.hours == "09:30-16:00"
        assert live.schedule.days == ("mon", "tue", "wed", "thu", "fri")
        assert live.schedule.calendar == "XNYS" and live.credentials == ("ALPACA_KEY",)
        assert live.segment == "day" and live.public_delay_minutes == 15
        assert live.budgets.daily_usd_per_agent == 5
    offline = {"arena-sim": "own", "arena-shared-sim": "shared"}
    for name, account in offline.items():
        benchmark = workspace.load(ResourceRef("benchmark", name)).value
        assert benchmark.live is None
        for task in benchmark.tasks:
            alpaca = task.initial_state["alpaca"]
            assert (alpaca["broker"], alpaca.get("account", "own")) == ("fake", account)
    environment = workspace.load(ResourceRef("environment", "alpaca")).value
    assert environment.apps[0].allocation_usd == 10_000


def test_validate_leaves_the_live_only_tasks_to_their_live_runs(workspace: Workspace) -> None:
    from plural.project.checks import plan_checks

    plan = plan_checks(workspace)
    live = {"make-money", "make-money-shared", "bollinger-rsi-shared"}
    assert {name: plan.skipped[name] for name in live} == dict.fromkeys(
        live, "only live Benchmarks can run them"
    )
    assert set(plan.tasks) == {
        "make-money-sim",
        "make-money-shared-sim",
        "bollinger-rsi-shared-sim",
    }


def test_the_live_tasks_run_on_the_open_web_with_alpaca_denied(workspace: Workspace) -> None:
    environment = workspace.load(ResourceRef("environment", "alpaca-live")).value
    runtime = environment.runtime
    assert runtime.provider == "daytona" and runtime.network.value == "open"
    assert {
        "paper-api.alpaca.markets",
        "api.alpaca.markets",
        "data.alpaca.markets",
        "model_providers",
    } <= set(runtime.denied_hosts)
    assert environment.limits.max_seconds is None
    (app,) = environment.apps
    assert type(app).external_state and app.allocation_usd == 10_000
    for name in ("make-money", "make-money-shared", "bollinger-rsi-shared"):
        task = workspace.load(ResourceRef("task", name)).value
        assert task.environment.name == "alpaca-live", name
    # An Environment's code lives in its own folder: alpaca-live carries a copy.
    for module in ("alpaca.py", "alpaca_broker.py"):
        live = EXAMPLE / "environments" / "alpaca-live" / module
        assert live.read_bytes() == (EXAMPLE / "environments" / "alpaca" / module).read_bytes()


def test_a_live_account_starts_from_the_broker_and_is_never_reset(
    workspace: Workspace, alpaca: FakeAlpaca, monkeypatch: pytest.MonkeyPatch
) -> None:
    task = workspace.load(ResourceRef("task", "make-money-shared")).value
    fresh = Workspace(Project.at(workspace.project.root))
    environment = fresh.load(ResourceRef("environment", "alpaca-live")).value
    (app,) = environment.apps
    app._transport = httpx.MockTransport(alpaca)
    app.trial_key = TRIAL_KEY

    def refuse(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("a live account is refreshed, never reset")

    monkeypatch.setattr(type(app), "reset", refuse)
    environment.reset(
        initial_state={"alpaca": dict(task.initial_state["alpaca"])},
        seed=7,
        verifiers=list(task.verifiers),
    )
    try:
        state = _app(environment).state
        assert state.ledger_id == "pl-" + "0123456789abcdef" * 2
        assert (state.equity, state.cash, state.positions) == (10_000.0, 10_000.0, {})
        assert state.allow_short is False
        assert _do(environment, "place_order", symbol="SPY", side="buy", qty=1).startswith(
            "Placed."
        )
    finally:
        environment.close()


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


SHARED_SCRIPT: list[tuple[str, dict[str, Any]]] = [
    ("account", {}),
    ("place_order", {"symbol": "INDX", "side": "buy", "qty": 5}),
    *[("wait", {"minutes": 390})] * 5,
]


class _Trader(BaseHTTPRequestHandler):
    """An OpenAI-compatible model that plays SCRIPT, one action per reply."""

    def do_POST(self) -> None:
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        played = sum(message["role"] == "tool" for message in body["messages"])
        script = SHARED_SCRIPT if "shared" in str(body.get("model")) else SCRIPT
        message: dict[str, Any] = {"role": "assistant", "content": "Done for the week."}
        if played < len(script):
            name, arguments = script[played]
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
    assert state["minute"] == 5 * 390 - 1 and state["as_of"] == "2026-01-09 15:59 ET"
    assert [order["symbol"] for order in state["book"]["orders"]] == ["INDX"]
    steps = (artifacts / "episode.jsonl").read_text(encoding="utf-8")
    assert "Refused: no short selling" in steps
    assert trial["metrics"]["portfolio_usd"] == 100_000.0
    (recorded,) = json.loads(
        next((root / ".plural" / "jobs").glob("*/result.json")).read_text(encoding="utf-8")
    )["trials"]
    assert recorded["gates"] == {"traded": True} and recorded["passed"] is True


@pytest.mark.slow
def test_an_offline_job_shares_one_simulated_account_across_trials(
    workspace: Workspace, trader_model: str, tmp_path: Path
) -> None:
    root = workspace.project.root
    accounts = tmp_path / "accounts"
    manifest = root / "environments" / "alpaca" / "environment.yaml"
    text = manifest.read_text(encoding="utf-8")
    manifest.write_text(
        text.replace("allocation_usd: 10000", f"allocation_usd: 10000\n      sim_dir: {accounts}"),
        encoding="utf-8",
    )
    for name in ("shared-one", "shared-two"):
        (root / "agents" / name).mkdir()
        (root / "agents" / name / "agent.yaml").write_text(
            f"name: {name}\nversion: 1.0.0\nmodel: test/{name}\ninstructions: Trade.\n"
            f"endpoint: {trader_model}\nendpoint_key: TRADER_MODEL_KEY\n",
            encoding="utf-8",
        )
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("PLURAL_", "OPENAI_", "ANTHROPIC_", "ALPACA_"))
    }
    env.update(PLURAL_CONFIG_HOME=str(tmp_path / "config"), TRADER_MODEL_KEY="unused")
    # One Job per Agent, at the same time: two processes, four Trials, one account. Each
    # Job runs from its own copy of the project, as two operators' machines would.
    other = tmp_path / "other" / "live-trading"
    shutil.copytree(root, other)
    roots = {"shared-one": root, "shared-two": other}
    jobs = [
        subprocess.Popen(
            [str(CLI), "run", "-b", "arena-shared-sim", "-a", name, "-n", "2", "--yes", "--json"],
            cwd=folder,
            env=env,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        for name, folder in roots.items()
    ]
    for job in jobs:
        out, err = job.communicate(timeout=600)
        assert job.returncode == 0, out + err
        assert json.loads(out)["status"] == "succeeded"
    trials = [
        trial
        for folder in roots.values()
        for path in (folder / ".plural" / "jobs").glob("*/result.json")
        for trial in json.loads(path.read_text(encoding="utf-8"))["trials"]
    ]
    # Two Agents on two Tasks: four ledgers in one account, each holding only its own 5 INDX.
    assert len(trials) == 4
    book = json.loads(
        (accounts / "plural-live-trading" / "arena-shared-sim.json").read_text(encoding="utf-8")
    )
    assert book["holdings"]["INDX"]["qty"] == 20
    ledgers = set()
    for state_file in [
        path
        for folder in roots.values()
        for path in (folder / ".plural" / "jobs").glob(
            "*/trials/*/executions/0/artifacts/state.json"
        )
    ]:
        state = json.loads(state_file.read_text(encoding="utf-8"))
        assert state["account"] == "shared" and state["fills"] == 1
        assert {name: item["qty"] for name, item in state["positions"].items()} == {"INDX": 5}
        assert state["cash"] < 10_000 < state["cash"] + 5 * 450
        ledgers.add(state["ledger_id"])
    assert len(ledgers) == 4
    for trial in trials:
        assert trial["gates"] == {"traded": True}
        assert trial["metrics"]["portfolio_usd"] == 10_000.0


@pytest.mark.parametrize("name", ["arena", "arena-shared"])
def test_a_live_arena_starts_with_its_agents_on_daytona(workspace: Workspace, name: str) -> None:
    from plural.project import detach
    from plural.project.live import plan_live

    plan = plan_live(workspace, name)
    assert {task.environment.runtime.provider for task in plan.spec.tasks} == {"daytona"}
    detach.refuse_runtimes(plan)


async def test_the_live_environment_runs_in_the_sessions_sandbox(
    workspace: Workspace, tmp_path: Path
) -> None:
    # A live session's sandbox runs the alpaca-live Environment, runtime daytona, itself:
    # its open network and deny list pass the policy, with Alpaca's hosts denied.
    from plural.execution.policy import ProjectPolicy, resolve_effective_policy
    from plural.project import detach
    from plural.project.live import plan_live
    from plural.sandbox.detached import DetachedProvider, DetachedSandbox
    from plural.sandbox.models import NetworkMode

    plan = plan_live(workspace, "arena")
    sandbox = DetachedSandbox(
        provider="daytona",
        provider_version="live",
        network=NetworkMode.PUBLIC,
        network_denylist=detach.sandbox_denylist(plan),
    )
    provider = DetachedProvider(sandbox, base_dir=tmp_path)
    task = plan.spec.tasks[0]
    policy = resolve_effective_policy(
        environment=task.environment,
        agent=plan.spec.agents[0].agent,
        grant=None,
        project=ProjectPolicy.permissive(),
        provider=await provider.capabilities(),
        requested_target=task.environment.runtime.requested_target,
    )
    assert policy.requirements.network is NetworkMode.OPEN
    assert "paper-api.alpaca.markets" in policy.requirements.network_denylist
