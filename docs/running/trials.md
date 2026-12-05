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

A **Trial** is one attempt: one Agent, one Task, one try. Two Agents on three Tasks
make six Trials; a second attempt doubles that. Every Trial keeps a complete record:
what the Agent did, what the world looked like after each step, what it cost, why it
stopped, and why it scored what it did.

```bash
plural job show JOB_ID
plural trial show TRIAL_ID
plural trial show TRIAL_ID --follow
```

`plural trial show` prints one Trial's result, each Verifier's score and feedback, and
the paths of its files. It reads a local record first, then the hosted project, where
the same Trials appear in the web app under Jobs.

## Attempts and executions

When an attempt fails for a reason unrelated to the Agent, such as a provider timeout,
Plural may retry it. The retry is another **execution** of the same Trial, not a new
Trial, so a passing failure never counts as an extra sample:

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

**The Job folder.** `config.json` is the resolved Job and `lock.json` its revision
lock; `run.json` pins the version and content hash of every input, which is what
`plural job rerun` reuses. All three are written when the Job is planned and never
change. `events.jsonl` is the append-only progress log: planning, provisioning,
execution, scoring, retries, reviews, and the final status. It carries status, not
model inputs or outputs. `result.json` is the Job's aggregate result.
`plural job record` publishes the whole record to the hosted project.

**The Trial folder.** `result.json` is the current Trial result: status, score, each
Verifier's scores, metrics, gates, evidence, and feedback, and the stop reason.
`selected.json` names the execution the result comes from.

**Each execution.** `receipt.json` binds the exact Task, Benchmark, model endpoint,
Environment, Verifiers, Agent, Harness, mode, and Runtime to the SHA-256 of every
artifact, with timing, phases, and cost. `result.json` is this execution's result.
`logs/` holds the Harness's and the Verifiers' captured output.

### The canonical record

These artifacts are the record. Everything else is derived from them.

- `episode.jsonl` is the episode: every reset, step, and model call in order, with
  token usage and timing. With Apps, each step carries the App host's observation and
  outcome rather than the Harness's; a step the host never ran is marked
  `unverified`. See [The episode record](#the-episode-record).
- `steps.jsonl` is the App host's own record of every action it ran, and
  `states.jsonl` each App's State after each step. Scoring, Checkpoints, and
  `plural verifier try|apply` read them.
- `apps.json` has each App's State at the start and the end, with its control level;
  a Verifier reads it as `episode.apps`. `state.json` is the final State (one App's,
  or a mapping from App name to State), and `observation.json` the last thing an
  action returned.
- `result.json` here is the Harness's final response.
- `workspace.bundle` holds the workspace snapshots the App host took, and
  `workspace.json` describes them. Checkpoints and a Verifier's `episode.workspace`
  read them.
- `trajectory.jsonl` is the Harness's own trajectory events, kept as it wrote them.
- `manifest.json` lists every artifact's path, SHA-256, media type, size, and role.

Rewards, observations, and outcomes come from the App host's `steps.jsonl`, never
from files the Harness writes. The App host runs apart from the Harness and signs what
it reports. A file the Harness returns as `steps.jsonl`, `states.jsonl`,
`rewards.jsonl`, or `apps.json` is dropped.

### Exports

These are views of the canonical record in other formats. This version still writes
them, but a future version stops; produce them on demand from the episode record with
`plural trial export`:

```bash
plural trial export TRIAL_ID --format atif --out atif.json
plural trial export TRIAL_ID --format chat
```

- `trajectory.json`, the `chat` export, is the conversation as an OpenAI chat
  transcript: the last request the model received, then its final reply. A Harness
  that called no model gets its steps as tool calls.
- `atif-trajectory.json`, the `atif` export, is the episode in ATIF (`ATIF-v1.7`),
  the Agent Trajectory Interchange Format other tools read. Each step's
  `metrics.cost_usd` is what the gateway billed for that call; a cost it did not
  return stays empty. Rewards and scores never appear in a step.
- `trajectory.normalized.json` is written only when there is no episode record to
  build ATIF from: the Harness's own trajectory, read by `normalize_trajectory` into
  one event list. Normalization is tolerant and does not invent missing data.

A Harness that writes its own `trajectory.json` or `atif-trajectory.json` keeps it.
The `Trace` format of the [tracing SDK](../reference/integrations.md#plural-intel-ci-and-opentelemetry)
(schema `trace.v3`) records model calls in your own application; a Job writes none,
and a receipt's `trace_id` alone uploads nothing.

### Files that appear only sometimes

Only files actually produced are present.

- `rewards.jsonl`, in a training Job only: the reward ledger, one line per reward,
  each tied to the step, turn, or span it credits. An evaluation writes none. See
  [Training and RL](training.md).
- `metrics.jsonl`: running-metric values a Verifier's `measure` hook produced after
  each step.
- `personas.jsonl`: every persona call, seeded from its App's RNG; see
  [Environments](../project/environments.md).
- `view.json`: the final display view, when the Environment renders one.
- `agent-trace.json`: an External Agent's self-reported trace. It never replaces the
  host-observed record; where the two disagree is listed in the result's `integrity`.
  See [External Agents](../project/agents.md).
- `seats/SEAT/`: in a party Task, each seat's own Harness files and transcripts.
- The TITO file a Harness declares, in a training Job: exact tokens in and out of
  every model call.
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
`executions/N/` folder; a review updates `selected.json` and the Trial and Job
`result.json` summaries. Write analyses as new files; editing a captured artifact
breaks its digest. Plural masks the exact values of credentials it injects in
captured logs, but not encoded copies or anything else your code writes. Hashes
detect changes; they don't prove a custom Harness recorded truthfully. See
[trust tiers](../project/runtimes.md#trust-tiers).

## Read a Trial

A low score can mean poor work or a broken run. Check them separately, in order:

1. Confirm the execution succeeded. If it failed, read its error before judging the
   Agent.
2. Confirm the receipt's pins and the model endpoint that actually ran.
3. Read the observations and actions, in `episode.jsonl` or
   `plural trial export --format chat`. Look for missing information, repeated tool
   errors, or a misunderstood response.
4. Check [how the episode ended](#how-the-episode-ended).
5. Compare the final State with each Verifier's evidence and feedback. A plausible
   answer may still leave the world wrong.

Reading a stored episode does not rerun the model; `plural trial rerun TRIAL_ID`
makes a new attempt with the pinned inputs.

## How the episode ended

Each Trial records why the attempt stopped, its `stop_reason`. Read it before
concluding an Agent failed: a truncated Trial still has a trajectory and Verifier
results, but may have been cut short. It takes one of the values in
`plural.STOP_REASONS`:

| Value | Meaning |
| --- | --- |
| `environment_terminated` | The world declared the Task over. |
| `environment_truncated` | The world could not continue. |
| `agent_finished`, `agent_response` | The Agent chose to stop. |
| `max_turns`, `max_seconds`, `max_cost` | A budget cut the run short. |
| `error` | The run failed. |
| `harness_timeout` | The Harness ran past its time and was killed. |

The Trial also records whether the Environment `terminated` or `truncated` the run.
A training Trial records its total per-step reward, `step_reward_total`, which never
contributes to the score; in an evaluation it is empty. See
[How an episode ends](../project/environments.md#how-an-episode-ends).

Plural's native loop always reports these. A custom Harness returns
`HarnessResult(metadata={"stop_reason": ..., "terminated": ..., "truncated": ...,
"turns": ...})`; without them its Trials have no stop reason, and a value not in
`plural.STOP_REASONS` is treated as unreported.

## Trajectories

A **trajectory** is the step-by-step story of an attempt: messages, reasoning when
the model supplies it, actions, tool results, observations, cost, and timing. In a
Trial record it is the episode record; the transcript and ATIF files are
[exports](#exports) of it. To read a trajectory a Harness wrote in another format,
use `normalize_trajectory`:

```python
from pathlib import Path
from plural.trajectory import normalize_trajectory

trajectory = normalize_trajectory(Path("trajectory.jsonl"))
for event in trajectory.events:
    print(event.sequence, event.kind)
```

Imported evidence stays unverified.

## The episode record

Plural records `episode.jsonl` itself, whatever the Harness writes. Each line has
`schema` (`"plural.episode/v1"`), a `sequence` that orders the episode, a `turn`,
`started_at`, `ended_at`, and `duration_ms`. There are three kinds:

- `environment.reset`: the first `observation`, `info`, and `view`.
- `environment.step`: the `action` and its `arguments`, the `observation` returned to
  the Harness, and the `terminated`, `truncated`, `info`, and `view` of the transition.
- `model.call`: the `model`, the request `messages` (only those new since the previous
  call; `messages_offset` gives their position), the offered `tools`, and the response
  `text`, `tool_calls`, `finish_reason`, and `usage`.

A model call opens a turn, and the steps it causes belong to it; a Harness that never
calls a model gets one turn per step. A failed call or step carries its `error`. Of a
step's fields, only the observation went to the Harness and so possibly to the model.

`usage` has one shape for every provider. `input_tokens` counts all prompt tokens,
including cached ones; `cached_input_tokens` is the cached part. A count or cost the
provider did not report is `null`, not zero. The receipt's `phases` can overlap, so
their sum is work done, not wall-clock time.
