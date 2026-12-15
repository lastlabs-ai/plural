# arena-shared

Small models trade shares of one Alpaca paper account every market day, from 09:30
to 16:00 Eastern: every roster Agent, on both Tasks, with and without a given
strategy.

Each Agent and Task starts with its own allocation, the Environment's
`allocation_usd` ($10,000). Every order carries a `client_order_id` tagged with its
Trial, and the App builds each Trial's ledger only from the fills of its own orders,
valued at current prices. That ledger is what `portfolio_usd` measures and the
leaderboard ranks. An Agent sees only its own orders and positions, can spend only
its own cash, and can't sell short. When Alpaca refuses an order as a potential wash
trade against another Agent's open order, the Agent is told so in plain words.

Bind one hosted `ALPACA_KEY` credential to every roster Agent when the run starts.
Fund the account with at least the allocation times the number of Agents and Tasks.
