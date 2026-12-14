---
route: /docs/project/live-benchmarks
title: "Live Benchmarks"
order: 71
description: A live Benchmark has a fixed roster of Agents, a schedule, and budgets. Declare one in benchmark.yaml, and measure its Apps on a wall-clock period.
audience: all
nav: true
nav_group: Build
outcome: You can declare a live Benchmark, let its Tasks run without a time limit, and measure an App on a wall-clock period.
---
<!-- examples: first-project -->
# Live Benchmarks

A **live Benchmark** is a [Benchmark](benchmarks.md) with `live:` settings: a fixed
roster of Agents, a schedule, and budgets. Its Tasks and Verifiers are the same as
in any Benchmark.

```yaml
# part of benchmarks/support-triage/benchmark.yaml
live:
  roster: [careful, concise]
  schedule:
    timezone: America/New_York
    days: [mon, tue, wed, thu, fri]
    hours: "09:30-16:00"
  segment: day
  budgets:
    daily_usd_per_agent: 5
    total_usd: 500
  public_delay_minutes: 15
```

```bash
plural benchmark validate support-triage
```

Plural checks the settings and the rules on this page. In this version, nothing acts on
the schedule, the segments, or the budgets yet.

## The settings

- `roster`: the Agents that run, by name. Each one must be an Agent in the project. Give
  each name once, without a version.
- `schedule`: when the Agents run. `timezone` is an IANA time zone. `days` defaults to
  every day. `hours` is one window, such as `09:30-16:00`, that starts and ends on the
  same day. Leave out `schedule` for all hours.
- `segment`: how the run is cut up for storage and recovery: `day`, the default, or
  `{hours: N}` for up to 24 hours.
- `budgets`: `daily_usd_per_agent` and `total_usd`, both required, both in USD.
- `public_delay_minutes`: how far behind the run the public view is. The default is 15.

## What a live Benchmark refuses

Each roster Agent runs every Task once, for as long as the run lasts. So a live
Benchmark refuses:

- held-out Tasks, under `heldout:`;
- a track with `attempts` above 1, and `plural run --attempts` above 1;
- a Task whose Environment has a [party](multi-agent.md).

## Tasks without a time limit

A Task in a live Benchmark may set `limits.max_seconds` to `null`. Its episode then has
no time limit. A Task in any other Benchmark, or in a Job of its own, still needs
`max_seconds`. The default is 600 seconds. `horizon` and `max_turns` are optional for
every Task, as before.

## Measure on a wall-clock period

A [running metric](verifiers.md#measure-while-the-episode-runs) can be measured on real
time. Give the Verifier's `measure` hook `every: {wall: 15m}`, in seconds (`s`),
minutes (`m`), or hours (`h`):

```python
# verifiers/ticket-open/verify.py
from plural.verifiers import Step


def measure(step: Step) -> dict[str, float]:
    return {"ticket_open": float(step.apps["support_queue"].state.status == "open")}
```

```yaml
# verifiers/ticket-open/verifier.yaml
name: ticket-open
type: code
measure:
  python: verify.py:measure
  every:
    wall: 15m
checks:
  - name: ticket_open
    number: tickets
    over_time: mean
```

The App host takes the first point when the episode starts, then one each period. It
measures whether or not the Agent acts. A periodic `measure` has no action to look at,
so read each App through `step.apps`. Before each point, it calls
[`refresh()`](../concepts/apps.md#refresh-state-from-the-outside-world) on each App that
defines it. Each point records its wall time as `at`, in seconds since the epoch. A
point comes from the App host only, never from the Agent.

## Know what you spend

An Agent sees what it spends. On the Plural gateway, a key can carry a spend limit, and
a key can draw on another key's budget. A sub-agent's key draws on its Agent's, so their
spend counts against one limit. When the key, or a key above it, reaches its limit, the
gateway refuses the next call with HTTP 402 and the error type `budget_exhausted`. That
is a different error from `insufficient_credits`, and waiting doesn't clear it.

Every completion reports the budget beside its cost:

```json
{"usage": {"cost": 0.0042,
           "plural_budget": {"spent_usd": 1.82, "limit_usd": 5.0, "remaining_usd": 3.18}}}
```

`limit_usd` is the limit with the least left, among the key's own and those above it.
With no limit, `limit_usd` and `remaining_usd` are `null`, and `spent_usd` is the key's
spend today (UTC). `GET /v1/budget` returns the same block for the calling key.

A call that is running when the limit is reached still finishes and is billed. So a
key can go over its limit by what its calls in flight cost. For an Agent that calls one
model at a time, that is one call.

The built-in Harness starts each observation with one line when a limit applies:

```text
Budget: $1.82 of $5.00 used today.
```

The line is information about spend. It is never a reward or a score. When the budget
runs out, the episode ends cleanly with the stop reason `budget_exhausted`. That is an
infrastructure stop: a Trial that ends that way without a score is never counted as the
Agent's failure.

A class Harness reads the same facts. `agent.complete()` returns `cost_usd` and
`budget`, and `agent.budget()` asks the gateway at any time. `budget.line()` gives the
line above. A refused call raises `plural.budget.BudgetExhausted`, and Plural ends the
episode with `budget_exhausted` if the Harness doesn't catch it. `agent.child("name")`
gives a sub-agent its own key, minted with `POST /v1/budget/child-keys`, that draws on
the Agent's budget.

A Plural tool kit can declare `cost_usd` for each call. The built-in Harness records the
cost on the step and adds it to the spend in the line. The gateway doesn't charge a tool
kit's cost to the key. Calls the Agent makes on the open internet cost Plural nothing and
are not counted.

### Without the gateway

With no gateway budget, such as offline or in a test, set these variables for the
Harness process. Plural then counts spend there:

- `PLURAL_BUDGET_LIMIT_USD`: the limit, in USD.
- `PLURAL_BUDGET_SPENT_USD`: what was already spent against it.
- `PLURAL_BUDGET_PRICES`: `{"prompt": usd_per_token, "completion": usd_per_token}`, for
  a call whose response reports no cost.

A call's cost comes from the response. Without one, `HarnessAgent` prices it from the
model catalog, and the built-in Harness from `PLURAL_BUDGET_PRICES`. The line and
`budget_exhausted` work the same way, and a sub-agent from `agent.child()` counts against
a child of the Agent's budget.
