---
route: /docs
title: Plural
order: 0
description: Evaluate AI Agents on your own work, score them with graders you trust, and find out why they fail.
audience: all
nav: true
nav_group: Start
---
# Plural

Plural answers a hard question: **which Agent is good at the work *you* care about, and
why does it fail when it does?**

Public leaderboards test models on someone else's problems. Your work has its own
tools, rules, and idea of what "done well" means. Plural lets you describe that work
once, run any Agent against it, and get results you can compare, repeat, and explain.

## How it works

Think of it as an exam: the hall, the questions, and the marking scheme stay the same
while different contestants sit it.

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

- **Describe the world.** Each system the Agent works with, such as a ticket queue, is
  an **App**. Its actions are the Agent's moves, and its **State** is the private truth
  the Agent never sees. An **Environment** is a set of Apps plus where they run and the
  limits on an attempt.
- **Write the assignments.** A **Task** is one piece of work in an Environment, with
  the **Verifiers** that grade it.
- **Decide what counts as good work.** A Verifier reads what actually happened,
  including the hidden State, and produces a **score**, and can declare **Metrics**
  and **gates**.
- **Build the exam.** A **Benchmark** is a fixed set of Tasks and the rules for ranking
  results.
- **Pick the contestants.** An **Agent** is a model, its instructions, and an optional
  **Harness**, the loop that drives the model. An agent that runs as its own service
  can take part as an **External Agent**.
- **Run it.** A **Job** runs Agents on a Task or a Benchmark. Each attempt is a
  **Trial**, which keeps every step, the cost, the score, and the exact inputs.
- **Find out why.** The **Inspector** reads each failed Trial, names the step where it
  went wrong and the cause, and tests the cause by **forking** the Trial from that step
  with the cause removed.

Because the world, the grader, and the contestant are separate, you can change the
model without rewriting the world, and the grading without rewriting the Agent. The
same Tasks can also collect graded data in a train Job; see
[Training and RL](running/training.md).

## Where your work lives

Everything you build lives in a **project**, a folder the `plural` command and the
Python SDK both read. A Job runs from your machine, or with `--detach` from a cloud
sandbox; each Trial runs where its Environment's Runtime says: your machine, Docker, or
a remote sandbox. Add `--record` to keep the run in a private hosted project at
[pluralintel.com](https://pluralintel.com), where your team can see it. Nothing is
public unless you publish it to the Hub.

## Reading path

1. **[Quickstart](getting-started.md)**: build a small game, score a model on it, and
   see the results in the web app, in about twenty minutes.
2. **[Core concepts](getting-started/concepts.md)**: every word above, in more detail.
3. **[Your first project](tutorials/support-queue.md)**: a support queue, run offline
   and then with a model.
4. **[Bring your own agent](guides/connect-external-agent.md)**: evaluate an agent
   that runs as its own service.
5. **Reference**: the [CLI guide](cli/evaluation.md), the
   [API reference](reference/api.md), [YAML and serialization](interfaces/yaml.md), and
   the [Glossary](reference/glossary.md).
