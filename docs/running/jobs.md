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
<!-- examples: first-project -->
# Run an evaluation

A **Job** is one run you start, such as "run this Agent on this Benchmark".

```bash
plural run -b support-triage -a careful
```

This command runs the Agent `careful` on each Task of `support-triage`, from the
[support queue tutorial](../tutorials/support-queue.md). The Job grades and records
each attempt as a [Trial](trials.md). It first pins the version and content hash of
every input, and copies their source into `.plural/packages/`. So you can rerun it
months later, after you edit your files.

## Check before you run

```bash
plural benchmark validate support-triage
plural task validate ticket-1
plural run -b support-triage -a careful --dry-run
```

`validate` checks a resource and everything it depends on. For a Task or Benchmark,
it also runs the Task's reference policy and a do-nothing player. It scans what the
Agent can read for the answers. `--no-probes` checks only the files.
`plural benchmark validate` also reports the
[isolation](../project/runtimes.md#verified) of the default Runtime. See
[Integrity](../operations/integrity.md).

`--dry-run` prints the version and content hash of every input, and the number of
Trials. It starts nothing and needs no model credential, so it is a safe check for CI.

## Run a Job

A run selects *what* to run: one Task (`-t`) or a Benchmark (`-b`). It selects *who*
runs it: a catalog model (`-m`) or a saved Agent (`-a`). A Python `Job` can compare
several Agents.

=== "CLI"

    ```bash
    plural run -t ticket-1 -m openai/gpt-5.6-luna
    plural run -b support-triage -a careful
    plural run -b support-triage -m openai/gpt-5.6-luna --harness codex
    ```

=== "Python"

    ```python
    from plural import Job
    from plural.project import Project, Workspace

    workspace = Workspace(Project.find())
    benchmark = workspace.get("benchmark", "support-triage")
    careful = workspace.get("agent", "careful")
    concise = workspace.get("agent", "concise")

    job = Job(benchmark, agents=[careful, concise])
    print(job.plan.job_id, job.plan.trial_count)
    ```

    <!-- example: not run, calls a model -->
    ```python
    result = job.run()
    for trial in result.trials:
        print(trial.status, trial.score)
    ```

`-m` without `--harness` uses `native`, Plural's built-in tool loop. `--harness` names
a Harness in `harnesses/`, or a built-in one such as `codex` or `claude-code`.

Every run is a new Job. Plural records a CLI run under `.plural/jobs/JOB_ID/`, as
[The Trial record](trials.md) describes. A Python `Job` runs locally, and isn't
recorded there. Inside a running event loop, use `await job.run_async()`.

By default, model calls go through Plural's gateway, which needs a Plural API key: from
`plural auth login` (or `--api-key-stdin`) or `PLURAL_API_KEY`. In Python, pass
`client=Client(api_key=...)`. An Agent with
[your own endpoint](../project/agents.md#use-your-own-endpoint), or with `auth: none`,
needs no Plural key.

`plural run` exits with status 1 when a Trial failed or the Job was canceled, so CI
can stop on it. A Trial that scored 0 still succeeded. A failed Trial couldn't
finish.

```bash
plural job list
plural job show JOB_ID
plural trial show TRIAL_ID
```

`job list` shows local and hosted Jobs, newest first. `job show` lists the Task,
status, and score of each Trial. Both `show` commands read a local record first, then
the hosted project. `--follow` streams progress.

### Load project resources

`Workspace` loads your project's saved resources by kind and name:

```python
task = workspace.get("task", "ticket-1")
environment = workspace.get("env", "support-queue")
job = Job(task, agents=[careful])
```

This `Job` plans the same Trials as `plural run -t ticket-1 -a careful`.
`workspace.get` accepts a kind name or its CLI noun, such as `"env"`, and returns the
validated SDK object. An invalid resource raises `ProjectError` with every problem. To build resources in Python instead, see the
[API reference](../reference/api.md).

:::details A model that isn't in the public catalog
Add a project model, such as your own endpoint, with a `CatalogContext`. Pass its
catalog to `Workspace` to validate the project's Agents and Verifiers against it:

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
:::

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

- **Attempts** is how many separate Trials each Agent gets at each Task, 1 by
  default. Ten Tasks with three attempts plan thirty Trials for each Agent.
- **Concurrency** (`-n`) is how many Trials run at once. In Python,
  `per_runtime_concurrency` limits the Trials that share one Environment Runtime, and
  defaults to `concurrency`.
- **Retries** run a Trial again after a temporary failure: a rate limit, an
  unavailable provider, a timeout, or an unavailable Runtime. A retry is another
  *execution* of the same Trial, so it never adds to your sample size. The wait starts
  at 0.25 seconds and doubles, up to 10 seconds. A Harness that timed out after the
  App host ran one of its actions keeps that outcome. Don't use retries to hide
  configuration or policy errors.

`--concurrency` defaults to `auto` on the CLI, and to 1 in Python. `auto` prints the
number it chose and why (`job.concurrency_reason` in Python). A Trial spends most of
its time waiting on the model. So `auto` takes the lowest of these limits, up to 64:

| Limit | Value |
| --- | --- |
| Trials in the Job | All of them |
| `local` Runtime | 4 per CPU, and 256 MB each from half this machine's memory |
| `docker` Runtime | 2 containers per CPU the Environment requests (default 1), and its `memory` (default 512 MB) from half this machine's memory |
| Remote Runtime, such as `daytona` | `PLURAL_MAX_SANDBOXES`, default 10 |
| A model served on this machine | 1, when `OPENAI_BASE_URL` or `ANTHROPIC_BASE_URL` is a loopback address and no Plural key routes through the gateway |
| `PLURAL_MODEL_CONCURRENCY` | Your provider's rate limit, when you set it |

Set `PLURAL_MODEL_CONCURRENCY` to your provider's concurrent-request limit, or, for a
model on your own GPU, to what its server batches. A number passed to `--concurrency`
is used as it is.

## Where Trials run

A Job runs from your machine, or with
[`--detach`](#long-runs-detach-interrupt-and-resume) from a cloud sandbox. The Environment's
`runtime.provider` decides where each Trial runs, not the command. It names where the
Agent runs, so it means the same thing however you start the Job:

- `local` runs resource code as child processes under your user account: a trusted
  subprocess, not a sandbox.
- `docker` runs each Trial in a sealed container on your machine.
- `daytona` runs each Trial in a remote sandbox (`plural[daytona]`).

Verifiers declare their own Runtime. See [Runtimes](../project/runtimes.md).

### Plural inside Docker and remote sandboxes

A Python Environment or Harness runs Plural's runners inside the sandbox. `docker`
builds your image once with Plural added, tagged `plural-runtime:<hash>`. Other
providers install Plural into each sandbox as it starts, which needs network.

The sandbox gets the same Plural code as the CLI that planned the Job.
`--plural-version 0.18.0` or `--plural-version latest` installs a published release
instead (from Python, set `PLURAL_RUNTIME_VERSION`). An image that already has the
selected version is used as it is. A `no-network` sandbox on a remote provider needs
one:

```dockerfile
FROM python:3.12-slim
RUN pip install --no-cache-dir plural==0.18.0
```

Inside a container, `localhost` is the container. Plural changes a loopback model URL,
such as `http://localhost:8005/v1`, to `host.docker.internal`. On Linux, bind that
server to an address the Docker bridge can reach, not only `127.0.0.1`.

## Record a Job in the hosted project

A local Job stays on this machine. To show it to your team under **Jobs** on the website,
bind the project to a hosted one. Then record the Job while it runs, or after:

```bash
plural init support-queue --push
plural run -b support-triage -a careful --record
plural job record JOB_ID
```

`--record` first pushes each input the hosted project lacks, as a new revision. Then
it reports each execution while it runs. `job record` uploads a finished Job whose
revisions are already pushed. `--push-pinned` pushes them from the copies kept when
the Job ran. Recording twice records nothing twice, and a reporting failure never
fails the local run. See
[Track runs and run in the cloud](../platform/runs.md).

## Long runs: detach, interrupt, and resume

A simulated year can take hours. `--detach` runs the Job in a Daytona sandbox that the
hosted project starts, records it while it runs, and returns at once:

```bash
plural run -t vend-year -a vending-luna --budget-usd 5 --detach
plural job show JOB_ID
```

`plural job show` copies the Job back while it runs. The project must be bound to a
hosted project. Its Environments use `runtime: daytona`, as they would from your
machine; the Trials run in the Job's sandbox rather than each starting another. An
Environment on `local` runs there too. Plural pushes the inputs as with `--record` and
uploads the project.

The hosted project starts the sandbox for one of its Daytona Runtimes, and `--runtime`
selects one. A Runtime on Plural's account bills the sandbox to your credits as
compute. One with its own stored Daytona key never uses credits. The sandbox lives up
to two days, and stops after thirty idle minutes once the Job finishes.

The App host and the Agent still run as separate OS users, with network limited to
what the Environments allow. So a detached Trial can be Verified, with isolation
`sandbox`, which is enough to publish. The sandbox gets a key for this Job only,
revoked when the run finishes. Your own key never leaves your machine.

`--budget-usd` limits what the Agents spend on models. Each Trial gets an equal share
as its cost limit, and no Trial starts once the budget is spent. A run that stops
early, because its machine slept or its process was killed, leaves its Trials
`interrupted`. With the Environment's
[`checkpoint_every`](../project/environments.md#checkpoints-and-resume),
`plural trial resume TRIAL_ID` continues one from its latest run checkpoint, and keeps
what it spent.

## Rerun and resume

```bash
plural job rerun JOB_ID
plural trial rerun TRIAL_ID
```

`job rerun` runs a recorded Job again with the exact inputs it pinned, as a new Job
linked through `rerun_of_job_id`. `trial rerun` runs one Trial as a one-Trial Job,
linked through `rerun_of_trial_id`. Both accept `--record`. Plural refuses a
hosted rerun when the catalog now resolves the model differently.

From Python, `job.run(resume=True)` keeps the Trials that already succeeded, and runs
the rest. It refuses when any planned input has changed.

## Revisions

Every result points to the exact setup it was measured on, after any edits.

- Your files are a **working copy**. `plural run` uses them unless you
  [name a revision](#calling-a-revision-by-name).
- A **content hash** covers a resource's resolved fields and the hashes of the
  resources it refers to. It leaves out names, titles, and versions. See
  [Revision identity](../architecture/revision-identity.md).
- A push that changes something saves a numbered **revision**, such as `#4`, in the
  hosted project: private, current at once, and never changed.
- A **release version** is an optional, permanent name for one revision, never only
  digits. Publishing a Benchmark requires one.

A change moves up the chain: an Environment update changes the hash of every Task that
uses it, and of their Benchmarks. Push the top of the chain with `--with-deps`, which
pushes every changed dependency first. Then name a release:

```bash
plural benchmark push support-triage --with-deps
plural benchmark release support-triage 1.2.0
```

Commit `plural.lock`, which records the exact revision each pushed resource pins. In
Python, SDK objects are frozen, so construct a new value to change one.
`benchmark.diff(other)` reports which Tasks changed, and `Client.push` saves one
object as a revision. [Push and pull](../guides/hosted-sync.md) covers conflicts,
ignored files, and pulling.

### Calling a revision by name

`name@3`, `name@1.2.0`, or `name@sha256:61d8a0c` names one exact revision: a revision
number, a release version, or a content hash of at least 7 hex digits. It works wherever a command names a Task, Benchmark, or Agent to run,
show, or pull:

```bash
plural run -b support-triage@1.2.0 -m openai/gpt-5.6-luna
plural run -t ticket-1@2 -a careful@sha256:61d8a0c --record
plural benchmark show support-triage@3
```

Unless your working copy holds that content, `plural run` restores the revision and
the revisions it pins under `.plural/versions/`. It runs that copy, not your files.
Restoring needs a signed-in project, and a revision never pushed can't be recalled.
The website (`/benchmarks/support-triage@3`) and the API use the same form.

## Evaluate or train

The default mode, `eval`, runs each Verifier's `check` at the end of the episode. It
records each Trial's score, metrics, cost, latency, and trajectory, and runs no
`reward` or `hindsight` hooks. The `train` mode (`mode=JobMode.TRAIN`, from
`plural.jobs`) also runs them, and writes each Trial's reward ledger. It requires exact
token capture. See [Training and RL](training.md).

`job.plan` fixes everything before the Job starts: the Task and Benchmark versions,
and the endpoint each model resolves to. It also fixes the content hashes of every
Environment, Verifier, Agent, and Harness, the Runtime provider, the mode, and the
Trials.

After that, the record only grows. See
[Evidence never changes](trials.md#evidence-never-changes).
