---
route: /docs/getting-started/concepts
title: Core concepts
order: 21
description: "The objects Plural is built from, in plain words: App, Environment, Task, Verifier, Agent, Benchmark, Job, and Trial, and how a project holds them."
audience: all
nav: true
nav_group: Start
---
# Core concepts

Plural has a small vocabulary. This page explains each word in turn. The example is
the Wordle game from the [Quickstart](../getting-started.md).

## The big picture

Evaluating an AI is like setting an exam, and Plural names each part:

| Everyday idea | In Plural | Wordle example |
| --- | --- | --- |
| A system the AI works with | **App** | The Wordle game |
| The world | **Environment** | The game, and where it runs |
| One assignment | **Task** | "The secret word is CRANE" |
| The grading rules | **Verifier** | Did the Agent guess the word? |
| The contestant | **Agent** | A model plus its instructions |
| The exam | **Benchmark** | Ten games and how to rank them |
| One sitting | **Job** | Three Agents on this Benchmark |
| One attempt | **Trial** | One Agent playing one game once |

You describe the first six. Plural creates Jobs and Trials when you run something.

## App

An **App** is one system that the Agent works with, such as the Wordle game or a ticket
queue. It has two halves:

- **Actions** are the moves it offers, like `guess`. What an action returns is the
  *only* thing the Agent sees.
- **State** is its private truth, like the secret word. The Agent never sees it, and
  the Verifier reads it.

You can write an App as a Python class or a FastMCP server. You can also connect an MCP
server, an HTTP API, or recordings of your agent at work.

An App can name two kinds of values that it needs. **Credentials** come from the Agent
that runs, and each Trial records whose credential acted. **Secrets** are setup values
that the project supplies. Neither one reaches the model. See [Apps](../concepts/apps.md).

## Environment

An **Environment** is one or more Apps, plus these parts:

- **Runtime**: where the Apps run. `local` is your machine, for code you trust.
  `docker` is a container. `daytona` is a remote sandbox for each attempt.
- **Resources**: files that every Task shares, like a word list.
- **Limits**: how many turns one attempt may take, and for how long.

One Environment hosts many Tasks. For Wordle, there is one Task per secret word.
Several Agents can also share one episode, each in its own seat. See
[Several Agents in one Task](../project/multi-agent.md) and
[Environments](../project/environments.md).

## Task

A **Task** is one assignment. It has plain-language instructions, its Environment, and
the Verifiers that grade it. It can also set the State that the world starts from,
such as the secret word.

How the world *works* belongs on the Apps. The facts of *this case* belong on the
Task. A Task can also hold an answer key, `expected`. Its Verifiers read the answer
key, and the Agent never sees it. See [Tasks](../project/tasks.md).

## Verifier

A **Verifier** decides what counts as good work. It has a `type` and a list of
**checks**. There are three types:

- `code`: a program that checks exactly. Use one whenever the answer is clear-cut.
- `judge`: a model that answers each check as a question.
- `human`: a form that a person fills in.

When an attempt finishes, the Verifier reads what happened, including the hidden
State. Then it gives each check a value. A check is `pass_fail`, a `scale` with
described levels, or a `number` with a unit, such as `margin_usd`.

Plural computes the **score** from the checks. The score is the mean of the applicable
pass/fail and scale checks, from 0 to 1. Numbers never go into the mean. A Task whose
checks are all numbers has no score, so its Benchmark ranks on one of the numbers.

A check marked `gate: true` is a **gate**. Only gates decide pass or fail: a Trial
passes when every applicable gate passes. So there are two rates:

- **Success rate**: the share of scored Trials whose score reached the Benchmark's
  success threshold. A Trial with no score is left out: one that wasn't judged, or one
  lost to an infrastructure error. An Agent's own failure scores 0, so it counts.
- **Pass rate**: the share of judged Trials that passed every gate. A Trial is judged
  when at least one gate applies to it.

The Agent never sees a Verifier, its checks, or the score.

:::details Rewards, for training
A code Verifier can also give **rewards**. A reward is credit after each action, or
once the episode is over. Only training Jobs run these hooks, and they record the
rewards in each Trial's reward ledger. A reward never changes a score and is never a
metric. Apps never give rewards. See [Training and RL](../running/training.md).
:::

See [Verifiers](../project/verifiers.md).

## Agent

An **Agent** is a contestant: a model plus your instructions. It isn't tied to one
world, so you test the Agent itself, not a version made for the test.

A **Harness** is the loop that drives the model. It shows the model what it can see,
asks it what to do, performs the action, and repeats. The default is `native`,
Plural's built-in loop. You can also pick `claude-code` or `codex`. Or you can
subclass `Harness`, even with a loop that calls no model. See
[Harnesses](../project/harnesses.md).

If your agent runs as its own service, connect it as an **External Agent**. An External
Agent has no Harness. The Job sends it each episode and runs its actions through the
Apps. See [Bring your own agent](../guides/connect-external-agent.md).

By default, model calls go through Plural's gateway, on your Plural account. Your own
provider keys and local models work the same way. Point the Agent at an
OpenAI-compatible `endpoint`: your provider's API, or a model server on your machine. Those runs need no Plural account. They show Not verified, because Plural
has no copy of the model calls. See
[Use your own endpoint](../project/agents.md#use-your-own-endpoint).

## Benchmark

A **Benchmark** is the exam: a fixed, ordered set of Tasks and the rules for ranking
results. It ranks on `primary_metric`, which is the score unless you name another
declared metric.

Tasks under `heldout` are kept back to confirm a fix, and their results stay hidden
until you reveal them. Benchmarks have versions, so Plural never compares an old
result with a different test. See [Benchmarks](../project/benchmarks.md).

## Job

A **Job** is one run that you start: these Agents on this Benchmark. It also sets the
number of attempts, and how many run at once. It pins the exact version of every input. So
`plural job rerun` repeats a Job even after you edit your files.

A Job runs from your machine. With `--detach`, it runs from a cloud sandbox instead.
See [Long runs](../running/jobs.md#long-runs-detach-interrupt-and-resume).

An **evaluation** Job, the default, grades the Agents. A **training** Job also runs
the reward hooks, and captures the exact model tokens for a training system. Plural
never changes a model's weights. See [Jobs](../running/jobs.md).

## Trial

A **Trial** is one attempt: one Agent, one Task, one try. It keeps these records:

- every step that the Agent took, its *trajectory*;
- its files and logs;
- its cost and timing;
- the score and metrics;
- the exact inputs.

When a Trial fails, the **Inspector** names the step where it went wrong, and the
cause. Then it tests the cause with a **fork**. A fork is a Trial that starts
from a **checkpoint** of the original at that step, with the cause removed. Its conclusion is
a **finding**. See [Trials](../running/trials.md) and
[Find out why an Agent fails](../running/inspector.md).

## Projects

Everything lives in a **project**: a folder with a `project.yaml` and one subfolder
per resource. For example, `environments/wordle/` holds `environment.yaml`. The
subfolder's name is the resource's name. Jobs and Trials have no manifest.

A manifest refers to other resources by name. It refers to Python code as
`file.py:Object`, and to files by paths inside the folder.

The `plural` command and the Python SDK read the same folder. An unknown field is an
error, so a typo fails loudly. See [YAML and serialization](../interfaces/yaml.md).
Connect a project to a private hosted project to share it and its runs with your team.

## Next

[Your first project](../tutorials/support-queue.md) puts these words to work. It is a
finished support-desk project that you run offline, then with a model.
