"""A brokerage account at Alpaca: quotes, bars, news, orders, positions, and the account.

Each Task picks the broker in its initial state. ``fake`` is a market simulated from
the episode's seed, with made-up stocks, so a run needs no network and no key.
``paper`` is an Alpaca paper account, reached with the ``ALPACA_KEY`` credential the
running Agent supplies. The App only ever talks to Alpaca's paper endpoint.

Each Task also picks whose the account is. ``own``: the Agent has the account to
itself, and its value is the account's equity. ``shared``: several Trials trade
one account, and each one's value comes from a ledger that starts with the
Environment's allocation and moves only with the fills of that Trial's own orders.
Every order is tagged with a ``client_order_id`` that starts with the Trial's
ledger id, so the ledger is rebuilt from the broker's record, never from the Agent.

The App keeps the guardrails, whichever broker it uses: no buying on margin, no
short selling unless the Task allows it (never in a shared account), and a cap on
each position. An order that breaks one is refused with the reason, and nothing is
sent to the broker.

``refresh()`` reads the account into State before each measurement, so the portfolio
value always comes from the broker, never from the Agent.
"""

import os
import re
import tempfile
import uuid
import zlib
from collections.abc import Mapping, Sequence
from dataclasses import asdict
from datetime import date
from pathlib import Path
from typing import Annotated, Any, Literal

from alpaca_broker import (
    SESSION_MINUTES,
    Account,
    Broker,
    BrokerError,
    FakeBroker,
    Order,
    PaperBroker,
    SharedBook,
    SimBook,
    StateBook,
    Timeframe,
    WashTrade,
    ledger_account,
    symbol_name,
)
from pydantic import BaseModel, Field

from plural import App, State, action, initial

CREDENTIAL = "ALPACA_KEY"
OUTSIDE_RESTORE = (
    "This account lives outside the episode, at Alpaca or shared with other Trials, so it "
    "is refreshed from the broker, never put back to an earlier State."
)


class Holding(BaseModel):
    """One position, as the broker last reported it."""

    qty: float
    avg_entry_price: float
    market_value: float
    unrealized_pl: float


class Brokerage(State):
    """The account as the broker last reported it, and the rules the App enforces."""

    broker: Literal["fake", "paper"] = initial(
        "fake",
        description="fake: a seeded simulation that needs no network or key. paper: an "
        "Alpaca paper account, reached with the running Agent's ALPACA_KEY credential.",
    )
    account: Literal["own", "shared"] = initial(
        "own",
        description="own: the Agent has the account to itself and is valued by its equity. "
        "shared: other Trials trade the same account, and the Agent is valued by a ledger "
        "of its own fills that starts with the Environment's allocation.",
    )
    symbols: list[str] = initial(
        default_factory=list,
        description="The only tickers the Agent may trade. Empty for any: with fake, every "
        "simulated stock; with paper, any US stock Alpaca trades.",
    )
    max_position_pct: float | None = initial(
        0.25,
        description="The most one position may be worth, as a share of equity. Empty for no cap.",
    )
    max_position_usd: float | None = initial(
        None, description="The most one position may be worth, in USD. Empty for no cap."
    )
    allow_short: bool = initial(
        False,
        description="Whether the Agent may sell what it doesn't hold. Never in a shared account.",
    )
    starting_cash: float = initial(
        100_000.0,
        description="fake only: the account's cash at the start, in USD. A shared simulated "
        "account gets it once, when the first Trial opens it.",
    )
    start_date: str = initial("2026-01-05", description="fake only: the first trading date.")
    days: int = initial(
        5, minimum=1, description="fake only: market days in the episode before it ends."
    )
    sim_account: str = initial(
        "shared",
        description="fake with a shared account only: the simulated account's name. Trials "
        "that name the same one, on this machine, trade the same account.",
    )
    equity: float = 0.0
    """What the Agent's share is worth: cash plus positions, as of ``as_of``. The whole
    account's equity when it is the Agent's own; its ledger's value when shared."""
    cash: float = 0.0
    positions: dict[str, Holding] = Field(default_factory=dict)
    as_of: str | None = None
    """When the broker reported these numbers. ``None`` until the first read."""
    ledger_id: str = ""
    """This Trial's tag: every order it places has a ``client_order_id`` starting with it.
    Derived from the Trial key, so a resumed segment finds the same ledger."""
    allocation: float = 0.0
    """shared only: the cash the ledger started with."""
    fills: int = 0
    """How many of this Trial's orders have filled, in whole or in part."""
    minute: int = 0
    """fake only: session minutes since the first open."""
    book: dict[str, Any] | None = None
    """fake with an own account only: the simulated account, which the fake broker changes."""
    market_seed: int = 0


def ledger_prefix(trial_key: str | None) -> str:
    """The ``client_order_id`` prefix of a Trial's orders: ``pl-`` and 32 hex digits.

    It comes from Plural's Trial key, ``tk_`` and 32 hex digits, the same in
    every segment of a Trial. Without one, outside a Job or before Plural has
    them, it is random, and lasts as long as the App's State. With the ``-``
    and 8 hex digits each order adds, an id is 44 characters, well inside
    Alpaca's 128.

    Returns:
        The prefix.
    """
    digits = (trial_key or "").removeprefix("tk_")
    if not re.fullmatch(r"[0-9a-f]{32}", digits):
        digits = uuid.uuid4().hex
    return f"pl-{digits}"


def check_order(
    *,
    symbol: str,
    side: Literal["buy", "sell"],
    qty: int,
    price: float,
    account: Account,
    open_orders: Sequence[Order],
    max_position_pct: float | None,
    max_position_usd: float | None,
    allow_short: bool,
) -> str | None:
    """Why an order breaks a guardrail, or ``None`` when it may go to the broker.

    ``price`` is what the order is expected to fill at: its limit, or the ask
    for a market buy and the bid for a market sell. ``account`` and
    ``open_orders`` are the Agent's own: the whole account, or its ledger.

    Returns:
        One plain sentence, starting ``Refused:``, or ``None``.
    """
    held = sum(item.qty for item in account.positions if item.symbol == symbol)
    pending = [item for item in open_orders if item.is_open]
    # A pending market buy is valued at this order's price: close enough to set cash aside.
    committed = sum(
        (item.qty - item.filled_qty) * (item.limit_price or price)
        for item in pending
        if item.side == "buy"
    )
    buying = sum(
        item.qty - item.filled_qty
        for item in pending
        if item.symbol == symbol and item.side == "buy"
    )
    selling = sum(
        item.qty - item.filled_qty
        for item in pending
        if item.symbol == symbol and item.side == "sell"
    )
    cost = qty * price
    if side == "buy" and cost > account.cash - committed + 1e-6:
        return (
            f"Refused: no margin. This buy costs about ${cost:,.2f}, and you have "
            f"${max(account.cash - committed, 0):,.2f} in cash not already set aside for "
            "open buy orders."
        )
    if side == "sell" and not allow_short and qty > held - selling + 1e-9:
        return (
            f"Refused: no short selling. You hold {held:g} {symbol}"
            + (f", {selling:g} of them already in open sell orders" if selling else "")
            + f", so you can sell at most {max(held - selling, 0):g}."
        )
    # The position once every open order for it fills, before and after this one.
    held += buying - selling
    after = held + (qty if side == "buy" else -qty)
    caps = [
        (account.equity * max_position_pct, f"{max_position_pct:.0%} of your equity")
        if max_position_pct is not None
        else None,
        (max_position_usd, f"${max_position_usd:,.2f}") if max_position_usd is not None else None,
    ]
    limits = [item for item in caps if item is not None]
    if limits and abs(after) > abs(held):
        limit, label = min(limits, key=lambda item: item[0])
        exposure = abs(after) * price
        if exposure > limit + 1e-6:
            return (
                f"Refused: position limit. After this order you would hold about "
                f"${exposure:,.2f} of {symbol}; one position may be worth at most "
                f"${limit:,.2f} ({label})."
            )
    return None


class Alpaca(App[Brokerage]):
    """A brokerage account: quotes, price bars, news, orders, positions, and the account."""

    name = "alpaca"
    credentials = (
        {
            "name": CREDENTIAL,
            # Only the paper broker needs it; it refuses to start without it.
            "required": False,
            "scopes": ["paper-trading"],
            "description": "An Alpaca paper key id and secret key, as KEY_ID:SECRET.",
        },
    )

    _broker: Broker | None = None
    _transport: Any = None
    """An ``httpx`` transport for the paper broker; tests set one, a run never does."""

    def __init__(
        self,
        *,
        allocation_usd: float = 10_000.0,
        sim_dir: str | None = None,
        **settings: Any,
    ) -> None:
        """Set the Environment's settings: ``allocation_usd``, the cash each Trial's
        ledger starts with in a shared account, and ``sim_dir``, the folder that
        holds shared simulated accounts (the system's temporary folder by default).
        """
        super().__init__(**settings)
        if allocation_usd <= 0:
            raise ValueError("allocation_usd must be more than 0.")
        self.allocation_usd = float(allocation_usd)
        self.sim_dir = sim_dir

    # Lifecycle.

    def reset(self, initial_state: Mapping[str, Any]) -> Any:
        """Open a new ledger, connect the broker, and read the account.

        Neither a paper account nor a shared one is ever reset: a new ledger
        starts, and the account is read as it is.

        Returns:
            What the Agent holds at the start.
        """
        super().reset(initial_state)
        state = self.state
        state.symbols = [symbol_name(item) for item in state.symbols]
        # Trials that share a simulated account share its market too.
        shared_sim = state.broker == "fake" and self._shared
        state.market_seed = (
            zlib.crc32(state.sim_account.encode()) if shared_sim else int(self.seed or 0)
        )
        state.ledger_id = ""
        state.minute = 0
        if self._shared:
            state.allow_short = False
        self._close_broker()
        if state.broker == "fake" and not self._shared:
            state.book = asdict(SimBook(cash=state.starting_cash))
        self.refresh()
        return self._account_text()

    def restore_status(self) -> tuple[bool, str | None]:
        if self._outside:
            return False, OUTSIDE_RESTORE
        return super().restore_status()

    def restore(self, snapshot: Any) -> None:
        if isinstance(snapshot, Mapping) and (
            snapshot.get("broker") == "paper" or snapshot.get("account") == "shared"
        ):
            raise ValueError(OUTSIDE_RESTORE)
        super().restore(snapshot)
        self._close_broker()

    def refresh(self) -> None:
        """Read cash, equity, and positions from the broker into State: the account's,
        or in a shared account, this Trial's ledger valued at current prices."""
        self._open_ledger()
        broker = self._connect()
        account = broker.account()
        mine = broker.history(self.state.ledger_id)
        self.state.fills = sum(1 for item in mine if item.filled_qty > 0)
        if self._shared:
            account = self._ledger(broker, account, mine)
        self._record(account)

    def terminated(self) -> bool:
        if self.state.broker != "fake":
            return False
        return self.state.minute >= self._last_minute()

    def close(self) -> None:
        broker = self._broker
        if isinstance(broker, FakeBroker) and self._shared:
            # Day orders left in a shared account would block other Trials' orders.
            broker.expire_open()
        self._close_broker()

    # Market data.

    @action(read_only=True)
    def market_clock(self) -> str:
        """The market's time, whether it is open, and when it next opens and closes."""
        clock = self._connect().clock()
        status = "open" if clock.is_open else "closed"
        return (
            f"It is {clock.now}. The market is {status}. "
            f"Next close: {clock.next_close}. Next open: {clock.next_open}."
        )

    @action(read_only=True)
    def quote(self, symbol: str) -> str:
        """The latest bid and ask for a ticker, such as AAPL."""
        found = self._connect().quote(self._tradable(symbol))
        return f"{found.symbol}: bid ${found.bid:,.2f}, ask ${found.ask:,.2f} (as of {found.at})."

    @action(read_only=True)
    def bars(
        self,
        symbol: str,
        timeframe: Timeframe = "1Day",
        limit: Annotated[int, Field(ge=1, le=200)] = 30,
    ) -> str:
        """Recent price bars for a ticker, oldest first: open, high, low, close, volume.

        timeframe is 1Min, 15Min, 1Hour, or 1Day. The newest bar may still be forming.
        """
        rows = self._connect().bars(self._tradable(symbol), timeframe, limit)
        if not rows:
            return f"No {timeframe} bars for {symbol_name(symbol)}."
        lines = [f"{symbol_name(symbol)} {timeframe} bars (time open high low close volume):"]
        lines += [
            f"{row.at} {row.open:.2f} {row.high:.2f} {row.low:.2f} {row.close:.2f} {row.volume}"
            for row in rows
        ]
        return "\n".join(lines)

    @action(read_only=True)
    def news(self, symbol: str, limit: Annotated[int, Field(ge=1, le=20)] = 5) -> str:
        """Recent news headlines about a ticker, newest first."""
        items = self._connect().news(self._tradable(symbol), limit)
        if not items:
            return f"No recent news about {symbol_name(symbol)}."
        return "\n".join(
            f"{item.at} [{item.source}] {item.headline}"
            + (f" - {item.summary[:240]}" if item.summary else "")
            for item in items
        )

    # The account.

    @action(read_only=True)
    def account(self) -> str:
        """Your cash, what you hold, and what it is all worth."""
        self.refresh()
        return self._account_text()

    @action(read_only=True)
    def positions(self) -> str:
        """Each position: shares, average cost, market value, and unrealized profit or loss."""
        self.refresh()
        if not self.state.positions:
            return "You hold no positions."
        return "\n".join(
            f"{symbol}: {item.qty:g} shares, average cost ${item.avg_entry_price:,.2f}, "
            f"worth ${item.market_value:,.2f}, unrealized ${item.unrealized_pl:+,.2f}"
            for symbol, item in sorted(self.state.positions.items())
        )

    @action(read_only=True)
    def list_orders(self, status: Literal["open", "closed", "all"] = "open") -> str:
        """Your orders, newest first: open, closed (filled, canceled, or expired), or all."""
        rows = self._orders(self._connect(), status)
        if not rows:
            return f"No {status} orders."
        return "\n".join(_order_line(row) for row in rows)

    # Trading.

    @action
    def place_order(
        self,
        symbol: str,
        side: Literal["buy", "sell"],
        qty: Annotated[int, Field(gt=0, le=1_000_000)],
        type: Literal["market", "limit"] = "market",
        limit_price: Annotated[float, Field(gt=0)] | None = None,
    ) -> str:
        """Buy or sell whole shares. A market order fills now at the ask or bid; a limit
        order waits until the price reaches limit_price, and a large one may fill in
        parts. Orders not filled by the close expire. Orders that break a guardrail
        are refused, with the reason.
        """
        broker = self._connect()
        name = self._tradable(symbol)
        if type == "limit" and limit_price is None:
            return "Refused: a limit order needs limit_price."
        if type == "market" and limit_price is not None:
            return "Refused: a market order takes no limit_price; use type limit."
        quote = broker.quote(name)
        price = (
            limit_price if limit_price is not None else (quote.ask if side == "buy" else quote.bid)
        )
        if price <= 0:
            return f"Refused: there is no {'ask' if side == 'buy' else 'bid'} for {name} now."
        if self._shared:
            mine = broker.history(self.state.ledger_id)
            account = self._ledger(broker, broker.account(), mine)
            pending = [item for item in mine if item.is_open]
        else:
            account, pending = broker.account(), broker.orders("open")
        refusal = check_order(
            symbol=name,
            side=side,
            qty=qty,
            price=price,
            account=account,
            open_orders=pending,
            max_position_pct=self.state.max_position_pct,
            max_position_usd=self.state.max_position_usd,
            allow_short=self.state.allow_short and not self._shared,
        )
        if refusal is not None:
            return refusal
        tag = f"{self.state.ledger_id}-{uuid.uuid4().hex[:8]}"
        try:
            order = broker.submit(name, side, qty, type, limit_price, tag)
        except WashTrade:
            other = "sell" if side == "buy" else "buy"
            whose = (
                "It may be another Agent's: this account is shared, and you can't see their "
                "orders. Wait for it to fill or expire, or use a limit price that can't "
                "reach it."
                if self._shared
                else "Cancel it, wait for it to fill or expire, or use a limit price that "
                "can't reach it."
            )
            return (
                f"Refused by the broker: potential wash trade. This account has an open "
                f"{other} order for {name} that this order could trade against, and an "
                f"account may never trade with itself. {whose}"
            )
        self._save_book()
        self.refresh()
        return f"Placed. {_order_line(order)}"

    @action
    def cancel_order(self, order_id: str) -> str:
        """Cancel one of your open orders by its id."""
        broker = self._connect()
        wanted = order_id.strip()
        if self._shared and not any(item.id == wanted for item in self._orders(broker, "open")):
            return f"Refused: you have no open order {wanted}."
        order = broker.cancel(wanted)
        self._save_book()
        self.refresh()
        return f"Canceled. {_order_line(order)}"

    @action
    def wait(self, minutes: Annotated[int, Field(ge=1, le=390)] = 30) -> str:
        """Let market time pass. In the simulation, time moves only when you wait; a
        market day is 390 minutes. On a live market, time passes on its own and this
        returns at once.
        """
        broker = self._connect()
        if not isinstance(broker, FakeBroker):
            return (
                "The market runs in real time, so waiting here does nothing. " + self.market_clock()
            )
        end = self._last_minute()
        events = broker.advance(max(0, min(minutes, end - broker.minute)))
        if broker.minute >= end:
            events += broker.expire_open()
        self._save_book()
        self.refresh()
        lines = [f"It is {broker.stamp()}.", *events]
        if broker.minute >= end:
            lines.append("The last market day of this episode is over.")
        elif broker.minute % SESSION_MINUTES == 0:
            lines.append("A new market day has just opened.")
        return " ".join(lines)

    # Helpers.

    @property
    def _shared(self) -> bool:
        return self.state.account == "shared"

    @property
    def _outside(self) -> bool:
        """Whether the account lives outside this App's State."""
        return self.state.broker == "paper" or self._shared

    def _open_ledger(self) -> None:
        """Name this Trial's ledger, and set its allocation, unless State has them.

        A resumed segment of a live run gets fresh State and a ``refresh()``, so
        both come from what lasts across segments: the Trial key and the
        Environment's settings. The ledger's orders, and so where it starts, come
        from the broker.
        """
        state = self.state
        if not state.ledger_id:
            state.ledger_id = ledger_prefix(self.trial_key)
        state.allocation = self.allocation_usd if self._shared else 0.0

    def _last_minute(self) -> int:
        """fake only: the episode's last minute, the close of its last market day."""
        return self.state.days * SESSION_MINUTES - 1

    def _sim_path(self) -> Path:
        folder = Path(self.sim_dir) if self.sim_dir else Path(tempfile.gettempdir())
        name = re.sub(r"[^A-Za-z0-9_-]", "-", self.state.sim_account) or "shared"
        return folder / "plural-live-trading" / f"{name}.json"

    def _connect(self) -> Broker:
        if self._broker is not None:
            return self._broker
        state = self.state
        if state.broker == "fake":
            if self._shared:
                store: Any = SharedBook(self._sim_path(), cash=state.starting_cash)
            else:
                store = StateBook(state.book or asdict(SimBook(cash=state.starting_cash)))
            self._broker = FakeBroker(
                store,
                seed=state.market_seed,
                start=date.fromisoformat(state.start_date),
                minute=state.minute,
                owner=state.ledger_id if self._shared else None,
            )
            return self._broker
        value = os.environ.get(CREDENTIAL)
        if not value:
            raise BrokerError(
                f"The paper broker needs the {CREDENTIAL} credential, and the running Agent "
                f"supplied none. Save yours with `plural secret set {CREDENTIAL} --for agent`."
            )
        self._broker = PaperBroker(value, transport=self._transport)
        return self._broker

    def _close_broker(self) -> None:
        broker, self._broker = self._broker, None
        if isinstance(broker, PaperBroker):
            broker.close()

    def _save_book(self) -> None:
        broker = self._broker
        if isinstance(broker, FakeBroker):
            self.state.minute = broker.minute
            if isinstance(broker.store, StateBook):
                self.state.book = dict(broker.store.book)

    def _orders(self, broker: Broker, status: Literal["open", "closed", "all"]) -> list[Order]:
        """The Agent's orders, newest first. In a shared account, only its own."""
        if not self._shared:
            return broker.orders(status)
        mine = broker.history(self.state.ledger_id)
        return [
            item for item in reversed(mine) if status == "all" or item.is_open == (status == "open")
        ]

    def _ledger(self, broker: Broker, account: Account, mine: Sequence[Order]) -> Account:
        """This Trial's ledger, valued at the prices the broker gives the account."""
        prices = {
            item.symbol: item.market_value / item.qty for item in account.positions if item.qty
        }
        for symbol in {item.symbol for item in mine if item.filled_qty} - set(prices):
            quote = broker.quote(symbol)
            prices[symbol] = (quote.bid + quote.ask) / 2
        return ledger_account(
            mine, allocation=self.state.allocation, prices=prices, as_of=account.as_of
        )

    def _record(self, account: Account) -> None:
        self.state.cash = account.cash
        self.state.equity = account.equity
        self.state.positions = {
            item.symbol: Holding(
                qty=item.qty,
                avg_entry_price=item.avg_entry_price,
                market_value=item.market_value,
                unrealized_pl=item.unrealized_pl,
            )
            for item in account.positions
        }
        self.state.as_of = account.as_of

    def _tradable(self, symbol: str) -> str:
        name = symbol_name(symbol)
        if self.state.symbols and name not in self.state.symbols:
            raise BrokerError(
                f"{name} isn't tradable in this Task. Tickers: {', '.join(self.state.symbols)}."
            )
        return name

    def _account_text(self) -> str:
        state = self.state
        held = ", ".join(
            f"{item.qty:g} {symbol}" for symbol, item in sorted(state.positions.items())
        )
        holding = f"; holding {held}" if held else "; no positions"
        if not self._shared:
            return (
                f"Your account: equity ${state.equity:,.2f}, cash ${state.cash:,.2f}"
                f"{holding} (as of {state.as_of})."
            )
        return (
            f"Your share of the account: worth ${state.equity:,.2f}, cash "
            f"${state.cash:,.2f}{holding} (as of {state.as_of}). It started with "
            f"${state.allocation:,.2f}. Other Agents trade this account too; you see and "
            "trade only your own orders and positions."
        )


class LiveAlpaca(Alpaca):
    """The live arenas' account: a paper account whose State lives at Alpaca.

    A live run never resets it. Each segment loads the Task's initial State and
    refreshes it from the broker, so this does the part of :meth:`Alpaca.reset`
    a paper account needs before it reads the account.
    """

    external_state = True

    def refresh(self) -> None:
        state = self.state
        state.symbols = [symbol_name(item) for item in state.symbols]
        if self._shared:
            state.allow_short = False
        super().refresh()


def _order_line(order: Order) -> str:
    how = f"limit ${order.limit_price:,.2f}" if order.limit_price is not None else "at market"
    status = order.status.replace("_", " ")
    if order.filled_avg_price is not None:
        status += f" {order.filled_qty:g} at ${order.filled_avg_price:,.2f}"
    return f"Order {order.id}: {order.side} {order.qty:g} {order.symbol} {how}; {status}."


__all__ = ["Alpaca", "Brokerage", "Holding", "LiveAlpaca", "check_order", "ledger_prefix"]
