---
route: /docs/how-plural-works
title: How Plural works
order: 24
description: What each part of Plural does, what happens in a run, what Verified means, how the numbers stay honest, how Verifiers and judges are checked, how failures are diagnosed, and how to read the Job report.
audience: all
nav: true
nav_group: Start
---
<!-- examples: first-project -->

# How Plural works

This page is for anyone who must trust Plural's numbers. It explains what Plural
does in a run, what it records, and what each number means. It also says where each
number stops. Everything here describes the code as it is. A test checks that every
command, field, and name on this page exists.

## The parts

You describe six parts in a project. Plural creates the last two when you run
something.

- An **App** is one system that the Agent works with. It has actions, which are the
  Agent's moves, and **State**, which is its private truth. An App is a Python class,
  an MCP server, an HTTP API, or a `replay` of recorded traffic.
- An **Environment** is a set of Apps and the **Runtime** where they run. It also sets
  the limits on one attempt: `max_turns`, `max_seconds`, and `max_cost_usd`. The
  Runtime is `local`, `docker`, or `daytona`.
- A **Task** is one assignment. It has instructions, its Environment, and its
  Verifiers. It can set the starting State with `initial_state`, and hold an answer
  key in `expected`. The Agent never sees `expected`.
- A **Verifier** decides what counts as good work. It is `code`, `judge`, or `human`.
- An **Agent** is a model, its instructions, and a **Harness**: the loop that drives
  the model. The default Harness is `native`. An **External Agent** runs as its own
  service and has no Harness.
- A **Benchmark** is a fixed set of Tasks and the rules for ranking results.
- A **Job** is one run: some Agents on a Task or a Benchmark.
- A **Trial** is one attempt by one Agent at one Task.

Every App has a control level, and the level limits where you can use it:

- `owned`: the App runs inside Plural, so Plural controls its State.
- `sandboxed`: a remote App with a reset, so each Trial starts clean.
- `live`: a remote App without a reset. A Benchmark refuses a `live` App whose
  actions can change anything. A training Job refuses any `live` App.
- `replayed`: recorded traffic, played back.

## What happens in a run

`plural run` does the same five things every time.

**1. Plan and pin.** Plural resolves every input and pins it by content hash. A
content hash covers content only, not names or version labels. So two identical
runs have the same hash, and `plural job rerun` repeats a Job exactly, even after
you edit your files. `--dry-run` shows the plan and stops.

**2. Choose where it runs.** The Job runs from your machine. Each Trial runs in the
Runtime that its Environment names, or in Docker when it names none. When Docker
isn't running, such an Environment runs on your machine instead, and Plural says that
those Trials can't be Verified. With `--detach`, the Job runs from a cloud sandbox instead of your machine.

**3. Run the episode.** One App host per Trial holds the Apps, their secrets, and the
Verifiers' step hooks. In a sandbox, the App host runs as its own OS user. The Agent
can send it actions, but it can't read the App host's folder, memory, or environment variables.
The App host signs its replies with a key for that Trial alone. Plural checks each
signature outside the Runtime.

After each action, the Agent receives only `observation`, `rendered`, `terminated`,
and `truncated`. It also gets the step number, and the action's error, if any. It never
receives State, a check, or a score.

The episode ends for one of the reasons in `plural.verifiers.STOP_REASONS`:

| Reason | Meaning |
| --- | --- |
| `environment_terminated`, `environment_truncated` | The Environment ended it. |
| `agent_finished`, `agent_response` | The Agent ended it. |
| `max_turns`, `max_seconds`, `max_cost` | A limit ended it. |
| `harness_timeout` | The Harness stopped answering. |
| `horizon_reached` | A long-running Environment reached its horizon. |
| `harness_reload`, `segment_ended` | A live segment ended early. The Agent reloaded its own Harness, or the runner asked the Harness to stop. |
| `error` | Something failed. |

**4. Grade it.** After the episode, each Verifier reads what happened, including the
final State and the answer key. It gives each check a value. Plural computes the score
from the checks.

**5. Keep the record.** Each Trial keeps its files in its own folder:

- `steps.jsonl`: each step, as the App host observed it;
- `states.jsonl`: the State after each step;
- `episode.jsonl`: the Agent's own record of its turns;
- `state.json`: the final State;
- `result.json`: the outcome, the score, and the trust facts.

Observations and outcomes come from the App host's `steps.jsonl`. They never
come from files the Agent writes. A step that the App host never ran is marked as
unverified.

Connect the project to pluralintel.com, and sign in. Then `plural run` records the
Job there as it runs. `--no-record` keeps it local. A run with unfinished
`PLURAL-TODO` files isn't recorded.

### An External Agent's episode

For an External Agent, the Job sends one signed `plural-episode-v1` request per
episode. The signature follows the Standard Webhooks scheme. The episode has its own
routes and its own token, and the token dies when the episode ends. The Agent's
actions still run through the App host.

In a recorded run, the request also carries `episode.gateway`: Plural's gateway URL
and a key for that Trial alone. The key calls chat completions only, and Plural revokes
it when the Trial ends.

The External Agent can send its own trace, `agent-trace.json`. Plural compares that
trace with what the App host and the gateway observed. The trace never replaces the
App host's record.

## Verified

People see one word for each Trial: **Verified** or **Not verified**. Not verified
always says why, and how to fix it. Underneath are three facts. Each one comes from
what Plural observed, never from what the Agent or the user reported.

| Fact | Values | The question it answers |
| --- | --- | --- |
| `isolation` | `sandbox`, `os_user`, `external`, `none` | Could the Agent have read the answer key, the State, or the Verifier? |
| `model_calls` | `plural_gateway`, `direct` | Does Plural have its own copy of every model call? |
| `record` | `attested`, `unattested` | Could anyone have changed the results afterward? |

A Trial is Verified when three things are true:

- `isolation` is `sandbox`, `os_user`, or `external`;
- `model_calls` is `plural_gateway`;
- `record` is `attested`.

Publishing a result to the Hub asks for more: `isolation` must be `sandbox`. That
needs a Runtime that enforces the network and passes the conformance suite, which
`plural runtime doctor --conformance` runs.

### The facts behind each value

**Isolation.** `sandbox` means three things. The App host ran as its own OS user, the
network was enforced, and the Runtime passed conformance. `os_user` means separate OS users,
without the rest. `external` means an External Agent: the answer key, the State, and
the Verifiers never leave Plural's side. `none` means the `local` Runtime, or an App
host that shared the Agent's OS user.

**Model calls.** `plural_gateway` means that every call went through Plural's gateway,
on a key for that Trial alone. Everything else is `direct`, such as calls with your own
provider key or endpoint. So is an External Agent that called its provider itself,
and a run that wasn't recorded.

**Record.** Only pluralintel.com sets `attested`, after three checks:

1. It registered the Trial before any results came in.
2. Every model call in the episode matches the gateway's log, and the log chains.
3. It re-scored each code Verifier, using the exact Plural release that ran the
   Trial. It runs the re-score in a sandbox with no network and no secrets. The checks
   and the score must match.

### The reasons you may see

Each reason names what happened and, in brackets, the fix. These are common ones:

| Reason | Fact |
| --- | --- |
| ran on the local Runtime, under your own user account with no sandbox (use Docker to verify) | `isolation` |
| Docker isn't running (start Docker to verify) | `isolation` |
| model calls went directly to your provider (route them through Plural's gateway to verify) | `model_calls` |
| your Harness could call models directly over the open internet (set network: allowlist to verify) | `model_calls` |
| not recorded (run plural auth login in a project bound to pluralintel.com to verify) | `model_calls` |
| the App host's report wasn't signed, so the results could be edited | `record` |
| waiting for Plural's checks | `record` |

### Integrity flags

An integrity flag marks something suspicious in a Trial, such as `answer_differs` or
`grader_file_touch`. It has a `code`, a `severity` (`info`, `warning`, or
`critical`), and the steps that show it. A flag never changes a score by itself.

A Benchmark's `integrity` rule decides what a `critical` flag does: `report`,
`exclude_critical`, or `zero_critical`. When the rule changes a result, Plural keeps
both the raw score and the adjusted one.

## Honest numbers

Plural reports four kinds of number. Each one answers a different question.

**Score.** A Trial's score is the mean of the applicable `pass_fail` and `scale`
checks of all its Verifiers, from 0 to 1. A scale maps onto 0 to 1. A `number`
check never goes into the mean. Verifiers have no weights. A check that doesn't apply
returns nothing, and stays out of the mean. A Trial where no check applied has no
score.

**Pass rate.** A Trial passes when every applicable gate passes. The pass rate is the
share of judged Trials that passed. A Trial is judged when at least one gate applies.

**Success rate.** The success rate is the share of scored Trials whose score reached
the Benchmark's `success_threshold`, which is 1.0 by default. A Trial with no score is
left out: one that wasn't judged, or one lost to an infrastructure error. An Agent's
own failure scores 0, so it counts.

**Numbers without a score.** A Task whose Verifiers declare only `number` checks has
no score by design. Its Benchmark ranks on one of the numbers as `primary_metric`, such
as a shop's profit in USD, in that check's `direction`. Such a Task has no success rate
and no mean score. This differs from a Trial that isn't judged: there, the Task has
`pass_fail` or `scale` checks, but none applied.

**pass^k.** With several attempts per Task, pass^k is the share of Tasks where *every*
attempt reached the success threshold. It shows reliability, not luck. Set the number
of attempts with `--attempts`.

### Failures are counted, not hidden

Plural sorts every attempt into an outcome class, such as `scored`, `agent_failure`,
or `infrastructure_error`. The Benchmark's `scoring` rules then decide what counts:

- `agent_failure: zero`, the default, scores an Agent's failure as 0. A limit that
  stops the Agent is the Agent's failure.
- `infrastructure_error: exclude` leaves out attempts that failed for a reason outside
  the Agent. Plural still reports how many there were.

### Every headline number has an interval

A mean score comes with a 95% interval. Plural computes it with a clustered
bootstrap: it resamples Tasks, then attempts within each Task, 2,000 times. So the
interval includes both the variation between Tasks and the variation between
attempts.

A Benchmark result shows no interval below `min_tasks_for_interval` Tasks, which is 5
by default. It says how many Tasks it needs instead.

### Comparisons give a verdict, not a bare difference

`plural job report` with `--compare` pairs two Jobs on the Tasks that they share. It
bootstraps the difference, and gives a verdict: `better`, `worse`, or
`within_noise`, when the interval crosses zero. Below 10 shared Tasks, the verdict is
`not_enough_data`.

### Held-out Tasks stay a test

A Benchmark can keep Tasks back under `heldout`. Diagnosis never looks at them. They
run only with `plural run --heldout`, and each such run is a peek. Plural counts every
peek and prints the count. Each peek makes the held-out result a little less of a
test. Jobs that diagnose or fork refuse held-out Tasks.

### Cost belongs to the right party

An Agent's cost is what its model calls cost, metered by the gateway when the calls
went through it. Simulated people in the Environment can call models too. Their cost
is the Trial's `environment_cost_usd`, which is never part of the Agent's cost.

## Verifiers and judge calibration

A Verifier declares **checks**. Each check is one of three kinds:

- `pass_fail`: true or false.
- `scale`: a level from a range, with a description for each level.
- `number`: a measurement with a unit, such as `margin_usd`. It can also have a
  `direction` and a `target`. A `number` check with `over_time` is recorded after
  each step, such as a shop's cash over a season.

A check with `gate: true` is a gate.

Use a `code` Verifier whenever a program can check the result exactly. Use a `judge`
when it can't. A judge is a model that answers each check as a question. `looks_at`
limits what the judge reads. The judge sees `expected` only on checks marked
`uses_expected`.

### A judge must earn trust

A judge is **calibrated** when it agrees with a person often enough. To grade a
judge's Trial, a person runs `plural trial review submit` with a value for each check.
These grades never change the judge's score. They only measure the judge.

A judge agrees on a check when its value equals the person's, or is within one level
on a scale. By default, a judge needs 20 Trials graded by a person. It is calibrated
when it agreed on every check in at least 80% of them. You can raise the bar with
`calibration`. Only grades of the judge's current revision count.

Plural reports agreement for each check with a 95% interval. An uncalibrated judge
doesn't block a run. But the run warns about it, and the Job report marks its results
as uncalibrated.

`plural verifier check` tests a Verifier before you trust it. It reports how often the
judge agrees with people, and lists each disagreement. It also flags weak checks, such
as a vague question or a scale without levels. Then it runs three probes. A reference
solution must pass. An Agent that does nothing must fail, and so must one that echoes
the instructions.

## Diagnosis and fixes

`plural job inspect` runs the **Inspector**. The Inspector writes one finding for each
failed Trial on the dev Tasks. It never looks at held-out Trials.

A finding names the `critical_step` where the Trial went wrong, and a `cause`. The
causes are `model`, `context`, `tools`, `instructions`, `harness`, `environment`,
`grader`, `task`, and `integrity`. A project can add its own. A finding also keeps its
evidence and the forks that tested it.

The Inspector tests a cause with forks. A fork restarts the Trial from a checkpoint
at the critical step. A **control** is a fork by the original Agent, from the same
point. A fork with a change, such as a different observation, is diagnostic. It
explains a cause, and you never ship it.

The model never chooses a finding's status. Plural computes it from the forks:

| Status | When |
| --- | --- |
| `confirmed` | A fork did better than its controls. |
| `refuted` | Every fork that decided ruled out an improvement. |
| `inferred` | There were no forks, or the cause lies outside the Agent. |
| `inconclusive` | Anything else. |

A fork **decided** when it ran enough attempts to compare: at least 3 forks and 3
controls from the same point. It **ruled out an improvement** when the top of its 95%
interval was at or below zero. Even the best case then showed no gain over its controls.
A fork with fewer attempts doesn't count either way.

A fix is a new revision of the Agent. `plural agent revise` writes one from a
`confirmed` finding, and refuses anything less. Then prove the fix with a new Job on
the dev Tasks, and compare the two Jobs:

```bash
plural run --benchmark support-triage --agent careful
plural job report NEW_JOB_ID --compare OLD_JOB_ID
```

Last, confirm the fix on the held-out Tasks with `plural run --heldout`.

## The Job report

`plural job report` writes `report.md` and `report.json` beside the Job. Code
computes every number in it. The report has these sections, in order:

1. **How the Agent performs**: for each Agent, the Trials, the pass rate, and the
   success rate. Then the mean score with its interval, and pass^k. With Benchmark `categories`,
   it also gives pass^k for each category. A table follows, with one row for each
   check, and for cost, latency, turns, tokens, and `succeeded`.
2. **Why it fails**: the failed Trials by cause, and how many causes were confirmed.
   Add `--findings` to list each finding.
3. **What changed**: with `--compare`, each verdict, the change, and its interval, on
   the dev Tasks and the held-out Tasks separately.
4. **Why the numbers can be trusted**: how many Trials are Verified, and each Not
   verified reason with its count. Then the integrity flags, and each judge's
   calibration.
5. **Facts**: every number above, with an id such as `N3`, and the Trials that it
   came from.

With `--summary`, a model also writes a short summary. The summary may cite numbers
only by their fact ids. Plural rejects a summary that writes a number of its own. So
every number in the report traces back to the Trials behind it.

## What Plural doesn't claim

- A run on the `local` Runtime is never Verified. Use Docker or a cloud sandbox.
- An External Agent can be Verified, but its results can't be published.
- An uncalibrated judge's scores are marked, but not blocked.
- A score is only as good as its checks. `plural verifier check` finds weak ones, but
  you decide what counts as good work.
