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

- **Project:** the folder holding everything you build: `project.yaml`, with one
  subdirectory per resource, such as `tasks/ticket-1/`.
- **App:** one system the Agent works with, such as a CRM behind an MCP server: a named
  bundle of actions and private State, written in Python or connected as an `mcp`,
  `openapi`, or `replay` App, with the names of the secrets it needs.
- **Environment:** the world the Agent works in: one or more Apps, plus the Runtime,
  resources, Harness policy, and limits they share.
- **Action:** a move an App offers, such as an MCP tool or a Python method marked
  `@action`. Only a name two Apps share is prefixed with the App's, such as
  `crm__search`.
- **Observation:** what an action returns, and the only part of a step the model sees:
  text, and any images and files beside it, which traces keep by hash.
- **State:** an App's full truth, including fields the Agent must not see, such as the
  correct answer. A Verifier reads its snapshots.
- **Control level:** how far Plural can trust an App to start each attempt fresh:
  `owned`, `sandboxed`, `live`, or `replayed`. A Benchmark refuses a `live` App that can
  change state, and training refuses every `live` App.
- **Runtime:** where the Environment runs, such as a container or your own computer,
  with its dependencies, connectivity, and limits. `local` is a trusted subprocess, not
  a sandbox.
- **SandboxProvider:** the plug-in that starts, controls, and stops a Runtime.
- **Model provider:** a company or server that answers model requests.
- **Resource:** a file an Environment or Task starts with, such as a policy document;
  an input, never an output.
- **Task:** one assignment: instructions and public information pinned to one
  Environment, graded by its own Verifiers and its Benchmark's.
- **Verifier:** a grader: a `type` (`code`, `judge`, or `human`) and a list of checks.
  A Benchmark's `verifiers:` grade all its Tasks; a Task lists only its extras.
- **Check:** one thing a Verifier grades: `pass_fail`, a `scale` with described
  `levels`, or a `number` with a unit. See [Checks](../project/verifiers.md#checks).
- **Agent:** the contestant: instructions, model configuration, and optionally a
  Harness. With no Harness, it uses `native`, Plural's built-in tool loop.
- **External Agent:** an Agent that runs as its own service, called once per episode,
  identified by its `url` and `version` label. See
  [External Agents](../project/external-agents.md).
- **Harness:** the loop around the model that shows it what it can see, asks what to
  do, and carries out the move. `Harness` is the base class you subclass;
  `HarnessDefinition` is the flattened public schema.
- **Tool kit:** tools Plural ships for a built-in Harness to carry, such as
  `pdf_viewer`, named in `toolkits`. Claude Code and Codex get them over MCP.
- **Grid:** one Agent per model and Harness, from `plural run` with several `--model`
  and `--harness` flags; `plural job report` pairs each row and column.
- **Harness grant:** the capabilities a Harness keeps in an Environment after its policy
  is applied.
- **Benchmark:** the exam: a versioned collection of Tasks for comparing Agents, ranked
  on the Verifier score or its `primary_metric`.

## Runs and their records

- **Job:** one run you start, such as two Agents on one Benchmark, with its mode,
  attempts, and scheduling. Every `plural run` creates a new Job.
- **Trial:** one Agent × one Task × one planned attempt.
- **Execution:** one actual go at a Trial; a retry is another execution.
- **Rerun:** a new Job on the exact inputs of an earlier Job or Trial, even if you have
  since edited your files.
- **Trajectory:** the step-by-step story of an attempt: messages, actions,
  observations, and related events.
- **Trace:** a record from a tracing or observability tool. Not every trajectory is a
  Trace.
- **Artifact:** an output file an attempt produced and Plural kept, identified by path
  and content hash.
- **Receipt:** the Trial's record of what ran: identities, Runtime, timing, and
  integrity information.
- **Review:** a person's values for a pending human Verifier's checks.
- **Verified:** what every Trial and Job shows, or **Not verified** with the reason
  and the fix. Underneath are three facts computed from how the Trial ran. Isolation
  (`sandbox`, `os_user`, `external`, `none`) comes from the provider, its conformance,
  the App host's OS user, and network enforcement; an External Agent's is `external`.
  Model calls (`plural_gateway`, `direct`) say whether they went through Plural's
  gateway. Record (`attested`, `unattested`, `unreported`) says whether pluralintel.com
  registered the Trial up front, matched its calls against the gateway's log, and
  re-ran its code Verifiers. Verified is `sandbox`, `os_user` or `external`,
  `plural_gateway`, and `attested`; a published result needs `sandbox`. See
  [Runtimes](../project/runtimes.md#verified).
- **Conformance:** probes in real sandboxes, cached per provider version, that check a
  provider keeps the promises isolation `sandbox` depends on. See
  [Runtimes](../project/runtimes.md#conformance).
- **Integrity finding:** a sign a Trial may have won by a shortcut, with a code, a
  severity, and the steps it points to. It changes a score only under a Benchmark's
  `scoring.integrity` rule. See
  [Integrity](../operations/integrity.md).
- **Reference policy:** a `reference:` function that solves a Task the way a careful
  person would, run by `plural task validate` to prove the Task can be solved. It never
  reaches the Agent.
- **Canary:** a random ID a Benchmark keeps beside its graders and out of every
  Agent-visible file. Output containing it is flagged `canary_seen`.
- **Verdict:** whether one result is really better than another: `better`, `worse`,
  `within_noise`, or `not_enough_data`, from a paired bootstrap over the Tasks both
  share.
- **Stop reason:** how an episode ended, one of `plural.STOP_REASONS`, such as
  `environment_terminated`, `agent_finished`, or `max_turns`.

## Scores, rewards, and training

- **Score:** the grade Plural computes for the finished work, `Trial.score`: the mean of
  the applicable pass/fail and scale checks of all the Task's Verifiers, from 0 to 1. A
  Benchmark ranks on it by default. The score is optional: a Task whose Verifiers declare
  only `number` checks has **no score** by design, and its Benchmark ranks on one of
  those numbers. A score is never 1 by default.
- **Not judged:** a Trial of a Task that has a score, none of whose pass/fail or scale
  checks applied. Its score is `None`, and means and rates leave it out.
- **Reward:** credit for one step, model call, or span of a trajectory, used to train
  models. Rewards exist only in training Jobs and never count toward the score or reach
  the Agent. `Trial.step_reward_total` totals a training episode's per-step rewards.
- **Step reward:** what a Verifier's `reward` function returns after each action,
  recorded with source `step`.
- **Hindsight credit:** what a Verifier's `hindsight` function returns once a training
  Trial is over, recorded with source `hindsight`.
- **Reward ledger:** `rewards.jsonl` in a training Trial: one record per reward, with
  its source, Verifier, version, target, and value.
- **TITO:** "tokens in, tokens out": the exact tokens sent to and received from the
  model, with aligned provenance, kept for training.

## Evaluating and improving an Agent

How Plural measures an Agent and finds out why it fails. Score and reward keep the
meanings above.

- **Metric:** a named measurement on a Trial: each of its Verifiers' checks, and the
  built-in `cost_usd`, `latency_seconds`, `turns`, `total_tokens`, and `succeeded`.
  `None` means not applicable. A metric is never a reward. See
  [Checks](../project/verifiers.md#checks).
- **Gate:** a check with `gate: true`. A `pass_fail` gate passes when true; a scale or
  number when its value meets its `target`, such as `">= 150"`.
- **Pass:** pass and fail come only from gates. A Trial passes when every gate that
  applies passes (`TrialResult.passed`). With none applicable it is **measured**, not
  passed or failed, and `passed` is `None`.
- **Success rate, pass rate:** the success rate is the share of judged Trials whose
  score reached the Benchmark's success threshold; a Task with no score has none. The
  pass rate is the share of Trials with an applicable gate that passed every one.
- **Calibrated:** a judge that agreed with a person on 80% of at least 20 Trials the
  person graded with its own checks (`calibration:` changes the bar). Until then it is
  **uncalibrated**, and reports mark its results. Calibration belongs to one revision
  of the judge. See [Calibrate a judge](../project/verifiers.md#calibrate-a-judge).
- **Running metric:** a `number` check with `over_time`, which a code Verifier's
  `measure` hook fills after each step, such as cash on hand, reduced to one value per
  Trial. It is never scored.
- **Held-out set:** the Tasks under a Benchmark's `heldout:`, kept back to confirm an
  improvement; diagnosis never looks at them. Each run against them, and each reveal,
  is a counted **peek**.
- **Checkpoint:** everything needed to restart a Trial exactly as it stood after step
  *k*: each App's State and random-number state, the workspace, the step counters, the
  clock, and the Agent's context. See [Checkpoints and forks](../running/forks.md).
- **Fork:** a Trial started from another Trial's Checkpoint, by another Agent or, as a
  **control**, by the original one.
- **History:** how a Fork's Agent learns what came before: `native` (as its own
  conversation), `transcript` (as text in its first message), or `none`.
- **Forkable:** an Environment whose Apps can all be restored from a Checkpoint. A
  `live` App never can.
- **Harness tool:** a tool a Harness brings itself, such as a shell, as opposed to an
  Environment's actions. Each call is a step in the same timeline.
- **Change:** one thing a Fork alters at the fork point other than the Agent, such as
  an observation, a message, or the next action, registered with `@change("name")`. A
  Fork with a change is **diagnostic**: it explains a cause and is never shipped.
- **Inspector:** Plural's agent for finding out why an Agent fails, with read-only
  evidence tools over a Job and Forks as experiments (`plural job inspect`). See
  [Find out why an Agent fails](../running/inspector.md).
- **Finding:** the Inspector's conclusion about one failed Trial: the critical step, a
  cause dimension (model, context, tools, instructions, Harness, environment, grader,
  task, integrity, or one a project adds), the cause, the evidence, the Forks that
  tested it, and a status (`confirmed`, `inferred`, `refuted`, `inconclusive`). A
  `grader` cause is Verifier code misjudging against a right answer key; a `task` cause
  is a wrong answer key, or a request missing what the key needs.
- **Signal:** a check, registered with `@signal("name")`, that points the Inspector at
  something wrong in a failed Trial.
- **Clock:** an Environment's simulated time, shared by its Apps; an episode ends at
  its `horizon`. See [Simulated time](../project/environments.md#simulated-time).
- **Interrupted:** a Trial whose runner stopped before it finished; with
  `checkpoint_every`, `plural trial resume` continues it as the same Trial.
- **Context policy:** the Agent's `context` (`window`, `summarize`, or `none`): how its
  Harness keeps a long episode within the model's context.
- **Persona:** a simulated person, such as a supplier: a `plural.sim.Persona` an App
  asks for answers, billed as the Environment's cost, never the Agent's.
- **Party, seat, opponent:** the Agents sharing one episode, their places in it, and
  the unranked ones a Benchmark keeps fixed (`opponents`). A Task's `party_size` pins
  its size. See [Several agents](../project/multi-agent.md).

## Versions and sharing

- **Push:** saving a resource to your hosted project as a private revision.
- **Revision:** one immutable snapshot of a resource, numbered `#1`, `#2`, … and
  identified by its content hash.
- **Content hash:** a SHA-256 over a resource's canonical JSON, leaving out labels such
  as name and version, with dependencies included by their own hashes. See
  [Revision identity](../architecture/revision-identity.md).
- **Version:** a release label, such as `1.0.0`, that names one revision forever and
  never affects its hash. Publishing a Benchmark requires one.
- **Lineage:** where a revision came from: `edited_from`, `forked_from`, and
  `derived_from` links.
- **Scope:** the account or hosted project hosted commands go to. It never changes what
  your credential may do.
- **Publication:** the explicit action, in the web app, that makes a Benchmark release
  and chosen results public.
- **Leaderboard:** the ranking of Agents on a Benchmark under a stated aggregation rule.

## Design notes

How some of these terms are implemented, for contributors and reviewers:
[the evaluation contract](../architecture/evaluation-contract.md),
[revision identity](../architecture/revision-identity.md), and
[Benchmark publications](../architecture/benchmark-publications.md). The
[documentation style](../STYLE.md) says how these pages use every term.
