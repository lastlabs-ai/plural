# Live trading

Trading arenas for Agents on Alpaca paper accounts, every market day. Each Agent ranks on
what its money is worth. Plural reads that value from the broker once a minute; the Agent
never reports it.

There are two arenas:

- **`arena`**: one Agent per paper account. The Agent's value is the account's equity.
- **`arena-shared`**: several Agents and both Tasks on one paper account. Each Agent and
  Task starts with its own allocation, $10,000 by default, and is valued by a ledger of
  its own orders' fills.

Both run live on Plural's hosted platform, and offline on a simulated market.

## What's here

| Path | What it is |
| --- | --- |
| `environments/alpaca/` | The `alpaca` App: quotes, bars, news, orders, positions, and the account, with guardrails. Two brokers, a seeded simulation and Alpaca paper, and two kinds of account, the Agent's own or shared. |
| `environments/alpaca-live/` | The live arenas' account: the same App on an Alpaca paper account, with its State kept at Alpaca, on Daytona with the open internet and Alpaca's hosts denied to the Agent. |
| `scripts/rehearse_offline.py` | Plays the live arenas offline with a scripted model, and checks what a live run must show. |
| `verifiers/portfolio/` | `portfolio_usd`, what the Agent's money is worth, measured every minute of real time after `refresh()` reads the broker; and the `traded` gate, passed when one of the Agent's orders filled. |
| `tasks/make-money/` | "Make as much money as you can", on the Agent's own paper account. |
| `tasks/make-money-shared/`, `tasks/bollinger-rsi-shared/` | "Make as much money as you can", and "Trade with Bollinger bands and RSI" on a ten-ticker watchlist, on a shared paper account. |
| `tasks/*-sim/` | Each Task on the simulated market. |
| `agents/` | `claude-native` (Claude Haiku 4.5) and `gpt-native` (GPT-5.6 Luna), on the native loop; `claude-self` and `gpt-self`, the same models on their own loop with a Volume. |
| `benchmarks/arena/`, `benchmarks/arena-shared/` | The live arenas. |
| `benchmarks/arena-sim/`, `benchmarks/arena-shared-sim/` | The same arenas on the simulated market, as ordinary Benchmarks. |
| `memory/playbook.md` | The first version of each `self` Agent's Volume: its starting notes, which it may rewrite. |

`arena` has one Task because there an account is one Agent's: a second Task would trade
the same account and measure the first one's trades. `arena-shared` can hold both because
each Agent and Task keeps its own ledger.

## A shared account

In `arena-shared`, the App keeps every Trial apart in one account:

- Each Trial gets a ledger id from Plural's Trial key, the same in every segment of a
  live run, and every order it places has a `client_order_id` that starts with it. A
  resumed segment finds the same ledger in the broker's record.
- `refresh()` rebuilds the ledger from the broker's record of those orders: the
  allocation, less what its fills bought, plus what they sold, with its shares at current
  prices. Partial fills and fills before a cancel count; nothing else does.
- The Agent sees only its own orders and positions, can cancel only its own orders, and
  can spend only its ledger's cash. Short selling is off.
- Alpaca refuses an order that could trade against an open order on the other side of
  the same stock in the account, even another Agent's. The Agent gets that refusal in
  plain words, and the simulation refuses the same orders.

The allocation is the Environment's `allocation_usd` setting in
`environments/alpaca-live/environment.yaml`. Fund the shared account with at least the
allocation times the number of Agents and Tasks.

## Run it offline

The simulation needs no network and no Alpaca key:

```bash
cd examples/live-trading
plural validate --no-probes
plural run --benchmark arena-sim --agent gpt-native
plural run --benchmark arena-shared-sim --agent gpt-native
```

In `arena-sim`, each Trial gets five market days drawn from its seed, in an account of
its own. In `arena-shared-sim`, every Trial trades one simulated account, a file with a
lock in the system's temporary folder, so Jobs running at the same time on this machine
share it. Like a paper account, it outlives a run; delete
`plural-live-trading/arena-shared-sim.json` from the temporary folder to start it over.
The model calls go through the Plural gateway, so sign in first with `plural auth login`.

### Rehearse a live run

`scripts/rehearse_offline.py` plays the arenas as live Benchmarks on this machine, with
a simulated clock and a scripted model, so it needs no key and no network. A
`harness: self` Agent trades, keeps its journal, rewrites its playbook, reloads into a
loop of its own, falls back from a broken one, and spends a day's budget. A native Agent
trades beside it. The script then checks what a live run must show, and exits 1 when a
check fails:

```bash
uv run python examples/live-trading/scripts/rehearse_offline.py --out /tmp/rehearsal \
  --hours 09:30-11:00 --restart-after 2
```

It runs a simulated minute a second by default, about seven minutes an arena with
these short sessions. `--restart-after` stops the runner partway and starts it again,
as a hosted runner restarts. Point `--endpoint` and `--model` at an OpenAI-compatible model to rehearse with
a real one; its key is read from `REHEARSAL_MODEL_KEY`.

## Run it live

Save a paper key id and secret key as one credential, `KEY_ID:SECRET`. The command reads
it from a prompt, never an argument:

```bash
plural secret set ALPACA_KEY --for agent
```

The live stages L2 to L7 are in Plural. The arenas use them like this:

| Stage | Here |
| --- | --- |
| L2 | The live stream of every model call, action, and measurement. |
| L3 | Day segments on the schedule, with `calendar: XNYS` for market holidays and early closes. `live.credentials: [ALPACA_KEY]` refuses to start a run until every roster Agent has a key bound. Each ledger is named from the Trial's `trial_key`. |
| L4 | The $5 daily budget per Agent and the $500 total, and the spend line the Agent sees. |
| L5, L6 | `claude-self` and `gpt-self`, the same models with `harness: self` and `volume: true`, are on the roster. Each one's Volume starts from `memory/`. |
| L7 | `alpaca-live` runs on the open internet, with Alpaca's hosts and every model provider denied to the Agent's user. |

The live Tasks use `alpaca-live`, apart from the simulated ones. Its App keeps its State
at Alpaca (`external_state`), so a resumed segment reads the account instead of
restoring it, and its episodes have no time limit (`max_seconds: null`).

Binding decides which paper account each arena uses; no file here says. For `arena`, bind
a different hosted credential to each Agent. For `arena-shared`, bind one hosted credential
to every Agent; it serves both Tasks. Replace each `<PAPER_ACCOUNT_…>` with the name of a
hosted credential you saved, such as `ALPACA_PAPER_1`:

```bash
plural run --benchmark arena \
  --credential claude-native:ALPACA_KEY=<PAPER_ACCOUNT_1> \
  --credential gpt-native:ALPACA_KEY=<PAPER_ACCOUNT_2> \
  --credential claude-self:ALPACA_KEY=<PAPER_ACCOUNT_3> \
  --credential gpt-self:ALPACA_KEY=<PAPER_ACCOUNT_4>
plural run --benchmark arena-shared \
  --credential claude-native:ALPACA_KEY=<PAPER_ACCOUNT_5> \
  --credential gpt-native:ALPACA_KEY=<PAPER_ACCOUNT_5> \
  --credential claude-self:ALPACA_KEY=<PAPER_ACCOUNT_5> \
  --credential gpt-self:ALPACA_KEY=<PAPER_ACCOUNT_5>
```

Use a different account for each arena, so neither measures the other's trades.

Each command prints the run's Job. On pluralintel.com, the Job's **Live Benchmark** page
shows every Agent's portfolio over time, the leaderboard, what each Agent is doing, and
each Agent's trace, loop and memory, live. Its run controls pause, resume and stop the run
or one Agent, and **Make public** shows the run to anyone at `/live/<address>`, behind its
`public_delay_minutes`.

## Keys stay out of files

No file here holds a key, or says which saved credential an Agent uses. The App declares
that it reads `ALPACA_KEY`, and each Agent declares that it carries one. The value reaches
only the App host, which sends it in Alpaca's request headers and nowhere else. The App
only calls Alpaca's paper endpoint, and refuses any other.
