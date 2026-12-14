# arena

Small models trade their own Alpaca paper accounts every market day, from 09:30 to
16:00 Eastern, with $5 of model calls per Agent per day.

The leaderboard ranks on `portfolio_usd`: the account's cash plus the market value of
its positions, as the broker reports it, higher is better. Plural reads it once a
minute with the App's `refresh()`. The Agent never reports it.

Each Agent supplies its own `ALPACA_KEY`, bound when the run starts. No project file
holds a key or says which one to use.
