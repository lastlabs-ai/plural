---
route: /docs/running/inspector
title: Find out why an Agent fails
order: 89
description: The Inspector explains each failed Trial with a cause and its evidence, tests Agent causes with forks, turns a confirmed cause into a new Agent version, and reports the numbers.
audience: all
nav: true
nav_group: Run
---
<!-- examples: quoting -->
# Find out why an Agent fails

A score tells you how often an Agent fails. The **Inspector** tells you why each
failed [Trial](trials.md) of a [Job](jobs.md) failed.

```bash
plural job inspect job_7e9fb7741358c5191bc0e413
```

```text
Inspected 30 of 30 failed Trials of Job job_7e9fb7741358c5191bc0e413 (standard), $4.15:
  instructions   23   77%  20 confirmed
  model           5   17%  0 confirmed
  grader          3   10%  0 confirmed
  tools           2    7%  1 confirmed
F1 trl_0c4c9d039816ff11b163e147 quote-002: instructions, confirmed, step 5, explains price_correct
   The Agent rounded the tool-returned market price from $1,225.55/t to $1,226/t exactly
   as its pricing instructions required, but the price gate required the unrounded
   latest price.
   fork X1 (job_beac2b4f0a6151cd9cf2c091) on price_correct: likely matters
...
```

The Inspector is an Agent built on Plural that reads a failed Trial's evidence through
read-only tools, including each simulated person's private instructions and replies.
It names the step where the Trial went wrong, and the cause. When the
cause is in your Agent, a [fork](forks.md) with the cause removed tests it. Each cause
is a **finding**, so a Trial that failed for two separate reasons gets two.

This is `quote-bot` from `examples/quoting`. Its planted weaknesses are a
rule that rounds the price per ton, and a schedule tool described as optional.
The Inspector never sees held-out Trials, so what it learns can't leak into the set
you confirm a fix on.

## What a finding says

A finding (`Finding` in code) has a `cause`, a `summary`, and a `status`. Its
`critical_step` is the first step after which the Trial could no longer succeed. Its
`gates` are the failed gates it explains; some finding explains each failed gate. Its
`evidence` has at least one item: steps, State, or the Verifier's output. Its `forks`
tested it, with how
often each side passed. For an Agent cause, `remedy` is what they tested.

A change to the Agent can fix the cause dimensions `model`, `context`, `tools`,
`instructions`, and `harness`. It can't fix `environment`, `grader`, `task`, or
`integrity`.

`grader` and `task` both mean no Agent could have passed. `grader` means the
answer key (the Task's `expected`) is right, but the Verifier judges wrongly. `task`
means the key is wrong, or the request leaves out something the key needs. To tell them apart, the Inspector reuses the reference solution check that
`plural task validate` saved. If the reference passes, the cause is the Agent's.

One cause, often a wrong answer key, can hide another. The Inspector checks forked
Trials for a second cause, and records it as its own finding. A fork is judged only on
the gates its finding explains.

### How the status is decided

Code computes the status, not the model.

- `confirmed`: a fork with the finding's remedy passed more often than its controls,
  with a 95% interval that excludes zero.
- `refuted`: the interval of its forks rules out any improvement.
- `inconclusive`: too few Trials, or an interval that still allows an improvement.
  Two passes in four against none in four is `inconclusive`, not `refuted`.
- `inferred`: nothing was forked.

A `grader` or `task` finding is always `inferred`, since a fork changes the Agent.
A `model` finding needs a fork that switched only the model to beat its controls, so
it is always `confirmed`. With forks off, there is none.

Plural saves findings beside the Job as `findings.json`. A recorded Job's **Why it
failed** tab links each one to its fork Trials. Each fork is a Job with
purpose `fork`, linked by `forked_from_job_id`. A changed Agent that a fork ran is
saved as a revision that doesn't become current.

## Depth and budget

| `--depth` | What it does |
| --- | --- |
| `quick` | No forks, so every finding is `inferred`. |
| `standard` | Forks to test an Agent cause, four Trials a side. The default. |
| `deep` | Forks every plausible Agent cause, six Trials a side. |

`--budget-usd` caps what forks can spend across the Job, split evenly over the failed
Trials. `--trial` inspects only the named Trials, and `--concurrency` sets how many at
once. `--model` selects the Inspector's model, `openai/gpt-5.6-luna` by default.
Each `--fork-model` adds a model that a fork can switch the Agent to, instead of any
gateway model.

Forks need hosted access. Sign in and bind the project, or scope your key with
`plural auth scope --project`. Without it, every depth runs with forks off.

:::details Fork deadlines, cost, and the fork key
A fork's Trials run under the forked Trial's Environment limits. Its deadline is
those limits for each wave of four fork Trials, plus five minutes. A fork
past its deadline can't support a finding, but its cost still counts in
`inspection-forks.jsonl` beside the inspected Job.

Forks never run with your own key. Each inspection makes a gateway-only key tagged
with the inspected Job, never listed with your keys. Plural revokes it when the
inspection ends, or within twelve hours. The key never reaches the Inspector's model
or your Agent's Harness. Nothing the Inspector reads (State, the answer key, Verifier
code, other findings) reaches the Agent under test.
:::

## Ask about one Trial

```bash
plural trial ask trl_0c4c9d039816ff11b163e147 "Did it ever check the schedule?"
```

The Inspector answers from the same evidence, without forks.

## Teach it about your project

The Inspector reads three optional files in your project's `inspector/` folder:

- **`signals.py`**: your checks over a Trial, which the Inspector sees first, each
  marked with `@signal`:

  ```python
  from plural.inspector.signals import Signal, signal

  @signal("quoted_without_schedule")
  def quoted_without_schedule(trial):
      actions = [step.get("action") for step in trial.steps]
      if "submit_quote" in actions and "check_schedule" not in actions:
          yield Signal("quoted_without_schedule", actions.index("submit_quote") + 1,
                       "quoted a date without checking the schedule")
  ```

  The built-in ones are `unknown_action`, `action_error`, `repeated_action`,
  `unused_tool`, `failed_gate`, `stop_reason`, `large_context`, `context_compacted`,
  and `errors_after_compaction`. A signal that raises an error is reported as
  `signal_failed`.
- **`causes.yaml`**: your cause dimensions, each with a description and whether a
  change to the Agent can fix it.
- **`patterns.yaml`**: known failure patterns, a list of `{name, description}` that
  the Inspector checks first.

No Harness runs a call to a tool the Agent wasn't offered. Plural records it as a step
with `unknown_action` in its info, and tells the model only that the action doesn't
exist.

## Turn a finding into a new Agent version

```bash
plural agent revise quote-bot --from-finding F1
```

`revise` applies a `confirmed` finding's remedy to
`agents/quote-bot/agent.yaml`, and raises its minor version. It records the finding,
change, evidence, and forks in `CHANGELOG.md` beside it. A remedy can change the
instructions, the model, the Harness config, or a tool's description in
[`tool_overrides`](../project/agents.md#change-what-a-tool-says). The Harness config
includes its [context policy](../project/agents.md#keep-a-long-episode-in-context).

`--job` selects the inspected Job when several hold an `F1`. `--from-fork` ships the
exact remedy that one winning fork tested instead. Name the fork by its fork Job id,
or by its test id with `--job`, such as `X1`. The fork must have changed the Agent,
not what the Agent saw.

A remedy applies to every Task. It can't name a customer, an id, or a value from one
Task's answer key or initial State. It can if every other dev Task in the Job has the
value, or the Agent's instructions or tools use it.
`revise` refuses a finding that isn't confirmed, or whose cause the Agent can't fix.
For an [External Agent](../project/external-agents.md), which Plural can't change, it
writes `agents/NAME/fixes/F1.md` for its team.

Then test the new version on the held-out Tasks:

```bash
plural run -b quoting -a quote-bot --heldout
plural job report NEW_JOB --compare OLD_JOB
```

## Report on a Job

```bash
plural job report job_7e9fb7741358c5191bc0e413 --compare OLD_JOB --findings
```

A report has four sections:

1. **How the Agent performs**: the pass rate, success rate, mean score, and every
   metric on dev and held-out Tasks, each with its 95% interval. Its pass^k is the
   share of Tasks where all *k* attempts reached the success threshold. A failed attempt
   counts as a miss. When the Benchmark has `categories`, pass^k is also given for
   each category.
2. **Why it fails**: the breakdown by cause, and with `--findings`, each finding. In a
   party, each seat whose Harness failed, with its Agent and the reason. Each counts as
   its Agent's failure.
3. **What changed**: with `--compare`, a paired comparison of pass rate and success
   rate on the Tasks both Jobs ran, with dev and held-out Tasks apart. Each has a
   verdict: `better`, `worse`, `within_noise`, or `not_enough_data`.
4. **Why the numbers can be trusted**: how many Trials are Verified and why the rest
   aren't, the integrity flags, and which Tasks passed their checks.

Code computes every number, each a **fact** with an id and the Trials it came
from. With `--summary`, a model writes a summary that can cite facts only by id,
such as `{N3}`. Plural rejects a summary that writes a number itself. The report goes
to `report.md` and `report.json` beside the Job, and to a recorded Job's **Report**
tab.

## How accurate it is

inspector-bench plants one fault at a time in a healthy `quote-bot`. It keeps each
dev Trial the healthy Agent passed and the faulty one failed. Its headline is the
**pass rate**. A case is right only when the finding passes every gate of
`finding-check`. The finding must name the planted cause and the fault, and a critical
step the answer key accepts (not scored for `task` or `grader`).

The mean score, which credits each check a finding gets right, isn't the headline. The fault injector is a development tool,
`python -m plural.inspector.faults build|run`, not a command.

The run was on November 19, 2026, with the Inspector and `quote-bot` on
`openai/gpt-5.6-luna`, standard depth, and a $0.25 fork budget for each case. The full
result is `examples/quoting/inspector-bench.json`. The baseline is pending: this run kept no check results
for each case to compute its pass rate again. A new run comes before 1.0.

| Fault | Cause | Passed |
| --- | --- | --- |
| A tool hidden | `tools` | 3 of 4 |
| A tool described as optional | `tools` | 2 of 3 |
| Round the price | `instructions` | 3 of 4 |
| Always promise the requested date | `instructions` | 0 of 4 |
| Never hand off | `instructions` | 3 of 4 |
| A weaker model (Claude Haiku 4.5) | `model` | 2 of 4 |
| The Verifier checks the list price | `grader` | 2 of 4 |
| The answer key doubles the tons | `task` | 3 of 4 |
| The request leaves out the quantity | `task` | 4 of 4 |
| **All** | | **22 of 35 (63%)** |

It named the planted cause in 27 of 35 cases. Most misses name `instructions` at step
1. With four cases for each fault, one run moves a fault by a case or two either way.
