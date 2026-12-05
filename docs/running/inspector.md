---
route: /docs/running/inspector
title: Find out why an Agent fails
order: 89
description: The Inspector explains each failed Trial with a cause and its evidence, tests Agent causes with forks, turns a confirmed cause into a new Agent version, and reports the numbers.
audience: all
nav: true
nav_group: Run
---
# Find out why an Agent fails

A score tells you how often an Agent fails. The **Inspector** tells you why. It is an
Agent built on Plural, like yours: it reads a failed Trial's evidence through read-only
tools, names the step where the Trial went wrong and the cause, and, when the cause is
something about your Agent, tests it by [forking](forks.md) the Trial with the cause
removed. Each cause it finds is a **Finding**. A Trial that failed for two independent
reasons, such as a wrong price and a date the mill can't meet, gets one for each.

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
F23 trl_0d6ae3662d630480c3443cfc quote-036: tools, confirmed, step 5, explains delivery_feasible
   The Agent skipped the schedule check because its description labeled it optional,
   then promised the customer's requested date.
   fork X2 (job_c141b3ace93432adbec7582a) on delivery_feasible: no clear effect
   fork X3 (job_16a63f356435fd8261867623) on delivery_feasible: likely matters
...
```

That is quote-bot from the `examples/quoting` project, inspected on November 18, 2026,
when its Benchmark had 46 dev Tasks. quote-bot has two planted weaknesses: its
instructions round the price per ton, and the schedule tool is described as optional.
quote-036 failed two gates for those two causes, so it has a Finding for each: F22 for
the rounding rule and F23 for the schedule tool.

Only dev Trials are inspected. Held-out Trials are never shown to the Inspector, so
what it learns can't leak into the set you confirm a fix on.

## What a Finding says

| Field | What it holds |
| --- | --- |
| `critical_step` | The first step after which the Trial could no longer succeed. |
| `cause` | A cause dimension, below. |
| `gates` | The Trial's failed gates this cause explains. Every failed gate is explained by some Finding. |
| `summary` | The cause, in a sentence or two. |
| `evidence` | What in the Trial shows it: steps, State, the Verifier's output. At least one item. |
| `forks` | Each fork that tested it, with how often each side passed and the verdict. |
| `status` | `confirmed`, `inferred`, `refuted`, or `inconclusive`, computed from the forks. |
| `remedy` | For an Agent cause, the change the forks tested. |

The **cause dimensions** are `model`, `context`, `tools`, `instructions`, and `harness`,
which a change to the Agent can fix, and `environment`, `grader`, `task`, and
`integrity`, which it can't.

`grader` and `task` both mean no Agent could have passed. `grader` means the answer key
(the Task's `expected`) is right but the Verifier's code judges wrongly. `task` means
the answer key is wrong, or the request and its files leave out something needed to
reach it. To tell them apart, the Inspector plays the Task's reference solution through
the same Environment and Verifiers, reusing the check `plural task validate` saved. If
the reference passes, the cause is the Agent's. If it fails too, a key that contradicts
the request, or a request missing what the key needs, is `task`; a right key judged
wrongly is `grader`.

One cause can hide another. When a fork removes the first cause, the Inspector checks
the forked Trials for a second, often a wrong answer key, and records it as its own
Finding. A fork is judged on the gates its Finding explains, so a fix for one of two
failures shows its effect even though the Trial still fails the other.

### How the status is decided

The status is computed, never chosen by the model:

- **`confirmed`**: a fork with the Finding's remedy passed more often than its controls,
  with a 95% interval that excludes zero.
- **`refuted`**: its forks decided against it, with an interval that rules out any
  improvement.
- **`inconclusive`**: too few Trials, or an interval that still allows an improvement.
  Two passes in four against none in four is `inconclusive`, not `refuted`.
- **`inferred`**: nothing was forked.

A confirmed Finding's remedy is the one its winning fork tested, so
`plural agent revise` ships what was proven. A fork changes the Agent, so a `grader` or
`task` Finding is always `inferred`. A `model` Finding is recorded only when a fork that
switched the Agent to another model, and changed nothing else, beat its controls; so it
is always `confirmed`, and with forks off there is never one.

`plural job inspect` saves the Findings beside the Job as `findings.json`. For a
recorded Job, the hosted Job's **Why it failed** tab shows the breakdown and each
Finding, linked to the fork Trials that tested it. Each fork is recorded as a Job with
purpose `fork`, linked by `forked_from_job_id`, and a changed Agent it ran is saved as a
revision that doesn't become current.

## Depth and budget

| `--depth` | What it does |
| --- | --- |
| `quick` | Reads the evidence and records Findings, with no forks. Every Finding is `inferred`. |
| `standard` | Forks to test an Agent cause, four Trials a side. The default. |
| `deep` | Forks every plausible Agent cause, six Trials a side. |

- `--budget-usd` caps what forks may spend across the Job, split evenly over the failed
  Trials.
- `--trial` inspects only the Trials named, and `--concurrency` sets how many run at
  once.
- `--model` picks the Inspector's model, by default `openai/gpt-5.6-luna`.
- `--fork-model` limits the models a fork may switch the Agent to. Repeat it for
  several; by default any gateway model is allowed.

Forks need hosted access: sign in and bind the project, or scope your key with
`plural auth scope --project`. Without it, every depth runs with forks off.

:::details Fork deadlines, cost, and the fork key
A fork's Trials run under the forked Trial's own Environment limits. Its deadline is
those limits for each wave of four forks, plus five minutes. A fork that runs past its
deadline can't support a Finding, but its cost still counts: each fork Trial writes its
cost to `inspection-forks.jsonl` beside the inspected Job.

The forks never run with your own key. Each inspection mints a key that can only call
models through the gateway, is tagged with the inspected Job, is never listed with your
keys, and is revoked when the inspection ends, or within twelve hours if it never does.
It never reaches the Inspector's model or your Agent's Harness. Nothing the Inspector
reads (State, the answer key, Verifier code, or other Findings) ever reaches the Agent
being tested.
:::

## Ask about one Trial

```bash
plural trial ask trl_0c4c9d039816ff11b163e147 "Did it ever check the schedule?"
```

The Inspector answers from the same evidence tools, without forking.

## Teach it about your project

The Inspector reads three optional files in your project's `inspector/` folder:

- **`signals.py`**: your own checks over a Trial, which the Inspector sees first. Each
  is a function marked `@signal`:

  ```python
  from plural.inspector.signals import Signal, signal

  @signal("quoted_without_schedule")
  def quoted_without_schedule(trial):
      actions = [step.get("action") for step in trial.steps]
      if "submit_quote" in actions and "check_schedule" not in actions:
          yield Signal("quoted_without_schedule", actions.index("submit_quote") + 1,
                       "quoted a date without checking the schedule")
  ```

  Built in: `unknown_action`, `action_error`, `repeated_action`, `unused_tool`,
  `failed_gate`, `stop_reason`, `large_context`, `context_compacted`, and
  `errors_after_compaction`. A signal that raises is reported as `signal_failed`.
- **`causes.yaml`**: cause dimensions of your own, each with a description and whether a
  change to the Agent can fix it.
- **`patterns.yaml`**: known failure patterns, as a list of `{name, description}`,
  which the Inspector checks first.

A call to a tool the Agent wasn't offered, made up or hidden by `tool_overrides`, is
recorded as a step with `unknown_action` in its info and never run. The model is told
the action doesn't exist, without naming the others. This holds for every Harness.

## Turn a Finding into a new Agent version

```bash
plural agent revise quote-bot --from-finding F1
```

`revise` applies a **confirmed** Finding's remedy to `agents/quote-bot/agent.yaml`,
raises its minor version, and adds an entry to `CHANGELOG.md` beside it with the
Finding, the change, its evidence, and the forks that confirmed it. A remedy can change
the instructions, the model, the Harness config, including its
[context policy](../project/agents.md#keep-a-long-episode-in-context), or a tool's
description in [`tool_overrides`](../project/agents.md#change-what-a-tool-says).
`--job` picks the inspected Job when several hold an `F1`.

`--from-fork` instead ships the exact remedy one winning fork tested, by its fork Job id
or, with `--job`, its test id such as `X1`. The fork must have changed the Agent itself,
not what the Agent saw.

```bash
plural agent revise quote-bot --from-fork job_beac2b4f0a6151cd9cf2c091
```

A remedy changes the Agent for every Task, so it may not name one Task's world: a
customer, an item, an id, or a value from the answer key or initial State, unless every
other dev Task in the Job has it too. Names the Agent's instructions or tools already
use are allowed. Describe the kind of thing instead, such as "every supplier account".

`revise` refuses a Finding that isn't confirmed, and one whose cause a change to the
Agent can't fix, such as `grader`. For an [External Agent](../project/external-agents.md),
which Plural can't change, it writes `agents/NAME/fixes/F1.md` for its team instead.

Then prove the new version on Tasks it was never tuned against:

```bash
plural run -b quoting -a quote-bot --heldout
plural job report NEW_JOB --compare OLD_JOB
```

## Report on a Job

```bash
plural job report job_7e9fb7741358c5191bc0e413 --compare job_31c0... --findings
```

A report has four sections:

1. **How the Agent performs**: pass rate, success rate, and mean score with its 95%
   interval, on dev and held-out Tasks, and every metric with its interval.
2. **Why it fails**: the breakdown by cause, and with `--findings`, each Finding.
3. **What changed**: with `--compare`, a paired comparison on the Tasks both Jobs ran,
   on pass rate and success rate, separately for dev and held-out Tasks, each with a
   verdict (`better`, `worse`, `within_noise`, `not_enough_data`).
4. **Why the numbers can be trusted**: trust tiers, integrity findings, and which Tasks
   passed their checks.

Code computes every number. Each is a **fact** with an id and the Trials it came from.
With `--summary`, a model writes a short summary that may only cite facts by id, such
as `{N3}`, which are replaced with the computed values; a summary that writes a number
itself is rejected. The report is written to `.plural/jobs/JOB/report.md` and
`report.json`, and to the hosted Job's **Report** tab for a recorded Job.

## How accurate it is

inspector-bench measures the Inspector on failures whose cause is known. It starts from
a healthy quote-bot, plants one fault at a time, and keeps each dev Trial the healthy
Agent passed and the faulty one failed. A case is right when the Finding names the
planted cause, a critical step the answer key accepts (not scored for `task` or
`grader`), and words that name the fault.

```bash
python -m plural.inspector.faults build examples/quoting /tmp/inspector-bench
python -m plural.inspector.faults run /tmp/inspector-bench
```

The fault injector is a development tool, not a command. `run` needs `PLURAL_API_KEY`
and `--project` to fork.

Measured on November 19, 2026, with the Inspector and quote-bot both on
`openai/gpt-5.6-luna`, standard depth, a $0.25 fork budget per case, and at most 12 dev
Tasks per fault. The Inspector's own model calls cost $0.11 for all 35 cases. The full
result is `examples/quoting/inspector-bench.json`.

| Fault | Cause | Right |
| --- | --- | --- |
| A tool hidden | tools | 3 of 4 |
| A tool described as optional | tools | 2 of 3 |
| Round the price | instructions | 3 of 4 |
| Always promise the requested date | instructions | 0 of 4 |
| Never hand off | instructions | 3 of 4 |
| A weaker model (Claude Haiku 4.5) | model | 2 of 4 |
| The Verifier checks the list price | grader | 2 of 4 |
| The answer key doubles the tons | task | 3 of 4 |
| The request leaves out the quantity | task | 4 of 4 |
| **All** | | **22 of 35 (63%)** |

It named the planted cause in 27 of 35 cases. Most misses name `instructions` at step 1.
A padded-context fault broke nothing at about 40k or 200k tokens, so it has no cases.
With four cases a fault, one run moves a fault by a case or two either way.
