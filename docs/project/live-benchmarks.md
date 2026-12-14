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

## Give an Agent a Volume

A **Volume** is an Agent's own folder, `/memory`, that it keeps from one segment to the
next. Each save is a new version with its parent and a diff, so you can see what the
Agent changed and pin an older version. Give an Agent a Volume with `volume: true`:

```yaml
# agents/careful/agent.yaml
name: careful
model: openai/gpt-5.6
instructions: Keep notes on what worked in /memory/notes.md.
volume: true
```

An Agent without `volume` keeps the version hash it had before Volumes existed.

With a Volume mounted, the native Harness's file tools, `read_file`, `write_file`,
`list_files`, and `run`, reach `/memory` as well as the workspace. In an Environment with
Apps, `read_file`, `write_file`, and `list_files` are offered for `/memory` only.

### How a version is saved

Plural's own side of the run saves the folder, never the Agent's OS user:

- At the start of a segment, it downloads the pinned version, or the latest, into
  `/memory` and gives the files to the Agent's OS user.
- At the end, it hashes every file and checks each new or changed file for secrets. It
  looks for the run's credential and secret values, and for common key formats such as
  private keys. A file that holds a secret is left out of the version. The warning names
  the file and the kind of secret, never the value.
- A Volume holds at most 1 GiB, and one file at most 16 MiB. A save over the cap is
  refused, and the previous version stays current. A larger file is left out.
- Symbolic links are never followed, and are left out.

Files are stored once per organization, by their SHA-256. A version's id is the SHA-256
of its file list, so the same files always make the same version.

In this version, `plural run` doesn't mount a Volume yet; the live runner that does
comes next. You can save versions yourself with `plural.volumes`:

```python
import tempfile
from pathlib import Path

from plural.volumes import LocalVolumeStore, VolumeSnapshotter

folder = Path(tempfile.mkdtemp())
store = LocalVolumeStore(folder / "volumes")
volume = store.create_volume("careful")

memory = VolumeSnapshotter(store, volume_id=volume, root=folder / "memory")
memory.start(None)
(folder / "memory" / "notes.md").write_text("Momentum worked on Monday.\n")
saved = memory.end(execution_id=None, source="segment_end")
print(saved.version, saved.diff_summary)
```

`HostedVolumeStore` keeps the versions in your hosted project instead. There, the
project's members can list versions, browse files, compare two versions, and download
one as a tar archive.

## Let an Agent change its own loop

With `harness: self`, the Agent's Harness lives in its Volume, and the Agent may rewrite
it:

```yaml
# agents/self-improver/agent.yaml
name: self-improver
model: openai/gpt-5.6
instructions: Keep the desk tidy. Improve how you work between sessions.
harness: self
volume: true
```

`harness: self` needs `volume: true`. The Agent's identity is its model, the seed loop
and its options, and its starting Volume. Its later loops are versions of the Volume.

### The seed loop

Until the Agent writes its own, it runs Plural's seed loop. In each segment, the seed:

- builds its system prompt from the Agent's `instructions`, how its tools work, its
  memory, and its limits;
- reads `/memory/README.md` and `/memory/notes.md` when they exist, and the two latest
  entries in `/memory/journal/`;
- offers the Environment's actions, plus `read_file`, `write_file`, `edit_file`,
  `list_files`, `run`, `reload_harness`, and `finish` when the Environment allows it;
- reaches the workspace and `/memory` with its file tools, and nothing else;
- returns every tool error to the model as text, and stops after 10 failed calls in a
  row;
- retries a model call that failed for a passing reason, such as a rate limit;
- keeps a long session in context with the Agent's
  [`context` policy](agents.md#keep-a-long-episode-in-context). The default summarizes
  older turns past 60,000 tokens and keeps the last 6.

Each tool result ends with the budget and time left. When the model budget runs out,
the segment ends.

### The journal

At the end of each segment, the seed asks the model for a short journal entry and saves
it as `/memory/journal/<time>.md`. It takes at most `reflection_turns` model calls of at
most `reflection_max_tokens` tokens each, and they count against the budget. The seed
keeps `reflection_seconds` of the segment for it. When the budget is used up, or the
time is, the entry is a note saying it was skipped.

### Write your own loop

The Agent writes `/memory/harness/harness.py`. The file defines one subclass of
`plural.Harness`. The seed writes its own source to `/memory/harness/seed_reference.py`,
so the Agent can copy it and change it. For a smaller change, subclass the seed:

```python
# In the Volume, as /memory/harness/harness.py
from pathlib import Path

from plural.harness.seed import SeedHarness


class MyLoop(SeedHarness):
    def instructions(self, environment):
        rules = Path("/memory/rules.md")
        if rules.is_file():
            return "# My rules\n" + rules.read_text()
        return ""
```

The new loop runs from the next segment. To use it now, the Agent calls
`reload_harness`. Plural checks the file first. If the check passes, the segment ends
with the stop reason `harness_reload`, which tells a live runner to start the next
segment at once. If it fails, the Agent sees the error and keeps working.

A loop calls models only through `agent.complete`. It runs as the Agent's OS user, like
any Harness, and never sees rewards, scores, credentials, or App host files.

### When a loop breaks

Before each segment, Plural checks the current `harness.py` in a separate process. It
must import within `check_timeout_seconds` and define one Harness class. Plural creates
it and checks its `run` method and tools. If the check fails, or the loop raises before it
has made `probation_turns` model calls, Plural:

1. marks that version bad, and never runs it again;
2. runs the last loop that worked, from `/memory/.plural/harness-good/`, or else the
   seed;
3. tells the model what failed, in its first message;
4. emits a `harness_fallback` event with the failed version and the error.

A loop that passes probation becomes the last good one. So a broken loop never stops
the Agent from working.

### What Plural records

Each change to `/memory/harness/` saves a Volume version with the source
`harness_changed` and emits a `version` event with `harness_changed: true`. A Trial
execution records `harness_source`: `seed`, or `volume@<version>` for the Agent's own
loop.

Its `harness_config` options are in
[Harnesses](harnesses.md#attach-a-built-in-harness).

### End a segment early

A live runner can end a segment early with `request_segment_end(reason)` on its Trial
runner. Plural writes a request file into each running Harness's workspace, and names it in
`PLURAL_SEGMENT_END_FILE`. The seed and the native loop stop at their next turn, with the
stop reason `segment_ended`. The seed still writes its journal entry. After 120 seconds,
Plural stops whatever is still running. A custom Harness reads the request with
`environment.segment_ending()`.
