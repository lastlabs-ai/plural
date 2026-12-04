---
route: /docs/running/jobs
title: "Jobs"
order: 80
description: Start a run of your Agents against a Task or Benchmark, see how many attempts it will make, and read how it went, what it cost, and how it scored.
audience: all
nav: true
nav_group: Run
outcome: You can dry-run, execute, and inspect a reproducible Job.
---
# Jobs

A **Job** is one run you start: "run these Agents on this Task" or "run these
Agents on this Benchmark". It makes the attempts, grades each one, and keeps a
complete record, so afterwards you can see how every Agent did, what it cost, and
why it scored what it did.

Think of a Job as one sitting of the exam. Each attempt by one Agent at one Task
is a [Trial](trials.md), and a Job is the set of Trials it planned.

## Why it matters

A Job is repeatable. Before it starts, it pins the exact version of every Task,
Agent, Environment, and Verifier it uses. You can rerun it months later with
`plural job rerun` and get the same experiment, even if you have edited your files
since.

## Run one from the command line

A run picks one Task (`-t`) or Benchmark (`-b`) and one Agent (`-a`) or model
(`-m`). Preview it first with `--dry-run`, then run it for real:

```bash
plural run -b wordle -a luna --dry-run
plural run -b wordle -a luna
plural job list
plural job show JOB_ID
plural job rerun JOB_ID
```

The dry run shows what the Job will use and how many Trials it will make, and
starts nothing. `plural job list` lists your Jobs, newest first. `plural job show`
lists each Trial's Task, status, and score. To dig into one attempt, see
[Trials and trajectories](trials.md).

Every run is a new Job. `plural job rerun` runs a recorded Job again with its
exact inputs, as a new Job linked to the original. `plural trial rerun TRIAL_ID`
does the same for a single Trial, as a new one-Trial Job.

> **Good to know:** A real run calls models through the Plural gateway, so it
> needs a Plural API key. `plural auth login` stores one, or store your own with
> `plural auth login --api-key-stdin` or set `PLURAL_API_KEY`.

## Run one from Python

The Python `Job` does the same thing and can compare several Agents in one run.
Given a `benchmark` and two Agents, `careful` and `concise`:

```python
from plural import Client, Job
from plural.jobs import RetryPolicy

job = Job(
    benchmark,
    agents=[careful, concise],
    client=Client(),
    attempts=2,
    concurrency=4,
    per_runtime_concurrency=2,
    retry=RetryPolicy(max_retries=2),
)
print(job.plan.trial_count)
result = job.run()
```

With three Tasks, two Agents, and two attempts, this Job creates twelve Trials.
Model calls go through the Plural gateway with the key `plural auth login` stored, or
`PLURAL_API_KEY`; `client=` picks another Client.

To use the resources in your project folder, load them with a `Workspace`:

```python
from plural import Job
from plural.project import Project, Workspace

workspace = Workspace(Project.find())
benchmark = workspace.get("benchmark", "wordle")
agent = workspace.get("agent", "luna")
result = Job(benchmark, agents=[agent]).run()
```

That Job runs locally and is not recorded under `.plural/jobs`. Use
`await job.run_async()` inside an existing event loop.

## Attempts, concurrency, and retries

Three settings shape a Job:

- **Attempts** is how many independent tries each Agent gets at each Task. Each
  attempt is its own Trial and counts in the results.
- **Concurrency** is how many Trials run at the same time.
- **Retries** rerun a Trial that failed for a passing reason, such as a timeout.
  A retry is another *execution* of the same Trial, not a new Trial, so it never
  inflates your sample size.

The defaults are `mode="eval"`, `attempts=1`, `concurrency=1`, `priority=0`, and no
retries. `per_runtime_concurrency` defaults to `concurrency`, so Trials that share
one Environment Runtime run in parallel too; set it lower to cap one Runtime.
`concurrency="auto"` sizes the Job from this machine, its Runtimes, and where the
model runs, and `job.concurrency_reason` says which limit set it; see
[Attempts and concurrency](../guides/jobs.md#attempts-and-concurrency).

Only rate limits, provider unavailability, timeouts, and Runtime unavailability
are retried. A Harness that timed out after the App host ran one of its actions
keeps that outcome rather than getting another try. The wait before a retry starts
at 0.25 seconds and doubles each time, up to 10 seconds.

> **Tip:** Do not use retries to hide configuration, evidence, or policy errors.
> Fix those instead.

## Local and recorded

By default, `plural run` runs the Job from this machine and records it only under
`.plural/jobs`. Each Environment's `runtime.provider` decides where its Trials
execute: in a local process, in Docker, or in a remote Daytona sandbox. The
Runtime is part of the Environment, so the same command runs a Benchmark locally
or remotely depending on how its Environments are declared.

To keep a Job in your private hosted project as well, so your team can see it in
the web app under Jobs:

| Command | What it does |
| --- | --- |
| `plural job record JOB_ID` | Records a finished local Job in the hosted project. |
| `plural run ... --record` | Records the Job in the hosted project while it runs here. |

Plural never runs a Job on its own servers.

`job record` and `--record` create the same hosted Job, marked as run by a client,
so recording a Job again records nothing twice. A recorded run opens each
hosted execution as it starts, reports liveness while it runs, and publishes the
trajectory, usage, and Verifier results when it ends. If the hosted service
cannot be reached mid-run, the local Job still finishes and `plural job record`
fills in what was missed.

A hosted Job pins pushed revisions. `plural job record` needs the revisions the
local Job ran to be pushed already; `plural job record JOB_ID --push-pinned` pushes
them from the copies kept when the Job ran, even after you edited the files.
`--record` pushes whatever the hosted project lacks first, as a new numbered
revision of any resource whose files changed. If a Trial cannot be uploaded, the
hosted Job is marked failed, and `plural run` says whether `plural job record`
can fill it in. See
[Record runs and run in the cloud](../platform/runs.md).

## Long runs: detach, interrupt, and resume

A simulated year can take hours. `--detach` runs the Job in a Daytona sandbox instead
of on your machine, records it in the hosted project as it runs, and returns:

```bash
plural run -t vend-year -a vending-luna --budget-usd 5 --detach
plural job show JOB_ID     # copies the Job back as it runs, and when it's done
```

The project must be bound to a hosted project (`plural project init`). Its inputs are
pushed and its hosted Job is created first, as with `--record`. Then the project is
packaged with its binding and uploaded, Plural is installed in the sandbox, and the Job
runs there as it would locally, in a folder of the sandbox's own: nothing depends on
your machine's paths. Its Environments must use the `local` Runtime, which then runs
inside the sandbox.

Inside the sandbox the App host still runs apart from the Agent, as it does on a Daytona
Runtime: the App host and the Agent each run as an OS user of their own, and the Agent
can't read the App host's folder. The sandbox starts from Plural's pinned image, and
unless an Environment asks for the public internet, it reaches only the hosted Plural,
the package index, and the hosts its Environments allow. Each Trial's
[trust tier](../project/runtimes.md#trust-tiers) is assessed for that sandbox, against the
conformance report your machine holds for the Runtime that started it, so a detached
Trial can come out `verified`.

Detaching needs only a Plural key: no Daytona key or SDK on your machine. The hosted
project starts the sandbox for one of its Daytona Runtimes (`--runtime` picks one
when it has several) and relays every command and file. A Runtime on Plural's account
bills the sandbox to your credits as compute usage; one with its own stored Daytona
key starts it on that account, where the key stays, and never draws on credits. The
sandbox lives as long as the Job's Trials need, up to two days, and isn't stopped for
being idle while the Job runs; once it finishes, the sandbox ends after thirty idle
minutes if `plural job show` hasn't already ended it.

The sandbox gets a key minted for this Job alone. It calls chat completions and records
this one Job, its Trials and their executions, and nothing else; it expires within two
days, and is revoked when the run finishes. The Job appears in the hosted project as it
runs, with no `plural job record`. Your own key never leaves your machine, and Plural
never tunnels to it, so a detached run needs a hosted Plural, not one on `localhost`.

A run that stops partway, because its machine slept or its process was killed, leaves
its Trials `interrupted`. With the Environment's
[`checkpoint_every`](../project/environments.md#checkpoints-and-resume),
`plural trial resume TRIAL_ID` continues one from its latest run checkpoint. `--budget-usd`
caps what a run spends on models, and a resumed Trial carries over what it had spent.

## Evaluate before routing or training

Eval mode, the default, runs the Verifiers at the end of each episode and
records the score, cost, latency, trajectory, and whether each Trial completed.
Compare results only across the same Agent and Benchmark versions. Use those
records to [choose a routing policy](../reference/integrations.md#route-after-evaluation)
for application traffic.

Train mode (`mode=JobMode.TRAIN`) also runs the Verifiers, and additionally
requires the Harness to record the exact tokens in and tokens out of every model
call. A Trial whose Harness does not support that capture fails with a
`tito_unsupported` error. Train mode also streams each step's reward as a progress
event. Rewards are for training; see
[Training and RL](training.md).

## Going deeper

This section is for readers who want to know exactly what a Job records and how
resuming works.

**What the plan pins.** `job.plan` fixes everything the Job will use before it
starts: the Task and Benchmark versions, the model endpoint each model resolves
to, the content hashes of every Environment, Verifier, Agent, and Harness, the
Runtime provider, the mode, and the list of Trials (one per Agent, Task, and
attempt).

**What a local run writes.** A local `plural run` is recorded under
`.plural/jobs/<job_id>/`: `config.json` and `lock.json` hold the resolved Job and
its lock, `events.jsonl` the progress events, `trials/` the Trial records, and
`run.json` the pinned version and content hash of every input. See
[Artifacts and evidence](artifacts.md) for the full layout.

**How reruns link.** `plural job rerun` creates a new Job linked to the original
through `rerun_of_job_id`. `plural trial rerun` creates a one-Trial Job linked
through `rerun_of_trial_id`.

**Resuming.** `job.run(resume=True)` keeps the Trials that already succeeded and
runs new executions for the rest. It refuses to resume when any planned input has
changed.
