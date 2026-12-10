---
route: /docs/reference/limitations
title: "Known limitations"
order: 250
description: "What Plural does not do yet, or does only with extra setup: hosting, execution providers, Harnesses, checkpoints, training, and routing."
audience: all
nav: true
nav_group: Reference
---
# Known limitations

What Plural doesn't do yet, or does only with extra setup.

## Projects and hosting

- Hosted commands need `plural auth login` and a project registered with
  `plural init <name> --push`. These are `push`, `pull`, `run --record`, and the hosted
  `show`, `list`, `job`, `trial`, and `review` commands.
- A Job runs from the machine that starts it, or with `plural run --detach` from a
  cloud sandbox the hosted project starts. Read
  [Long runs](../running/jobs.md#long-runs-detach-interrupt-and-resume).
- `plural job record` pushes no resources unless you pass `--push-pinned`. That option
  pushes the Job's revisions from the copies in `.plural/packages`.
- Revisions saved on pluralintel.com, or pushed before 0.15, have no source package. A
  pull rebuilds Tasks, Agents, and Benchmarks from their stored definition. You can't
  pull Environments, Verifiers, and Harnesses.
- `.pluralignore` matches exact file paths only, not patterns or directories.
- Package digests check integrity only. Plural doesn't support signatures,
  attestations, or publisher identity.

## Execution

- Runtime providers other than `local`, `docker`, and `daytona` need a separately
  installed `SandboxProvider`, whose extension API is in alpha. Read
  [Security](../operations/security.md#choose-the-process-boundary).
- Receipts are unsigned. A Trial's [isolation](../project/runtimes.md#verified) comes
  from facts reported by the machine that ran the Job. The hosted platform computes it
  again, but can't observe those facts. Before it attests the record, it checks the
  model calls against the gateway's log, and runs the code Verifiers again.
- A recorded Trial's gateway key lives at most 7 days. A sandbox on Plural's Daytona
  account ends after 6 hours, whatever the episode's `max_seconds`. Use your own
  Daytona key for longer episodes.
- No provider reports blocked connections yet, so `egress_denied` never fires.
- Redaction matches exact secret values in captured logs only. It misses encoded
  secrets, custom artifacts, and external logs.
- `plural trial review list` doesn't show the full contracted evidence view. Open the
  evidence with `plural trial show`.
- Cost limits can't meter model calls a custom Harness makes outside Plural's
  gateway.
- A `Resource` descriptor doesn't fetch, mount, or grant access to its path or URI. To
  stage files, use `source`, `inline`, or `resolver` delivery.
- A Verifier that runs a command receives every captured artifact. Isolate untrusted
  Verifiers with their own `VerifierRuntime`.
- A Job calls models only through OpenAI-compatible `/chat/completions` endpoints. It
  doesn't use the `Client` adapters for the Anthropic, Google, Bedrock, and Azure
  native APIs.
- A custom Harness reports a stop reason only when it returns one in
  `HarnessResult.metadata`.

## Checkpoints and forks

- Workspace snapshots keep file contents and the executable bit, not other modes.
  Symbolic links come back as links, but a Verifier's `episode.workspace` leaves
  them out. Plural never restores running processes. A checkpoint taken after one
  starts warns.
- A fork into Codex always gets a transcript. Claude Code continues a history natively.
- An Environment with no Apps still has an App host. So its Trials keep a timeline and
  workspace snapshots, and can reach isolation `sandbox`. An External Agent there has no
  App host.

## Training

Plural prepares training material, but doesn't train the model. Train mode
needs a Harness that captures TITO. It is stored as hashed artifacts, which Plural
doesn't replicate or attest. There are no training algorithms, model
checkpoints, or deployment. `plural run` has no train mode, so use a Python `Job`. Read
[Training and RL](../running/training.md).

## Routing

Job results don't train or configure a router. Choose candidates and a routing policy
in your application, and keep the Harness behavior you evaluated. Read
[Route after evaluation](integrations.md#route-after-evaluation).
