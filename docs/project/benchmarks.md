---
route: /docs/project/benchmarks
title: "Benchmarks"
order: 70
description: A Benchmark is the exam, a fixed set of Tasks with a leaderboard. Build one, run your Agents on it, hold Tasks out, and choose on correctness, consistency, latency, and cost.
audience: all
nav: true
nav_group: Build
outcome: You can create a Benchmark, run a Job against it, and use those four metrics to choose an agent.
---
# Benchmarks

A **Benchmark** is the exam: a fixed set of Tasks that every Agent sits, such as thirty
real support tickets, plus the rules for ranking the results. Each Task's Verifiers
score every attempt, and Plural ranks the Agents on those scores, or on a metric the
Benchmark names, never on rewards. A released version, such as `1.0.0`, never changes,
so an old result is never compared against a different exam.

## Create a Benchmark

Start from Tasks you already have (see [Tasks](tasks.md)):

```python
from plural import Benchmark, Job

benchmark = Benchmark(
    name="support-triage",
    version="1.0.0",
    description="Categorize, answer, and resolve common support requests.",
    tasks=[ticket_1, ticket_2, ticket_3],
)
job = Job(benchmark, agents=[careful, concise], attempts=2, concurrency=2)
```

Task names must be unique, and the version is required.

### Save a Benchmark in a project

In a project, a Benchmark is a folder under `benchmarks/` named after it, holding
`benchmark.yaml` and a required `README.md` that explains what it measures:

```bash
plural benchmark init support-triage
plural benchmark add ticket-1 ticket-2 ticket-3 --benchmark support-triage
```

`plural benchmark add` and `plural benchmark remove` take Task names or a pattern such
as `'ticket-*'`, and edit the `tasks` list, keeping its comments. This is
`benchmark.yaml` from the [support queue tutorial](../tutorials/support-queue.md):

```yaml
name: support-triage
version: 1.0.0
description: Categorize and resolve support tickets according to policy.
purpose: >-
  Measures whether an Agent reads a ticket and its policy, routes it to the
  right team, and closes it with a reply.
verifiers:
  - correct-category
tasks:
  - ticket-1
  - ticket-2
  - ticket-3
scoring:
  metric: Correctly triaged tickets
  description: Share of tickets resolved with the expected category and a drafted reply.
  aggregation: weighted_mean
  score_range: [0.0, 1.0]
  success_threshold: 1.0
  agent_failure: zero
  infrastructure_error: exclude
  harness_timeout: agent_failure
```

`name` must match the folder name, and `tasks` names Task folders. `verifiers` grade
every Task in the Benchmark, beside any a Task lists itself; see
[Attach Verifiers once](verifiers.md#attach-verifiers-once). Pushing, releasing,
and `--record` require a `README.md`, a `purpose`, and a `scoring.description`; while
the template's `PLURAL-TODO` lines remain, the Benchmark still runs locally. The
[release fields](#declare-what-a-release-measures) go here, named and nested as in
Python.

```bash
plural benchmark validate support-triage
plural benchmark push support-triage --with-deps
```

`validate` checks the Benchmark and everything it depends on. `push` saves an
immutable, private revision, as for [Tasks](tasks.md#push-and-pull).

`primary_metric` is what the Benchmark ranks on. It defaults to `score`, and can name
any [check](verifiers.md#checks) its Verifiers declare, such as
`primary_metric: net_worth_usd` in the `vending-sim` example. A named metric ranks on
its mean over the Trials it applied to, in its `direction`; the score is still shown
beside it.

A Task played by several Agents can join only when it pins `party_size`; the Benchmark
then decides who fills the other seats. See
[Put a party in a Benchmark](multi-agent.md#put-a-party-in-a-benchmark).

### How failures are scored

Every attempt has one outcome, and `scoring` decides what each is worth:

| Outcome | When | Scored as |
| --- | --- | --- |
| Scored | The Verifiers graded the attempt's checks. | The score Plural computes from them. |
| Agent failure | The Agent crashed, gave up, or ran out of turns, time, or budget with no score, or the Harness produced no valid answer. | The bottom of `score_range` with `agent_failure: zero`; left out with `exclude`. |
| Infrastructure error | The Runtime, the model provider, or a Verifier failed; or the Task did, with a file over the model gateway's caps (`task_error`). | Left out, and reported separately. |
| Cancelled or still running | | Not counted; blocks official ranking while running. |

A Harness of your own killed for running past its time follows `harness_timeout`:
`agent_failure` counts it against the Agent; `infrastructure_error`, the default, leaves
it out. Plural's built-in Harness stops itself in time.

`success_threshold` is the score at which an attempt counts as a success. Left out, it
is the top of `score_range`; `null` means the Benchmark has no notion of success.

## Run the Benchmark

Every Agent attempts every Task `attempts` times, so three Tasks, two Agents, and two
attempts make twelve Trials. From the command line, each run is one Job with one saved
Agent:

```bash
plural run --benchmark support-triage --agent careful --attempts 2 --dry-run
plural run --benchmark support-triage --agent careful --attempts 2 --concurrency 2
plural run --benchmark support-triage --agent concise --attempts 2 --concurrency 2
```

`--dry-run` prints the plan without calling a model, and `--model` in place of
`--agent` runs a catalog model with Plural's built-in Harness. See
[Jobs](../running/jobs.md) for API keys and `--record`; `--evaluation-track ID` records
a run under one of the Benchmark's [tracks](#declare-what-a-release-measures).

A Python `Job` can compare several Agents at once. `job.run().aggregates` has a row per
Agent with `mean_score` (see [How a score is aggregated](#how-a-score-is-aggregated)),
`coverage`, the share of Tasks with a scored attempt, `total_cost`, and
`mean_latency_seconds`.

## Hold Tasks out

An Agent fixed by looking at the Tasks it fails gets better at those Tasks, not
necessarily at the work. Keep some Tasks back, never looked at while you diagnose and
fix, and use them only to confirm a fix:

```yaml
# benchmarks/support-triage/benchmark.yaml
tasks: [triage-001, triage-002, triage-003, triage-004, triage-005, triage-006]
heldout: [triage-002, triage-005]
```

The rest are the **development** Tasks. Hold out about a third, with a similar share
from each category, and at least 10, since a paired verdict needs 10 shared Tasks
(`plural benchmark validate` warns below that); holding out every Task is refused. Held
out means untouched by any run, inspection, Fork, or revision; the hosted project
refuses a revision that newly holds out a Task with any Trial on it.

- `plural run --benchmark support-triage` runs only the development Tasks.
- `plural run --benchmark support-triage --heldout` runs only the held-out Tasks. That
  run is a **peek**, counted in `.plural/heldout.jsonl`; record a confirming run
  (`--record`) so the hosted project counts it too.
- A Job run to diagnose failures, or one that lets an Agent learn (`purpose: learn`),
  refuses held-out Tasks, and the hosted leaderboard ranks on development Tasks only.
- In a hosted Job, held-out Trials' results stay hidden until you reveal them from the
  Benchmark's **Tasks** tab. Revealing is per person, and counts as a peek.

## Read the results

Read four numbers together; an overall average hides the tradeoffs:

- **Correctness**: the Verifier score, or the `primary_metric`.
- **Consistency**: from `attempts`, independent Trials of each Agent and Task pair.
  Retries recover a failed execution; they are not samples to compare.
- **Latency**: mean seconds per attempt, over the attempts that reported it.
- **Cost**: measured model usage in USD, totalled per Agent.

The run summary also shows the **success rate**, the share of attempts whose score
reached `success_threshold`, and, when Verifiers declare
[gates](verifiers.md#gates-and-targets), the **pass rate**, the share of judged
attempts that passed every gate. A common rule: drop every Agent below a correctness
floor, prefer lower cost, break ties on latency, and check the same per category. To
dig in:

```bash
plural job show JOB_ID
plural trial show TRIAL_ID
```

`job show` prints the per-case scores behind the averages; `trial show` prints one
Trial's result, Verifier evidence, and artifacts (see
[The Trial record](../running/trials.md)). `plural job rerun JOB_ID` runs the exact
inputs a Job pinned again, as a new linked Job.

## Use the findings

Keep the Tasks and scoring stable while you compare Agents. A changed case, Verifier,
or Environment, pushed with `--with-deps`, becomes a new numbered revision, so earlier
results keep their meaning. Give a revision a citable version with
`plural benchmark release NAME 1.1.0`. A newer Task or Environment version never changes
an existing release; the hosted project offers it as an update you save as the next
release. Scores from different releases compare only on Tasks, scoring, and tracks that
did not change; see [Revisions](../running/jobs.md#revisions).

## Publish a release with results

Pushing keeps a Benchmark private. Publishing a release and chosen results is a
separate step in the hosted project, with a preview of exactly what becomes public.
Each published result is frozen from the Jobs it ran in, on one track, so a run with no
`--evaluation-track` is never published. Traces, Verifier setups, hidden State,
resources, and secrets are never published, and a published release never changes. See
[Publish to the Hub](../platform/publish.md) and
[Benchmark publications](../architecture/benchmark-publications.md).

## Going deeper

### Declare what a release measures

A release can say what it measures, how its score is built, and which comparisons are
fair. All of these fields are optional, but a Benchmark cannot rank results officially
until it declares a track.

```python
from plural import Benchmark
from plural.benchmarks import BenchmarkCategory, BenchmarkScoring, EvaluationTrack

benchmark = Benchmark(
    name="support-triage",
    version="1.1.0",
    tasks=[ticket_1, ticket_2, ticket_3],
    purpose="How reliably an Agent resolves common support requests end to end.",
    success="The ticket is categorized, answered, and resolved according to policy.",
    limitations=["English tickets only."],
    categories=[
        BenchmarkCategory(id="billing", name="Billing", tasks=["ticket-1", "ticket-2"]),
        BenchmarkCategory(id="technical", name="Technical", tasks=["ticket-3"]),
    ],
    scoring=BenchmarkScoring(task_weights={"ticket-3": 2}),
    tracks=[
        EvaluationTrack(id="controlled", name="Controlled", kind="models",
                        instructions="none", attempts=2),
        EvaluationTrack(id="open", name="Open systems", kind="agents"),
    ],
    default_view="models",
)
```

- **Categories** group Tasks for per-category results. Keep their ids when you rename
  them.
- **Scoring** declares the score range, success threshold, Task weights, the coverage
  an entry needs to rank, and how failures count.
- **Tracks** are versioned comparison rules: attempts, retries, allowed Harnesses,
  instructions, tools, inference settings, and limits, never looser than a Task's
  Environment limits. A **Models** track holds everything but the model constant; an
  **Agents** track compares complete systems as built. Changing a rule needs a new
  track `version`; renaming it does not.

### How a score is aggregated

A configuration's score on a release and track is built in two steps, so a Task with
many attempts never outweighs a Task with few:

1. Attempts at the same Task are averaged. Every required attempt counts; the best is
   never selected.
2. Task averages are combined with the release's Task weights, equal by default.

Attempts are classified first, as in [How failures are scored](#how-failures-are-scored),
and a Task with no scored attempt is unknown, not zero. An entry ranks officially only
when it ran on a track, covers the release's declared share of Tasks (all by default),
and every required attempt has finished; otherwise it shows as not ranked, with reasons.

The interval beside a score is a seeded 95% clustered-bootstrap interval over Tasks,
then attempts within each. It needs at least `min_tasks_for_interval` Tasks with
results, five by default. With several
attempts per Task, results also show **pass^k**, the share of Tasks where every attempt
reached the success threshold: the number to watch when an Agent must be reliable.

Results are never compared by their bare difference. Each leaderboard row, and each
Agent in a multi-Agent Job, gets a verdict against the leader from a paired bootstrap
over the Tasks both ran: **Better** or **Worse** when the 95% interval of the
difference is entirely above or below zero, **Within noise** when it crosses zero, and
**Not enough data** with fewer than ten shared Tasks. Cost and latency are averaged per
attempt over the attempts that reported them, with the count shown.

### Integrity

Every recorded Trial is checked for signs that the Agent exploited the Benchmark
instead of doing the Task; see [Integrity](../operations/integrity.md). A finding
changes no score by default. A release's `scoring.integrity` decides what a `critical`
finding does to its attempt: `report`, the default, only shows it; `exclude_critical`
drops the attempt like an infrastructure error; `zero_critical` scores it at the bottom
of the range. Results count the flagged attempts and keep both the raw and the adjusted
numbers.

A Benchmark can also declare a `canary`: a random ID of 16 to 64 letters, digits, or
dashes, kept out of everything the Agent can see. An Agent that writes it either read a
grader file or was trained on the Benchmark, and is flagged.

```yaml
canary: 3f6b2a9e-1c4d-4e8f-9a7b-5d2c8e1f0a6b
scoring:
  integrity: exclude_critical
```
