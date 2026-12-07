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

Plural has a small vocabulary. This page takes each word in turn, using the Wordle
game from the [Quickstart](../getting-started.md) as the example.

## The big picture

Evaluating an AI is like setting an exam, and Plural names each part:

| Everyday idea | In Plural | Wordle example |
| --- | --- | --- |
| A system the AI works with | **App** | The Wordle game |
| The world | **Environment** | The game, and where it runs |
| One assignment | **Task** | "The secret word is CRANE" |
| The grader | **Verifier** | Did the Agent guess the word? |
| The contestant | **Agent** | A model plus its instructions |
| The exam | **Benchmark** | Ten games and how to rank them |
| One sitting | **Job** | Three Agents on this Benchmark |
| One attempt | **Trial** | One Agent playing one game once |

You describe the first six. Plural creates Jobs and Trials when you run something.

## App

An **App** is one system the Agent works with, such as the Wordle game or a ticket
queue. It has two halves:

- **Actions** are the moves it offers, like `guess`. What an action returns is the
  *only* thing the Agent sees.
- **State** is its private truth, like the secret word. The Agent never sees it; the
  Verifier reads it.

Write an App as a Python class or a FastMCP server, or connect an MCP server, an HTTP
API, or recordings of an agent at work. **Credentials** an App needs come from the
Agent that runs, and each Trial records whose acted; **secrets** are setup values the
project owns. Neither reaches the model. See [Apps](../concepts/apps.md).

## Environment

An **Environment** is one or more Apps, plus:

- **Runtime**: where they run. `local` is your machine, for code you trust; `docker` is
  a container; `daytona` is a remote sandbox per attempt.
- **Resources**: files every Task shares, like a word list.
- **Limits**: how many turns and how long one attempt may take.

One Environment hosts many Tasks, one per secret word for Wordle. Several Agents can
share one episode, each in its own seat; see
[Several Agents in one Task](../project/multi-agent.md) and
[Environments](../project/environments.md).

## Task

A **Task** is one assignment: plain-language instructions, its Environment, the
Verifiers that grade it, and optionally the State the world starts from, such as the
secret word. How the world *works* belongs on the Apps; the facts of *this case*, on
the Task. A Task can also hold an answer key, `expected`, which its Verifiers read
and the Agent never sees. See [Tasks](../project/tasks.md).

## Verifier

A **Verifier** is the grader. When an attempt finishes, its `check` reads what
happened, including the hidden State, and gives a **score**, usually from 0 to 1. A
Task's score is the weighted score of its Verifiers. A Verifier is **deterministic** (a
function that checks exactly; use one whenever the answer is clear-cut), an **agent**
(a model answering each check as a question), or **human** (a form a person fills in).

A Verifier can also declare **Metrics**, named measurements such as `margin_usd`, each
with a kind (`binary`, `score`, `number`, `rating`, or `running`) and a direction. A
metric marked `gate: true` is a **gate**. A Trial passes when every applicable gate
passes; with none applicable it is not judged. So there are two rates:

- **Success rate**: the share of Trials whose score reached the success threshold.
- **Pass rate**: the share of judged Trials that passed every gate.

The Agent never sees a Verifier, its score, or its metrics.

:::details Rewards, for training
A deterministic Verifier can also give **rewards**: credit after each action, or once
the episode is over. Only training Jobs run these hooks, recording the rewards in each
Trial's reward ledger. A reward never changes a score and is never a metric, and Apps
never give rewards. See [Training and RL](../running/training.md).
:::

See [Verifiers](../project/verifiers.md).

## Agent

An **Agent** is a contestant: a model plus your instructions. It is not tied to one
world, so you test the Agent, not a version tailored to the test.

A **Harness** is the loop that shows the model what it can see, asks it what to do,
performs the action, and repeats. The default is `native`, Plural's built-in loop; you
can pick `claude-code` or `codex`, or subclass `Harness`, even with one that calls no
model. See [Harnesses](../project/harnesses.md).

An agent that runs as its own service is an **External Agent**, with no Harness: the
Job sends it each episode and runs its actions through the Apps. See
[Connect an External Agent](../guides/connect-external-agent.md).

Model calls go through the Plural gateway and need a Plural API key, unless the Agent
calls no model or its own OpenAI-compatible endpoint. See [Agents](../project/agents.md).

## Benchmark

A **Benchmark** is the exam: a fixed, ordered set of Tasks and the rules for ranking
results. It ranks on `primary_metric`: the score by default, or any declared metric.
Tasks under `heldout` are kept back for confirming a fix; their results stay hidden
until you reveal them. Benchmarks are versioned, so an old result is never compared
against a different test. See [Benchmarks](../project/benchmarks.md).

## Job

A **Job** is one run you start: these Agents on this Benchmark, with how many attempts
and how many at once. It pins the exact version of every input, so `plural job rerun`
repeats it even after you edit your files. A Job runs from your machine, or with
`--detach` from a cloud sandbox; see
[Long runs](../running/jobs.md#long-runs-detach-interrupt-and-resume).

An **evaluation** Job, the default, grades the Agents. A **training** Job also runs
the reward hooks and captures the exact model tokens for a training system; Plural
never changes a model's weights. See [Jobs](../running/jobs.md).

## Trial

A **Trial** is one attempt: one Agent, one Task, one try. It keeps every step the Agent
took (its *trajectory*), its files and logs, cost, timing, the score and metrics, and
the exact inputs.

When a Trial fails, the **Inspector** names the step where it went wrong and the
cause, and tests the cause with a **Fork**: a Trial started from a **Checkpoint** of
the original at that step, with the cause removed. Its conclusion is a **Finding**.
See [Trials](../running/trials.md) and
[Find out why an Agent fails](../running/inspector.md).

## Projects

Everything lives in a **project**: a folder with a `project.yaml` and one subfolder
per resource, such as `environments/wordle/` holding `environment.yaml`. The folder's
name is the resource's name. Manifests refer to other resources by name, to Python
code as `file.py:Object`, and to files by paths inside the folder. Jobs and Trials have
no manifest.

The `plural` command and the Python SDK read the same folder. An unknown field is an
error, so a typo fails loudly; see [YAML and serialization](../interfaces/yaml.md).
Push a project to a private hosted project to share it and its runs with your team.

## Next

[Your first project](../tutorials/support-queue.md) puts these words to work in a
finished support-desk project that you run offline, then with a model.
