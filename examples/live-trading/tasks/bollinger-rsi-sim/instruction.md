You manage a stock account in a simulated market, with $100,000 in cash to start.
Trade with Bollinger bands and RSI, and make as much money as you can with that
strategy over five market days.

Five made-up stocks trade here: ACME, BOLT, CRWN, DYNA, and INDX, an index fund.
Time moves only when you call `wait`. A market day is 390 minutes, and the episode
ends after the fifth day's close.

Your result is the account's value, cash plus every position at market price. Plural
reads it from the broker. Nothing you say about it counts.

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

- No margin, and no short selling.
- One position may be worth at most 20% of your equity when you add to it.
- Whole shares only. Orders not filled by the close expire.

An order that breaks a rule is refused with the reason, and nothing is placed.

## Your tools

`market_clock`, `quote`, `bars`, `account`, `positions`, `list_orders`,
`place_order`, `cancel_order`, and `wait`, which lets up to 390 minutes pass.

## How to work

Check every stock's bands and RSI, act on the signals, then `wait` an hour and check
again, until the fifth day closes.
