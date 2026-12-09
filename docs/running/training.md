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
<!-- examples: wordle -->
# Training and RL

Train a model when even the best model keeps making the same kind of mistake. Plural
collects graded training runs with the [Tasks](../project/tasks.md),
[Environments](../project/environments.md), and
[Verifiers](../project/verifiers.md) you already built.

```bash
plural job export JOB_ID --rewards --out training.jsonl
```

This command exports the learning data of a training [Job](jobs.md) for
your trainer. A separate training system updates the weights, stores model checkpoints,
and deploys the trained model.

A **score** comes from the Verifiers' `check` at the end of an attempt, and a
[Benchmark](../project/benchmarks.md) ranks only on it. A **reward** is credit for one
move, or one part of a trajectory, that tells a training algorithm which moves helped.
Rewards exist only in training Jobs. They never count toward the score, and the Agent
never sees them.

## 1. Establish a baseline

Run the Agent in an evaluation Job and [inspect its failures](inspector.md). Fix
Environment and Verifier problems before you treat low scores as model weaknesses.
Keep held-out Tasks out of your training data for the final comparison.

## 2. Choose a Harness with exact token capture

Train mode requires **TITO**, exact tokens in and tokens out: the token IDs that the
model received and produced on every call. A class-based
[Harness](../project/harnesses.md) declares it and returns the records:

```python
from plural import Agent, Client, Harness, HarnessResult, Job
from plural.jobs import JobMode, TITORecord
from plural.project import Project, Workspace


class ExactTokenHarness(Harness):
    name = "exact-token-loop"
    supports_tito = True

    def run(self, task, agent, environment):
        records: list[TITORecord] = []
        # Add one TITORecord for each model call, from the call itself.
        return HarnessResult(response="complete", tito=records)
```

Plural writes them to `tito.jsonl`. Each `TITORecord` comes from the actual
call. It holds the step, tokenizer, model, input, output, and observation token IDs,
output text, and aligned log probabilities.

Retokenizing a saved transcript doesn't give the same data. The built-in Harnesses
don't capture TITO. In train mode, a Trial fails with `tito_unsupported` when its
Harness doesn't declare `supports_tito`. It fails with `evidence_missing` or
`artifact_failed` when its records are missing, empty, or invalid.

## 3. Collect one training Trial

Set train mode on the Python `Job`. `plural run` always runs an evaluation Job.

```python
workspace = Workspace(Project.find())
task = workspace.get("task", "crane")
luna = workspace.get("agent", "luna")
agent = Agent(name="luna-tito", model=luna.model, harness=ExactTokenHarness())
job = Job(task, agents=[agent], mode=JobMode.TRAIN, client=Client())
```

<!-- example: not run, calls a model -->
```python
result = job.run()
```

This needs a Plural API key. Start with one Task and one attempt. Inspect the token
records, trajectory, final State, and Verifier results before you add more. Complete
pending human [reviews](reviews.md) before you use a run as scored data.

## 4. Add rewards where needed

Every reward of a training Trial goes in its **reward ledger**, `rewards.jsonl` in
the Trial's artifacts. Each line names its source, Verifier, version, value, and
target: a step, a model call, or a span of text or tokens inside a call. A Verifier's
`reward` function runs after each action and can read every App. Its `hindsight`
function reads the finished Trial and credits the moves that deserve it. See
[rewards for training](../project/verifiers.md#rewards-for-training).

### Label stored Trials

Edit a Verifier's `reward` or `hindsight`, then see what it gives on training
Trials you already ran:

```bash
plural verifier try solved --job JOB_ID
```

```text
TRIAL_ID: score 1, 5 step rewards totaling +1, 1 hindsight totaling +0.7
  step  e5     +1.000  step
  step  e5     +0.700  hindsight
```

`try` runs no Agent and saves nothing. `reward` runs again on each recorded step,
against the State each App had then. `hindsight` runs on the finished trajectory. On
an evaluation Trial, `try` runs only `check` and `measure` again.

When the numbers look right, raise the Verifier's `version` and record them:

```bash
plural verifier apply solved --job JOB_ID
plural trial reward TRIAL_ID
```

```text
step  e5     +1.000  step:solved@2.0.0
step  e5     +1.000  step:solved@2.1.0
step  e5     +0.700  hindsight:solved@2.1.0
```

Each version's records stay beside the others, so an export can select which
labels to use. `apply` skips a Trial that already has records from the current
version. For a recorded Job, `apply` also adds the new records to the hosted
Trials' ledgers, once each. Keep `check` stable while you experiment.

## 5. Export training data

`plural job export JOB_ID --rewards` writes one JSON line for each Trial of a training
Job: its `score`, and its `turns`. Each turn is one model call, with its TITO record
and the rewards credited to it. A step's reward goes to the model call
whose turn issued the action. Plural maps span rewards onto token positions.

- `--verifier NAME` or `--verifier NAME@VERSION` keeps only those Verifiers. By
  default, the export uses every Verifier at its latest version.
- `--aggregate sum|mean|last` combines several rewards on one target, `sum` by
  default.
- `--include-off-recording` keeps rewards on steps where a replayed App answered a
  call that its recording didn't cover.

## 6. Train and evaluate again

1. Apply your data access, redaction, and split rules to the export.
2. Convert it into your trainer's format. Keep each Trial's Task and Agent versions
   and score.
3. Serve the trained model through a supported endpoint, and create an Agent version
   for it.
4. Run it on the held-out Tasks with the same scoring and Runtime.
5. Compare quality, cost, latency, and failures with `plural job report --compare`.
