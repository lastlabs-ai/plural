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

Every word Plural uses, with the exact rule behind it. For the bigger
picture, read [Core concepts](../getting-started/concepts.md).

## The pieces you build

- **Project:** the folder with `project.yaml` and one subdirectory per
  resource, such as `tasks/ticket-1/`.
- **App:** one system the Agent works with, such as a CRM behind an MCP server. It has
  actions, private State, and the names of the secrets it needs. You write it in
  Python, or connect an `mcp`, `openapi`, or `replay` App.
- **Environment:** the world the Agent works in: its Apps, plus the Runtime,
  resources, Harness policy, and limits they share.
- **Action:** a move an App offers, such as an MCP tool or a Python method marked
  `@action`. Only a name two Apps share gets the App's prefix, such as `crm__search`.
- **Observation:** what an action returns: text, with any images and files. It is the
  only part of a step the model sees. Traces keep its files by hash.
- **State:** an App's full truth, including fields the Agent must not see, such as the
  correct answer. A Verifier reads snapshots of the State.
- **Control level:** how far Plural can trust an App to start each attempt fresh:
  `owned`, `sandboxed`, `live`, or `replayed`. A Benchmark refuses a `live` App whose
  actions can change State that Plural can't reset. Training refuses every `live` App.
- **Runtime:** where the Environment runs, such as a container or your computer, with
  its dependencies, connectivity, and limits. The `local` Runtime is a trusted
  subprocess, not a sandbox.
- **SandboxProvider:** the plug-in that starts, controls, and stops a Runtime.
- **Model provider:** a company or server that answers model requests.
- **Resource:** a file an Environment or Task starts with, such as a policy
  document. It is an input, never an output.
- **Task:** one assignment: instructions and public information pinned to one
  Environment, scored by its own Verifiers and its Benchmark's.
- **Verifier:** what decides what counts as good work: a `type` (`code`, `judge`, or
  `human`) and its checks. A Benchmark's `verifiers:` apply to all its Tasks. A
  Task lists only its extra Verifiers.
- **Check:** one thing a Verifier measures: `pass_fail`, a `scale` with described
  `levels`, or a `number` with a unit. Read
  [Verifiers](../project/verifiers.md#checks).
- **Agent:** the contestant: instructions, a model configuration, and an optional
  Harness. With no Harness, it uses `native`, Plural's built-in tool loop.
- **Volume:** an Agent's persistent `/memory` folder, saved as versions with diffs.
  An Agent with `volume: true` has one. Read
  [Live Benchmarks](../project/live-benchmarks.md#give-an-agent-a-volume).
- **External Agent:** an Agent that runs as its own service, called once per episode
  and identified by its `url` and `version` label. Read
  [External Agents](../project/external-agents.md).
- **Harness:** the loop that shows the model what it can see, asks what to do, and
  performs the action. You subclass `Harness`, and the public schema is
  `HarnessDefinition`.
- **Tool kit:** tools Plural ships for a built-in Harness, such as `pdf_viewer`,
  named in `toolkits`. Claude Code and Codex get them over MCP.
- **Grid:** one Agent per model and Harness, from several `--model` and `--harness`
  flags on `plural run`. `plural job report` pairs each row and column.
- **Harness grant:** the capabilities a Harness keeps in an Environment after its
  policy applies.
- **Benchmark:** the exam: a versioned collection of Tasks for comparing Agents. It
  ranks them on the Verifier score or on its `primary_metric`.
- **Live Benchmark:** a Benchmark with `live:` settings: a fixed roster of Agents, a
  schedule, and budgets. Read [Live Benchmarks](../project/live-benchmarks.md).

## Runs and their records

- **Job:** one run you start, such as two Agents on one Benchmark, with its mode,
  attempts, and scheduling. Every `plural run` creates a new Job.
- **Trial:** one Agent × one Task × one planned attempt.
- **Execution:** one actual attempt at a Trial; a retry is another.
- **Episode:** one run of an Agent through a Task's Environment, from `reset()` to a
  stop reason. Each step is one action and its observation. A Verifier reads the
  Agent's final answer as `episode.answer`, and the Task's answer key as
  `episode.expected`.
- **Rerun:** a new Job on the exact inputs of an earlier Job or Trial, even after
  edits.
- **Trajectory:** the step-by-step record of an attempt: messages, actions,
  observations, and other events.
- **Trace:** a record from a tracing or observability tool. Not every trajectory is a
  trace.
- **Artifact:** an output file an attempt produced and Plural kept, identified
  by path and content hash.
- **Receipt:** the Trial's record of what ran: identities, Runtime, timing, and
  integrity information.
- **Review:** a person's values for a pending human Verifier's checks.
- **Verified:** what every Trial and Job shows, or **Not verified** with the reason and
  the fix. Three facts decide it. Isolation (`sandbox`, `os_user`, `external`, `none`)
  says if the Agent could reach the answer key, State, or Verifiers. Model calls
  (`plural_gateway`, `direct`) say if calls went through Plural's gateway. Record is
  `attested` when pluralintel.com registered the Trial, matched its calls to the
  gateway's log, and scored its code Verifiers again. Otherwise it is `unattested`, or
  `unreported` for a planned Trial that never reported. Verified is `sandbox`,
  `os_user`, or `external`, plus `plural_gateway` and `attested`. Publishing needs `sandbox`.
  Read [Runtimes](../project/runtimes.md#verified).
- **Verified (open network):** Verified for a Trial on an open network with a deny
  list. It also needs `model_providers` denied and enforced, no provider key given to
  the Agent, and the open-network conformance probes passed. Read
  [Runtimes](../project/runtimes.md#verified-with-an-open-network).
- **Deny list:** the hosts an Agent's user can't reach on an open network
  (`network: {mode: open, deny: [...]}`). `model_providers` names every model provider
  host. A hostname deny list is best effort.
- **Conformance:** probes in real sandboxes, cached per provider version, that test
  the provider promises that isolation `sandbox` depends on.
- **Integrity flag:** a sign a Trial may have won by a shortcut, with a code, a
  severity, and the steps it points to. It changes a score only under a Benchmark's
  `scoring.integrity` rule. Read [Integrity](../operations/integrity.md).
- **Reference policy:** a `reference:` function that solves a Task as a careful person
  would. `plural task validate` runs it to prove the Task can be
  solved. It never reaches the Agent.
- **Canary:** a random ID a Benchmark keeps beside its Verifiers and out of every file
  the Agent can see. Output that contains it is flagged `canary_seen`.
- **Verdict:** whether one result is better than another: `better`, `worse`,
  `within_noise`, or `not_enough_data`. It comes from a paired bootstrap over the Tasks
  both results share.
- **Stop reason:** how an episode ended, one of `plural.verifiers.STOP_REASONS`, such as
  `environment_terminated`, `agent_finished`, or `max_turns`. `budget_exhausted` means
  the Agent's model budget ran out, an infrastructure stop.

## Scores, rewards, and training

- **Score:** `Trial.score`, the mean of the applicable pass/fail and scale checks of
  all the Task's Verifiers, from 0 to 1. A Benchmark ranks on it by default. A Task
  whose Verifiers have only `number` checks has **no score**, and its Benchmark ranks
  on one of those numbers. A score is never 1 by default.
- **Not judged:** a Trial of a Task with a score, where no pass/fail or scale check
  applied. Its score is `None`, and means and rates leave it out.
- **Reward:** credit for one step, model call, or span of a trajectory, used to train
  models. Rewards exist only in training Jobs, and never count toward the score or
  reach the Agent. `Trial.step_reward_total` totals a training episode's
  per-step rewards.
- **Step reward:** what a Verifier's `reward` function returns after each action,
  recorded with source `step`.
- **Hindsight credit:** what a Verifier's `hindsight` function returns after a training
  Trial, recorded with source `hindsight`.
- **Reward ledger:** `rewards.jsonl` in a training Trial: one record per reward, with
  its source, Verifier, version, target, and value.
- **TITO:** "tokens in, tokens out": the exact tokens sent to and received from the
  model, with aligned provenance, kept for training.

## Evaluating and improving an Agent

How Plural measures an Agent and finds out why it fails. Score and reward keep
[their meanings](#scores-rewards-and-training).

- **Metric:** a named measurement on a Trial: each of its Verifiers' checks, and the
  built-in `cost_usd`, `latency_seconds`, `turns`, `total_tokens`, and `succeeded`.
  `None` means not applicable. A metric is never a reward.
- **Gate:** a check with `gate: true`. A `pass_fail` gate passes when true, and a
  scale or number gate when its value meets its `target`, such as `">= 150"`.
- **Pass:** pass and fail come only from gates. A Trial passes when every gate that
  applies passes (`TrialResult.passed`). With none applicable, the Trial
  neither passes nor fails, and `passed` is `None`.
- **Success rate, pass rate:** the success rate is the share of scored Trials whose
  score reached the Benchmark's success threshold. A Task with no score has none. The pass
  rate is the share of Trials with an applicable gate that passed every one.
- **Calibrated:** a judge that agreed with a person on 80% of at least 20 Trials the
  person scored with its checks. `calibration:` changes the bar. Until then
  the judge is **uncalibrated**, and reports mark its results. Calibration belongs to
  one revision of the judge. Read
  [Calibrate a judge](../project/verifiers.md#calibrate-a-judge).
- **Running metric:** a `number` check with `over_time`, such as cash on hand. A code
  Verifier's `measure` hook fills it after each step. It becomes one value per Trial and
  is never scored.
- **Held-out set:** the Tasks under a Benchmark's `heldout:`, kept back to confirm an
  improvement and never used in diagnosis. Each run against them, and each reveal, is
  a counted **peek**.
- **Checkpoint:** everything needed to restart a Trial exactly as it stood after step
  *k*. It holds each App's State and random-number generators, the workspace, the step
  counters, the clock, and the Agent's context. Read
  [how to fork](../running/forks.md).
- **Fork:** a Trial started from another Trial's checkpoint by another Agent. A fork by
  the original Agent is a **control**.
- **History:** how a fork's Agent learns what came before: `native` (as its own
  conversation), `transcript` (as text in its first message), or `none`.
- **Forkable:** an Environment whose Apps can all be restored from a checkpoint, which
  a `live` App never can.
- **Harness tool:** a tool a Harness brings itself, such as a shell, not an
  Environment's action. Each call is a step in the same timeline.
- **Change:** what a fork alters at the fork point besides the Agent, such as an
  observation, a message, or the next action. Register it with
  `@change("name")`. A fork with a change is **diagnostic**: it explains a cause and
  is never shipped.
- **Inspector:** Plural's Agent that finds out why an Agent fails
  (`plural job inspect`), with read-only evidence tools over a Job and forks as
  experiments. Read [Find out why an Agent fails](../running/inspector.md).
- **Finding:** the Inspector's conclusion about one failed Trial: the critical step, a
  cause dimension, the cause, the evidence, and the forks that tested it. Its status is
  `confirmed`, `inferred`, `refuted`, or `inconclusive`. Dimensions are `model`,
  `context`, `tools`, `instructions`, `harness`, `environment`, `grader`, `task`,
  `integrity`, or one a project adds. A `grader` cause is wrong Verifier code with a
  correct answer key. A `task` cause is a wrong answer key, or a request that
  lacks what the key needs.
- **Signal:** a check, registered with `@signal("name")`, that points the Inspector at
  a problem.
- **Clock:** an Environment's simulated time, shared by its Apps. An episode ends at
  the `horizon`. Read [Simulated time](../project/environments.md#simulated-time).
- **Interrupted:** a Trial whose runner stopped early. With
  `checkpoint_every`, `plural trial resume` continues it as the same Trial.
- **Context policy:** the Agent's `context` (`window`, `summarize`, or `none`): how its
  Harness keeps a long episode within the model's context.
- **Persona:** a simulated person, such as a supplier: a `plural.sim.Persona` that an
  App asks for answers. Its cost is the Environment's, never the Agent's.
- **Party, seat, opponent:** the Agents in one episode, their places in it, and the
  unranked ones a Benchmark keeps fixed (`opponents`). A Task's
  `party_size` pins its size. Read [Several Agents](../project/multi-agent.md).

## Versions and sharing

- **Push:** saving a resource to your hosted project as a private revision.
- **Revision:** one immutable snapshot of a resource, numbered `#1`, `#2`, and so on,
  and identified by its content hash.
- **Content hash:** a SHA-256 over a resource's canonical JSON, without labels such as
  name and version, with dependencies by their own hashes.
- **Version:** a release label, such as `1.0.0`, that names one revision forever and
  never changes its hash. Publishing a Benchmark requires one.
- **Lineage:** where a revision came from: `edited_from`, `forked_from`, and
  `derived_from` links.
- **Scope:** the account or hosted project hosted commands go to. It never
  changes what your credential can do.
- **Publication:** the explicit action on pluralintel.com that makes a Benchmark
  release and chosen results public.
- **Leaderboard:** the ranking of Agents on a Benchmark under a stated aggregation
  rule.

## Design notes

For how these terms are implemented, read
[the evaluation contract](../architecture/evaluation-contract.md),
[revision identity](../architecture/revision-identity.md), and
[Benchmark publications](../architecture/benchmark-publications.md). The
[documentation style](../STYLE.md) says how pages use each term.
