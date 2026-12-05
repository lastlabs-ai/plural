---
route: /docs/reference/glossary
title: Glossary
order: 220
description: Short definitions for every word Plural uses, from the pieces you build to the records a run produces.
audience: all
nav: true
nav_group: Reference
---

# Glossary

Every word Plural uses, with the exact rule behind it. For the bigger picture, read
[Core concepts](../getting-started/concepts.md).

## The pieces you build

- **Project:** the folder that holds everything you build: a directory containing
  `project.yaml`, with one subdirectory per resource, such as `tasks/ticket-1/`.
- **App:** one system the Agent works with, such as a CRM behind an MCP server or an
  HTTP API. A named bundle of actions and private State, written in Python or connected
  as an `mcp`, `openapi`, or `replay` App, with the names of the secrets it needs.
- **Environment:** the world the Agent works in, such as a support desk: one or more
  Apps, plus the Runtime, resources, Harness policy, and limits they share.
- **Action:** a move an App offers, such as an MCP server's tool or a Python method
  marked `@action`. The Agent sees it under its own name; only a name two Apps share is
  prefixed with the App's, such as `crm__search`.
- **Observation:** what an action returns, and the only part of a step the model sees.
- **State:** an App's full truth, including fields the Agent must not see, such as the
  correct answer. A Verifier reads its snapshots.
- **Control level:** how far Plural can trust an App to start each attempt fresh:
  `owned`, `sandboxed`, `live`, or `replayed`, derived from the App's kind and settings.
  A Benchmark refuses a `live` App that can change state, and training refuses every
  `live` App.
- **Runtime:** where the Environment runs, such as a sealed container or your own
  computer, with its dependencies, connectivity, and limits. `local` is a trusted
  subprocess, not a sandbox.
- **SandboxProvider:** the plug-in that starts, controls, and stops a Runtime.
- **Model provider:** a company or server that answers model requests.
- **Resource:** a file an Environment or Task starts with, such as a policy document.
  It is an input, never something a run produces.
- **Task:** one assignment: instructions and public information pinned to one
  Environment and one or more Verifiers.
- **Verifier:** the grader attached to a Task that decides what counts as good work. It
  can be code (deterministic), an AI judge (agent), or a person (human).
- **Evidence contract:** what a Verifier needs to see: the artifacts and observation or
  State fields it asks for.
- **Agent:** the contestant: instructions, model configuration, and optionally a
  Harness. With no Harness, an Agent uses `native`, Plural's built-in tool loop.
- **External Agent:** an Agent that runs as its own service and is called once per
  episode. Its identity is its `url` and `version` label. See
  [External Agents](../project/external-agents.md).
- **Harness:** the loop around the model that shows it what it can see, asks what to
  do, and carries out the move. `Harness` is the base class you subclass;
  `HarnessDefinition` is the flattened public schema for a packaged Harness.
- **Harness grant:** the capabilities one Harness keeps in one Environment after the
  Environment's policy is applied.
- **Benchmark:** the exam: a versioned collection of Tasks used to compare Agents. It
  ranks on the Verifier score, or on its `primary_metric`.

## Runs and their records

- **Job:** one run you start, such as "run these two Agents on this Benchmark", with its
  Agents, mode, attempts, and scheduling. Every `plural run` creates a new Job.
- **Trial:** one Agent × one Task × one planned attempt.
- **Execution:** one actual go at a Trial. A retry after a failure is another execution
  of the same Trial.
- **Rerun:** a new Job that runs the exact inputs of an earlier Job or Trial, even if
  you have edited your files since, linked by `rerun_of_job_id` or `rerun_of_trial_id`.
- **Trajectory:** the step-by-step story of an attempt: normalized messages, actions,
  observations, and related events.
- **Trace:** a record from a tracing or observability tool. Not every trajectory is a
  Trace.
- **Artifact:** an output file an attempt produced and Plural kept, identified by path
  and content hash.
- **Receipt:** the Trial's proof of what ran: recorded identities, Runtime, timing, and
  integrity information.
- **Review:** a person's score for a pending human Verifier.
- **Trust tier:** `verified`, `standard`, or `unverified`, computed for every Trial
  from how it ran: isolation, network enforcement, a pinned image, provider
  conformance, and a signed host report.
- **Conformance:** probes run in real sandboxes, cached per provider version, that check
  a provider keeps the promises a `verified` result depends on. See
  [Runtimes](../project/runtimes.md#conformance).
- **Integrity finding:** a sign that a Trial may have won by a shortcut, such as reading
  a grader file: a code with a severity (`info`, `warning`, or `critical`) and the steps
  it points to. It never changes a score unless a Benchmark's `scoring.integrity` rule
  says so. See [Integrity](../operations/integrity.md).
- **Reference policy:** a `reference:` function on a Task or its Environment that
  solves the Task the way a careful person would, run by `plural task validate` to prove
  the Task can be solved. It never reaches the Agent.
- **Canary:** a random ID a Benchmark keeps beside its graders and out of every
  Agent-visible file. An Agent whose output contains it read a grader or was trained on
  the Benchmark, and is flagged `canary_seen`.
- **Verdict:** whether one result is really better than another: `better`, `worse`,
  `within_noise`, or `not_enough_data`, from a paired bootstrap of the difference over
  the Tasks both results share.
- **Stop reason:** how one episode ended, one of `plural.STOP_REASONS`, such as
  `environment_terminated`, `agent_finished`, or `max_turns`.

## Scores, rewards, and training

- **Score:** the grade a Verifier's `check` gives the finished work, usually between 0
  and 1, aggregated onto the Trial as `Trial.score`. It is what a Benchmark ranks on by
  default.
- **Reward:** credit for one target of a trajectory (a step, a model call, or a span
  within one), used to train models. Rewards exist only in training Jobs and never
  count toward the score or reach the Agent. `Trial.step_reward_total` is a training
  episode's total of per-step rewards, and `None` in an evaluation.
- **Step reward:** what a Verifier's `reward` function returns after each action,
  recorded with source `step`.
- **Hindsight credit:** what a Verifier's `hindsight` function returns once a training
  Trial is over, recorded with source `hindsight`. It runs after `check`, and on stored
  training Trials with `plural verifier apply`.
- **Reward ledger:** `rewards.jsonl` in a training Trial's artifacts, one record per
  reward, with its source, Verifier, version, target, and value.
- **TITO:** "tokens in, tokens out": the exact tokens sent to and received from the
  model, with aligned provenance, kept for training.

## Evaluating and improving an Agent

These words name how Plural measures an Agent and finds out why it fails. Score and
reward keep the meanings above.

- **Metric:** a named measurement a Verifier declares, such as "price correct" or
  "margin in dollars", with a kind (`binary`, `score`, `number`, `rating`, or
  `running`), a direction, and an optional unit. A Verifier's `check` produces values at
  the end of the episode; `None` means it does not apply. A metric is never a reward.
  See [Declare metrics](../project/verifiers.md#declare-metrics).
- **Gate:** a metric with `gate: true` that an attempt must pass to count as done. A
  `binary` gate passes at 1; any other kind passes when its value meets its `target`,
  such as `">= 150"`.
- **Pass:** a Trial passes when every gate that applies to it passes
  (`TrialResult.passed`). With no gate that applies, it is **not judged** and `passed`
  is `None`.
- **Success rate, pass rate:** two different shares. The success rate is the share of
  Trials whose score reached the Benchmark's success threshold; the pass rate is the
  share of judged Trials that passed every gate.
- **Running metric:** a metric of kind `running`, produced by a Verifier's `measure`
  hook after each step, such as the cash in a simulated business, and reduced to one
  value by its aggregate, such as the final or lowest value.
- **Held-out set:** the Tasks under a Benchmark's `heldout:`, kept back to confirm an
  improvement on work the Agent was never tuned on. Diagnosis never looks at them, and a
  Task any Trial has run can't be newly held out. Each run against them, and each reveal
  of their results, is a **peek**, and is counted.
- **Checkpoint:** everything needed to restart a Trial exactly as it stood after step
  *k*: each App's State and random-number state, the workspace, the step counters, the
  Environment's clock, and the Agent's context. Save one by name with
  `plural trial checkpoint`. See [Checkpoints and forks](../running/forks.md).
- **Fork:** a Trial started from another Trial's Checkpoint, by another Agent or, as a
  **control**, by the original one. Run with `plural trial fork`.
- **History:** how a Fork's Agent learns what happened before the fork point: `native`
  (as its own conversation, when it has every tool the history used), `transcript` (as
  text in its first message), or `none`. Each Fork Trial records which.
- **Forkable:** an Environment whose Apps can all be restored from a Checkpoint. A
  `live` App never can.
- **Harness tool:** a tool a Harness brings itself, such as a shell or a file editor,
  as opposed to an Environment's actions. Each call is a step in the same timeline.
- **Change:** one thing a Fork alters at the fork point other than the Agent, such as
  an observation, a message, or the next action, registered with `@change("name")`. A
  Fork with a change is **diagnostic**: it explains a cause and is never shipped.
- **Inspector:** Plural's agent for finding out why an Agent fails: an Agent built on
  Plural, with read-only evidence tools over a Job, that runs Forks as experiments. Run
  with `plural job inspect` and `plural trial ask`. See
  [Find out why an Agent fails](../running/inspector.md).
- **Finding:** the Inspector's conclusion about one failed Trial: the critical step, a
  cause dimension (model, context, tools, instructions, Harness, environment, grader,
  task, integrity, or one a project adds), the cause, the evidence, the Forks that
  tested it, and a status (`confirmed`, `inferred`, `refuted`, or `inconclusive`). A
  `grader` cause is Verifier code judging wrongly against a right answer key; a `task`
  cause is a wrong answer key, or a request missing what the key needs.
  `plural agent revise` turns a confirmed one into a new Agent version.
- **Signal:** a check, registered with `@signal("name")`, that points the Inspector at
  what looks wrong in a failed Trial, such as a call to a tool that doesn't exist.
- **Clock:** an Environment's simulated time, shared by its Apps. A `wait` action moves
  it, and an episode with a `horizon` ends there with `stop_reason: horizon_reached`.
  See [Simulated time](../project/environments.md#simulated-time).
- **Interrupted:** a Trial whose runner stopped before it finished. With
  `checkpoint_every`, `plural trial resume` continues it from its latest run checkpoint
  as the same Trial, not a Fork.
- **Context policy:** the Agent's `context` (`window`, `summarize`, or `none`): how its
  Harness keeps a long episode within the model's context.
- **Persona:** a simulated person, such as a supplier: a `plural.sim.Persona` an App
  asks for answers, replayed in Forks and billed as the Environment's cost, never the
  Agent's.
- **Party, seat, opponent:** the Agents that share one episode, their places in it, and
  the ones a Benchmark keeps fixed. An Environment declares its `party`; a Task's
  `party_size` pins its size and `competitive` marks the seats as rivals; a Benchmark's
  `opponents` fill the other seats and are never ranked, and `seatings: rotate` plays
  each ranked Agent from every seat. See [Several agents](../project/multi-agent.md).

## Versions and sharing

- **Push:** saving a resource to your hosted project as a private revision.
- **Revision:** one immutable snapshot of a resource, numbered `#1`, `#2`, `#3` per
  resource and identified by its content hash.
- **Content hash:** a SHA-256 over the canonical JSON of a definition, leaving out
  labels such as name and version, with dependencies included by their own hashes. See
  [Revision identity](../architecture/revision-identity.md).
- **Version:** a release label, such as `1.0.0`, that names one revision forever and
  never affects its content hash. Publishing a Benchmark requires one.
- **Lineage:** where a revision came from: typed `edited_from`, `forked_from`, and
  `derived_from` links recorded by the hosted project.
- **Scope:** the account or hosted project that hosted commands go to. It never changes
  what your credential may do.
- **Publication:** the explicit action, in the web app, that makes a Benchmark release
  and chosen results public.
- **Leaderboard:** the ranking of Agents on a Benchmark under a stated aggregation rule.

## Design notes

How some of these terms are implemented, for contributors and reviewers:
[the evaluation contract](../architecture/evaluation-contract.md),
[revision identity](../architecture/revision-identity.md), and
[Benchmark publications](../architecture/benchmark-publications.md).
