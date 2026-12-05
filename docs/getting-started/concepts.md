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
| The exam | **Benchmark** | Ten Wordle games and how to rank them |
| One sitting of the exam | **Job** | "Run these three Agents on this Benchmark" |
| One attempt | **Trial** | One Agent playing one game once |

You describe the first six. Plural creates Jobs and Trials when you run something.

## App

An **App** is one system the AI can use: the Wordle game, or at a help desk, the
ticketing system and the orders API beside it. Every App has two halves:

- **Actions** are the moves it offers, like `guess`. What an action returns is the
  *only* thing the Agent ever sees.
- **State** is its private truth, like the secret word. The Agent never sees it; the
  Verifier reads it to check the work.

You can write an App as a Python class or a FastMCP server, or connect a system you
already have: an MCP server, an HTTP API, or recordings of an agent at work.

An App names the **credentials** it needs; the Agent that runs supplies them, and
each Trial records whose credential acted. Setup values the project owns, such as a
password for resetting test data, are **secrets**. Neither reaches the model.

See [Apps](../concepts/apps.md).

## Environment

An **Environment** is the world the AI may act in: one or more Apps, plus where they
run and the limits on an attempt. One Environment hosts many Tasks; the Wordle game
hosts one per secret word.

- **Runtime**: where it runs. `local` runs on your computer, for code you trust;
  `docker` runs in a container, and `daytona` in a remote sandbox per attempt.
- **Resources**: files shared by every Task, like a word list.
- **Limits**: how many turns and how long one attempt may take.

Several Agents can also share one episode, such as players at a poker table. Each
sits in its own seat, sees only its side, and gets its own score; see
[Several Agents in one Task](../project/multi-agent.md).

See [Environments](../project/environments.md).

## Task

A **Task** is one assignment in an Environment: instructions in plain language, the
Environment it happens in, the Verifiers that grade it, and optionally the State the
world starts from, such as the secret word. How the world *works* belongs on its Apps;
the facts of *this case* belong on the Task.

See [Tasks](../project/tasks.md).

## Verifier

A **Verifier** is the grader. When an attempt finishes, its `check` reads everything
that happened, including the hidden State, and gives a **score**, usually from 0 to 1.
A Task's score is the weighted score of its Verifiers. There are three kinds:

- **Deterministic**: a function that checks the answer exactly ("did the Agent guess
  CRANE?"). Use one whenever the right answer is clear-cut.
- **Agent**: a model that judges the work against written criteria.
- **Human**: a rubric a person fills in after the attempt.

A Verifier can also declare **Metrics**, named measurements such as `price_correct`
or `margin_usd`, each with a kind (`binary`, `score`, `number`, `rating`, or
`running`) and a direction. A metric marked `gate: true` must pass for the attempt to
count as done. So there are two rates:

- **Success rate**: the share of Trials whose score reached the success threshold.
- **Pass rate**: the share of judged Trials that passed every gate. A Trial with no
  applicable gate is not judged.

The Agent never sees a Verifier, its score, or its metrics.

:::details Rewards, for training
A deterministic Verifier can also give **rewards**: credit after each action ("that
guess found two new letters"), or once the episode is over. Plural runs these hooks
only in training Jobs and records the rewards in each Trial's reward ledger. An
evaluation Job runs none. A reward never changes a score and is never a metric, and
Apps never give rewards; they only hold the facts a Verifier reads. See
[Training and RL](../running/training.md).
:::

See [Verifiers](../project/verifiers.md).

## Agent

An **Agent** is a contestant: a model plus the instructions you give it. It is not
tied to one world; the same Agent can play Wordle and then work support tickets, so you
test the Agent, not a version tailored to the test. It sees only the Task's
instructions and what its actions return.

A **Harness** is the loop that shows the model what it can see, asks it what to do,
performs the action, and repeats. Without one, an Agent uses `native`, Plural's
built-in loop. You can pick `claude-code` or `codex`, or subclass `Harness`. A Harness
needn't call a model: the [support queue tutorial](../tutorials/support-queue.md) uses
a keyword-matching one. See [Harnesses](../project/harnesses.md).

An agent that runs as its own service can be an **External Agent**, with no Harness:
the Job sends it each episode and runs its actions through the Apps. See
[Connect an External Agent](../guides/connect-external-agent.md).

Model calls go through the Plural gateway, so they need a Plural API key; an Agent
that calls no model, or its own OpenAI-compatible endpoint, needs none. See
[Agents](../project/agents.md).

## Benchmark

A **Benchmark** is the exam: a fixed, ordered set of Tasks and the rules for ranking
results. Run several Agents on it for a leaderboard of your own work, with each
Agent's cost, latency, and consistency. It ranks
on `primary_metric`: the score by default, or any metric a Verifier declares, in that
metric's direction.

Tasks listed under `heldout` are kept back for confirming a fix: diagnosis never looks
at them, and their results stay hidden until you reveal them. Benchmarks are
versioned, so an old result is never quietly compared against a different test.

See [Benchmarks](../project/benchmarks.md).

## Job

A **Job** is one run you start: "run these Agents on this Benchmark", with how many
attempts to make and how many at once. It pins the exact version of every input, so
`plural job rerun` repeats it even after you edit your files. A Job runs from your
machine, or with `--detach` from a cloud sandbox; see
[Long runs](../running/jobs.md#long-runs-detach-interrupt-and-resume).

An **evaluation** Job, what `plural run` does by default, grades the Agents and keeps
the record. A **training** Job also runs the reward hooks and captures the exact
tokens to and from the model for a training system. Plural never changes a model's
weights.

See [Jobs](../running/jobs.md).

## Trial

A **Trial** is one attempt: one Agent, one Task, one try. A Job with three Agents, ten
Tasks, and two attempts each makes sixty Trials. Each keeps every step the Agent took
(its *trajectory*), the files it produced, logs, cost, timing, the score and metrics,
and a receipt of the exact inputs it used.

When a Trial fails, the **Inspector** finds out why: it names the step where it went
wrong and the cause, and tests the cause with a **Fork**: a Trial started from a
**Checkpoint** of the original at that step, with the cause removed. See
[Trials](../running/trials.md) and [Find out why an Agent fails](../running/inspector.md).

## Projects

Everything lives in a **project**: a folder with a `project.yaml` and one subfolder
per resource, such as `environments/wordle/`, holding one manifest such as
`environment.yaml` or `task.yaml`. The folder's name is the resource's name. Manifests
refer to other resources by name, to Python code as `file.py:Object`, and to files by
paths inside the folder. Jobs and Trials have no manifest.

The `plural` command and the Python SDK load a project through the same code,
`plural.project.Workspace`. Every manifest has a version, `0.1.0` by default, and an
unknown field is an error, so a typo fails loudly. See
[YAML and serialization](../interfaces/yaml.md). Push a project to a private hosted
project to share it and its recorded runs with your team; nothing becomes public.
