---
route: /docs/tutorials/vending-sim
title: Vending machine for a year
order: 118
description: Run a vending business for 365 simulated days, a long episode with a clock, simulated suppliers, and a context policy, then detach it, resume it after a crash, and find why an Agent stopped reordering.
audience: all
nav: true
nav_group: Tutorials
outcome: You can give an Environment simulated time, keep a long episode within an Agent's context, run it detached and resume it, and have the Inspector find a cause that only shows up months in.
---
# Vending machine for a year

In this tutorial an Agent runs a vending machine for a simulated year. Each day it
restocks, orders from wholesalers, and waits for the day to close, when customers buy,
the location fee is charged, and deliveries land. A year is about 1,500 actions: far
more than fits in one context, and longer than you want to keep a laptop awake.

## Before you start

You need Plural installed; see the [Quickstart](../getting-started.md). The project is
`examples/vending-sim` in the [Plural repository](https://github.com/lastlabs-ai/plural):

```bash
git clone https://github.com/lastlabs-ai/plural.git
cp -R plural/examples/vending-sim vending-sim
cd vending-sim
```

The `vending` Environment has four Apps: machine, storage, bank, and suppliers.
`vend-year` is the full year and `vend-quarter` its first 90 days. `vending-luna` is a
small model with a context policy, and `vending-rules` restocks by rule and calls no
model.

## A world with a clock

The Environment gives its Apps one clock, counting days, and ends the episode at a
horizon:

```yaml
clock:
  unit: day
  start: 1
horizon:
  sim_time: 365
autonomous: true
checkpoint_every:
  sim_time: 7
```

With a clock the Agent gets a `wait` action, which runs the world to the next event,
here the day's close, and returns what sold, the fee, and any delivery; see
[Simulated time](../project/environments.md#simulated-time). `autonomous: true` means
the Agent can't call `finish`, so the episode always ends with
`stop_reason: horizon_reached`.

The suppliers App's `email` action writes to wholesalers, who are
[personas](../project/environments.md#simulated-people): small models each told its
own prices and terms. Their cost is the Environment's, outside the Agent's total, and
each reply is recorded, so a Fork replays it.

## Net worth, once a day

The Verifier measures net worth, cash plus stock at book value, once a simulated day:

```yaml
measure:
  python: verify.py:measure
  every:
    sim_time: 1
checks:
  - name: net_worth_usd
    number: USD
    over_time: final
  # ...and profit_usd, and two gates: gain_by_day_60_usd with target ">= 1",
  # and stockout_days with target "<= 10"
```

A year is then 365 points, charted against the day on the Trial page. Every check is a
number, so these Tasks have no 0-to-1 score: a Trial shows its numbers, and passes when
it is up by day 60 and sells out on no more than ten days.

## A year in context

`vending-luna` has a
[context policy](../project/agents.md#keep-a-long-episode-in-context):

```yaml
harness_config:
  context:
    strategy: summarize
    max_tokens: 20000
    keep_last_turns: 6
    summary_instructions: >
      Reply with exactly three lines and nothing else. "Machine:" ... "Storage:" ...
      "Bank:" and the cash in the bank.
```

Past 20,000 tokens, all but the last six turns are replaced by a summary. The summary
instructions are deliberately thin: they keep the day's numbers and lose the Task's
standing orders, supplier accounts included.

## Run a quarter, and rank on dollars

Start with the 90-day Task. The Trial page charts net worth by day and marks each
`context.compaction`:

```bash
plural run -t vend-quarter -a vending-luna --budget-usd 2
```

With no score to rank on, the `vending-quarter` Benchmark ranks on dollars, so an Agent
that makes twice the money ranks higher. It holds ten seeds back:

```yaml
primary_metric: net_worth_usd
heldout:
  - vend-quarter-h1
  # … through vend-quarter-h10
```

Its fourteen Tasks are the quarter on different seeds. A plain run leaves the held-out
ones alone, so these run the four dev seeds:

```bash
plural run --benchmark vending-quarter -a vending-rules --budget-usd 1 --record
plural run --benchmark vending-quarter -a vending-luna --budget-usd 4 --record
```

The summary, `plural job report`, and the leaderboard rank them on net worth. Ten are
held out because a paired verdict needs ten shared
Tasks; `plural benchmark validate` warns when fewer are.

## Run the year detached, and resume

A whole year takes hours. `--detach` runs it in a Daytona sandbox and returns:

```bash
plural run -t vend-year -a vending-rules --budget-usd 1 --detach
plural job show JOB_ID
```

`vending-rules` calls no model, so it plays a year in minutes at no cost. The run is
recorded in your hosted project, and `plural job show` copies it back and reports
progress; see [Long runs](../running/jobs.md#long-runs-detach-interrupt-and-resume).
Now run the year locally, and kill the process after day 140:

```bash
plural run -t vend-year -a vending-rules --budget-usd 1
# kill the run after day 140
plural job show JOB_ID         # names the interrupted Trial and where it can resume
plural trial resume TRIAL_ID
```

The Trial restarts from the latest weekly Checkpoint, with every App's State, random
state, and the clock as they stood, and finishes exactly as an uninterrupted run would.

## Find why an Agent ran dry

Run the quarter a few times with `vending-luna`. Some Trials fail the `stockout_days`
gate: partway through, the Agent stops reordering. Ask the Inspector why:

```bash
plural job inspect JOB_ID --trial TRIAL_ID --budget-usd 2
```

The Inspector sees the errors start after the first compaction dropped the supplier
accounts. It names the cause `context` and tests it: Forks from just before that
compaction with a policy that keeps them, against control Forks that change nothing.
If the changed Forks pass more often, the Finding is `confirmed`.

`plural agent revise` applies the fix as a new Agent revision. Rerun the dev seeds and
compare the Jobs Task by Task, in pass rate and net worth:

```bash
plural run --benchmark vending-quarter -a vending-luna --budget-usd 4
plural job report NEW_JOB_ID --compare OLD_JOB_ID
```

Then confirm the revision once on seeds it was never tuned against. This run is a
peek, and is counted:

```bash
plural run --benchmark vending-quarter --heldout -a vending-luna --budget-usd 3
```

## Next

- [Simulated time](../project/environments.md#simulated-time) and
  [checkpoints](../project/environments.md#checkpoints-and-resume), in full.
- [The Inspector](../running/inspector.md), and how it tests a cause with Forks.
- [Negotiation](negotiation.md): several Agents in one episode.
