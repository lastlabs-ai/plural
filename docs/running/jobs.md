---
route: /docs/running/jobs
title: "Run an evaluation"
order: 80
description: Check a run before it starts, run Agents on a Task or Benchmark from the CLI or Python, size and place it, record it in your hosted project, run it in the cloud, and rerun any earlier setup exactly.
audience: all
nav: true
nav_group: Run
outcome: You can dry-run, execute, record, and rerun a reproducible Job.
---
# Run an evaluation

A **Job** is one run you start: "run this Agent on this Task" or "run these Agents
on this Benchmark". Each attempt by one Agent at one Task is a
[Trial](trials.md). The Job makes the attempts, grades each one, and keeps a
complete record, so afterwards you can see how every Agent did, what it cost, and
why it scored what it did.

A Job is repeatable. Before it starts, it pins the exact version and content hash
of every input and copies their source into `.plural/packages/`, so you can rerun
it months later after editing your files. The examples use the
[support queue tutorial](../tutorials/support-queue.md)'s project.

## Check before you run

Check everything before spending anything:

```bash
plural benchmark validate support-triage
plural task validate ticket-1
plural run -b support-triage -a careful --dry-run
```

`validate` checks a resource and everything it depends on. For a Task or Benchmark
it also runs the Task's reference policy and a do-nothing player, scans what the
Agent can read for the answers, and prints the problems it found with the next
command to run; `--no-probes` checks only the files. `plural benchmark validate`
also reports the [trust tier](../project/runtimes.md#trust-tiers) the default
Runtime gives. See [Integrity](../operations/integrity.md).

`--dry-run` resolves every input, prints the version and content hash of each one
and the number of Trials, and starts nothing. It needs no model credential, which
makes it a safe preflight for CI.

## Run a Job

A run picks *what* to run, one Task (`-t`) or a Benchmark (`-b`), and *who* runs
it, a catalog model (`-m`) or a saved Agent (`-a`). From Python, `Job` does the
same and can compare several Agents in one run, here a `benchmark` and Agents
`careful` and `concise` [loaded from the project](#load-project-resources).

=== "CLI"

    ```bash
    plural run -t ticket-1 -m openai/gpt-5.6-luna
    plural run -b support-triage -a careful
    plural run -b support-triage -m openai/gpt-5.6-luna --harness codex
    ```

=== "Python"

    ```python
    from plural import Job

    job = Job(benchmark, agents=[careful, concise])
    print(job.plan.job_id, job.plan.trial_count)
    result = job.run()
    for trial in result.trials:
        print(trial.status, trial.score)
    ```

`-m` without `--harness` uses `native`, Plural's built-in tool loop; `--harness`
names a Harness in `harnesses/` or a built-in one such as `codex` or
`claude-code`. Every run is a new Job. A CLI run is recorded under
`.plural/jobs/JOB_ID/` in the project; [The Trial record](trials.md) describes
every file. A Python `Job` runs locally and is not recorded there. Use
`await job.run_async()` inside an existing event loop.

A run that calls a live model sends every call through the Plural gateway, so it
needs a Plural API key: the one `plural auth login` stores,
`plural auth login --api-key-stdin`, or `PLURAL_API_KEY`. `--dry-run` needs no
key, and neither does an Agent with `auth: none`. In Python, pass
`client=Client(api_key=...)` to use another key.

Each Trial prints a line when it finishes, with a running mean; the final result
applies the Benchmark's own scoring. `plural run` exits with status 1 when any Trial
failed or the Job was cancelled, so a CI step can stop on it. A Trial that scored 0
still succeeded; a failed Trial is one that could not finish.

Then read the results:

```bash
plural job list
plural job show JOB_ID
plural trial show TRIAL_ID
```

`job list` shows local and hosted Jobs, newest first. `job show` lists each
Trial's Task, status, and score, with the aggregate so far on a running Job. Both
`show` commands read a local record first, then the hosted project; `--follow`
streams progress.

### Load project resources

From Python, load the resources saved in your project by kind and name instead of
building them:

```python
from plural import Job
from plural.project import Project, Workspace

workspace = Workspace(Project.find())
task = workspace.get("task", "ticket-1")
agent = workspace.get("agent", "careful")
result = Job(task, agents=[agent]).run()
```

This plans the same Trials as `plural run -t ticket-1 -a careful`. `workspace.get`
accepts a kind name or its CLI noun, such as `"env"`, and returns the validated SDK
object after loading everything it depends on. An invalid resource raises
`ProjectError` with every problem listed. Every resource can also be built in
Python; see the [API reference](../reference/api.md).

A project model that is not in the public catalog, such as your own endpoint, is
added with a `CatalogContext`. Passing its catalog to `Workspace` validates the
project's Agents and Verifiers against it:

```python
from plural.catalog import CatalogContext, ModelCatalog, ModelEndpoint, ModelSpec
from plural.project import Project, Workspace

endpoint = ModelEndpoint(provider="project-gateway", upstream_id="support-model-v2")
context = CatalogContext(
    ModelCatalog(entries=(ModelSpec(id="project/support-model", endpoints=(endpoint,)),))
)
agent = context.agent(model="project/support-model", provider="project-gateway")
workspace = Workspace(Project.find(), catalog=context.catalog)
```

The gateway at `PLURAL_GATEWAY_URL` must serve that model.

## Attempts and concurrency

=== "CLI"

    ```bash
    plural run -b support-triage -a careful --attempts 3 --concurrency 8
    ```

=== "Python"

    ```python
    from plural import Job
    from plural.jobs import RetryPolicy

    job = Job(
        benchmark,
        agents=[careful, concise],
        attempts=3,
        concurrency="auto",
        per_runtime_concurrency=2,
        retry=RetryPolicy(max_retries=2),
    )
    ```

- **Attempts** is how many independent Trials each Agent gets at each Task. Ten
  Tasks with three attempts plan thirty Trials per Agent. It defaults to 1.
- **Concurrency** (`-n`) is how many Trials run at once. In Python,
  `per_runtime_concurrency` caps the Trials that share one Environment Runtime;
  it defaults to `concurrency`.
- **Retries** rerun a Trial that failed for a passing reason: a rate limit,
  provider unavailability, a timeout, or an unavailable Runtime. A retry is another
  *execution* of the same Trial, not a new Trial, so it never inflates your sample
  size. The wait starts at 0.25 seconds and doubles, up to 10 seconds. A Harness
  that timed out after the App host ran one of its actions keeps that outcome. Don't
  use retries to hide configuration or policy errors.

`--concurrency` defaults to `auto` on the CLI (the Python default is 1). It sizes
the Job before the run and prints the number and the reason, which Python reports as
`job.concurrency_reason`:

```text
Running benchmark/support-triage with careful (openai/gpt-5.6-luna) locally: 5 Trials, 5 at a time (auto: every Trial at once).
```

A Trial spends most of its time waiting on the model, so `auto` takes the lowest of
these limits, with a ceiling of 64:

| Limit | Value |
| --- | --- |
| Trials in the Job | All of them |
| `local` Runtime | 4 per CPU, and 256 MB each from half this machine's memory |
| `docker` Runtime | 2 containers per CPU the Environment requests (default 1), and its `memory` (default 512 MB) from half this machine's memory |
| Remote Runtime, such as `daytona` | `PLURAL_MAX_SANDBOXES`, default 10 |
| A model served on this machine | 1, when `OPENAI_BASE_URL` or `ANTHROPIC_BASE_URL` is a loopback address and no Plural key routes through the gateway |
| `PLURAL_MODEL_CONCURRENCY` | Your provider's rate limit, when you set it |

When your provider rate-limits, set `PLURAL_MODEL_CONCURRENCY` to its
concurrent-request allowance; for a model on your own GPU, only as far as its server
batches requests. A number passed to `--concurrency` is used as it is.

## Where Trials run

A Job runs from your machine, or with `--detach` from a cloud sandbox
([below](#long-runs-detach-interrupt-and-resume)). Where each Trial executes is
decided by its Environment's `runtime.provider`, not by the command, so the same
command runs a Benchmark locally or remotely. Verifiers declare their Runtime
independently. See [Runtimes](../project/runtimes.md) for every setting.

- **`local`** runs resource code as child processes under your user account. It is
  a trusted subprocess, not a sandbox. Use it only for code you trust.
- **`docker`** runs each Trial in a sealed container on your machine.
- **`daytona`** runs each Trial in a remote sandbox (`plural[daytona]`).

### Plural inside Docker and remote sandboxes

An Environment written as a Python class, and a Python Harness, run Plural's own
runners inside the sandbox, so `plural run` provides the `plural` package before the
Harness starts. `docker` builds your image once with Plural added, tagged
`plural-runtime:<hash>`, and reuses it. Other providers install Plural into each
sandbox as it starts, which takes a few seconds and needs the sandbox's network.

By default the sandbox gets the same Plural code as the CLI that planned the Job, so
an unreleased build works too. `--plural-version 0.18.0` or `--plural-version latest`
installs a published release instead; from Python, set `PLURAL_RUNTIME_VERSION` in
the Job's environment. An image that already has the selected version is used as it
is, and a `no-network` sandbox on a remote provider needs one:

```dockerfile
FROM python:3.12-slim
RUN pip install --no-cache-dir plural==0.18.0
```

Inside a container, `localhost` is the container. Plural rewrites a loopback model
URL, such as `http://localhost:8005/v1`, to `host.docker.internal`. On Linux, bind
that server to an address the Docker bridge can reach, not only `127.0.0.1`.

## Record a Job in the hosted project

A local Job stays on this machine. To let your team see it in the web app under
Jobs, bind the project to a hosted one and record the Job, either while it runs or
after it finishes:

```bash
plural init support-queue --push
plural run -b support-triage -a careful --record
plural job record JOB_ID
```

Both create the same hosted Job, with every execution's record, and recording again
records nothing twice. `--record` first pushes any input the hosted project lacks, as a new numbered
revision of any resource whose files changed, then opens each execution as it
starts. `job record` pins the revisions the local Job ran, so they must be pushed
already; `--push-pinned` pushes them from the copies kept when the Job ran. A
reporting failure never fails the local run: the command prints what could not be
recorded, and `plural job record JOB_ID` fills it in. `job rerun` and `trial rerun`
accept `--record` too. See [Record runs and run in the cloud](../platform/runs.md).

## Long runs: detach, interrupt, and resume

A simulated year can take hours. `--detach` runs the Job in a Daytona sandbox that
the hosted project starts, instead of on your machine, records it as it runs, and
returns:

```bash
plural run -t vend-year -a vending-luna --budget-usd 5 --detach
plural job show JOB_ID
```

`plural job show` copies the Job back as it runs. The project must be bound to a
hosted project, and its Environments must use the `local` Runtime, which then runs
inside the sandbox. Inputs are pushed and the hosted Job created first, as with
`--record`; then the project is uploaded, Plural is installed in the sandbox, and the
Job runs there as it would locally.

Detaching needs only a Plural key. The hosted project starts the sandbox for one of
its Daytona Runtimes (`--runtime` picks one). A Runtime on Plural's account bills the
sandbox to your credits as compute; one with its own stored Daytona key never draws on
credits. The sandbox lives up to two days, and ends after thirty idle minutes once the
Job finishes. Inside it, the App host and the Agent still run as separate OS users,
and network access is limited to what the Environments allow, so a detached Trial can
come out `verified`. The sandbox gets a key for this Job alone, revoked when the run
finishes; your own key never leaves your machine.

`--budget-usd` caps what the Agents spend on models: each Trial gets an even share
as its cost limit, and no Trial starts once it is spent. A run that stops partway,
because its machine slept or its process was killed, leaves its Trials
`interrupted`. With the Environment's
[`checkpoint_every`](../project/environments.md#checkpoints-and-resume),
`plural trial resume TRIAL_ID` continues one from its latest run checkpoint, carrying
over what it had spent.

## Rerun and resume

```bash
plural job rerun JOB_ID
plural trial rerun TRIAL_ID
```

`job rerun` runs a recorded Job again with the exact inputs it pinned, as a new Job
linked through `rerun_of_job_id`. `trial rerun` runs one Trial as a one-Trial Job
linked through `rerun_of_trial_id`. A hosted rerun is refused when the catalog would
now resolve the model differently.

From Python, `job.run(resume=True)` keeps the Trials that already succeeded and runs
new executions for the rest. It refuses when any planned input has changed.

## Revisions

You can keep editing your project. Every earlier result still points at the exact
setup it was measured on, so an old score never quietly takes on a new meaning.

- Your files are a **working copy**. `plural run` uses them unless you
  [name a revision](#calling-a-revision-by-name).
- Each resource has a **content hash**: a fingerprint of its resolved fields and of
  the hashes of the resources it refers to. Names, titles, and versions are left out,
  so renaming keeps the hash. See [Revision identity](../architecture/revision-identity.md).
- A push that changes something saves a numbered **revision**, such as `#4`, in the
  hosted project. It is private, current immediately, and never changes. Pushing
  content a resource already holds reuses that revision. A push is refused when
  someone pushed a newer revision after the one you edited.
- A **release version** is an optional, permanent name for one revision, never only
  digits. Publishing a Benchmark requires one.

Resources refer to each other, so a change ripples upward: an Environment update
changes the hash of every Task that uses it, and of the Benchmarks holding those
Tasks. Push the top of the chain with `--with-deps`, which pushes every changed
dependency first, then name a release:

```bash
plural benchmark push support-triage --with-deps
plural benchmark release support-triage 1.2.0
```

Without `--with-deps`, every dependency must already be pushed with identical
content. `plural.lock` records the exact revision each pushed resource pins; commit
it. In Python, SDK objects are frozen, so construct a new value to change one;
`benchmark.diff(other)` reports which Tasks changed, and `Client.push` saves one
object as a revision. See [Push and pull](../guides/hosted-sync.md).

### Calling a revision by name

`name@3`, `name@1.2.0`, or `name@sha256:61d8a0c` keeps naming one exact revision
after your files move on. After `@`, give a revision number, a release version, or a
content hash of at least 7 hex digits, wherever a command names a Task, Benchmark, or
Agent to run, show, or pull:

```bash
plural run -b support-triage@1.2.0 -m openai/gpt-5.6-luna
plural run -t ticket-1@2 -a careful@sha256:61d8a0c --record
plural benchmark show support-triage@3
plural benchmark pull support-triage@1.2.0 --force
```

Unless your working copy already holds that content, `plural run` restores the
revision, and the revisions it pins, under `.plural/versions/` and runs that copy,
without touching your files. An input named without a version comes from your working
copy. Restoring needs a signed-in project; a revision never pushed cannot be
recalled. `pull name@3` replaces the working copy, keeping a backup of files that
differ. The web app (`/benchmarks/support-triage@3`) and the API take the same form.

## Evaluate or train

Eval mode, the default, runs each Verifier's `check` at the end of the episode and
records the score, metrics, cost, latency, and trajectory of each Trial. It runs no
`reward` or `hindsight` hooks. Compare results only across the same Agent and
Benchmark revisions.

Train mode (`mode=JobMode.TRAIN`, from `plural.jobs`) also runs the Verifiers' reward
hooks, writes each Trial's reward ledger, and requires the Harness to record the
exact tokens in and out of every model call; a Harness that can't fails with
`tito_unsupported`. See [Training and RL](training.md).

:::details What a Job pins and what may change
`job.plan` fixes everything before the Job starts: the Task and Benchmark versions,
the model endpoint each model resolves to, the content hashes of every Environment,
Verifier, Agent, and Harness, the Runtime provider, the mode, and the list of Trials
(one per Agent, Task, and attempt). A local Job's `config.json`, `lock.json`, and
`run.json` record it and never change.

Records only grow. A Job may gain progress events, retry executions, one immutable
submission per pending human Verifier, and derived exports written to new locations.
A review can resolve `awaiting_review` and update `selected.json` and the Trial and
Job `result.json` summaries; it cannot change model actions, earlier Verifier
outcomes, receipt pins, or artifact bytes. Don't edit captured evidence in place: an
edit breaks the recorded digest.
:::
