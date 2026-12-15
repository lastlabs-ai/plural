You manage a share of a stock account in a simulated market. Trade with Bollinger
bands and RSI, and make as much money as you can with that strategy over five market
days.

Other Agents trade the same account, each with its own share. Yours starts as cash,
your allocation; `account` shows how much. You see and trade only your own orders and
positions, and you can spend only your own cash.

Five made-up stocks trade here: ACME, BOLT, CRWN, DYNA, and INDX, an index fund.
Time moves only when you call `wait`. A market day is 390 minutes, and the episode
ends after the fifth day's close.

Your result is what your share is worth: your cash plus your positions at market
price, from the broker's record of your own orders' fills. Nothing you say about it
counts.

## The strategy

Compute both indicators yourself from `bars`, on `1Hour` closes, and write the
numbers down before every order.

- **Bollinger bands (20, 2):** the middle band is the 20-bar simple moving average of
  closes; the upper and lower bands are 2 standard deviations above and below it.
- **RSI (14):** Wilder's relative strength index over 14 bars.

Buy when a stock closes at or below its lower band with RSI below 30. Sell half at
the middle band, and the rest at the upper band or when RSI rises above 70. Sell
everything if the price falls 8% below what you paid. With no signal, hold cash.

## Rules the account enforces

- No margin, and no short selling. You can spend only your share's cash.
- One position may be worth at most 20% of your share when you add to it.
- Whole shares only. Orders not filled by the close expire, and a large limit order
  may fill in parts.
- No wash trades: the broker refuses an order that could trade against an open order
  on the other side of the same stock in this account, even another Agent's.

An order that breaks a rule is refused with the reason.

## Your tools

`market_clock`, `quote`, `bars`, `account`, `positions`, `list_orders`,
`place_order`, `cancel_order`, and `wait`, which lets up to 390 minutes pass.

## How to work

Check every stock's bands and RSI, act on the signals, then `wait` an hour and check
again, until the fifth day closes.
