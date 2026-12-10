---
route: /docs/platform/runs
title: Track runs and run in the cloud
order: 106
description: "Record a Job in your hosted project with --record, run its Trials in cloud sandboxes with a Runtime, detach a long run to a cloud sandbox, and supply the credentials and secrets a run needs."
audience: all
nav: true
nav_group: Platform
outcome: You can record a run in the web app, move its Trials to cloud sandboxes, and supply its credentials and secrets.
---
<!-- examples: first-project -->
# Track runs and run in the cloud

Use this page to show a Job in the web app, and run its Trials in the cloud.

```bash
plural init my-eval --push
plural run --benchmark support-triage --agent careful --record
```

The first command connects the folder to a private hosted project, once. It registers
the project as it is and overwrites nothing. The second runs a Benchmark, and
`--record` shows the run to your team in the web app.

A cloud Runtime on the Environment, such as Daytona, runs the Trials in the cloud, with
or without `--record`. For a run that takes hours,
`plural run --detach` moves the whole Job into a Daytona sandbox that your hosted
project starts. It records the Job and returns. Read
[Long runs](../running/jobs.md#long-runs-detach-interrupt-and-resume).

## Record a run in the web app

`--record` first pushes what the hosted project doesn't have, such as an edited Task,
as its next revision. Then it opens the hosted Job, and reports each Trial as it
starts, runs, and gets its score. Open **Jobs** in the web app to watch.

- `plural job record JOB_ID` records a finished local Job.
- `plural job rerun JOB_ID --record` runs a Job again on its pinned inputs.
- If the connection stops, the local Job still finishes. `plural job record` then
  uploads what was missed.

Plural never records anything twice, or makes anything public. In the web app,
**Run a Job** and **Rerun** build the command to copy. You can rerun a
Job only from the checkout that ran it.

### Bind a Benchmark run to an evaluation track

A Benchmark can declare evaluation **tracks**: versioned rules that make results
comparable, such as a fixed number of attempts. Only a Job bound to a track can rank on
a leaderboard and be published:

```bash
plural run --benchmark support-triage --agent careful --record --evaluation-track controlled
```

The run uses the track's attempts. Plural refuses an Agent that breaks the track's rules,
such as with a Harness it doesn't allow, before it runs. Read [Benchmarks](../project/benchmarks.md#declare-what-a-release-measures).

## Run Trials in cloud sandboxes

An Environment's `runtime` decides where its Trials run:

```yaml
# part of environments/support-queue/environment.yaml
runtime:
  provider: daytona
```

- `local` runs a process on your machine, with no isolation.
- `docker` runs a container, and needs Docker.
- `daytona` runs a cloud sandbox on Plural's Daytona account, unless you give your
  own key.

Plural bills sandboxes to your credits by the vCPU, memory, and disk they use.
**Usage** shows that compute apart from model calls. The provider's API key never
reaches your machine. Plural stops a sandbox that is idle for 30 minutes, and ends one
that runs for 6 hours.

A long run that uses up your credits pauses, but doesn't fail. Model calls wait until
you add credits. Plural keeps the sandboxes until the balance is $5 below zero. Read
[Out of credits](../operations/troubleshooting.md#a-run-pauses-or-a-model-call-fails-with-out-of-credits).

A project Runtime sizes sandboxes, or uses your own Daytona account. With it, an
organization can also choose the providers members use. Read [Runtimes](../project/runtimes.md).

## Supply credentials and secrets

Apps declare the names of the values they need, and a run fills them in. No value
ever reaches the model or its Harness.

- A **credential** belongs to the person who runs the Agent, such as their GitHub
  token. Store yours once with `plural secret set NAME --for agent`. Each Trial records
  whose credential acted.
- A **secret** belongs to the project, for setup such as a reset command or a
  Verifier's database password. Store it in the hosted project with
  `plural secret set NAME`, and a run fills it in for every member.

`plural run` names any missing value before it starts. [Apps](../concepts/apps.md)
shows how an App declares them.

For revisions and `plural.lock`, read [Push and pull](../guides/hosted-sync.md). To
share a Benchmark and its leaderboard, read [Publish to the Hub](publish.md).
