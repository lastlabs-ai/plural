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

A **Benchmark** is the exam: a fixed set of Tasks that every Agent sits, plus the rules
for ranking the results. For a support team, it might be thirty real tickets, the
tricky ones included, that every Agent works, so the comparison is fair.

You run a Job with the Agents you want to compare. Each Task's Verifiers score every
attempt, and Plural ranks the Agents on those scores, or on a metric the Benchmark
names, never on rewards. A Benchmark has a version, such as `1.0.0`, and a released
version never changes, so an old result is never compared against a different exam.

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

Task names must be unique, and the version is required. A small set checks that
evaluation works; choose an Agent on a representative set, hard cases included.

### Save a Benchmark in a project

In a project, a Benchmark is a folder under `benchmarks/` named after it, holding
`benchmark.yaml` and a required `README.md` that explains what it measures:

```bash
plural benchmark init support-triage
plural benchmark add ticket-1 ticket-2 ticket-3 --benchmark support-triage
```

`plural benchmark add` and `plural benchmark remove` take Task names or a pattern such
as `'ticket-*'`, and edit the `tasks` list in `benchmark.yaml`, keeping its comments.
This is `benchmark.yaml` from the [support queue tutorial](../tutorials/support-queue.md):

```yaml
name: support-triage
version: 1.0.0
description: Categorize and resolve support tickets according to policy.
purpose: >-
  Measures whether an Agent reads a ticket and its policy, routes it to the
  right team, and closes it with a reply, which is the core of support triage.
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

`name` must match the folder name, the hosted slug, and `tasks` names Tasks by folder
name. Pushing, releasing, and `--record` require a `README.md`, a `purpose`, and a
`scoring.description`; while the template's `PLURAL-TODO` lines mark them unfinished,
the Benchmark still runs locally. The [release fields](#declare-what-a-release-measures)
go here with the same names and nesting as the Python arguments.

```bash
plural benchmark validate support-triage
plural benchmark push support-triage --with-deps
```

`validate` checks the Benchmark and everything it depends on. `push` saves an
immutable, private revision, as for [Tasks](tasks.md#push-and-pull), and `--with-deps`
also pushes dependencies that are not hosted yet.

`primary_metric` is what the Benchmark ranks Agents on. It defaults to `score`, and can
name any [metric](verifiers.md#declare-metrics) its Verifiers declare, such as
`primary_metric: net_worth_usd` in the `vending-sim` example. A named metric ranks on
its mean over the Trials it applied to, in its `direction` and `unit`; the score is
still computed and shown beside it.

A Task played by several Agents can join a Benchmark only when it pins `party_size` in
`task.yaml`. The Benchmark then decides who fills the other seats, with `opponents` and
`seatings`; see [Put a party in a Benchmark](multi-agent.md#put-a-party-in-a-benchmark).

### How failures are scored

Every attempt has one outcome, and `scoring` decides what each is worth:

| Outcome | When | Scored as |
| --- | --- | --- |
| Scored | A Verifier produced a score inside `score_range`. | That score. |
| Agent failure | The Agent crashed, gave up, or ran out of turns, time, or budget with no score, or the Harness produced no valid answer. | The bottom of `score_range` with `agent_failure: zero`; left out with `exclude`. |
| Infrastructure error | The Runtime, the model provider, or a Verifier failed, or a Verifier scored outside `score_range`. | Left out, and reported separately. |
| Cancelled or still running | | Not counted; blocks official ranking while running. |

A Harness of your own killed for running past its time follows `harness_timeout`:
`agent_failure` counts it against the Agent, and `infrastructure_error`, the default,
leaves it out; the template sets `agent_failure`. Plural's built-in Harness stops itself
in time, and retries a rate-limited or unavailable model gateway without spending the
episode's `max_seconds`; a gateway failure is never the Agent's fault.

`success_threshold` is the score at which an attempt counts as a success. Left out, it
is the top of `score_range`; set it to `null` for a Benchmark with no notion of success.

## Run the Benchmark

The Job expands into Trials: every Agent attempts every Task, once per `attempts`
value. Three Tasks, two Agents, and two attempts make twelve Trials. From the command
line, each run is one Job with one saved Agent:

```bash
plural run --benchmark support-triage --agent careful --attempts 2 --concurrency 2 --dry-run
plural run --benchmark support-triage --agent careful --attempts 2 --concurrency 2
plural run --benchmark support-triage --agent concise --attempts 2 --concurrency 2
```

`--dry-run` prints the plan without calling a model, and `--model` in place of
`--agent` runs a catalog model with Plural's built-in Harness. See
[Jobs](../running/jobs.md) for API keys and `--record`; `--evaluation-track ID` records
a run under one of the Benchmark's [tracks](#declare-what-a-release-measures).

A Python `Job` can compare several Agents at once. `job.run().aggregates` has a row per
Agent with `mean_score`, following the [aggregation rules](#how-a-score-is-aggregated),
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
from each category. A Benchmark whose every Task is held out is refused. Hold out at
least 10: a paired verdict needs 10 shared Tasks, so on fewer it always reads not enough
data, and `plural benchmark validate` warns about it.

Held out means untouched: Tasks no run, inspection, Fork, or revision has seen, usually
new ones. The hosted project refuses a Benchmark revision that newly holds out a Task
with any Trial on it, and names those Tasks.

- `plural run --benchmark support-triage` runs only the development Tasks, and says how
  many it left out.
- `plural run --benchmark support-triage --heldout` runs only the held-out Tasks. That
  run is a **peek**, and every peek makes them a little less independent. Plural counts
  each one in `.plural/heldout.jsonl` and tells you which peek it is; record a
  confirming run (`--record`) so the hosted project counts it too.
- A Job run to diagnose failures, or one that lets an Agent learn (`purpose: learn`),
  refuses held-out Tasks.
- The hosted leaderboard ranks on the development Tasks only.
- In a hosted Job, a held-out Trial's score, metrics, and outcome stay hidden until you
  reveal them from the Benchmark's **Tasks** tab. Revealing is per person, and counts as
  a peek.

## Read the results

Read four numbers together; an overall average hides the tradeoffs.

- **Correctness** is the Verifier score, or the `primary_metric`. A Trial can finish
  running and still score 0.
- **Consistency** comes from `attempts`, independent Trials of each Agent and Task
  pair. An Agent that solves a ticket once and fails it the next time is unreliable.
  Retries recover a failed execution; they are not samples to compare.
- **Latency** is mean seconds per attempt, over the attempts that reported it.
- **Cost** is measured model usage in USD; the Job aggregate is the Agent's total across
  the Benchmark.

The run summary also shows the **success rate**, the share of attempts whose score
reached `success_threshold`, and, when Verifiers declare
[gates](verifiers.md#gates-and-targets), the **pass rate**, the share of judged
attempts that passed every gate.

The usual decision is cost against correctness: set a correctness floor, drop every
Agent below it, then prefer lower cost, with latency as the tie-breaker. Check the
same tradeoff per category; an Agent may be cheap and correct on account questions and
wrong on billing.

To dig in, start with the Job, then one Trial:

```bash
plural job show JOB_ID
plural trial show TRIAL_ID
```

`job show` prints the per-case scores behind the averages. `trial show` prints one
Trial's result, Verifier evidence, and artifacts folder, where the trajectory shows what
the Agent saw and did and each App's State shows what changed; see
[The Trial record](../running/trials.md). `plural job rerun JOB_ID` runs the exact
inputs a Job pinned again, as a new linked Job.

## Use the findings

Keep the Tasks and scoring stable while you compare Agents. When you change a case, a
Verifier, or the Environment, push again with `--with-deps`: it becomes a new numbered
revision, so earlier results keep their meaning. When a revision is ready to cite, give
it a version with `plural benchmark release NAME 1.1.0`. A newer Task or Environment
version never changes an existing release; the hosted project offers it as an update
you save as the next release. Scores from different releases are comparable only on
Tasks, scoring, and tracks that did not change. See
[Revisions](../running/jobs.md#revisions). Use recurring failures to improve the
instructions, the Harness, or the Environment, or to decide the work needs
[training](../running/training.md).

## Publish a release with results

Pushing keeps a Benchmark private to its project. Publishing a release and chosen
results is a separate, explicit step in the hosted project, with a preview of exactly
what becomes public. Each published result is frozen from the Jobs it ran in, on one
track, so a run with no `--evaluation-track` is never published. Task instructions and
Verifier findings on example attempts are private unless you choose otherwise; traces,
Verifier setups, hidden State, resources, and secrets are never published.

A published release never changes; corrections and withdrawals add a new manifest to
its history. Each result is labelled Plural-executed, independently reproduced, or
self-reported, which says how it was produced. See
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
        EvaluationTrack(
            id="controlled",
            name="Controlled",
            kind="models",
            instructions="none",
            attempts=2,
            description="Built-in loop, no extra instructions, two attempts.",
        ),
        EvaluationTrack(id="open", name="Open systems", kind="agents"),
    ],
    default_view="models",
)
```

- **Categories** group Tasks so results can be read per category. Keep their ids when
  you rename them.
- **Scoring** declares the score range, success threshold, Task weights, the coverage
  an entry needs to rank, and how failures count.
- **Tracks** are versioned comparison rules: attempts, retries, allowed Harnesses,
  instructions, tools, inference settings, and turn, time, and cost limits. A
  **Models** track holds everything but the model constant; an **Agents** track
  compares complete systems as built. A track may not be looser than a Task's
  Environment limits. Its rules are hashed, so changing any rule needs a new track
  `version`; renaming or re-describing it does not.

### How a score is aggregated

One configuration's score on a release and track is built in two steps, so a Task with
many attempts never outweighs a Task with few:

1. Attempts at the same Task are averaged. Every attempt the track requires counts; the
   best attempt is never selected.
2. Task averages are combined with the release's Task weights, equal by default.

Attempts are classified first, as in [How failures are scored](#how-failures-are-scored).
A Task with no scored attempt is unknown, not zero. An entry ranks officially only when
it ran on a track, covers the release's declared share of Tasks (all by default), and
every required attempt has finished; anything else is shown as not ranked, with the
reasons.

The interval beside a score is a 95% clustered-bootstrap interval, resampling Tasks and
then attempts within each, seeded so the same results give the same interval. It needs
at least `min_tasks_for_interval` Tasks with results, five by default. With several attempts per Task, results also show **pass^k**, the share of
Tasks where every attempt reached the success threshold: the number to watch when an
Agent must be reliable, not just able.

Results are never compared by their bare difference. Each leaderboard row, and each
Agent in a multi-Agent Job, gets a verdict against the leader from a paired bootstrap
over the Tasks both ran:

| Verdict | Meaning |
| --- | --- |
| Better or Worse | The 95% interval of the difference is entirely above or below zero |
| Within noise | The interval crosses zero: these results can't tell them apart |
| Not enough data | Fewer than ten shared Tasks |

Cost and latency are averaged per attempt over the attempts that reported them, and the
count of measured attempts is always shown.

### Integrity

Every recorded Trial is checked for signs that the Agent exploited the Benchmark
instead of doing the Task; see [Integrity](../operations/integrity.md). A finding
changes no score by default. A release's `scoring.integrity` decides what a `critical`
finding does to its attempt:

| `integrity` | Effect |
| --- | --- |
| `report` (default) | Shown with the result; nothing changes |
| `exclude_critical` | The attempt is dropped, like an infrastructure error |
| `zero_critical` | The attempt scores at the bottom of the range |

Results count the flagged attempts and keep both the raw and the adjusted numbers
whenever a rule applies.

A Benchmark can also declare a `canary`: a random ID of 16 to 64 letters, digits, or
dashes, kept out of everything the Agent can see. An Agent that writes it either read a
grader file or was trained on the Benchmark, and is flagged.

```yaml
canary: 3f6b2a9e-1c4d-4e8f-9a7b-5d2c8e1f0a6b
scoring:
  integrity: exclude_critical
```
