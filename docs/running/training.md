---
route: /docs/running/training
title: Training and RL
order: 105
description: When no model is good enough yet, reuse your Tasks and graders to collect training data, hand it to your own trainer, and check the result on held-out Tasks.
audience: all
nav: true
nav_group: Run
outcome: You understand what train mode requires and what a downstream trainer must do.
---
# Training and RL

When even the best model keeps making the same kind of mistake, train one. Plural
reuses the Tasks, Environments, and Verifiers you already built to collect graded
training runs, then tests the improved model on the same kind of work. Plural prepares
the learning data; updating weights, storing model checkpoints, and deploying the
trained model need a separate training system.

A **score** comes from the Verifiers' `check` at the end of an attempt, and is the
only thing a Benchmark ranks on. A **reward** is credit for one move, or one stretch
of a trajectory, that a training algorithm uses to work out which moves helped.
Rewards exist only in training Jobs, never count toward the score, and the Agent never
sees them.

## 1. Establish a baseline

Run the Agent in an evaluation Job and [inspect its failures](inspector.md). Fix
Environment and Verifier problems before treating low scores as model weaknesses, and
keep held-out Tasks out of your training data for the final comparison.

## 2. Choose a Harness with exact token capture

Train mode requires **TITO**, exact tokens in and tokens out: the precise token IDs the
model received and produced on every call. A class-based Harness declares it and
returns the records:

```python
from plural import Harness, HarnessResult


class ExactTokenHarness(Harness):
    name = "exact-token-loop"
    supports_tito = True

    def run(self, task, agent, environment):
        # Capture these values from the actual model call.
        records = (...)
        return HarnessResult(response="complete", tito=records)
```

Plural writes the records to `tito.jsonl`. In train mode, a Trial whose Harness
doesn't declare `supports_tito` fails with `tito_unsupported`, and one whose records
are missing, empty, or invalid fails with `evidence_missing` or `artifact_failed`. The
built-in Harnesses don't capture TITO. Each `TITORecord` holds the step, tokenizer,
model, input, output, and observation token IDs, output text, and aligned log
probabilities, all from the actual call; retokenizing a saved transcript is not
equivalent.

## 3. Collect one training Trial

Train mode is set on the Python `Job`; `plural run` always runs an evaluation Job.

```python
from plural import Client, Job
from plural.jobs import JobMode
from plural.project import Project, Workspace

workspace = Workspace(Project.find())
task = workspace.get("task", "ticket-1")
agent = workspace.get("agent", "exact-token")
result = Job(task, agents=[agent], mode=JobMode.TRAIN, client=Client()).run()
```

This needs a Plural API key. Start with one Task and one attempt, and inspect the
token records, trajectory, final State, and Verifier results before scaling up.
Complete any pending human reviews before using a run as scored data.

## 4. Add rewards where needed

Every reward a training Trial earns goes in its **reward ledger**, `rewards.jsonl` in
the Trial's artifacts. Each line names its source, its Verifier and version, its
value, and its target: a step, a model call, or a span of text or tokens within one.
There are two ways to produce them:

- **While the episode runs**, a Verifier's `reward` function runs after each action and
  can read every App. See [Reward each step](../project/verifiers.md#rewards-for-training).
- **In hindsight**, a Verifier's `hindsight` function reads the whole finished Trial
  and credits whichever moves deserve it. See
  [Credit in hindsight](../project/verifiers.md#rewards-for-training).

### Label stored Trials

Rewards are often designed after the data exists. Edit a Verifier's `reward` or
`hindsight`, then see what it gives on training Trials you already ran, without running
the Agent again or saving anything. `reward` runs again on each recorded step, against
the State each App had then, and `hindsight` on the finished trajectory. On an
evaluation Trial, `try` reruns only `check` and `measure`.

```bash
plural verifier try solved --job JOB_ID
```

```text
TRIAL_ID: score 1, 5 step rewards totalling +1, 1 hindsight totalling +0.7
  step  e5     +1.000  step
  step  e5     +0.700  hindsight
```

When the numbers look right, bump the Verifier's `version` and record them:

```bash
plural verifier apply solved --job JOB_ID
plural trial reward TRIAL_ID
```

```text
step  e5     +1.000  step:solved@0.1.0
step  e5     +1.000  step:solved@0.2.0
step  e5     +0.700  hindsight:solved@0.2.0
```

Each version's records sit beside the others, so an export can pick which labels to
use. A Trial that already has records from the current version is left as it is. For
a recorded Job, `apply` adds the new records to the hosted Trials' ledgers too, once
each. Keep `check` stable while you experiment.

## 5. Export training data

```bash
plural job export JOB_ID --rewards --out training.jsonl
```

This writes one JSON line per Trial of a training Job: its `score`, and `turns`, one
entry per model call, with its TITO record and the rewards credited to it (a step's
reward goes to the model call whose turn issued the action; span rewards are mapped
onto token positions).

- `--verifier NAME` or `--verifier NAME@VERSION` keeps only those Verifiers. By default
  every Verifier is used, at its latest version.
- `--aggregate sum|mean|last` combines several rewards on one target; `sum` by default.
- `--include-off-recording` keeps rewards on steps where a replayed App answered a call
  its recording didn't cover.

## 6. Train and evaluate again

Convert the export into your trainer's format, keeping each Trial's Task and Agent
versions and score, and apply your data access, redaction, and split rules first.
After training, serve the model through a supported endpoint, create a new Agent
version, and run it on the held-out Tasks with the same scoring and Runtime. Then
compare quality, cost, latency, and failures with `plural job report --compare`.
