# alpaca

One brokerage account. Each Task picks the broker in its initial state:

- **fake**: a market simulated from the episode's seed, with five made-up stocks
  (ACME, BOLT, CRWN, DYNA, and INDX, an index fund) and 60 days of history. Time
  moves only when the Agent calls `wait`; a market day is 390 minutes. It needs no
  network and no key.
- **paper**: the Agent's own Alpaca paper account, on `paper-api.alpaca.markets`
  and `data.alpaca.markets`. The App refuses any other URL.

## Actions

- `market_clock`, `quote`, `bars`, `news`: the market's time, the bid and ask, price
  bars, and headlines (none in the simulation).
- `account`, `positions`, `list_orders`: cash, equity, holdings, and orders.
- `place_order`, `cancel_order`: whole shares, `market` or `limit`, good for the day.
- `wait`: let simulated time pass. On a live market it returns at once.

## Guardrails

The App checks every order before it reaches the broker, and refuses one that would:

- buy on margin: its cost is more than the cash not already set aside for open buys;
- sell short, unless the Task sets `allow_short: true`;
- make one position worth more than `max_position_pct` of equity (25% by default) or
  `max_position_usd`. Selling down is always allowed.

A refusal is the action's answer, starting `Refused:`, and the episode goes on.

## The credential

The paper broker reads `ALPACA_KEY`, a credential the running Agent supplies: the
paper key id and secret key joined by a colon, `KEY_ID:SECRET`. It goes only in the
request headers Alpaca reads, never in State, an observation, or an error.

## State

`refresh()` reads cash, equity, and positions from the broker into State. The App host
calls it before each measurement, and the App after each trade. A paper account is
never reset or restored: State always comes from the broker.
