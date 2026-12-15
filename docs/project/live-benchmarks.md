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

## Follow the run as it happens

When a run records to the hosted platform, Plural sends its events while the episode
runs instead of only when it ends. About once a second, it reads what is new in the
episode and in the App host's steps, and sends each model call and action. It also
sends each wall-clock point as a `measurement` event, with its metric, value, unit and
time. A point that failed is sent too, with `ok: false` and its error.

The events carry the same keys as the upload at the end of the episode, so the
platform stores each one once. An action is sent once the App host has recorded it.
Plural sends at most 20 events a second for each run, and holds the rest for the next
second. Whatever is still held when the episode ends goes up with the final upload.

`status`, `version` and `harness_fallback` events are also defined for live runs.
Nothing in this version sends them.

On the platform, a live run's page shows only what is `public_delay_minutes` old.
Members of the project see it live.
