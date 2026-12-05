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
# Track runs and run in the cloud

A Job runs from your machine, or, with `plural run --detach`, from a cloud sandbox that
your hosted project starts. Two independent choices, which combine freely, decide
what happens around it: `--record` shows the run in the web app for your team, and a
cloud Runtime on the Environment, such as Daytona, runs its Trials somewhere other
than your machine. For a run that takes hours, `--detach` moves the whole Job into a
Daytona sandbox, records it, and returns; see
[Long runs](../running/jobs.md#long-runs-detach-interrupt-and-resume).

## Record a run in the web app

Connect the project folder to a private hosted project once; this registers the
project as it is and overwrites nothing:

```bash
plural init my-eval --push
```

Then add `--record` to any run:

```bash
plural run --benchmark support --agent careful --record
```

`--record` first pushes anything the run needs that the hosted project doesn't hold,
such as an edited Task, as its next revision. Then it opens the hosted Job and reports
each Trial as it starts, runs, and is scored. Open **Jobs** in the web app to watch.

`plural job record JOB_ID` records a finished local Job after the fact, and
`plural job rerun JOB_ID --record` reruns one with exactly the same pinned inputs. If
the connection drops mid-run, the local Job still finishes, and `plural job record`
uploads what was missed. Recording again records nothing twice, and recording never
makes anything public. In the web app, **Run a Job** and **Rerun** build the command
for you to copy; a Job can be rerun only from the checkout that ran it.

### Bind a Benchmark run to an evaluation track

A Benchmark can declare evaluation **tracks**, versioned rules that make results
comparable, such as a fixed number of attempts. Only a Job bound to a track can be
ranked on a leaderboard and published:

```bash
plural run --benchmark support --agent careful --record --evaluation-track controlled
```

The run uses the track's attempts. An Agent that breaks the track's rules, such as a
Harness the track doesn't allow, is refused before anything runs. See
[Benchmarks](../project/benchmarks.md#declare-what-a-release-measures).

## Run Trials in cloud sandboxes

An Environment's `runtime` decides where its Trials execute:

```yaml
runtime:
  provider: daytona
```

`local` runs a process on your machine with no isolation, `docker` a container (you
need Docker), and `daytona` a cloud sandbox on Plural's Daytona account unless you
give it your own key. Sandboxes are billed to your credits by the vCPU, memory, and
disk they use; **Usage** shows that compute apart from model calls. The provider's API
key never reaches your machine. A sandbox idle for 30 minutes is stopped, and one
running for 6 hours is ended.

A long run that uses up your credits pauses rather than fails: model calls wait until
you add credits, and sandboxes keep their state until the balance is $5 below zero. See
[Out of credits](../operations/troubleshooting.md#a-run-pauses-or-a-model-call-fails-with-out-of-credits).
To size sandboxes, use your own Daytona account, or let an organization decide which
providers members may use, set up a project Runtime; see
[Runtimes](../project/runtimes.md).

## Supply credentials and secrets

Apps declare the names of the values they need, and a run fills them in. No value ever
reaches the model or its Harness.

- A **credential** belongs to whoever runs the Agent, such as their own GitHub token.
  Store yours once with `plural secret set NAME --for agent`. Each Trial records whose
  credential acted.
- A **secret** belongs to the project, for setup such as a reset command or a
  Verifier's database password. Store it in the hosted project with
  `plural secret set NAME`, and a run fills it in for every member.

`plural run` names any missing value before it starts. See
[Apps](../concepts/apps.md) for how an App declares them.

Next: [Push and pull](../guides/hosted-sync.md) covers revisions and `plural.lock`, and
[Publish to the Hub](publish.md) shares a Benchmark and its leaderboard.
