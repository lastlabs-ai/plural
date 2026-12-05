---
route: /docs/running/trials
title: The Trial record
order: 85
description: One Trial is one Agent's attempt at one Task. Every file its record keeps, how to read what happened step by step, why it stopped, and why it scored what it did.
audience: all
nav: true
nav_group: Run
---
# The Trial record

A **Trial** is one attempt: one Agent, one Task, one try. Every Trial keeps a complete
record: what the Agent did, what the world looked like after each step, what it cost,
why it stopped, and why it scored what it did. This page is the reference for every
file in it.

```bash
plural trial show TRIAL_ID --follow
```

`plural trial show` prints one Trial's result, each Verifier's score and feedback, and
the paths of its files, reading a local record first, then the hosted project.

## Attempts and executions

A retry after a failure unrelated to the Agent, such as a provider timeout, is another
**execution** of the same Trial, not a new Trial:

```text
Job
└── Trial (attempt=1)
    ├── execution 0  failed: timeout
    └── execution 1  succeeded and selected
```

Executions are numbered from zero; planned attempts from one. A Trial moves through
planned, queued, provisioning, running, scoring, and `awaiting_review` (only when a
person must grade it; see [Reviews](reviews.md)) to a terminal state.

## The files

A local run writes its record under `.plural/jobs/` at the project root:

```text
.plural/jobs/JOB_ID/
  config.json  lock.json  run.json  events.jsonl  result.json
  trials/TRIAL_ID/
    result.json  selected.json
    executions/0/
      receipt.json  result.json
      logs/  stdout.log  stderr.log  verifier.stdout.log  verifier.stderr.log
      artifacts/
        episode.jsonl  steps.jsonl  states.jsonl  manifest.json
        apps.json  state.json  observation.json  result.json
        workspace.json  workspace.bundle  trajectory.jsonl
        trajectory.json  atif-trajectory.json
```

**The Job folder.** `config.json` (the resolved Job), `lock.json` (its revision lock),
and `run.json` (the version and content hash of every input, which `plural job rerun`
reuses) are written when the Job is planned and never change. `events.jsonl` is the
append-only progress log, with no model inputs or outputs. `result.json` is the Job's
aggregate result.

**The Trial folder.** `result.json` is the current result: status, score, each
Verifier's scores, metrics, gates, evidence, and feedback, and the stop reason.
`selected.json` names the execution it comes from.

**Each execution.** `receipt.json` binds the exact Task, Benchmark, model endpoint,
Environment, Verifiers, Agent, Harness, mode, and Runtime to the SHA-256 of every
artifact, with timing, phases (which can overlap), and cost. `result.json` is this
execution's result; `logs/` holds the Harness's and Verifiers' output.

### The canonical record

These artifacts are the record. Everything else is derived from them.

- `episode.jsonl` is the episode: every reset, step, and model call in order. See
  [The episode record](#the-episode-record).
- `steps.jsonl` is the App host's own record of every action it ran, and
  `states.jsonl` each App's State after each step. Scoring, Checkpoints, and
  `plural verifier try|apply` read them.
- `apps.json` has each App's State at the start and the end, with its control level;
  a Verifier reads it as `episode.apps`. `state.json` is the final State (one App's,
  or a mapping from App name to State), and `observation.json` the last thing an
  action returned.
- `result.json` here is the Harness's final response.
- `workspace.bundle` holds the workspace snapshots the App host took, described by
  `workspace.json`. Checkpoints and a Verifier's `episode.workspace` read them.
- `trajectory.jsonl` is the Harness's own trajectory events, kept as it wrote them.
- `manifest.json` lists every artifact's path, SHA-256, media type, size, and role.

Observations, outcomes, and rewards come from the App host, which runs apart from the
Harness and signs what it reports. A `steps.jsonl`, `states.jsonl`, `rewards.jsonl`,
or `apps.json` the Harness returns is dropped.

### Exports

A **trajectory** is the step-by-step story of an attempt. In a Trial record it is the
episode record; these files are derived exports of it. A future version stops writing
them; produce them on demand with `plural trial export`:

```bash
plural trial export TRIAL_ID --format atif --out atif.json
plural trial export TRIAL_ID --format chat
```

- `trajectory.json`, the `chat` export, is the conversation as an OpenAI chat
  transcript: the last request the model received, then its final reply. A Harness
  that called no model gets its steps as tool calls.
- `atif-trajectory.json`, the `atif` export, is the episode in the Agent Trajectory
  Interchange Format (`ATIF-v1.7`). Each step's `metrics.cost_usd` is what the gateway
  billed for that call, if it returned one. Rewards and scores never appear.
- `trajectory.normalized.json` is written only when there is no episode record to
  build ATIF from: the Harness's own trajectory as one event list.

A Harness that writes its own `trajectory.json` or `atif-trajectory.json` keeps it.
To read a trajectory a Harness wrote in another format, use `normalize_trajectory`,
which is tolerant and invents no missing data; imported evidence stays unverified:

```python
from pathlib import Path
from plural.trajectory import normalize_trajectory

for event in normalize_trajectory(Path("trajectory.jsonl")).events:
    print(event.sequence, event.kind)
```

A Job writes no `Trace` (`trace.v3`); that is the
[tracing SDK](../reference/integrations.md#plural-intel-ci-and-opentelemetry)'s
format for your own application.

### Files that appear only sometimes

- `rewards.jsonl`, in a training Job only: the reward ledger, one line per reward,
  each tied to the step, turn, or span it credits. An evaluation writes none. See
  [Training and RL](training.md).
- The TITO file a Harness declares, in a training Job: exact tokens in and out of
  every model call.
- `metrics.jsonl`: running-metric values a Verifier's `measure` hook produced after
  each step.
- `personas.jsonl`: every persona call, seeded from its App's RNG; see
  [Environments](../project/environments.md).
- `view.json`: the final display view, when the Environment renders one.
- `agent-trace.json`: an External Agent's self-reported trace. It never replaces the
  host-observed record; disagreements are listed in the result's `integrity`.
- `seats/SEAT/`: in a party Task, each seat's own Harness files and transcripts.
- `reviews/VERIFIER/` in the Trial folder: one immutable `submission.json` and the
  resolved `result.json` per human review.
- `checkpoints/` in the Trial folder: Checkpoints named with
  `plural trial checkpoint`. See [Checkpoints and forks](forks.md).
- `run/` in the Trial folder: the journal of a long execution whose Environment sets
  `checkpoint_every` (steps, States, metrics, `run-checkpoints.jsonl`,
  `journal.json`), which `plural trial resume` continues from.
- `sync.json` in the Job folder: what has been recorded in the hosted project.

### Evidence never changes

Receipts, logs, manifests, and artifact bytes are immutable. A retry adds a new
`executions/N/` folder; a review updates `selected.json` and the `result.json`
summaries, but never model actions, earlier Verifier outcomes, or receipt pins. Write
analyses as new files; editing a captured artifact breaks its digest. Plural masks
the credential values it injects in captured logs, but not encoded copies or anything
your code writes. Hashes detect changes; they don't prove a custom Harness recorded
truthfully (see [trust tiers](../project/runtimes.md#trust-tiers)).

## Read a Trial

A low score can mean poor work or a broken run. Check, in order:

1. That the execution succeeded; if not, read its error before judging the Agent.
2. The receipt's pins and the model endpoint that actually ran.
3. The observations and actions, in `episode.jsonl` or
   `plural trial export --format chat`: missing information, repeated tool errors, a
   misunderstood response.
4. [How the episode ended](#how-the-episode-ended).
5. The final State against each Verifier's evidence and feedback. A plausible answer
   may still leave the world wrong.

To find the cause automatically, use the [Inspector](inspector.md).
`plural trial rerun TRIAL_ID` makes a new attempt with the pinned inputs.

## How the episode ended

Each Trial records why the attempt stopped, its `stop_reason`, one of
`plural.STOP_REASONS`. Read it before concluding an Agent failed: a truncated Trial
still has a trajectory and Verifier results, but may have been cut short.

| Value | Meaning |
| --- | --- |
| `environment_terminated` | The world declared the Task over. |
| `environment_truncated` | The world could not continue. |
| `agent_finished`, `agent_response` | The Agent chose to stop. |
| `max_turns`, `max_seconds`, `max_cost` | A budget cut the run short. |
| `error` | The run failed. |
| `harness_timeout` | The Harness ran past its time and was killed. |

The Trial also records whether the Environment `terminated` or `truncated` the run,
and, in a training Job only, `step_reward_total`, which never contributes to the
score. See [How an episode ends](../project/environments.md#how-an-episode-ends).
Plural's native loop always reports these. A custom Harness returns
`HarnessResult(metadata={"stop_reason": ..., "terminated": ..., "truncated": ...,
"turns": ...})`; a value not in `plural.STOP_REASONS` is treated as unreported.

## The episode record

Plural records `episode.jsonl` itself, whatever the Harness writes. Each line has
`schema` (`"plural.episode/v1"`), a `sequence` that orders the episode, a `turn`,
`started_at`, `ended_at`, and `duration_ms`. There are three kinds:

- `environment.reset`: the first `observation`, `info`, and `view`.
- `environment.step`: the `action` and its `arguments`, the `observation` returned to
  the Harness, and the `terminated`, `truncated`, `info`, and `view` of the transition.
  With Apps, these come from the App host, not the Harness; a step the host never ran
  is marked `unverified`.
- `model.call`: the `model`, the request `messages` (only those new since the previous
  call; `messages_offset` gives their position), the offered `tools`, and the response
  `text`, `tool_calls`, `finish_reason`, and `usage`.

A model call opens a turn, and the steps it causes belong to it; a Harness that never
calls a model gets one turn per step. A failed call or step carries its `error`. Only
a step's observation went to the Harness, and so possibly to the model. In `usage`,
the same for every provider, `input_tokens` includes the `cached_input_tokens`, and a
count the provider did not report is `null`, not zero.
