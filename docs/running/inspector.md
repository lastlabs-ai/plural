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
Agent built on Plural: it reads a failed Trial's evidence through read-only tools,
names the step where the Trial went wrong and the cause, and, when the cause is
something about your Agent, tests it by [forking](forks.md) the Trial with the cause
removed. Each cause it finds is a **Finding**; a Trial that failed for two independent
reasons gets one for each.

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

That is quote-bot from `examples/quoting`, whose planted weaknesses are instructions
that round the price per ton and a schedule tool described as optional. Only dev
Trials are inspected; held-out Trials are never shown to the Inspector, so what it
learns can't leak into the set you confirm a fix on.

## What a Finding says

A Finding names the `critical_step`, the first step after which the Trial could no
longer succeed; its `cause`; the failed `gates` it explains (every failed gate is
explained by some Finding); a `summary`; at least one item of `evidence` (steps,
State, the Verifier's output); the `forks` that tested it, with how often each side
passed; its `status`; and, for an Agent cause, the `remedy` the forks tested.

The **cause dimensions** are `model`, `context`, `tools`, `instructions`, and `harness`,
which a change to the Agent can fix, and `environment`, `grader`, `task`, and
`integrity`, which it can't.

`grader` and `task` both mean no Agent could have passed: `grader`, that the answer
key (the Task's `expected`) is right but the Verifier judges wrongly; `task`, that the
key is wrong or the request leaves out something needed to reach it. To tell them
apart, the Inspector reuses the reference-solution check `plural task validate` saved;
if the reference passes, the cause is the Agent's.

One cause can hide another, so the Inspector checks forked Trials for a second cause,
often a wrong answer key, and records it as its own Finding. A fork is judged only on
the gates its Finding explains.

### How the status is decided

The status is computed, never chosen by the model:

- **`confirmed`**: a fork with the Finding's remedy passed more often than its controls,
  with a 95% interval that excludes zero.
- **`refuted`**: its forks decided against it, with an interval that rules out any
  improvement.
- **`inconclusive`**: too few Trials, or an interval that still allows an improvement.
  Two passes in four against none in four is `inconclusive`, not `refuted`.
- **`inferred`**: nothing was forked.

A `grader` or `task` Finding is always `inferred`, since a fork changes the Agent. A
`model` Finding needs a fork that switched only the model to beat its controls, so it
is always `confirmed`, and with forks off there is none.

Findings are saved beside the Job as `findings.json`, and a recorded Job's **Why it
failed** tab shows each one, linked to its fork Trials. Each fork is recorded as a Job
with purpose `fork`, linked by `forked_from_job_id`; a changed Agent it ran is saved
as a revision that doesn't become current.

## Depth and budget

| `--depth` | What it does |
| --- | --- |
| `quick` | Reads the evidence and records Findings, with no forks. Every Finding is `inferred`. |
| `standard` | Forks to test an Agent cause, four Trials a side. The default. |
| `deep` | Forks every plausible Agent cause, six Trials a side. |

`--budget-usd` caps what forks may spend across the Job, split evenly over the failed
Trials. `--trial` inspects only the Trials named, `--concurrency` how many at once.
`--model` picks the Inspector's
model (`openai/gpt-5.6-luna` by default), and each `--fork-model` adds a model a fork
may switch the Agent to; by default any gateway model is allowed. Forks need hosted
access: sign in and bind the project, or scope your key with
`plural auth scope --project`. Without it, every depth runs with forks off.

:::details Fork deadlines, cost, and the fork key
A fork's Trials run under the forked Trial's own Environment limits, and its deadline
is those limits for each wave of four forks, plus five minutes. A fork past its
deadline can't support a Finding, but its cost still counts in
`inspection-forks.jsonl` beside the inspected Job.

Forks never run with your own key. Each inspection mints a gateway-only key tagged with
the inspected Job, never listed with your keys, and revoked when the inspection ends or
within twelve hours. It never reaches the Inspector's model or your Agent's Harness,
and nothing the Inspector reads (State, the answer key, Verifier code, other Findings)
reaches the Agent being tested.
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
- **`causes.yaml`**: your own cause dimensions, each with a description and whether a
  change to the Agent can fix it.
- **`patterns.yaml`**: known failure patterns, a list of `{name, description}` the
  Inspector checks first.

In every Harness, a call to a tool the Agent wasn't offered is never run; it is
recorded as a step with `unknown_action` in its info, and the model is told only that
the action doesn't exist.

## Turn a Finding into a new Agent version

```bash
plural agent revise quote-bot --from-finding F1
```

`revise` applies a **confirmed** Finding's remedy to `agents/quote-bot/agent.yaml`,
raises its minor version, and records the Finding, change, evidence, and forks in
`CHANGELOG.md` beside it. A remedy can change the instructions, the model, the Harness
config, including its
[context policy](../project/agents.md#keep-a-long-episode-in-context), or a tool's
description in [`tool_overrides`](../project/agents.md#change-what-a-tool-says).
`--job` picks the inspected Job when several hold an `F1`. `--from-fork` instead ships
the exact remedy one winning fork tested, by its fork Job id or, with `--job`, its test
id such as `X1`; the fork must have changed the Agent, not what the Agent saw.

A remedy applies to every Task, so it may not name one Task's world (a customer, an
id, a value from the answer key or initial State) unless every other dev Task in the
Job has it too, or the Agent's instructions or tools already use it. `revise` refuses
a Finding that isn't confirmed or whose cause the Agent can't fix. For an [External Agent](../project/external-agents.md), which Plural
can't change, it writes `agents/NAME/fixes/F1.md` for its team instead.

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

1. **How the Agent performs**: pass rate, success rate, mean score, and every metric,
   each with its 95% interval, on dev and held-out Tasks. pass^k is the share of
   Tasks where all *k* attempts reached the success threshold. When the Benchmark
   has `categories`, pass^k is also given for each category.
2. **Why it fails**: the breakdown by cause, and with `--findings`, each Finding.
3. **What changed**: with `--compare`, a paired comparison of pass rate and success
   rate on the Tasks both Jobs ran, for dev and held-out Tasks separately, each with a
   verdict (`better`, `worse`, `within_noise`, `not_enough_data`).
4. **Why the numbers can be trusted**: how many Trials are Verified and why the rest
   aren't, integrity findings, and which Tasks
   passed their checks.

Code computes every number, each a **fact** with an id and the Trials it came from.
With `--summary`, a model writes a summary that may only cite facts by id, such as
`{N3}`; one that writes a number itself is rejected. The report goes to `report.md`
and `report.json` beside the Job, and to a recorded Job's **Report** tab.

## How accurate it is

inspector-bench plants one fault at a time in a healthy quote-bot and keeps each dev
Trial the healthy Agent passed and the faulty one failed. Its headline is the **pass
rate**: a case is right only when the Finding passes every gate of `finding-check`, so
it names the planted cause, a critical step the answer key accepts (not scored for
`task` or `grader`), and words that name the fault. The mean score, which credits a
Finding for each check it gets right, is not the headline. The fault injector is a
development tool, `python -m plural.inspector.faults build|run`, not a command.
Measured on November 19, 2026, with the Inspector and quote-bot on
`openai/gpt-5.6-luna`, standard depth, and a $0.25 fork budget per case; the full
result is `examples/quoting/inspector-bench.json`. The baseline is pending: this run
kept no per-case check results, so its pass rate couldn't be recomputed, and it is
re-recorded before 1.0.

| Fault | Cause | Passed |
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

It named the planted cause in 27 of 35 cases; most misses name `instructions` at step
1. With four cases a fault, one run moves a fault by a case or two either way.
