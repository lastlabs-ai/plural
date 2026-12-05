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

In this tutorial an Agent runs a vending machine for a simulated year. Each day it checks
the machine and storage, restocks, orders from wholesalers, and waits for the day to
close. Customers buy what is in the machine, the location fee comes out of the bank, and
deliveries land in storage when they are due. Nothing happens unless the Agent waits, and
nothing ends until day 365.

A year is about 1,500 actions, far more than fits in one context, and longer than you
want to keep a laptop awake for.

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
here the day's close, and returns what sold, the fee, and any delivery. The machine App books that close with `self.schedule(...)` and applies it in
`advance(until)`; see [Simulated time](../project/environments.md#simulated-time).
`autonomous: true` means the Agent can't call `finish`, so the episode always runs to
the horizon and ends with `stop_reason: horizon_reached`.

## Suppliers who answer email

The suppliers App's `email` action lets the Agent write to each wholesaler. The answers
come from [personas](../project/environments.md#simulated-people), small models each
told its own prices and terms. What they cost is the Environment's cost, shown on the
Trial page as *Simulated people*, outside the Agent's total. Each reply is recorded in
the Trial, so a Fork replays it rather than asking the model again.

## Net worth, once a day

The Verifier measures net worth, cash plus stock at book value, once a simulated day
rather than after every action:

```yaml
measure:
  python: verify.py:measure
  every:
    sim_time: 1
metrics:
  - name: net_worth_usd
    kind: running
    direction: higher
    unit: USD
    aggregate: final
  # ...and two gates: profitable_by_day_60, and stockout_days with target "<= 10"
```

A year is then 365 points however many actions the Agent takes, charted against the day
on the Trial page. A Trial passes when it is profitable by day 60 and sells out on no
more than ten days.

## A year in context

`vending-luna` runs on a small model with a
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

Once the conversation passes 20,000 tokens, all but the last six turns are replaced by a
summary. The summary instructions are deliberately thin: they keep the day's numbers and
lose the Task's standing orders, supplier accounts included.

## Run a quarter, and rank on dollars

Start with the 90-day Task. On the Trial page, the chart shows net worth by day, and
the episode marks each `context.compaction`:

```bash
plural run -t vend-quarter -a vending-luna --budget-usd 2
```

A score between 0 and 1 says whether the quarter reached its profit target; it can't
say that one Agent made twice the money. The `vending-quarter` Benchmark ranks on the
dollar metric instead, and holds ten seeds back:

```yaml
primary_metric: net_worth_usd
heldout:
  - vend-quarter-h1
  # … through vend-quarter-h10
```

Its fourteen Tasks are the quarter on different seeds: day 1 falls on another weekday,
or the machine's `customers` draws another run of customers. A plain run leaves the
held-out seeds alone, so these run the four dev seeds, once per Agent:

```bash
plural run --benchmark vending-quarter -a vending-rules --budget-usd 1 --record
plural run --benchmark vending-quarter -a vending-luna --budget-usd 4 --record
```

The run summary, `plural job report`, and the Benchmark's leaderboard rank the two on
net worth, higher first, with the score beside it. Ten are held out because a paired
verdict needs ten shared Tasks; `plural benchmark validate` warns when fewer are.

## Run the year detached, and resume

A whole year takes hours. `--detach` runs it in a Daytona sandbox and returns:

```bash
plural run -t vend-year -a vending-rules --budget-usd 1 --detach
plural job show JOB_ID
```

`vending-rules` calls no model, so it plays a year in minutes at no cost. The detached
run records the Job in your hosted project with a key minted for that Job alone, and
`plural job show` copies it back and says how far it has got; see
[Long runs](../running/jobs.md#long-runs-detach-interrupt-and-resume).

Now run the year locally, and kill the process partway, after day 140:

```bash
plural run -t vend-year -a vending-rules --budget-usd 1
# kill the run after day 140
plural job show JOB_ID         # names the interrupted Trial and where it can resume
plural trial resume TRIAL_ID
```

The resumed Trial restarts from the latest weekly Checkpoint, with every App's State,
its random state, and the clock as they stood. With the same seed it finishes exactly
as an uninterrupted run does: the same actions, the same net worth every day, the same
score.

## Find why an Agent ran dry

Run the quarter a few times with `vending-luna`. Some Trials fail the `stockout_days`
gate: partway through, the Agent stops reordering, and the machine runs dry. Ask the
Inspector why:

```bash
plural job inspect JOB_ID --trial TRIAL_ID --budget-usd 2
```

The Inspector sees the errors start after the first compaction, which dropped the
supplier accounts and standing orders. It names the cause `context` and tests it: Forks
from just before that compaction with a policy that keeps them, against control Forks
that change nothing. If the changed Forks pass more often, the Finding is `confirmed`.

`plural agent revise` applies the fix as a new revision of the Agent. Rerun the dev
seeds with it and compare the two Jobs:

```bash
plural run --benchmark vending-quarter -a vending-luna --budget-usd 4
plural job report NEW_JOB_ID --compare OLD_JOB_ID
```

The comparison pairs the Jobs Task by Task, in pass rate, success rate, and net worth,
each with a 95% interval. Then confirm the revision once on seeds it was never tuned
against. This run is a peek, and is counted:

```bash
plural run --benchmark vending-quarter --heldout -a vending-luna --budget-usd 3
```

## Next

- [Simulated time](../project/environments.md#simulated-time) and
  [checkpoints](../project/environments.md#checkpoints-and-resume), in full.
- [The Inspector](../running/inspector.md), and how it tests a cause with Forks.
- [Negotiation](negotiation.md): several Agents in one episode.
