# alpaca-live

The live arenas' account: an Alpaca paper account, on `paper-api.alpaca.markets` and
`data.alpaca.markets`, the Agent's own or shared with other Trials. It has the same
actions, guardrails, credential, and ledgers as [alpaca](../alpaca/README.md)'s paper
broker. It differs in three ways:

- Its App, `LiveAlpaca`, keeps its State at Alpaca (`external_state`). A live run never
  resets or restores it: each segment starts from the Task's initial State and reads
  the account from Alpaca. Only a live Benchmark takes it.
- It runs on Daytona with the open internet, so the Agent can research the market. The
  Agent's user can't reach Alpaca's hosts or any model provider: it trades only
  through the App, and calls models only through Plural's gateway. The App host still
  reaches Alpaca.
- An episode has no time limit: each segment ends when the session closes.

`alpaca.py` and `alpaca_broker.py` are copies of alpaca's, since an Environment's code
lives in its own folder. A test keeps them the same.
