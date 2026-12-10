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
<!-- examples: first-project -->
# Benchmarks

A **Benchmark** is a fixed set of [Tasks](tasks.md) that every Agent attempts, with the
rules that rank the results. Use it to compare Agents on the same work.

```bash
plural benchmark init support-triage
plural benchmark add ticket-1 ticket-2 ticket-3 --benchmark support-triage
plural run --benchmark support-triage --agent careful --attempts 2 --dry-run
```

These commands create the Benchmark, add three Tasks, and print the plan for a Job.
Each Task's Verifiers score every attempt. Plural ranks the Agents on those scores, or on
a metric the Benchmark names, never on rewards. A released version, such as
`1.0.0`, never changes.

## Save a Benchmark in a project

A Benchmark is a folder under `benchmarks/` with its name. It holds `benchmark.yaml` and
a required `README.md` that says what it measures. `plural benchmark add` and
`plural benchmark remove` take Task names or a pattern, such as `'ticket-*'`. They edit
the `tasks` list and keep its comments. This file is from the
[support queue tutorial](../tutorials/support-queue.md):

```yaml
# benchmarks/support-triage/benchmark.yaml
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

- `name` must match the folder name. `version` is required.
- `tasks` names Task folders. Each Task name must be unique.
- `verifiers` score every Task, in addition to each Task's own Verifiers. Read
  [Attach Verifiers once](verifiers.md#attach-verifiers-once).
- Pushing, releasing, and `--record` need a `README.md`, a `purpose`, and a
  `scoring.description`. While the template's `PLURAL-TODO` lines remain, the Benchmark
  still runs locally.
- The [release fields](#declare-what-a-release-measures) go here, nested as in Python.

```bash
plural benchmark validate support-triage
plural benchmark push support-triage --with-deps
```

`validate` checks the Benchmark and everything it depends on. `push` saves an
immutable, private revision, as for [Tasks](tasks.md#push-and-pull).

`scoring.metric` is only the score's display name, "Score" by default. It never changes
what the Benchmark ranks on.

`primary_metric` is what the Benchmark ranks on. It defaults to `score`, and can name
any [check](verifiers.md#checks) that its Verifiers declare, such as `net_worth_usd` in
the `vending-sim` example. A named metric ranks on its mean over the Trials it applied
to, in its `direction`. Results still show the score.

A Task that several Agents play can join only when it sets `party_size`. The Benchmark
then decides who fills the other seats. Read
[Put a party in a Benchmark](multi-agent.md#put-a-party-in-a-benchmark).

### Create a Benchmark in Python

```python
from plural import Benchmark, Job
from plural.project import Project, Workspace

workspace = Workspace(Project.find())
tasks = [workspace.get("task", name) for name in ("ticket-1", "ticket-2", "ticket-3")]
agents = [workspace.get("agent", name) for name in ("careful", "concise")]

benchmark = Benchmark(
    name="support-triage",
    version="1.0.0",
    description="Categorize, answer, and resolve common support requests.",
    tasks=tasks,
)
job = Job(benchmark, agents=agents, attempts=2, concurrency=2)
```

A Python `Job` can compare several Agents. `job.run().aggregates` has a row per
Agent, with [`mean_score`](#how-a-score-is-aggregated), `total_cost`, and
`mean_latency_seconds`. It also has `coverage`, the share of Tasks with a scored attempt.

## How failures are scored

Each attempt has one outcome, and `scoring` decides what it is worth:

- **Scored:** the Verifiers scored the attempt's checks.
- **Agent failure:** the Agent crashed, gave up, or ran out of turns, time, or budget
  with no score. A Harness that gives no valid answer is also an Agent failure. With
  `agent_failure: zero`, it gets the bottom of `score_range`. With `exclude`, Plural
  leaves it out.
- **Infrastructure error:** the Runtime, the model provider, or a Verifier failed, or a
  Task file was over the model gateway's limits (`task_error`). Plural leaves it out
  and reports it separately.
- **Canceled or still running:** not counted. A running attempt blocks official ranking.

Plural stops a Harness of your own that runs past its time. `harness_timeout:
agent_failure` counts it against the Agent. `infrastructure_error`, the default, leaves
it out. Plural's built-in Harness stops itself in time.

`success_threshold` is the score at which an attempt counts as a success. It defaults to
the top of `score_range`. `null` means that nothing counts as a success.

## Run the Benchmark

Every Agent attempts every Task `attempts` times, so three Tasks, two Agents, and two
attempts make twelve Trials. On the command line, each run is one Job with one Agent:

```bash
plural run --benchmark support-triage --agent careful --attempts 2 --concurrency 2
plural run --benchmark support-triage --agent concise --attempts 2 --concurrency 2
```

- `--dry-run` prints the plan without a call to a model.
- `--model`, in place of `--agent`, runs a catalog model with Plural's built-in Harness.
- `--evaluation-track ID` records a run under one of the Benchmark's
  [tracks](#declare-what-a-release-measures).

For API keys and `--record`, read [Jobs](../running/jobs.md).

## Hold Tasks out

Fix an Agent on the Tasks it fails, and it gets better at those Tasks, not always at
the work. Keep some Tasks back, and use them only to confirm a fix:

```yaml
# part of benchmarks/support-triage/benchmark.yaml
heldout: [ticket-3]
```

The other Tasks are the **development** Tasks.

- Hold out about a third of the Tasks, with a similar share from each category.
- Hold out at least 10, because a paired verdict needs 10 shared Tasks.
  `plural benchmark validate` warns below that. Plural refuses to hold out every Task.
- Hold out only Tasks that no run, inspection, fork, or revision has used. The hosted
  project refuses a revision that newly holds out a Task with a Trial on it.

- `plural run --benchmark support-triage` runs only the development Tasks.
- `plural run --benchmark support-triage --heldout` runs only the held-out Tasks. That
  run is a **peek**, counted in `.plural/heldout.jsonl`. Record it with `--record`, so
  the hosted project counts it too.
- A Job that diagnoses failures, or lets an Agent learn (`purpose: learn`), refuses
  held-out Tasks. The hosted leaderboard ranks on development Tasks only.
- In a hosted Job, held-out results stay hidden until you reveal them on the
  Benchmark's **Tasks** tab. Each reveal is for one person, and counts as a peek.

## Read the results

Read four numbers together, because one average hides the tradeoffs.

- **Correctness:** the score, or the `primary_metric`.
- **Consistency:** from `attempts`, the independent Trials of each Agent and Task.
  Retries recover a failed execution, and are not samples to compare.
- **Latency:** the mean seconds per attempt, over the attempts that reported it.
- **Cost:** the measured model usage in USD, totaled per Agent.

The run summary also shows the **success rate**: the share of scored Trials whose
score reached `success_threshold`. When Verifiers declare
[gates](verifiers.md#gates-and-targets), it shows the **pass rate**: the share of
judged attempts that passed every gate.

A common rule: drop every Agent below a correctness floor, and prefer lower cost. Break
ties on latency, and check each category. To look closer, run:

```bash
plural job show JOB_ID
plural trial show TRIAL_ID
```

`job show` prints the scores behind the averages. `trial show` prints a Trial's
result, Verifier evidence, and artifacts, as in [The Trial record](../running/trials.md).
`plural job rerun JOB_ID` runs a Job's pinned inputs again, as a new linked Job.

## Keep results comparable

Keep the Tasks and scoring stable while you compare Agents. A changed Task, Verifier, or
Environment, pushed with `--with-deps`, becomes a new numbered revision. Earlier
results keep their meaning.

Give a revision a citable version with `plural benchmark release NAME 1.1.0`. A newer Task or Environment version never changes an existing release. The
hosted project offers it as an update to save as the next release. Scores from different releases compare only on Tasks, scoring, and
tracks that didn't change. Read [Revisions](../running/jobs.md#revisions).

## Publish a release with results

Pushing keeps a Benchmark private. You publish a release and chosen results in the
hosted project, with a preview of what becomes public.

- Each published result is frozen from the Jobs it ran in, on one track. Plural
  never publishes a run with no `--evaluation-track`.
- Plural never publishes traces, Verifier setups, hidden State, resources, or secrets.
- A published release never changes.

Read [Publish to the Hub](../platform/publish.md) and
[Benchmark publications](../architecture/benchmark-publications.md).

## Declare what a release measures

A release can say what it measures, how its score is built, and which comparisons are
fair. All of these fields are optional. A Benchmark can't rank results officially until
it declares a track.

```python
from plural.benchmarks import BenchmarkCategory, BenchmarkScoring, EvaluationTrack

release = Benchmark(
    name="support-triage",
    version="1.1.0",
    tasks=tasks,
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
            id="controlled", name="Controlled", kind="models", instructions="none", attempts=2
        ),
        EvaluationTrack(id="open", name="Open systems", kind="agents"),
    ],
    default_view="models",
)
```

- **Categories** group Tasks for results. Keep their ids when you rename them.
- **Scoring** declares the score range, success threshold, Task weights, the coverage
  that an entry needs to rank, and how failures count.
- **Tracks** are versioned comparison rules: attempts, retries, allowed Harnesses,
  instructions, tools, inference settings, and limits. A track's limits are never looser
  than a Task's Environment limits. A **Models** track holds everything
  but the model constant. An **Agents** track compares complete systems as built. A
  change to a rule needs a new track `version`, but a new name doesn't.

### How a score is aggregated

Plural builds a configuration's score on a release and track in two steps. That way, a
Task with many attempts never outweighs a Task with few:

1. Plural averages the attempts at each Task. Every required attempt counts, and Plural
   never selects the best one.
2. Plural combines the Task averages with the release's Task weights, equal by default.

Plural first classifies attempts as in
[How failures are scored](#how-failures-are-scored). A Task with no scored attempt is
unknown, not zero. An entry ranks officially only when all of these are true:

- it ran on a track;
- it covers the release's declared share of Tasks, all by default;
- every required attempt has finished.

Otherwise, it shows as not ranked, with reasons.

The interval beside a score is a seeded 95% clustered-bootstrap interval over Tasks,
then attempts within each. It needs results on at least `min_tasks_for_interval`
Tasks, five by default. With several attempts per Task,
results also show **pass^k**: the share of Tasks where every attempt reached the
success threshold. Watch pass^k when an Agent must be reliable.

Plural never compares results by their bare difference. Each leaderboard row, and each
Agent in a multi-agent Job, gets a verdict against the leader. A paired bootstrap
over the Tasks that both ran decides it:

- **Better** or **Worse:** the 95% interval of the difference is fully above or below
  zero.
- **Within noise:** the interval crosses zero.
- **Not enough data:** there are fewer than ten shared Tasks.

Cost and latency are means over the attempts that reported them, with the count.

### Integrity

Plural checks each recorded Trial for signs that the Agent exploited the Benchmark
instead of doing the Task. Read [Integrity](../operations/integrity.md). By default,
an integrity flag changes no score. A release's `scoring.integrity` decides what a
`critical` integrity flag does to its attempt:

- `report`, the default, only shows it.
- `exclude_critical` drops the attempt, as for an infrastructure error.
- `zero_critical` gives the attempt the bottom of the range.

Results count the flagged attempts, and keep the raw and adjusted numbers.

A Benchmark can also declare a `canary`: a random ID of 16 to 64 letters, digits, or
dashes. The Agent never sees it. Plural flags an Agent that writes it: it read a
Verifier file, or was trained on the Benchmark.

```yaml
# part of benchmarks/support-triage/benchmark.yaml
canary: 3f6b2a9e-1c4d-4e8f-9a7b-5d2c8e1f0a6b
scoring:
  integrity: exclude_critical
```
