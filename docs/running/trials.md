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

A **Trial** is one attempt: one Agent, one Task, one try. Its record keeps every step,
the world after each step, the cost, the stop reason, and the score. This page
describes every file in it.

```bash
plural trial show TRIAL_ID --follow
```

`plural trial show` prints one Trial's result, each Verifier's score and feedback,
and the paths of its files. It reads a local record first, then the hosted project.

## Attempts and executions

A retry after a failure that isn't the Agent's, such as a provider timeout, is another
**execution** of the same Trial:

```text
Job
└── Trial (attempt=1)
    ├── execution 0  failed: timeout
    └── execution 1  succeeded and selected
```

Executions are numbered from zero, and planned attempts from one. A Trial goes from
planned, queued, provisioning, running, and scoring to finished. It waits at
`awaiting_review` only when a person must grade it. See [Reviews](reviews.md).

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
```

**The Job folder.** Plural writes `config.json` (the resolved Job), `lock.json` (its
revision lock), and `run.json` at planning, and never changes them.
`run.json` has the version and content hash of every input, for `plural job rerun`.
`events.jsonl` is the append-only progress log, with no model inputs or outputs.
`result.json` is the Job's aggregate result.

**The Trial folder.** `result.json` is the current result: status, score, each
Verifier's scores, metrics, gates, evidence, feedback, and stop reason. `selected.json` names the execution it comes from.

**Each execution.** `receipt.json` binds the exact Task, Benchmark, model endpoint,
Environment, Verifiers, Agent, Harness, mode, and Runtime to the SHA-256 of every
artifact. It also has the timing, the phases (which can overlap), and the cost.
`result.json` is this execution's result. `logs/` holds the Harness and Verifier
output.

### The canonical record

Plural derives everything else from these artifacts.

- `episode.jsonl` is the episode: every reset, step, and model call in order. See
  [The episode record](#the-episode-record).
- `steps.jsonl` is the App host's record of every action it ran, and `states.jsonl`
  each App's State after each step. Scoring, checkpoints, and
  `plural verifier try|apply` read them.
- `apps.json` has each App's State at the start and the end, with its control level.
  A Verifier reads it as `episode.apps`.
- `state.json` is the final State, one App's or a mapping from App name to State.
  `observation.json` is the last thing an action returned.
- `result.json` is the Harness's final response.
- `workspace.bundle` holds the App host's workspace snapshots, which
  `workspace.json` describes. A checkpoint and a Verifier's `episode.workspace` read
  them.
- `trajectory.jsonl` is the Harness's own trajectory events, as it wrote them.
- `manifest.json` lists the path, SHA-256, media type, size, and role of every
  artifact.

Observations, outcomes, and rewards come from the App host, which runs apart from the
Harness and signs what it reports. Plural drops a `steps.jsonl`, `states.jsonl`,
`rewards.jsonl`, or `apps.json` that the Harness returns.

### Exports

A **trajectory** is the step-by-step story of an attempt. A Trial record stores only
the episode record, and every trajectory is a view of it, built when read. The trace
viewer on pluralintel.com builds one, and so does `plural trial export`:

```bash
plural trial export TRIAL_ID --format atif --out atif.json
plural trial export TRIAL_ID --format chat
```

- `chat` is the conversation as an OpenAI chat transcript: the last request the
  model received, then its final reply. A Harness that called no model gets its steps
  as tool calls.
- `atif` is the episode in the Agent Trajectory Interchange Format (`ATIF-v1.7`).
  Each step's `metrics.cost_usd` is what the gateway billed for that call, if it
  returned one. Rewards and scores never appear.

Plural keeps a trajectory that a Harness writes, such as `trajectory.jsonl`, as it is.
To read one in another format, pass a file path or its events to
`normalize_trajectory`. It is tolerant and invents no missing data. Imported evidence
stays unverified.

```python
from plural.trajectory import normalize_trajectory

events = [{"role": "user", "content": "Quote 15 tons of A572-50."}]
for event in normalize_trajectory(events).events:
    print(event.sequence, event.kind)
```

A Job writes no `Trace` (`trace.v3`), the
[tracing SDK](../reference/integrations.md#plural-intel-ci-and-opentelemetry)'s format
for your own application.

### Files that appear only sometimes

- `rewards.jsonl`, in a training Job only: the reward ledger, one line for each
  reward, tied to the step, turn, or span it credits. See
  [Training and RL](training.md).
- The TITO file a Harness declares, in a training Job: exact tokens in and out of
  every model call.
- `metrics.jsonl`: running-metric values from a Verifier's `measure` hook after each
  step.
- `personas.jsonl`: every [persona](../project/environments.md) call, seeded from its
  App's RNG.
- `view.json`: the final display view, when the Environment renders one.
- `agent-trace.json`: an External Agent's self-reported trace. It never replaces the
  host-observed record. The result's `integrity` lists where the two disagree.
- `seats/SEAT/`: in a party Task, the Harness files and transcripts of each seat.
- `reviews/VERIFIER/` in the Trial folder: one immutable `submission.json` and the
  resolved `result.json` for each human review.
- `checkpoints/` in the Trial folder: each checkpoint named with
  `plural trial checkpoint`. See [checkpoints and forks](forks.md).
- `run/` in the Trial folder: the journal of a long execution whose Environment sets
  `checkpoint_every`, for `plural trial resume`. It holds steps, States, metrics,
  `run-checkpoints.jsonl`, and `journal.json`.
- `sync.json` in the Job folder: what Plural has recorded in the hosted project.

### Evidence never changes

Receipts, logs, manifests, and artifact bytes are immutable. A retry adds a new
`executions/N/` folder. A review updates `selected.json` and the `result.json`
summaries, but never model actions, earlier Verifier outcomes, or receipt pins.

Write analyses as new files, because an edit to a captured artifact breaks its
digest. Plural masks the credential values it injects in captured logs, but not
encoded copies or anything your code writes. Hashes detect changes, but don't prove
that a custom Harness recorded the truth. See
[Verified](../project/runtimes.md#verified).

## Read a Trial

A low score can mean poor work or a broken run. Check in this order:

1. Make sure the execution succeeded. If not, read its error before you judge the Agent.
2. Check the receipt's pins and the model endpoint that ran.
3. Read the observations and actions in `episode.jsonl` or
   `plural trial export --format chat`. Look for missing information, repeated tool
   errors, or a misread response.
4. Check [how the episode ended](#how-the-episode-ended).
5. Compare the final State with each Verifier's evidence and feedback. A plausible
   answer can still leave the world wrong.

The [Inspector](inspector.md) finds the cause automatically.
`plural trial rerun TRIAL_ID` makes a new attempt with the pinned inputs.

## How the episode ended

Each Trial records why the attempt stopped as its `stop_reason`, one of
`plural.verifiers.STOP_REASONS`. Read it before you blame the Agent. A truncated
Trial still has a trajectory and Verifier results, but can be incomplete.

| Value | Meaning |
| --- | --- |
| `environment_terminated` | The world declared the Task over. |
| `environment_truncated` | The world couldn't continue. |
| `agent_finished`, `agent_response` | The Agent chose to stop. |
| `max_turns`, `max_seconds`, `max_cost` | A budget stopped the run. |
| `error` | The run failed. |
| `harness_timeout` | The Harness ran past its time, and Plural stopped it. |

The Trial also records whether the Environment `terminated` or `truncated` the run.
A training Job also records `step_reward_total`, which never adds to the score. See
[How an episode ends](../project/environments.md#how-an-episode-ends).

Plural's native loop always reports them. A custom Harness returns
`HarnessResult(metadata={"stop_reason": ..., "terminated": ..., "truncated": ...,
"turns": ...})`. Plural treats a value that isn't in `plural.verifiers.STOP_REASONS` as
unreported.

## The episode record

Plural records `episode.jsonl` itself, whatever the Harness writes. Each line has
`schema` (`"plural.episode/v1"`), a `sequence` that orders the episode, a `turn`,
`started_at`, `ended_at`, and `duration_ms`. There are three kinds of line:

- `environment.reset`: the first `observation`, `info`, and `view`.
- `environment.step`: the `action` and its `arguments`, the `observation` returned to
  the Harness, and the `terminated`, `truncated`, `info`, and `view` of the
  transition. With Apps, these come from the App host, not the Harness. A step the
  host never ran is marked `unverified`.
- `model.call`: the `model`, the request `messages`, the offered `tools`, and the
  response `text`, `tool_calls`, `finish_reason`, and `usage`. The `messages` are only
  those new since the previous call, and `messages_offset` gives their position.

A model call opens a turn, and the steps it causes belong to that turn. A Harness that
never calls a model gets one turn for each step. A failed call or step carries its
`error`. Only a step's observation went to the Harness, and so possibly to the model.

`usage` is the same for every provider. Its `input_tokens` includes the
`cached_input_tokens`. A count the provider didn't report is `null`, not zero.
