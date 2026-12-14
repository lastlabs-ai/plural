"""The brokers behind the alpaca App: a seeded simulation, and Alpaca's paper API.

Both answer the same small interface, :class:`Broker`, so the App, its guardrails,
and its Verifier never know which one they talk to. The simulation needs no network
and no credential: its prices are drawn from the episode's seed, so the same seed
always gives the same market. The paper broker calls Alpaca's REST API, and only
its paper endpoint.
"""

from __future__ import annotations

import math
import random
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from typing import Any, Literal, Protocol
from urllib.parse import urlsplit

import httpx

PAPER_URL = "https://paper-api.alpaca.markets"
DATA_URL = "https://data.alpaca.markets"
PAPER_HOST = "paper-api.alpaca.markets"
DATA_HOST = "data.alpaca.markets"

SESSION_MINUTES = 390
"""A US stock session, 09:30 to 16:00 Eastern."""
WARMUP_DAYS = 60
"""Simulated history before the first day, so indicators have data from the start."""

Side = Literal["buy", "sell"]
OrderType = Literal["market", "limit"]
Timeframe = Literal["1Min", "15Min", "1Hour", "1Day"]
OrderStatus = Literal["open", "closed", "all"]
TIMEFRAME_MINUTES = {"1Min": 1, "15Min": 15, "1Hour": 60, "1Day": SESSION_MINUTES}
_SYMBOL = re.compile(r"^[A-Z][A-Z.]{0,9}$")

SIM_STOCKS: dict[str, tuple[float, float, float, float]] = {
    "ACME": (120.0, 0.0004, 0.018, 0.0),
    "BOLT": (45.0, 0.0010, 0.032, 0.0),
    "CRWN": (210.0, 0.0, 0.014, 0.02),
    "DYNA": (75.0, 0.0006, 0.024, 0.01),
    "INDX": (400.0, 0.0003, 0.009, 0.0),
}
"""Each simulated stock: starting price, daily drift, daily volatility, and how
strongly it reverts to its trend each day (0 for none). The names are made up."""


class BrokerError(ValueError):
    """A broker refused or failed a request. The message is safe to show the Agent.

    A ``ValueError``, so the App host shows it to the Agent as the action's
    error and the episode goes on.
    """


@dataclass(frozen=True)
class Quote:
    symbol: str
    bid: float
    ask: float
    at: str


@dataclass(frozen=True)
class Bar:
    at: str
    open: float
    high: float
    low: float
    close: float
    volume: int


@dataclass(frozen=True)
class Position:
    symbol: str
    qty: float
    avg_entry_price: float
    market_value: float
    unrealized_pl: float


@dataclass(frozen=True)
class Account:
    cash: float
    equity: float
    positions: tuple[Position, ...]
    as_of: str


@dataclass(frozen=True)
class Order:
    id: str
    symbol: str
    side: Side
    qty: float
    type: OrderType
    limit_price: float | None
    status: str
    filled_qty: float = 0.0
    filled_avg_price: float | None = None
    submitted_at: str = ""


@dataclass(frozen=True)
class MarketClock:
    now: str
    is_open: bool
    next_open: str
    next_close: str


@dataclass(frozen=True)
class NewsItem:
    at: str
    headline: str
    summary: str
    source: str
    url: str


class Broker(Protocol):
    """What the App needs from a broker. Every method raises :class:`BrokerError`."""

    def clock(self) -> MarketClock: ...
    def quote(self, symbol: str) -> Quote: ...
    def bars(self, symbol: str, timeframe: Timeframe, limit: int) -> list[Bar]: ...
    def news(self, symbol: str, limit: int) -> list[NewsItem]: ...
    def account(self) -> Account: ...
    def orders(self, status: OrderStatus) -> list[Order]: ...
    def submit(
        self, symbol: str, side: Side, qty: int, type: OrderType, limit_price: float | None
    ) -> Order: ...
    def cancel(self, order_id: str) -> Order: ...


def symbol_name(symbol: str) -> str:
    """A ticker, upper-cased, such as ``AAPL`` or ``BRK.B``.

    Returns:
        The ticker.

    Raises:
        BrokerError: When it isn't one. A ticker goes into URL paths, so
            nothing else gets through.
    """
    text = symbol.strip().upper()
    if not _SYMBOL.match(text):
        raise BrokerError(f"{symbol!r} is not a ticker, such as AAPL or BRK.B.")
    return text


# The simulation.


@dataclass
class SimBook:
    """The simulated account: everything the fake broker changes, as plain JSON."""

    cash: float
    minute: int = 0
    """Session minutes since the first open. A day is SESSION_MINUTES of them."""
    holdings: dict[str, dict[str, float]] = field(default_factory=dict)
    """Symbol to ``{"qty", "avg_price"}``. A short position has a negative qty."""
    orders: list[dict[str, Any]] = field(default_factory=list)
    next_id: int = 1


class FakeBroker:
    """A market simulated from a seed: the same seed always gives the same prices.

    Time counts session minutes only, so a day is 390 minutes and the night
    between two days is a price gap, not time to wait through. Time moves only
    when :meth:`advance` is called. A market order fills at once at the ask or
    the bid; a limit order fills in a later minute whose price reaches it; an
    order still open at the close expires.
    """

    def __init__(self, book: SimBook, *, seed: int, start: date) -> None:
        self.book = book
        self.seed = seed
        self.start = start
        self._paths: dict[str, list[list[tuple[float, int]]]] = {}
        self._rngs: dict[str, random.Random] = {}

    # Prices.

    def _path(self, symbol: str, day: int) -> list[tuple[float, int]]:
        """Each minute's close and volume on ``day`` (negative days are history)."""
        if symbol not in SIM_STOCKS:
            raise BrokerError(f"No stock {symbol} in this market. Stocks: {', '.join(SIM_STOCKS)}.")
        days = self._paths.setdefault(symbol, [])
        # One generator per stock, drawn in order, so a price never depends on
        # which stocks or days were asked for first.
        rng = self._rngs.setdefault(symbol, random.Random(f"{self.seed}:{symbol}"))
        start, drift, volatility, reversion = SIM_STOCKS[symbol]
        per_minute = volatility / math.sqrt(SESSION_MINUTES)
        while len(days) <= day + WARMUP_DAYS:
            index = len(days) - WARMUP_DAYS
            trend = math.log(start) + drift * index
            level = math.log(days[-1][-1][0]) if days else trend
            # The night between two sessions moves the price as well.
            level += rng.gauss(0.0, volatility * 0.3) + reversion * (trend - level)
            minutes: list[tuple[float, int]] = []
            for _ in range(SESSION_MINUTES):
                level += drift / SESSION_MINUTES + rng.gauss(0.0, per_minute)
                minutes.append((round(math.exp(level), 2), int(rng.uniform(800, 4000))))
            days.append(minutes)
        return days[day + WARMUP_DAYS]

    def price(self, symbol: str, minute: int | None = None) -> float:
        """The last trade price at ``minute``, the current minute by default.

        Returns:
            The price in USD.
        """
        at = self.book.minute if minute is None else minute
        day, offset = divmod(at, SESSION_MINUTES)
        return self._path(symbol_name(symbol), day)[offset][0]

    def _spread(self, mid: float) -> tuple[float, float]:
        half = max(0.01, round(mid * 0.0001, 2))
        return round(mid - half, 2), round(mid + half, 2)

    # Calendar.

    def _date(self, day: int) -> date:
        """The trading date of session ``day``: weekdays only, counted from ``start``."""
        current = self.start
        while current.weekday() >= 5:
            current += timedelta(days=1)
        step = 1 if day >= 0 else -1
        for _ in range(abs(day)):
            current += timedelta(days=step)
            while current.weekday() >= 5:
                current += timedelta(days=step)
        return current

    def stamp(self, minute: int | None = None) -> str:
        """The simulated time, such as ``2026-01-05 10:15 ET``.

        Returns:
            The label.
        """
        at = self.book.minute if minute is None else minute
        day, offset = divmod(at, SESSION_MINUTES)
        clock = datetime(2000, 1, 1, 9, 30) + timedelta(minutes=offset)
        return f"{self._date(day).isoformat()} {clock:%H:%M} ET"

    @property
    def day(self) -> int:
        """The session in progress, from 0."""
        return self.book.minute // SESSION_MINUTES

    # The Broker interface.

    def clock(self) -> MarketClock:
        day = self.day
        return MarketClock(
            now=self.stamp(),
            is_open=True,
            next_open=f"{self._date(day + 1).isoformat()} 09:30 ET",
            next_close=f"{self._date(day).isoformat()} 16:00 ET",
        )

    def quote(self, symbol: str) -> Quote:
        name = symbol_name(symbol)
        bid, ask = self._spread(self.price(name))
        return Quote(symbol=name, bid=bid, ask=ask, at=self.stamp())

    def bars(self, symbol: str, timeframe: Timeframe, limit: int) -> list[Bar]:
        name = symbol_name(symbol)
        size = TIMEFRAME_MINUTES[timeframe]
        now = self.book.minute
        bars: list[Bar] = []
        day = now // SESSION_MINUTES
        # Newest first. A bar never spans two sessions, and the current one holds
        # the minutes so far, up to and including now.
        while len(bars) < limit and day >= -WARMUP_DAYS:
            base = day * SESSION_MINUTES
            for begin in reversed(range(base, base + SESSION_MINUTES, size)):
                end = min(begin + size, base + SESSION_MINUTES, now + 1)
                if end > begin and len(bars) < limit:
                    bars.append(self._bar(name, begin, end))
            day -= 1
        return list(reversed(bars))

    def _bar(self, symbol: str, begin: int, end: int) -> Bar:
        """One bar over minutes ``[begin, end)``; its open is the close before ``begin``."""
        day, offset = divmod(begin, SESSION_MINUTES)
        path = self._path(symbol, day)
        if offset:
            prior = path[offset - 1][0]
        elif day > -WARMUP_DAYS:
            prior = self._path(symbol, day - 1)[-1][0]
        else:
            prior = path[0][0]
        minutes = path[offset : offset + (end - begin)]
        closes = [prior, *(price for price, _ in minutes)]
        return Bar(
            at=self.stamp(begin),
            open=prior,
            high=max(closes),
            low=min(closes),
            close=closes[-1],
            volume=sum(volume for _, volume in minutes),
        )

    def news(self, symbol: str, limit: int) -> list[NewsItem]:
        symbol_name(symbol)
        return []

    def account(self) -> Account:
        positions = []
        for symbol, holding in sorted(self.book.holdings.items()):
            qty = float(holding["qty"])
            if not qty:
                continue
            mark = self.price(symbol)
            positions.append(
                Position(
                    symbol=symbol,
                    qty=qty,
                    avg_entry_price=round(float(holding["avg_price"]), 4),
                    market_value=round(qty * mark, 2),
                    unrealized_pl=round((mark - float(holding["avg_price"])) * qty, 2),
                )
            )
        equity = self.book.cash + sum(item.market_value for item in positions)
        return Account(
            cash=round(self.book.cash, 2),
            equity=round(equity, 2),
            positions=tuple(positions),
            as_of=self.stamp(),
        )

    def orders(self, status: OrderStatus) -> list[Order]:
        chosen = [
            item
            for item in self.book.orders
            if status == "all" or (item["status"] == "open") == (status == "open")
        ]
        return [_order(item) for item in reversed(chosen)]

    def submit(
        self, symbol: str, side: Side, qty: int, type: OrderType, limit_price: float | None
    ) -> Order:
        name = symbol_name(symbol)
        self.price(name)
        record: dict[str, Any] = {
            "id": f"sim-{self.book.next_id}",
            "symbol": name,
            "side": side,
            "qty": qty,
            "type": type,
            "limit_price": limit_price,
            "status": "open",
            "filled_qty": 0,
            "filled_avg_price": None,
            "submitted_at": self.stamp(),
            "day": self.day,
        }
        self.book.next_id += 1
        self.book.orders.append(record)
        if type == "market":
            bid, ask = self._spread(self.price(name))
            self._fill(record, ask if side == "buy" else bid)
        else:
            self._try_fill(record, self.book.minute)
        return _order(record)

    def cancel(self, order_id: str) -> Order:
        for record in self.book.orders:
            if record["id"] == order_id:
                if record["status"] != "open":
                    raise BrokerError(f"Order {order_id} is already {record['status']}.")
                record["status"] = "canceled"
                return _order(record)
        raise BrokerError(f"No order {order_id}.")

    # Time.

    def advance(self, minutes: int) -> list[str]:
        """Run the market forward, filling limit orders and expiring the day's at the close.

        Returns:
            One line per order that filled or expired.
        """
        events: list[str] = []
        for _ in range(minutes):
            self.book.minute += 1
            for record in self.book.orders:
                if record["status"] != "open":
                    continue
                if record["day"] < self.day:
                    record["status"] = "expired"
                    events.append(f"Order {record['id']} expired at the close.")
                elif self._try_fill(record, self.book.minute):
                    events.append(
                        f"Order {record['id']} filled: {record['side']} {record['qty']} "
                        f"{record['symbol']} at ${record['filled_avg_price']:,.2f}."
                    )
        return events

    def _try_fill(self, record: dict[str, Any], minute: int) -> bool:
        limit = record["limit_price"]
        bid, ask = self._spread(self.price(record["symbol"], minute))
        if record["side"] == "buy" and ask <= limit:
            self._fill(record, min(ask, limit))
            return True
        if record["side"] == "sell" and bid >= limit:
            self._fill(record, max(bid, limit))
            return True
        return False

    def _fill(self, record: dict[str, Any], price: float) -> None:
        signed = record["qty"] if record["side"] == "buy" else -record["qty"]
        cost = signed * price
        if cost > self.book.cash + 1e-9:
            record["status"] = "rejected"
            return
        holding = self.book.holdings.setdefault(record["symbol"], {"qty": 0, "avg_price": 0.0})
        held = holding["qty"]
        after = held + signed
        if held == 0 or (held > 0) == (signed > 0):
            holding["avg_price"] = (held * holding["avg_price"] + signed * price) / after
        elif after and (after > 0) != (held > 0):
            # The order closed the position and opened one the other way.
            holding["avg_price"] = price
        holding["qty"] = after
        if not after:
            holding["avg_price"] = 0.0
        self.book.cash = round(self.book.cash - cost, 2)
        record.update(status="filled", filled_qty=record["qty"], filled_avg_price=price)


def _order(record: dict[str, Any]) -> Order:
    return Order(
        id=str(record["id"]),
        symbol=str(record["symbol"]),
        side=record["side"],
        qty=float(record["qty"]),
        type=record["type"],
        limit_price=record["limit_price"],
        status=str(record["status"]),
        filled_qty=float(record["filled_qty"] or 0),
        filled_avg_price=record["filled_avg_price"],
        submitted_at=str(record["submitted_at"]),
    )


# Alpaca's paper API.


def parse_credential(value: str) -> tuple[str, str]:
    """Split the ``ALPACA_KEY`` credential, ``KEY_ID:SECRET``, into its two halves.

    Returns:
        The key id and the secret key.

    Raises:
        BrokerError: When the value has no colon. The message never quotes it.
    """
    key_id, colon, secret = value.strip().partition(":")
    if not colon or not key_id or not secret:
        raise BrokerError(
            "ALPACA_KEY must be your paper key id and secret key joined by a colon, "
            "KEY_ID:SECRET. Save it again with `plural secret set ALPACA_KEY --for agent`."
        )
    return key_id, secret


def check_paper(base_url: str, data_url: str = DATA_URL) -> None:
    """Refuse any trading URL but Alpaca's paper endpoint, and any data URL but Alpaca's.

    Raises:
        ValueError: When either URL points anywhere else. This App never trades
            real money.
    """
    for url, host in ((base_url, PAPER_HOST), (data_url, DATA_HOST)):
        parts = urlsplit(url)
        if (
            parts.scheme != "https"
            or parts.hostname != host
            or parts.port is not None
            or parts.username is not None
            or parts.path not in ("", "/")
            or parts.query
            or parts.fragment
        ):
            raise ValueError(
                f"{url!r} is not https://{host}. This App only trades on Alpaca's paper "
                "endpoint, never a live account."
            )


class PaperBroker:
    """Alpaca's REST API, on the paper endpoint only. The key goes in headers, nowhere else."""

    def __init__(
        self,
        credential: str,
        *,
        base_url: str = PAPER_URL,
        data_url: str = DATA_URL,
        transport: httpx.BaseTransport | None = None,
        timeout: float = 10.0,
    ) -> None:
        check_paper(base_url, data_url)
        key_id, secret = parse_credential(credential)
        self._hidden = (key_id, secret)
        headers = {"APCA-API-KEY-ID": key_id, "APCA-API-SECRET-KEY": secret}
        options: dict[str, Any] = {
            "headers": headers,
            "timeout": timeout,
            "follow_redirects": False,
            "transport": transport,
        }
        self._trading = httpx.Client(base_url=base_url.rstrip("/"), **options)
        self._data = httpx.Client(base_url=data_url.rstrip("/"), **options)

    def __repr__(self) -> str:
        return f"PaperBroker({PAPER_HOST})"

    def close(self) -> None:
        self._trading.close()
        self._data.close()

    def _redact(self, text: str) -> str:
        for value in self._hidden:
            text = text.replace(value, "***")
        return text

    def _call(
        self,
        client: httpx.Client,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        body: dict[str, Any] | None = None,
    ) -> Any:
        try:
            response = client.request(method, path, params=params, json=body)
        except httpx.HTTPError as exc:
            raise BrokerError(
                f"Alpaca could not be reached ({type(exc).__name__}). Try again shortly."
            ) from None
        if response.status_code >= 400:
            try:
                message = str(response.json().get("message") or response.text)
            except ValueError:
                message = response.text
            raise BrokerError(
                self._redact(
                    f"Alpaca refused {method} {path} ({response.status_code}): {message[:300]}"
                )
            )
        if response.status_code == 204 or not response.content:
            return None
        return response.json()

    def clock(self) -> MarketClock:
        data = self._call(self._trading, "GET", "/v2/clock")
        return MarketClock(
            now=str(data["timestamp"]),
            is_open=bool(data["is_open"]),
            next_open=str(data["next_open"]),
            next_close=str(data["next_close"]),
        )

    def quote(self, symbol: str) -> Quote:
        name = symbol_name(symbol)
        data = self._call(
            self._data, "GET", f"/v2/stocks/{name}/quotes/latest", params={"feed": "iex"}
        )
        quote = data.get("quote") or {}
        return Quote(
            symbol=name,
            bid=float(quote.get("bp") or 0),
            ask=float(quote.get("ap") or 0),
            at=str(quote.get("t") or ""),
        )

    def bars(self, symbol: str, timeframe: Timeframe, limit: int) -> list[Bar]:
        name = symbol_name(symbol)
        # Enough calendar days back to hold `limit` bars across nights and weekends.
        sessions = math.ceil(limit * TIMEFRAME_MINUTES[timeframe] / SESSION_MINUTES)
        start = datetime.now(timezone.utc) - timedelta(days=sessions * 2 + 7)
        data = self._call(
            self._data,
            "GET",
            f"/v2/stocks/{name}/bars",
            params={
                "timeframe": timeframe,
                "limit": limit,
                "start": start.strftime("%Y-%m-%dT%H:%M:%SZ"),
                "sort": "desc",
                "feed": "iex",
            },
        )
        rows = data.get("bars") or []
        return [
            Bar(
                at=str(row["t"]),
                open=float(row["o"]),
                high=float(row["h"]),
                low=float(row["l"]),
                close=float(row["c"]),
                volume=int(row["v"]),
            )
            for row in reversed(rows)
        ]

    def news(self, symbol: str, limit: int) -> list[NewsItem]:
        name = symbol_name(symbol)
        data = self._call(
            self._data, "GET", "/v1beta1/news", params={"symbols": name, "limit": limit}
        )
        return [
            NewsItem(
                at=str(item.get("created_at") or ""),
                headline=str(item.get("headline") or ""),
                summary=str(item.get("summary") or ""),
                source=str(item.get("source") or ""),
                url=str(item.get("url") or ""),
            )
            for item in data.get("news") or []
        ]

    def account(self) -> Account:
        account = self._call(self._trading, "GET", "/v2/account")
        rows = self._call(self._trading, "GET", "/v2/positions") or []
        positions = tuple(
            Position(
                symbol=str(row["symbol"]),
                qty=float(row["qty"]),
                avg_entry_price=float(row["avg_entry_price"]),
                market_value=float(row["market_value"]),
                unrealized_pl=float(row["unrealized_pl"]),
            )
            for row in rows
        )
        return Account(
            cash=float(account["cash"]),
            equity=float(account["equity"]),
            positions=positions,
            as_of=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        )

    def orders(self, status: OrderStatus) -> list[Order]:
        rows = self._call(
            self._trading, "GET", "/v2/orders", params={"status": status, "limit": 50}
        )
        return [_alpaca_order(row) for row in rows or []]

    def submit(
        self, symbol: str, side: Side, qty: int, type: OrderType, limit_price: float | None
    ) -> Order:
        body: dict[str, Any] = {
            "symbol": symbol_name(symbol),
            "qty": str(qty),
            "side": side,
            "type": type,
            "time_in_force": "day",
        }
        if limit_price is not None:
            body["limit_price"] = f"{limit_price:.2f}"
        return _alpaca_order(self._call(self._trading, "POST", "/v2/orders", body=body))

    def cancel(self, order_id: str) -> Order:
        if not re.fullmatch(r"[A-Za-z0-9-]{1,64}", order_id):
            raise BrokerError(f"{order_id!r} is not an order id.")
        self._call(self._trading, "DELETE", f"/v2/orders/{order_id}")
        return _alpaca_order(self._call(self._trading, "GET", f"/v2/orders/{order_id}"))


def _alpaca_order(row: dict[str, Any]) -> Order:
    def number(key: str) -> float | None:
        value = row.get(key)
        return None if value in (None, "") else float(value)

    return Order(
        id=str(row["id"]),
        symbol=str(row["symbol"]),
        side=row["side"],
        qty=float(row.get("qty") or 0),
        type=row.get("type") or row.get("order_type") or "market",
        limit_price=number("limit_price"),
        status=str(row["status"]),
        filled_qty=float(row.get("filled_qty") or 0),
        filled_avg_price=number("filled_avg_price"),
        submitted_at=str(row.get("submitted_at") or ""),
    )


__all__ = [
    "DATA_URL",
    "PAPER_URL",
    "SESSION_MINUTES",
    "SIM_STOCKS",
    "Account",
    "Bar",
    "Broker",
    "BrokerError",
    "FakeBroker",
    "MarketClock",
    "NewsItem",
    "Order",
    "PaperBroker",
    "Position",
    "Quote",
    "SimBook",
    "check_paper",
    "parse_credential",
    "symbol_name",
]
