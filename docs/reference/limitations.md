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
  with `plural init <name> --push`.
- A Job runs from the machine that starts it, or with `plural run --detach` from a
  cloud sandbox the hosted project starts; see
  [Long runs](../running/jobs.md#long-runs-detach-interrupt-and-resume).
- `plural job record` pushes no resources unless you pass `--push-pinned`, which
  pushes the revisions the Job ran from the copies in `.plural/packages`.
- Revisions saved in the web app, or pushed before 0.15, have no source package. Tasks,
  Agents, and Benchmarks are rebuilt from their stored definition on pull;
  Environments, Verifiers, and Harnesses cannot be pulled.
- `.pluralignore` matches exact file paths only, not patterns or directories.
- Package digests verify integrity only; signatures, attestations, and publisher
  identity are unsupported.

## Execution

- Runtime providers other than `local`, `docker`, and `daytona` need a separately
  installed `SandboxProvider`, whose extension API is in alpha. See
  [Security](../operations/security.md#choose-the-process-boundary).
- Receipts are unsigned. A Trial's isolation
  [label](../project/runtimes.md#trust-labels) comes from facts the machine that ran
  the Job reports; pluralintel.com recomputes it but cannot re-observe them. Its model
  calls and Verifier results it does check, against the gateway's log and its own
  re-run, before it attests the record.
- A recorded Trial's gateway key lives at most 7 days, and a sandbox on Plural's
  Daytona account is ended after 6 hours, whatever the episode's `max_seconds`. Use
  your own Daytona key for longer episodes.
- No provider reports blocked connections yet, so `egress_denied` never fires.
- Redaction matches exact secret values in captured logs only; it misses encoded
  secrets, custom artifacts, and external logs.
- `plural trial review list` does not expose the full contracted evidence view; open
  the evidence with `plural trial show`.
- Cost limits cannot meter model calls a custom Harness makes outside Plural's gateway.
- A `Resource` descriptor does not fetch, mount, or grant access to its path or URI.
  Use `source`, `inline`, or `resolver` delivery to stage files.
- A Verifier that runs a command receives every captured artifact; isolate untrusted
  scorers with their own `VerifierRuntime`.
- A Job calls models only through OpenAI-compatible `/chat/completions` endpoints; the
  `Client` adapters for Anthropic, Google, Bedrock, and Azure native APIs are not used.
- A custom Harness reports a stop reason only when it returns one in
  `HarnessResult.metadata`.

## Checkpoints and forks

- Workspace snapshots keep file contents and the executable bit, not other modes.
  Symbolic links are restored as links, but a Verifier's `episode.workspace` leaves
  them out. Running processes are never restored; a Checkpoint taken after one warns.
- A Fork into Codex always gets a transcript; Claude Code continues a history natively.
- An Environment with no Apps still has an App host, so its Trials keep a timeline and
  workspace snapshots and can reach isolation `sandbox`; an External Agent in one has
  no App host.

## Training

Plural prepares the material for training; it does not train the model. Train mode
needs a Harness that captures TITO, stored as hashed artifacts that are not replicated
or attested. There are no training algorithms, model checkpoints, or deployment, and
`plural run` has no train mode; use a Python `Job`. See
[Training and RL](../running/training.md).

## Routing

Job results do not train or configure a router; choose candidates and a routing policy
in your application, keeping the Harness behaviour you evaluated. See
[Route after evaluation](integrations.md#route-after-evaluation).
