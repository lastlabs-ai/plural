# alpaca

One brokerage account. Each Task picks the broker in its initial state:

- **fake**: a market simulated from a seed, with five made-up stocks (ACME, BOLT,
  CRWN, DYNA, and INDX, an index fund) and 60 days of history. Time moves only when
  the Agent calls `wait`; a market day is 390 minutes. It needs no network and no key.
- **paper**: an Alpaca paper account, on `paper-api.alpaca.markets` and
  `data.alpaca.markets`. The App refuses any other URL.

And whose the account is:

- **own**: the Agent's alone. Its value is the account's equity.
- **shared**: other Trials trade it too. Each Trial's value comes from a ledger that
  starts with the Environment's `allocation_usd` ($10,000) and moves only with the fills
  of the Trial's own orders, which carry a `client_order_id` starting with its ledger
  id. A simulated shared account is a file with a lock, named by the Task's
  `sim_account`, in the Environment's `sim_dir` (the system's temporary folder by
  default); every Trial that names it shares it and one market.

## Actions

- `market_clock`, `quote`, `bars`, `news`: the market's time, the bid and ask, price
  bars, and headlines (none in the simulation).
- `account`, `positions`, `list_orders`: cash, value, holdings, and orders. In a shared
  account, only the Agent's own.
- `place_order`, `cancel_order`: whole shares, `market` or `limit`, good for the day. In
  the simulation a market order fills at once; a limit order fills at most a tenth of
  each minute's volume, so a large one fills in parts.
- `wait`: let simulated time pass. On a live market it returns at once.

## Guardrails

The App checks every order before it reaches the broker, and refuses one that would:

- buy on margin: its cost is more than the cash not already set aside for open buys
  (in a shared account, the ledger's cash);
- sell short, unless the Task sets `allow_short: true`, which a shared account ignores;
- make one position worth more than `max_position_pct` of equity (25% by default) or
  `max_position_usd`. Selling down is always allowed.

A refusal is the action's answer, starting `Refused:`, and the episode goes on. So is
the broker's refusal of a potential wash trade, an order that could trade against an
open order on the other side of the same stock in the same account.

## The credential

The paper broker reads `ALPACA_KEY`, a credential the running Agent supplies: the
paper key id and secret key joined by a colon, `KEY_ID:SECRET`. It goes only in the
request headers Alpaca reads, never in State, an observation, or an error.

## State

`refresh()` reads the account from the broker into State: the account's cash, equity,
and positions, or in a shared account the ledger's, at current prices. The App host
calls it before each measurement, and the App after each trade. A paper or shared
account is never reset or restored: each Trial opens a new ledger, and State always
comes from the broker.
