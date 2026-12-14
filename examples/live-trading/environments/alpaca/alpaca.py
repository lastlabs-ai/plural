"""A brokerage account at Alpaca: quotes, bars, news, orders, positions, and the account.

Each Task picks the broker in its initial state. ``fake`` is a market simulated from
the episode's seed, with made-up stocks, so a run needs no network and no key.
``paper`` is the Agent's own Alpaca paper account, reached with the ``ALPACA_KEY``
credential the running Agent supplies. The App only ever talks to Alpaca's paper
endpoint.

The App keeps the guardrails, whichever broker it uses: no buying on margin, no
short selling unless the Task allows it, and a cap on each position. An order that
breaks one is refused with the reason, and nothing is sent to the broker.

``refresh()`` reads the account into State before each measurement, so the portfolio
value always comes from the broker, never from the Agent.
"""

import os
from collections.abc import Mapping, Sequence
from dataclasses import asdict
from datetime import date
from typing import Annotated, Any, Literal

from alpaca_broker import (
    SESSION_MINUTES,
    Account,
    Broker,
    BrokerError,
    FakeBroker,
    Order,
    PaperBroker,
    SimBook,
    Timeframe,
    symbol_name,
)
from pydantic import BaseModel, Field

from plural import App, State, action, initial

CREDENTIAL = "ALPACA_KEY"
PAPER_RESTORE = (
    "A paper account lives at Alpaca, so it is refreshed from the broker, never put back "
    "to an earlier State."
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
        description="fake: a seeded simulation that needs no network or key. paper: the "
        "Agent's Alpaca paper account, reached with its ALPACA_KEY credential.",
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
        False, description="Whether the Agent may sell what it doesn't hold."
    )
    starting_cash: float = initial(100_000.0, description="fake only: cash at the start, in USD.")
    start_date: str = initial("2026-01-05", description="fake only: the first trading date.")
    days: int = initial(
        5, minimum=1, description="fake only: market days in the episode before it ends."
    )
    equity: float = 0.0
    """Cash plus the market value of every position, as of ``as_of``."""
    cash: float = 0.0
    positions: dict[str, Holding] = Field(default_factory=dict)
    as_of: str | None = None
    """When the broker reported these numbers. ``None`` until the first read."""
    book: dict[str, Any] | None = None
    """fake only: the simulated account, which the fake broker changes."""
    market_seed: int = 0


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
    for a market buy and the bid for a market sell.

    Returns:
        One plain sentence, starting ``Refused:``, or ``None``.
    """
    held = sum(item.qty for item in account.positions if item.symbol == symbol)
    pending = [
        item
        for item in open_orders
        if item.status in ("new", "open", "accepted", "pending_new", "partially_filled")
    ]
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
            # Only the paper broker needs it; reset refuses paper without it.
            "required": False,
            "scopes": ["paper-trading"],
            "description": "Your Alpaca paper key id and secret key, as KEY_ID:SECRET.",
        },
    )

    _broker: Broker | None = None
    _transport: Any = None
    """An ``httpx`` transport for the paper broker; tests set one, a run never does."""

    # Lifecycle.

    def reset(self, initial_state: Mapping[str, Any]) -> Any:
        """Connect the broker and read the account. A paper account is never reset.

        Returns:
            What the account holds at the start.
        """
        super().reset(initial_state)
        self.state.symbols = [symbol_name(item) for item in self.state.symbols]
        self.state.market_seed = int(self.seed or 0)
        self._close_broker()
        if self.state.broker == "fake":
            self.state.book = asdict(SimBook(cash=self.state.starting_cash))
        self.refresh()
        return self._account_text("Your account")

    def restore_status(self) -> tuple[bool, str | None]:
        if self.state.broker == "paper":
            return False, PAPER_RESTORE
        return super().restore_status()

    def restore(self, snapshot: Any) -> None:
        if isinstance(snapshot, Mapping) and snapshot.get("broker") == "paper":
            raise ValueError(PAPER_RESTORE)
        super().restore(snapshot)
        self._close_broker()

    def refresh(self) -> None:
        """Read cash, equity, and positions from the broker into State."""
        self._record(self._connect().account())

    def terminated(self) -> bool:
        if self.state.broker != "fake" or self.state.book is None:
            return False
        return int(self.state.book["minute"]) >= self._last_minute()

    def close(self) -> None:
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
        """Cash, equity, and the cash still free to spend, after open buy orders."""
        self.refresh()
        return self._account_text("Your account")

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
        rows = self._connect().orders(status)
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
        order waits until the price reaches limit_price. Orders not filled by the
        close expire. Orders that break a guardrail are refused, with the reason.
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
        account = broker.account()
        refusal = check_order(
            symbol=name,
            side=side,
            qty=qty,
            price=price,
            account=account,
            open_orders=broker.orders("open"),
            max_position_pct=self.state.max_position_pct,
            max_position_usd=self.state.max_position_usd,
            allow_short=self.state.allow_short,
        )
        if refusal is not None:
            return refusal
        order = broker.submit(name, side, qty, type, limit_price)
        self._save_book()
        self.refresh()
        return f"Placed. {_order_line(order)}"

    @action
    def cancel_order(self, order_id: str) -> str:
        """Cancel an open order by its id."""
        order = self._connect().cancel(order_id.strip())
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
        events = broker.advance(max(0, min(minutes, end - broker.book.minute)))
        self._save_book()
        self.refresh()
        lines = [f"It is {broker.stamp()}.", *events]
        if broker.book.minute >= end:
            lines.append("The last market day of this episode is over.")
        elif broker.book.minute % SESSION_MINUTES == 0:
            lines.append("A new market day has just opened.")
        return " ".join(lines)

    # Helpers.

    def _last_minute(self) -> int:
        """fake only: the episode's last minute, the close of its last market day."""
        return self.state.days * SESSION_MINUTES - 1

    def _connect(self) -> Broker:
        if self._broker is not None:
            return self._broker
        if self.state.broker == "fake":
            book = SimBook(**(self.state.book or {"cash": self.state.starting_cash}))
            self._broker = FakeBroker(
                book,
                seed=self.state.market_seed,
                start=date.fromisoformat(self.state.start_date),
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
        if isinstance(self._broker, FakeBroker):
            self.state.book = asdict(self._broker.book)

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

    def _account_text(self, title: str) -> str:
        state = self.state
        held = ", ".join(
            f"{item.qty:g} {symbol}" for symbol, item in sorted(state.positions.items())
        )
        return (
            f"{title}: equity ${state.equity:,.2f}, cash ${state.cash:,.2f}"
            + (f"; holding {held}" if held else "; no positions")
            + f" (as of {state.as_of})."
        )


def _order_line(order: Order) -> str:
    how = f"limit ${order.limit_price:,.2f}" if order.limit_price is not None else "at market"
    status = order.status.replace("_", " ")
    if order.filled_avg_price is not None:
        status += f" {order.filled_qty:g} at ${order.filled_avg_price:,.2f}"
    return f"Order {order.id}: {order.side} {order.qty:g} {order.symbol} {how}; {status}."


__all__ = ["Alpaca", "Brokerage", "Holding", "check_order"]
