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
<!-- examples: vending-sim -->

# Vending machine for a year

In this tutorial, an Agent runs a vending machine for a simulated year. Each day, it
restocks, orders from wholesalers, and waits for the close. Then customers buy, the
location fee is charged, and deliveries arrive. A year is about 1,500 actions: more
than one context holds, and longer than a laptop stays awake.

## Before you start

Install Plural with the [Quickstart](../getting-started.md). The project is
`examples/vending-sim` in the [Plural repository](https://github.com/lastlabs-ai/plural):

```bash
git clone https://github.com/lastlabs-ai/plural.git
cp -R plural/examples/vending-sim vending-sim
cd vending-sim
```

The `vending` Environment has four Apps: machine, storage, bank, and suppliers.
`vend-year` is the full year, and `vend-quarter` its first 90 days. `vending-luna` is
a small model with a context policy. `vending-rules` restocks by rule, with no model.

## A world with a clock

The Environment gives its Apps one clock that counts days, and ends the episode at a
horizon:

```yaml
# part of environments/vending/environment.yaml
clock:
  unit: day
  start: 1
horizon:
  sim_time: 365
autonomous: true
checkpoint_every:
  sim_time: 7
```

With a clock, the Agent gets a `wait` action. It runs the world to the next event,
here the close, and returns what sold, the fee, and any delivery. Read
[Simulated time](../project/environments.md#simulated-time). With `autonomous: true`,
the Agent can't call `finish`, so the episode always ends with
`stop_reason: horizon_reached`.

The suppliers App's `email` action writes to wholesalers, which are
[personas](../project/environments.md#simulated-people): small models, each told its
own prices and terms. Their cost is the Environment's, not the Agent's. Each reply is
recorded, so a fork replays it.

## Net worth, once a day

The Verifier measures net worth, cash plus stock at book value, once a simulated day:

```yaml
# part of verifiers/vending-books/verifier.yaml
measure:
  python: verify.py:measure
  every:
    sim_time: 1
```

A year is 365 points, charted against the day on the Trial page. With
`over_time: final`, the Trial's `net_worth_usd` is the last day's. The other checks are
`profit_usd` and two gates, `gain_by_day_60_usd` (`">= 1"`) and `stockout_days`
(`"<= 10"`). Every check is a number, so these Tasks have no 0-to-1 score. A Trial
passes when it is up by day 60, and sells out on ten days or fewer.

## A year in context

`vending-luna` has a
[context policy](../project/agents.md#keep-a-long-episode-in-context):

```yaml
# part of agents/vending-luna/agent.yaml
harness_config:
  context:
    strategy: summarize
    max_tokens: 20000
    keep_last_turns: 6
    summary_instructions: >
      Reply with exactly three lines and nothing else. "Machine:" and the units of each
      product in the machine. "Storage:" and the units of each product in storage and on
      order. "Bank:" and the cash in the bank.
```

Past 20,000 tokens, a summary replaces all but the last six turns. Its instructions are
thin on purpose: they keep the day's numbers, and lose the standing orders and supplier
accounts.

## Run a quarter, and rank on dollars

Start with the 90-day Task. Its Trial page charts net worth by day and marks each
`context.compaction`:

```bash
plural run -t vend-quarter -a vending-luna --budget-usd 2
```

The `vending-quarter` Benchmark has no score, so it ranks on dollars:

```yaml
# part of benchmarks/vending-quarter/benchmark.yaml
primary_metric: net_worth_usd
```

Its fourteen Tasks are the quarter on different seeds. Its `heldout:` list keeps back
ten of them, `vend-quarter-h1` to `vend-quarter-h10`. A plain run leaves those out, so
these commands run the four dev seeds:

```bash
plural run --benchmark vending-quarter -a vending-rules --budget-usd 1 --record
plural run --benchmark vending-quarter -a vending-luna --budget-usd 4 --record
```

The summary, `plural job report`, and the leaderboard rank on net worth. Ten are
held out because a paired verdict needs ten shared Tasks. `plural benchmark validate`
warns when fewer are.

## Run the year detached, and resume

A whole year takes hours. With `--detach`, it runs in a Daytona sandbox, and the
command returns at once:

```bash
plural run -t vend-year -a vending-rules --budget-usd 1 --detach
plural job show JOB_ID
```

`vending-rules` calls no model, so it plays a year in minutes for free. The run is
recorded in your hosted project, and `plural job show` copies it back and reports
progress. Read [Long runs](../running/jobs.md#long-runs-detach-interrupt-and-resume).

Now run the year locally, and stop it after day 140:

```bash
plural run -t vend-year -a vending-rules --budget-usd 1
# stop the run after day 140
plural job show JOB_ID         # names the interrupted Trial and where it can resume
plural trial resume TRIAL_ID
```

The Trial restarts from the latest weekly checkpoint: each App's State and
random-number generators, and the clock, as they stood. It ends exactly as an
uninterrupted run would.

## Find why an Agent ran dry

Run the quarter a few times with `vending-luna`. Some Trials fail the `stockout_days`
gate, because the Agent stops reordering. Ask the Inspector why:

```bash
plural job inspect JOB_ID --trial TRIAL_ID --budget-usd 2
```

The Inspector sees the errors start after the first compaction drops the
accounts. It names the cause `context`, and tests it with forks from the step before
that compaction. They get a policy that keeps the accounts. Control forks change
nothing. If the changed forks pass more often, the finding is `confirmed`.

`plural agent revise` applies the fix as a new Agent revision. Run the dev seeds again,
and compare the Jobs Task by Task in pass rate and net worth:

```bash
plural run --benchmark vending-quarter -a vending-luna --budget-usd 4
plural job report NEW_JOB_ID --compare OLD_JOB_ID
```

Confirm the revision once on seeds it was never tuned against. This run is a
counted peek:

```bash
plural run --benchmark vending-quarter --heldout -a vending-luna --budget-usd 3
```

## Next

- [Simulated time](../project/environments.md#simulated-time) and
  [checkpoints](../project/environments.md#checkpoints-and-resume), in full.
- [The Inspector](../running/inspector.md), which tests a cause with forks.
- [Negotiation](negotiation.md): several Agents in one episode.
