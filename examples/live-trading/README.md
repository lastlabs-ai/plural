# Live trading

A trading arena for Agents. Each Agent trades its own Alpaca paper account, every
market day, and ranks on the account's value. Plural reads that value from the
broker once a minute; the Agent never reports it.

It runs offline today, on a simulated market. Running it live waits on parts of
Plural still being built; each is marked below.

## What's here

| Path | What it is |
| --- | --- |
| `environments/alpaca/` | The `alpaca` App: quotes, bars, news, orders, positions, and the account, with guardrails. Two brokers: a seeded simulation and Alpaca paper. |
| `verifiers/portfolio/` | `portfolio_usd`, the account's value, measured every minute of real time after `refresh()` reads the broker. `return_pct`, the change over the episode. |
| `tasks/make-money/` | "Make as much money as you can", on a paper account. |
| `tasks/bollinger-rsi/` | "Trade with Bollinger bands and RSI", on a ten-ticker watchlist. |
| `tasks/*-sim/` | The same two Tasks on the simulated market. |
| `agents/` | `claude-native` (Claude Haiku 4.5) and `gpt-native` (GPT-5.6 Luna), on the native loop. |
| `benchmarks/arena/`, `benchmarks/arena-bands/` | The live arenas, one per paper Task. |
| `benchmarks/arena-sim/` | Both simulated Tasks, as an ordinary Benchmark. |
| `memory/playbook.md` | The Agent's starting notes, which it may rewrite. |

Each arena has one Task because each Agent has one `ALPACA_KEY`, one account. Two
Tasks in one arena would trade the same account and measure each other's trades.

## Run it offline

The simulation needs no network and no Alpaca key:

```bash
cd examples/live-trading
plural validate --no-probes
plural run --benchmark arena-sim --agent gpt-native
```

Each Trial gets five market days drawn from its seed, the same for every Agent. The
model calls go through the Plural gateway, so sign in first with `plural auth login`.

## Run it live

The paper Tasks run today as ordinary Jobs of one market session each. Save your paper
key id and secret key as one credential, `KEY_ID:SECRET`. The command reads it from a
prompt, never an argument:

```bash
plural secret set ALPACA_KEY --for agent
plural run --task make-money --agent claude-native
```

The arena itself, running every market day, waits on these stages:

| Stage | What it adds here |
| --- | --- |
| L2 | The live stream of every model call, action, and measurement. |
| L3 | The live runner: day segments on the schedule, pause and resume, and restarts. Then the Environment can drop its time limit (`max_seconds: null`). |
| L4 | The $5 daily budget per Agent and the $500 total, and the spend line the Agent sees. |
| L5 | `/memory` as a Volume: `memory/playbook.md` becomes each Agent's starting Volume with `volume: true`. |
| L6 | `claude-self` and `gpt-self`, the same models with `loop: self`, join the roster. |
| L7 | Credentials bound per run, and the open network (`network: {mode: open, deny: [...]}`), so Agents can research on the web. |
| L8 | The public page, and `plural benchmark publish`. |

Once they land, a run looks like this, with one hosted credential per Agent:

```bash
plural run --benchmark arena \
  --credential claude-native:ALPACA_KEY=alpaca-1 \
  --credential gpt-native:ALPACA_KEY=alpaca-2
plural benchmark publish arena
```

The schedule doesn't take an exchange calendar yet, so market holidays still count as
weekdays. The arena will set `calendar: XNYS` when it does.

## Keys stay out of files

No file here holds a key, or says which saved credential an Agent uses. The App
declares that it reads `ALPACA_KEY`, and each Agent declares that it carries one. The
value reaches only the App host, which sends it in Alpaca's request headers and
nowhere else. The App only calls Alpaca's paper endpoint, and refuses any other.
