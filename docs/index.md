---
route: /docs
title: Plural
order: 0
description: Evaluate AI Agents on your own work, score them with Verifiers you trust, and find out why they fail.
audience: all
nav: true
nav_group: Start
---
# Plural

Plural tells you **which Agent does *your* work well**. It also tells you why an Agent
fails when it does.

Public leaderboards test models on someone else's problems. Your work has its own
tools, its own rules, and its own idea of good work. With Plural, you describe that
work once. Then you run any Agent against it, and you get results that you can
compare, repeat, and explain.

## How it works

Think of an exam. The hall, the questions, and the marking scheme stay the same, while
different contestants sit it.

```mermaid
flowchart LR
  app["Apps"] --> env["Environment"]
  env --> task["Task"]
  ver["Verifiers"] --> task
  task --> bench["Benchmark"]
  agent["Agents"] --> job["Job"]
  bench --> job
  job --> trial["Trials"]
```

- **Describe the world.** An **App** is one system that the Agent works with, such as
  a ticket queue. Its actions are the Agent's moves. Its **State** is the private
  truth that the Agent never sees. An **Environment** is a set of Apps, the
  **Runtime** where they run, and the limits on each attempt.
- **Write the assignments.** A **Task** is one piece of work in an Environment. It
  lists the **Verifiers** that grade it.
- **Decide what counts as good work.** A Verifier reads what happened,
  including the hidden State. It produces a **score**, and it can declare metrics and
  gates.
- **Build the exam.** A **Benchmark** is a fixed set of Tasks and the rules for
  ranking results.
- **Pick the contestants.** An **Agent** is a model, its instructions, and an optional
  **Harness**: the loop that drives the model. If your agent runs as its own service,
  it can take part as an **External Agent**.
- **Run it.** A **Job** runs Agents on a Task or a Benchmark. Each attempt is a
  **Trial**. A Trial keeps every step, the cost, the score, and the exact inputs.
- **Find out why.** The **Inspector** reads each failed Trial. It names the step where
  the Trial went wrong, and the cause. Then it tests the cause with a fork: it restarts
  the Trial from that step with the cause removed.

The world, the Verifier, and the Agent are separate, so you can change one without
rewriting the others. For example, you can try a new model without changing a single
Task. The same Tasks can also collect graded data in a train Job. See
[Training and RL](running/training.md).

## Where your work lives

Everything you build lives in a **project**. A project is a folder that the `plural`
command and the Python SDK both read.

A Job runs from your machine. With `--detach`, it runs from a cloud sandbox instead.
Each Trial runs where its Environment's Runtime says: your machine, Docker, or a
remote sandbox.

Connect the folder to a private hosted project at
[pluralintel.com](https://pluralintel.com), and `plural run` records every run there
for your team. Nothing is public unless you publish it to the Hub.

## Reading path

1. **[Quickstart](getting-started.md)**: build a small game, score a model on it, and
   see the results in the web app. It takes about twenty minutes.
2. **[Core concepts](getting-started/concepts.md)**: every word above, in more detail.
3. **[Your first project](tutorials/support-queue.md)**: a support queue, run offline
   and then with a model.
4. **[Bring your own agent](guides/connect-external-agent.md)**: evaluate your agent
   when it runs as its own service.
5. **[How Plural works](how-plural-works.md)**: what each part does, what happens in a
   run, and how far you can trust the numbers.
6. **Reference**: the [CLI guide](cli/evaluation.md), the
   [API reference](reference/api.md), [YAML and serialization](interfaces/yaml.md), and
   the [Glossary](reference/glossary.md).
