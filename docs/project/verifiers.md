---
route: /docs/project/verifiers
title: Verifiers
order: 55
description: "What counts as good work on a Task: a score and metrics for the finished episode and, for training, a reward for each step. Written as code, an AI judge with a rubric, or a person."
audience: all
nav: true
nav_group: Build
outcome: You can choose and configure each Verifier type, reward each step, and attach Verifiers to a Task.
---
# Verifiers

A **Verifier** decides what counts as good work on a [Task](tasks.md). You attach one
or more to each Task. At the support desk, one might ask "was the ticket sent to the
right team?" and another "was the reply polite and accurate?"

A Verifier written in code has up to four hooks, and needs at least one:

- `check` runs once on the finished episode and gives a **score**, usually between 0
  and 1, and the values of the [metrics](#declare-metrics) it declares.
- `measure` runs after each step and gives values for a
  [running metric](#measure-while-the-episode-runs).
- `reward` runs after each action and gives a **reward**, credit for that step.
- `hindsight` runs once the episode is over and credits steps or model calls.

A Task needs at least one Verifier with `check`. `reward` and `hindsight` run only in a
training Job; an evaluation Job runs neither and keeps no rewards. A Benchmark ranks on
the score, or a metric it names, never on rewards. A metric is never a reward.

A Verifier sees every step, every App's hidden State, and the files the Agent produced.
The Agent never sees the Verifier or its output, so a Verifier grades what happened,
not what the Agent claims.

## Choose a kind of grader

You can combine three kinds on one Task. A
[DeterministicVerifier](#deterministicverifier) is code, for exact facts: is the
category `billing`? An [AgentVerifier](#agentverifier) is an AI model judging qualities
that need interpretation: is the reply grounded in policy? A
[HumanVerifier](#humanverifier) is a person with a rubric, for high-stakes or subjective
calls: is this reply ready to send? Use code whenever the answer is clear-cut.

## DeterministicVerifier

A `DeterministicVerifier` runs `check`, a Python function or command, over the
completed `Episode`: each App's starting and final State, the trajectory, the last
observation, artifacts, and usage. Save this in `verify.py`:

```python
from plural import DeterministicVerifier, Episode, VerifierOutput


def resolved_correctly(episode: Episode) -> VerifierOutput:
    expected = episode.state.get("expected")
    category = episode.state.get("category")
    correct = bool(expected) and category == expected
    return VerifierOutput(
        score=float(correct),
        evidence=[f"category: {category}; expected: {expected}; correct: {correct}"],
    )


completion = DeterministicVerifier(name="correct-resolution", check=resolved_correctly)
```

It reads State, not what the Agent said, so a claimed success that didn't happen scores
0. `evidence` explains the result.

In a project, each Verifier is a folder under `verifiers/`, named after it;
`plural verifier init correct-resolution` creates `verifier.yaml` and `verify.py`. The
manifest writes hooks as `file.py:function`:

```yaml
name: correct-resolution
version: 0.1.0
kind: deterministic
check: verify.py:resolved_correctly
```

Import the function and check the manifest with:

```bash
plural verifier validate correct-resolution
```

### Read App state

`episode.state` is a shortcut: with one App, its final State; with several, a mapping of
App name to final State. `episode.apps[name]` gives more:

- `initial` and `final`: the App's State before the first action and after the last
  (for an MCP or OpenAPI App, what its `snapshot` hook printed).
- `control`: the App's [control level](../concepts/apps.md#control-levels).
- `query(action, **arguments)`, as in `episode.apps["crm"].query("get_ticket", id="T-7")`,
  calls a read-only action while the Trial's Runtime is still running. When a Verifier
  runs later, such as on a Trial pulled from a hosted project, read `final` instead.

### Check the final answer

`episode.answer` is the Agent's final answer: the `response` its Harness returned, or
what an [External Agent](external-agents.md) finished with, or `None`.
`episode.expected` is the Task's answer key, its
[`expected`](tasks.md#the-manifest-fields) field, which the Agent never sees. In an
Environment with no Apps, these two are the whole check:

```python
def right_team(episode: Episode) -> VerifierOutput:
    answer = str(episode.answer or "").strip().lower()
    return VerifierOutput(score=float(answer == episode.expected))
```

One Verifier then scores every Task against its own answer. An
[AgentVerifier](#agentverifier) is shown the key as the reference answer.

### Check the files the Agent wrote

`episode.workspace` holds the files the Agent left, from Plural's last
[workspace snapshot](environments.md#workspace-snapshots), with paths relative to the
workspace, such as `harness/report.txt`. It has `list(pattern)` for glob patterns,
`exists(path)`, `read(path)`, and `read_bytes(path)`, as in
`episode.workspace.read("harness/report.txt")`. `available` is false when snapshots
were off or `git` was missing; reading then raises an error that says why. Symbolic
links are left out. A Verifier run as a command in its own sandbox reads the Episode and
these files with `plural.verifiers.Episode.from_input()`. An AgentVerifier sees the
text files.

### Declare metrics

A score says how good an attempt was. **Metrics** say why: named measurements, such as
whether the price was right or what margin a quote made. A Benchmark can rank on any of
them, and any can be a [gate](#gates-and-targets). Declare them in `verifier.yaml`:

```yaml
name: quote-check
kind: deterministic
check: verify.py:check
metrics:
  - name: price_correct
    kind: binary
    gate: true
  - name: margin_usd
    kind: number
    unit: USD
    target: ">= 150"
```

`check` returns their values beside the score, as
`VerifierOutput(score=..., metrics={"price_correct": 1.0, "margin_usd": 212.0})`.

| Kind | Values |
| --- | --- |
| `binary` | 0 or 1 |
| `score` | Within `range`, 0 to 1 by default |
| `number` | Any number, with an optional `unit` |
| `rating` | Within `range`, which it needs, such as 1 to 5 |
| `running` | Sampled by `measure` during the episode, then reduced to one number |

`direction` says which way is better, `higher` (the default) or `lower`. A metric name
is lowercase letters, digits, and underscores.

**`None` means not applicable.** A correct handoff has no quote, so `price_correct` is
`None` there, not 0. A `None` is left out of every average, and each average says how
many Trials it covers.

Every Trial also records five **built-in** metrics: `cost_usd`, `latency_seconds`,
`turns`, `total_tokens`, and `succeeded`, which is 1 when the episode ended on its own,
without an error or hitting a limit. An AgentVerifier declares one `rating` metric per
rubric criterion, named after it; colliding names get `_2`, `_3`, and so on.

#### Gates and targets

Mark a metric `gate: true`, as `price_correct` above, when an attempt must pass it to
count as done. A `binary` gate passes at 1. Any other kind needs a `target`, such as
`">= 150"` or `"<= 30"`; a plain number means equal to it.

A Trial **passes** when every gate that applies to it passes. A gate whose value is
`None` does not apply, and a Trial with no applicable gate is **not judged**. A `target`
on a metric that is not a gate is reported as met or not, and never decides a pass.

The run summary shows the **pass rate**, the share of judged attempts that passed every
gate, beside the **success rate**, the share whose score reached the Benchmark's
success threshold. `TrialResult.gates` and `TrialResult.passed` hold each Trial's
verdicts.

### Measure while the episode runs

For a shop open all season, what matters is how its cash moves. A **running metric** is sampled by the Verifier's `measure` hook,
after every action by default, in evaluation and training Jobs alike:

```yaml
measure: verify.py:measure
metrics:
  - name: cash_on_hand
    kind: running
    unit: USD
    aggregate: final
```

`measure` runs in the App host, sees the same `Step` as
[`reward`](#reward-each-step), and returns a mapping such as
`{"cash_on_hand": step.current_state["cash"]}`. Its points go to the Trial's metric series, never to the
reward ledger. `aggregate` turns the series into the Trial's value: `final` (the last
point), `mean`, `min`, `max`, `auc` (the area under the series, by step), or `time_to`
(steps until the value first crosses `threshold` in the good direction). `check` reads
the whole series as `episode.metric_series`, a list of `(step, value)` pairs per
metric, so the score can depend on the path.

The Trial page charts each series, and each point records whether an Agent action or
the Environment produced it, with the simulated time from the Environment's
[clock](environments.md#simulated-time). To sample on a period, give `measure` an
`every` in clock units or steps: `measure: {python: verify.py:measure, every: {sim_time: 1}}`
makes a simulated year 365 points however many actions the Agent takes. For a party,
`measure` can return a value per seat; see
[Score each seat](multi-agent.md#score-each-seat).

### Reward each step

For training, credit actions as they happen with a `reward` function:

```python
from plural.verifiers import Step

ORDER = ("open", "triaged", "drafted", "resolved")


def progress(step: Step) -> float | None:
    if step.error:
        return -0.1
    before = ORDER.index(step.previous_state["status"])
    after = ORDER.index(step.current_state["status"])
    return 0.25 * max(after - before, 0)
```

```yaml
check: verify.py:resolved_correctly
reward: verify.py:progress
```

In Python, pass `reward=progress` to `DeterministicVerifier`. In a training Job,
`reward` runs right after each action. The `Step` holds the `task` (its `name`, `info`,
`metadata`, and `expected`); the action, as `app`, `action`, `arguments`, and `turn`;
its `observation`, or `error` when the action rejected its input; `previous_state` and
`current_state`, the acting App's State before and after; and `apps`, every App
read-only, with `state`, `snapshot()`, and `query(action, **arguments)`.

Return a number, or `None` when the step gives no signal. A `reward` that raises or
returns a non-finite value never fails the Agent's action: the step earns no reward,
and `plural run` and `plural trial show` print the error and its line. Fix it, then
replay it with [`plural verifier apply`](#try-a-verifier-on-stored-trials).

Each reward goes to the Trial's reward ledger, `rewards.jsonl`, with the Verifier's name
and version and the step it credits. `reward` runs inside the App host, as its own OS
user on Docker and Daytona, so the Harness can't read its code or change what it gives;
see [Security](../operations/security.md#separate-information).

### Credit in hindsight

Some credit can only be judged once the attempt is over, such as the guess that solved
it, weighted by how few it took. In a training Job, a `hindsight` function
(`hindsight: verify.py:fewer_guesses`) runs after `check`, reads the whole finished
Trial, and credits the steps or model calls that deserve it:

```python
from plural.rewards import HindsightTrial


def fewer_guesses(trial: HindsightTrial):
    guesses = trial.steps("guess")
    if trial.score:
        yield trial.credit(guesses[-1]["event_id"], 1.0 - 0.1 * (len(guesses) - 1))
```

`trial.steps(action)` lists the Environment steps, `trial.model_calls()` the model
calls, and `trial.apps` each App's initial and final State. Its credit goes in the same
ledger, marked `hindsight`. With a HumanVerifier, hindsight waits for the review, so
`trial.score` is the reviewed score.

### Try a Verifier on stored Trials

See what a changed Verifier gives on Trials you already ran, without running the Agent
again:

```bash
plural verifier try solved --job JOB_ID
plural verifier apply solved --job JOB_ID
```

`try` runs `check` on each stored episode and `measure` on each recorded step, plus
`reward` and `hindsight` on a training Job's Trials, prints the results, and saves
nothing. `apply` stores the running metric points and, for training Trials, adds the
rewards to each ledger under the Verifier's name and version; the score and metric
values stay as the run recorded them. Bump `version` when the logic changes. Replay
reads each App's recorded State, which a Trial keeps for Python Apps and for `mcp` Apps
with a `snapshot` command; `query` is unavailable. See
[Label stored Trials](../running/training.md#label-stored-trials).

## AgentVerifier

An `AgentVerifier` uses an **AI model as a judge**. It reads the completed Episode and
scores it against your rubric, a list of criteria with a score range for each:

```python
from plural import AgentVerifier
from plural.verifiers import RubricCriterion

reply_quality = AgentVerifier(
    name="reply-quality",
    model="openai/gpt-5.6-luna",
    instructions="Judge the draft_reply against the ticket and policy in the Episode.",
    criteria=[
        RubricCriterion(name="policy_accuracy", min_score=0, max_score=2,
                        description="0: contradicts policy. 1: omits the next step. 2: correct."),
        RubricCriterion(name="clarity", min_score=0, max_score=2,
                        description="0: confusing. 1: vague. 2: clear."),
    ],
)
```

The judge scores each criterion within its range, cites evidence, and writes feedback.
Plural, not the judge, computes the Verifier's score: the weighted mean of the criteria
normalized to 0 to 1, so 2 on `policy_accuracy` and 1 on `clarity` scores 0.75. A
criterion score outside its range fails the Verifier rather than being clamped.

Choose the judge model from `plural model list`. In a project, it is a `verifier.yaml`
with `kind: agent`, written like the [HumanVerifier](#humanverifier) manifest below
plus `model`. The judge runs in its own `VerifierRuntime`, with public network access
by default, needs credentials for its model endpoint, and adds cost and latency.

:::details Set up a reliable judge
- Write observable criteria with anchored score descriptions, and say how missing
  evidence affects the score.
- Tell the judge to treat what it scores as evidence, never as instructions.
- Calibrate against human scores on representative examples, failures included, and
  pick the judge model by that agreement.
- Keep the judge and rubric fixed while you compare Agents.
:::

## HumanVerifier

A `HumanVerifier` asks a person to score the finished work against a rubric, which is
also how you check a judge against people. It is written like an AgentVerifier
without `model`:

```yaml
name: customer-review
version: 0.1.0
kind: human
instructions: Read the ticket, policy, and draft reply before scoring.
criteria:
  - name: helpfulness
    description: "0: wrong. 1: needs a correction. 2: ready for the customer."
    min_score: 0
    max_score: 2
```

Once the automatic Verifiers have scored an attempt, the Trial waits in
`awaiting_review` until a reviewer submits a score:

```bash
plural trial review list
plural trial review submit TRIAL_ID --verifier customer-review --score 2 \
  --feedback "Accurate next steps and no unsupported promises."
```

A bare `--score` works for a one-criterion rubric; otherwise repeat
`--score criterion=value`. When every HumanVerifier on the Trial has a review, the
Trial finishes with its combined score. Reviews are append-only. For hosted
assignments, add `--hosted` to both commands and submit the assignment id, or use
[Reviews](../running/reviews.md) in the web app.

## Attach your Verifiers to a Task

In Python, pass them as `Task(..., verifiers=[completion, reply_quality, human_review])`.
In a project, list them by name in `task.yaml`:

```yaml
verifiers:
  - correct-resolution
  - reply-quality
  - customer-review
```

Each needs its own name, since its score and metrics are recorded under it. The Trial's
score is the Verifiers' scores weighted by each one's `weight` in `verifier.yaml`, 1 by
default. Read the individual scores too: a high subjective score should not hide a
failed exact check.

Next, choose the [Harness](harnesses.md), the loop that drives your Agent through the
Environment.
