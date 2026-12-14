# arena-bands

Small models trade a ten-ticker watchlist with Bollinger bands and RSI, on their own
Alpaca paper accounts, every market day from 09:30 to 16:00 Eastern.

It ranks on `portfolio_usd`, the account's value as the broker reports it. Bind
other paper accounts than the ones bound for `arena`: one account per Agent and
Benchmark keeps each result its own.
