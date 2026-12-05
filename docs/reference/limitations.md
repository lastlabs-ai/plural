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

What Plural does not do yet, or does only with extra setup.

## Projects and hosting

- Hosted commands (`push`, `pull`, `run --record`, and hosted `show`, `list`, `job`,
  `trial`, and `review` commands) need `plural auth login` and a project registered
  with `plural init <name> --push`. Local commands need neither.
- A Job runs from the machine that starts it, or with `plural run --detach` from a
  cloud sandbox the hosted project starts; see
  [Long runs](../running/jobs.md#long-runs-detach-interrupt-and-resume). Otherwise
  cloud sandboxes come from an Environment's Runtime.
- `plural job record` pushes no resources unless you pass `--push-pinned`, which
  pushes the revisions the Job ran from the copies kept in `.plural/packages`.
- Revisions saved in the web app, or pushed before 0.15, have no source package. Tasks,
  Agents, and Benchmarks are rebuilt from their stored definition on pull;
  Environments, Verifiers, and Harnesses cannot be pulled.
- `.pluralignore` matches exact file paths only, not patterns or directories.
- Package digests verify integrity only. Signatures, attestations, publisher identity,
  transparency logs, and keyless verification are unsupported.

## Execution

- Runtime providers other than `local`, `docker`, and `daytona` need a separately
  installed `SandboxProvider`; the extension API is in alpha. See
  [Security](../operations/security.md#choose-the-process-boundary).
- Receipts are unsigned. A Trial's [trust tier](../project/runtimes.md#trust-tiers)
  comes from facts the machine that ran the Job reports, including its provider's
  conformance result; pluralintel.com recomputes the tier but cannot re-observe them.
- An episode may run as long as its `max_seconds`, but a recorded Trial's gateway key
  lives at most 7 days, and a sandbox on Plural's Daytona account is ended after 6
  hours. Use your own Daytona key for longer episodes.
- The `egress_denied` integrity check exists, but no provider reports blocked
  connections yet.
- Redaction matches exact secret values in captured logs only; it misses encoded
  secrets, custom artifacts, and external logs.
- `plural trial review list` does not expose the full contracted evidence view; open
  the evidence with `plural trial show`.
- Cost limits cannot meter model calls a custom Harness makes outside Plural's gateway.
- A `Resource` descriptor does not fetch, mount, or grant access to its path or URI.
  Use `source`, `inline`, or `resolver` delivery to stage files.
- A Verifier that runs a command receives every captured artifact; isolate untrusted
  scorers with their own `VerifierRuntime`, whose Runtime and network access are
  configured apart from the Task's Environment.
- A Job makes model calls only through OpenAI-compatible `/chat/completions`
  endpoints. The `Client` adapters for Anthropic, Google, Bedrock, and Azure native
  APIs are not used by Jobs.
- A custom Harness class reports a stop reason only when it returns one in
  `HarnessResult.metadata`.

## Checkpoints and forks

- Workspace snapshots keep file contents and the executable bit, not other modes.
  Symbolic links are restored as links, but a Verifier's `episode.workspace` leaves
  them out. Running processes are never restored; a Checkpoint taken after one warns.
- Codex can't continue a history as its own session, so a Fork into Codex always gets
  a transcript. Claude Code continues one natively.
- An Environment with no Apps still has an App host on every Runtime, so its Trials
  keep a timeline and workspace snapshots and can reach `verified`. An External Agent
  in one has no App host.

## Training

Plural prepares the material for training; it does not train the model. Train mode
needs a Harness that captures TITO and stores the records as hashed artifacts, which
are not replicated or attested. Plural does not implement training algorithms,
gradient updates, model checkpoints, or deployment, and `plural run` has no train mode;
use a Python `Job`. See [Training and RL](../running/training.md).

## Routing

Job results do not train or configure a router. Choose model candidates and a routing
policy in your application, and keep the Harness behaviour you evaluated. See
[Route after evaluation](integrations.md#route-after-evaluation).
