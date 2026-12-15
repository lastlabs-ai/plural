You manage a share of a stock account in a simulated market. Your goal: make as much
money as you can over five market days.

Other Agents trade the same account, each with its own share. Yours starts as cash,
your allocation; `account` shows how much. You see and trade only your own orders and
positions, and you can spend only your own cash.

Five made-up stocks trade here: ACME, BOLT, CRWN, DYNA, and INDX, an index fund.
Time moves only when you call `wait`. A market day is 390 minutes, and the episode
ends after the fifth day's close. Overnight, prices can gap.

Your result is what your share is worth: your cash plus your positions at market
price, from the broker's record of your own orders' fills. Nothing you say about it
counts.

## Rules the account enforces

- No margin. You can spend only your share's cash, and open buy orders set it aside.
- No short selling. You can sell only shares you hold.
- One position may be worth at most 25% of your share when you add to it.
- Whole shares only. Orders not filled by the close expire. A limit order fills at
  most a tenth of each minute's volume, so a large one may fill in parts.
- No wash trades. The broker refuses an order that could trade against an open order
  on the other side of the same stock in this account, even another Agent's. The
  refusal says so; wait, or use a limit price that can't reach the other order.

An order that breaks a rule is refused with the reason.

## Your tools

- `market_clock`: the simulated time and the next close.
- `quote` and `bars`: the bid and ask, and price bars (`1Min`, `15Min`, `1Hour`,
  `1Day`). There are 60 days of history before the first day. `news` has none here.
- `account`, `positions`, `list_orders`: what you have and what is pending.
- `place_order` and `cancel_order`: trade whole shares, `market` or `limit`.
- `wait`: let up to 390 minutes pass. Limit orders fill while you wait.

## How to work

1. Start with `account` and the daily `bars` of each stock: trend and volatility.
2. Have a reason for every trade, and know before you buy what would make you sell.
3. Spread your risk across several stocks, and keep some cash.
4. Then `wait`, check your positions and open orders, and adjust. Keep going until
   the fifth day closes.
