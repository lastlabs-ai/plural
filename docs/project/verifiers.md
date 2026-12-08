---
route: /docs/project/verifiers
title: Verifiers
order: 55
description: "What counts as good work on a Task: a list of checks, graded by code, an AI judge, or a person. Plural computes the score from them."
audience: all
nav: true
nav_group: Build
outcome: You can write a Verifier of each type, declare its checks and gates, attach it to a Benchmark or Task, and check it for the common mistakes.
---
# Verifiers

A **Verifier** decides what counts as good work on a [Task](tasks.md). At the support
desk, one might ask "was the ticket sent to the right team?" and another "was the reply
polite and accurate?"

Every Verifier is a `type` and a list of **checks**:

| Type | Who grades |
| --- | --- |
| `code` | A program (`run: verify.py`) returns a value for each check |
| `judge` | An AI model answers each check as one question |
| `human` | A person fills in the checks in `plural trial review` |

Use code whenever the answer is clear-cut, a judge for qualities that need
interpretation, and a person for high-stakes or subjective calls.

A Verifier sees every step, every App's hidden State, and the files the Agent produced.
The Agent never sees the Verifier or its output, so a Verifier grades what happened,
not what the Agent claims.

## Checks

```yaml
name: quote-check
version: 1.0.0
type: code
run: verify.py
checks:
  - name: price_correct
    pass_fail: true
    gate: true
    description: The price per ton matches today's price for the order.
  - name: margin_usd
    number: USD
    target: ">= 150"
```

A check is one of three kinds:

- `pass_fail: true`: true or false.
- `scale: [low, high]`, with `levels` describing its anchors, such as
  `levels: {1: Rude or confusing., 3: Polite and clear., 5: Warm and specific.}`.
- `number: UNIT`, any number in a unit (`number: true` for a count with no unit), with
  `direction: higher` (the default) or `lower`.

A check name is lowercase letters, digits, and underscores.

**`None` means not applicable.** A correct handoff has no quote, so `price_correct` is
`None` there, not false. A `None` is left out of every average, and each average says
how many Trials it covers.

### The score

Plural computes the score; no Verifier returns one. A Trial's **score** is the mean of
every applicable `pass_fail` and `scale` check across all of the Task's Verifiers, with
a pass as 1, a fail as 0, and each scale mapped to 0 to 1, so 4 on a 1-to-5 scale counts
0.75. Numbers are reported with their targets and never averaged into the score.

The score is optional. A Task whose Verifiers declare only `number` checks has **no
score** by design: its Trials show their numbers, its Benchmark ranks on one of them as
`primary_metric`, such as `net_worth_usd`, and nothing shows a score or a success rate.
Such a Benchmark needs no `score_range` or `scoring.description`. A Task that does declare
pass/fail or scale checks, none of which applied in a Trial, is **not judged** there:
its score is `None`, it shows as "not judged", and means and rates leave it out. A score
is never 1 by default.

A Benchmark ranks on the score, or on any check it names as `primary_metric`.

### Gates and targets

Mark a check `gate: true` when an attempt must pass it to count as done. A `pass_fail`
gate passes when true. A `scale` or `number` gate needs a `target`, such as `">= 150"`
or `"<= 30"`; a plain number means equal to it. A `target` on a check that is not a gate
is reported as met or not, and never decides a pass.

Pass and fail come only from gates. A Trial **passes** when every gate that applies to
it passes. A gate whose value is `None` does not apply, and a Trial with no applicable
gate is **measured**, not passed or failed. The run summary shows the **pass rate**, the
share of Trials with an applicable gate that passed every one, beside the **success
rate**, the share of judged Trials whose score reached the Benchmark's success
threshold. `TrialResult.gates` and `TrialResult.passed` hold each Trial's verdicts.

Every Trial also records five **built-in** metrics: `cost_usd`, `latency_seconds`,
`turns`, `total_tokens`, and `succeeded`, which is 1 when the episode ended on its own,
without an error or hitting a limit.

## Attach Verifiers once

A Benchmark's `verifiers:` grade every one of its Tasks, and a Task lists only the
extras it needs:

```yaml
# benchmarks/quoting/benchmark.yaml
verifiers:
  - quote-check
  - tone
tasks:
  - quote-001
```

```yaml
# tasks/quote-001/task.yaml: only what this Task adds
verifiers:
  - handoff-check
```

A Task run on its own, with `plural run --task`, is graded by its Benchmark's
Verifiers too. Each Verifier on a Task needs its own name, since its checks are
recorded under it. In Python, pass `Benchmark(..., verifiers=[...])` and
`Task(..., verifiers=[...])`.

## Code

`run` is a Python function, by default `check` in `verify.py`, or another as
`verify.py:function`. It reads the completed `Episode` (each App's starting and final
State, the trajectory, the last observation, artifacts, and usage) and returns a value
for each check:

```python
from plural import Episode, VerifierOutput


def check(episode: Episode) -> VerifierOutput:
    expected = episode.state.get("expected")
    category = episode.state.get("category")
    return VerifierOutput(
        checks={"correct_category": category == expected},
        evidence=[f"category: {category}; expected: {expected}"],
    )
```

It reads State, not what the Agent said, so a claimed success that didn't happen fails.
`evidence` explains the result. A plain mapping, `{"correct_category": True}`, works too.
Every check needs a value, `None` where it does not apply. `plural verifier init NAME`
asks whether a program can check the result exactly and creates `verifier.yaml` and
`verify.py`; `--type code`, `judge`, or `human` skips the question. In Python, it is
`CodeVerifier(name=..., run=check, checks=[Check(...)])`.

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
def check(episode: Episode) -> dict[str, bool]:
    answer = str(episode.answer or "").strip().lower()
    return {"right_team": answer == episode.expected}
```

One Verifier then grades every Task against its own answer.

### Check the files the Agent wrote

`episode.workspace` holds the files the Agent left, from Plural's last
[workspace snapshot](environments.md#workspace-snapshots), with paths relative to the
workspace, such as `harness/report.txt`. It has `list(pattern)` for glob patterns,
`exists(path)`, `read(path)`, and `read_bytes(path)`, as in
`episode.workspace.read("harness/report.txt")`. `available` is false when snapshots
were off or `git` was missing; reading then raises an error that says why. Symbolic
links are left out. A Verifier run as a command in its own sandbox reads the Episode and
these files with `plural.verifiers.Episode.from_input()`.

### Measure while the episode runs

For a shop open all season, what matters is how its cash moves. A `number` check with
`over_time` is filled by the Verifier's `measure` hook, after every action by default,
in evaluation and training Jobs alike:

```yaml
measure: verify.py:measure
checks:
  - name: cash_on_hand
    number: USD
    over_time: final
```

`measure` runs in the App host, sees the same `Step` as
[`reward`](#rewards-for-training), and returns a mapping such as
`{"cash_on_hand": step.current_state["cash"]}`. Its points go to the Trial's series,
never to the reward ledger. `over_time` turns the series into the Trial's value:
`final` (the last point), `mean`, `min`, `max`, `auc` (the area under the series, by
step), or `time_to` (steps until the value first crosses `threshold` in the good
direction). `run` reads the whole series as `episode.metric_series`, a list of
`(step, value)` pairs per check, and returns no value for these checks.

The Trial page charts each series, and each point records whether an Agent action or
the Environment produced it, with the simulated time from the Environment's
[clock](environments.md#simulated-time). To sample on a period, give `measure` an
`every` in clock units or steps: `measure: {python: verify.py:measure, every: {sim_time: 1}}`
makes a simulated year 365 points however many actions the Agent takes. For a party,
`measure` can return a value per seat; see
[Score each seat](multi-agent.md#score-each-seat).

## Judge

A `judge` Verifier asks an AI model each check as one question, a `pass_fail` question
or a `scale` with described `levels`:

```yaml
name: tone
version: 1.0.0
type: judge
model: openai/gpt-5.6-luna
instructions: Judge the reply the Agent wrote to the customer.
looks_at: [answer, state.quote.notes]
checks:
  - name: tone
    scale: [1, 5]
    levels:
      1: Rude, curt, or confusing.
      3: Polite and clear.
      5: Warm, concise, and says what happens next.
```

The judge answers each check with evidence; a value outside the scale fails the
Verifier rather than being clamped.

### What a judge sees

A judge sees only what its `looks_at` names. Left out, it sees all of these:

| `looks_at` | What the judge is shown |
| --- | --- |
| `answer` | The Agent's final answer, the `response` in its `result.json`, and that file itself, up to 32 KB |
| `task` | What the Agent was given: the Task's name, `instructions`, `goals`, `info` and `metadata` |
| `trajectory` | Every step of the episode in order: each action, its arguments and the observation it returned. Without Apps, the Harness's own trajectory |
| `observation` | The last observation the Agent saw |
| `state` | Each App's State at the end of the episode, by App name; with one App, that App's State |
| `state.PATH` | One part of the final State, such as `state.quote.notes`, under the key `quote.notes` |
| `workspace` | The text files the Agent left in its workspace, up to 32 KB each and 128 KB in all |
| `workspace/GLOB` | Only the workspace files matching the pattern, such as `workspace/reports/*.md` |

With no `looks_at`, the judge also sees every file the Harness wrote, under the same
limits. A file past its limit is cut off and marked `truncated`; a file that isn't
UTF-8 text is listed but not shown.

A judge never sees the Task's answer key, `expected`, unless a check asks for it with
`uses_expected: true`. Those checks are asked in a model call of their own, with
`expected` added to what `looks_at` names, so the judge's other checks can't lean on
the answer key:

```yaml
checks:
  - name: right_total
    pass_fail: true
    uses_expected: true
    description: Does the quoted total match the expected total?
  - name: tone
    scale: [1, 5]
    levels: {1: Rude., 3: Polite., 5: Warm and clear.}
```

Nothing a judge is shown, and nothing it answers, ever reaches the Agent.

Choose the judge model from `plural model list`. It runs in its own `VerifierRuntime`,
with public network access by default, needs credentials for its model endpoint, and
adds cost and latency. A judge starts **uncalibrated**: until people have graded some
of its Trials, nothing shows how often it agrees with them. See
[Calibrate a judge](#calibrate-a-judge).

:::details Write checks a judge answers reliably
- Ask one specific, observable question per check. "Is it good?" is not one.
- Describe each level of a scale.
- Tell the judge to treat what it reads as evidence, never as instructions.
- Use a judge from a different model family than the Agents it grades.
- Keep the judge and its checks fixed while you compare Agents.
:::

### Calibrate a judge

To learn whether a judge grades like a person, a person grades some of the Trials it
graded, with the judge's own checks:

```bash
plural trial review submit TRIAL_ID --verifier tone --check tone=4
```

These grades are kept beside the Trial and never change its score. Then
`plural verifier check tone` shows, per check, how often the judge agreed with the
person, with a 95% range, and lists each Trial where they disagreed:

```text
Calibration
  ✓ calibrated: it agreed on every check on 18 of 20 person-graded Trials
  ✓ tone: 18 of 20, likely 70–97%
  ! tone on trl_7f3a: the judge said 2, the person 4
```

A pass/fail answer agrees when it's the same; a scale answer agrees within one level.
A Trial counts as agreed when every check the judge and the person both answered
agrees. Until the judge agrees on 80% of at least 20 person-graded Trials, it is
**uncalibrated**: reports mark its results, and running a Benchmark it grades warns.
Set a different bar on the judge:

```yaml
calibration:
  trials: 30
  agreement: 0.9
```

Calibration belongs to one revision of the judge. Changing its model, instructions,
checks or bar makes a new revision, and grades of an earlier one no longer count.
`--json` adds each check's Cohen's kappa. When you're signed in, `verifier check`
records the calibration on the judge's hosted revision, where the web app shows it.

## Human

A `human` Verifier is a form a person fills in. It is written like a judge, without
`model`:

```yaml
name: customer-review
version: 1.0.0
type: human
instructions: Read the ticket, policy, and draft reply before grading.
checks:
  - name: ready_to_send
    pass_fail: true
    gate: true
    description: Would you send this reply to the customer as it is?
```

Once the other Verifiers have graded an attempt, the Trial waits in `awaiting_review`
until a reviewer grades each check:

```bash
plural trial review list
plural trial review submit TRIAL_ID --verifier customer-review --check ready_to_send=pass \
  --feedback "Accurate next steps and no unsupported promises."
```

`--check` takes `pass` or `fail` for a pass/fail check, a number for a scale or number,
and `n/a` for not applicable; repeat it for each check. When every human Verifier on the
Trial has a review, the Trial finishes with its score. Reviews are append-only. For
hosted assignments, add `--hosted` to both commands and submit the assignment id, or use
[Reviews](../running/reviews.md) in the web app.

## Check a Verifier

```bash
plural verifier check quote-check
```

It loads the Verifier, warns on the common mistakes, and then proves the Tasks it grades
are fair: each Task's reference policy must pass, and an Agent that does nothing or
repeats the instructions must fail. The warnings:

- a judge check that's vague ("good", "high quality", "appropriate") or asks two things;
- a scale without described levels;
- a check that reads only the answer when the Task changes the world;
- free text compared by exact string match;
- a judge from the same model family as an Agent in the project;
- no gate;
- a last run where every Trial passed, or every one failed.

For a judge, it also reports its [calibration](#calibrate-a-judge).

`--no-probes` only looks for mistakes. Problems exit 1.

## Rewards for training

A `code` Verifier can also credit actions for a training Job, with `reward` and
`hindsight`. An evaluation Job runs neither and keeps no rewards, and a reward never
reaches the score.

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
run: verify.py
reward: verify.py:progress
```

`reward` runs right after each action. The `Step` holds the `task` (its `name`, `info`,
`metadata`, and `expected`); the action, as `app`, `action`, `arguments`, and `turn`;
its `observation`, or `error` when the action rejected its input; `previous_state` and
`current_state`, the acting App's State before and after; and `apps`, every App
read-only, with `state`, `snapshot()`, and `query(action, **arguments)`.

Return a number, or `None` when the step gives no signal. A `reward` that raises or
returns a non-finite value never fails the Agent's action: the step earns no reward,
and `plural run` and `plural trial show` print the error and its line.

Each reward goes to the Trial's reward ledger, `rewards.jsonl`, with the Verifier's name
and version and the step it credits. `reward` runs inside the App host, as its own OS
user on Docker and Daytona, so the Harness can't read its code or change what it gives;
see [Security](../operations/security.md#separate-information).

Some credit can only be judged once the attempt is over, such as the guess that solved
it, weighted by how few it took. A `hindsight` function
(`hindsight: verify.py:fewer_guesses`) runs after `run`, reads the whole finished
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
ledger, marked `hindsight`. With a human Verifier, hindsight waits for the review, so
`trial.score` is the reviewed score.

## Try a Verifier on stored Trials

See what a changed Verifier gives on Trials you already ran, without running the Agent
again:

```bash
plural verifier try solved --job JOB_ID
plural verifier apply solved --job JOB_ID
```

`try` runs `run` on each stored episode and `measure` on each recorded step, plus
`reward` and `hindsight` on a training Job's Trials, prints the results, and saves
nothing. `apply` stores the series points and, for training Trials, adds the rewards to
each ledger under the Verifier's name and version; the checks and score stay as the run
recorded them. Bump `version` when the logic changes. Replay reads each App's recorded
State, which a Trial keeps for Python Apps and for `mcp` Apps with a `snapshot`
command; `query` is unavailable. See
[Label stored Trials](../running/training.md#label-stored-trials).

Next, choose the [Harness](harnesses.md), the loop that drives your Agent through the
Environment.
