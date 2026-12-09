---
route: /docs/operations/security
title: Security
order: 934
description: What Plural keeps private, where your keys live, what the Agent never sees, and how to choose isolation and data access for your evaluations.
audience: all
nav: true
nav_group: Reference
---
# Security

Your work stays private. A push saves a private revision, and nothing is
public until you publish it on pluralintel.com. The Agent sees only the Task's
instructions and the observations its actions return. Plural checks the safety
controls you ask for and records what ran. You still decide which code, model
providers, and people you trust.

## Choose the process boundary

Each Runtime draws the line in another place:

- `local` runs the Environment, Harness, and Verifiers as a trusted subprocess under
  your user account. It is not a sandbox. Use it only for code you trust.
- Docker adds container controls, but trusts the host and the Docker daemon.
- Daytona gives isolation to an external service and its SDK.
- Plural trusts a third-party `SandboxProvider` to report and enforce its capabilities.

Plural refuses to start a run when the provider can't enforce a declared control, but
can't detect every provider bug or malicious implementation. On every provider
except `local`, a Trial runs only if the App host can run as its own OS user. Each Trial
records whether it is [Verified](../project/runtimes.md#verified), from how it ran. To
test a provider in real sandboxes, run `plural runtime doctor --conformance`. For
shortcuts an Agent might take, read [Integrity](integrity.md).

**Opening a project runs its code.** Some commands load an Environment, such as
`plural env validate` and `plural run --dry-run`. Before any Runtime starts, they import
its Python files, start its MCP servers, and fetch its OpenAPI documents locally. Run `plural` only in projects whose code you trust.

## Separate information

Scores, rewards, termination flags, State, and Verifier data never enter the model's
context. A Runtime with Apps also keeps the Harness, the code under test, away from the
Verifiers:

- **The App host runs as its own OS user.** On Docker and Daytona, the process with
  the Apps and their secrets is a separate user from the Harness. Only it can read its
  files. In a training Job, it also holds the Verifiers' `reward` functions. Each Trial records this as `app_isolation`.
- **The host signs what it reports** with a per-Trial key that the Harness never gets.
  A process that pretends to be the host fails the Trial. The Harness reaches Apps only
  through actions.
- **The host's record is the one that counts.** Observations, rewards, and whether the
  episode ended come from the host's `steps.jsonl`, never from files the Harness
  writes. A step the Harness reports but the host never ran is marked unverified.
- **The episode ends when the Harness's run ends.** Plural stops the Harness's
  processes, and the host refuses more actions, so nothing can act while the Verifiers
  run. Plural doesn't retry a Harness that timed out after an action, so it can't
  roll a bad episode again.
- **Plural reads declared files as regular files** inside the Harness's folder, never
  through a symlink.
- **Each App's process sees only its own values.** An MCP server or OpenAPI hook gets
  only the credentials and secrets that its App declares. A remote MCP server may not
  redirect.
- **Verifier `check` code runs outside the Runtime**, after the Harness finishes.
- **Harness setup runs first.** A Harness's `setup` commands run as root, before any
  secret, seat token, or App file is in the Runtime. For the strongest boundary, put
  those tools in the image and leave `setup` empty.
- **Seats in a party are kept apart**, each Harness as its own OS user. The exception
  is a party that chooses `shared` seats (`seat_isolation: none`). Read
  [What each seat sees](../project/multi-agent.md#what-each-seat-sees-and-what-it-cannot).

On the `local` Runtime, the Harness and the Apps share your user account, so each
Trial records `app_isolation: none`. Use Docker or Daytona for scores you rely on. Daytona
isolation needs `sudo` and `useradd` in the image, and an Agent user that can't use
`sudo`.

Verifiers receive the full final episode, including State. Isolate untrusted Verifier
code, and don't capture secrets.

## Handle secrets

`plural auth login` keeps your credential in your OS keyring, or in a private file in
your user config directory. A push refuses files that look like credentials, such as
`.env` files and private keys. Supply every other value when the Job runs:

- **Credentials**, such as a CRM token, belong to the person who runs the Agent. Each
  person saves their own with `plural secret set --for agent` or on their Profile.
  The values are encrypted, and only that person's sign-in can use them. CI exports
  them instead. They reach only the App host.
- **App secrets** are names that the App declares. Plural reads the values from the
  Job's environment variables or the hosted project's secrets (`plural secret set`). It
  gives them only to the App host and Verifier queries. A missing value stops the run
  before it starts.
- **Runtime variables** (`RuntimeVariable`) are visible to the Harness, so keep
  credentials on Apps.
- **Harness secrets** are names that a custom Harness declares and an Agent grants. An
  undeclared name fails before Plural forwards any value.
- **Model keys** go from the Job to the Harness and judge Verifiers. You don't list
  them.

Never put secret values in YAML, Task info, State, action results, resources, logs, or
artifacts. Plural replaces the exact values of injected secrets in the logs, step
records, States, snapshots, and error messages it captures. It can't catch an
encoded or transformed secret. It doesn't redact files the Harness writes, or data your
code sends elsewhere.

## Hosted access

- `plural auth scope` selects where hosted commands go. It never changes what your
  credential can do.
- A browser login stores a 30-day API key for the account selected in the browser
  that approved it. The key is listed under **Keys**, and `plural auth logout` deletes
  it. Use a key limited to one project for CI. It reaches only that project.
- Listing a resource on the Hub and
  [publishing a Benchmark release](../architecture/benchmark-publications.md) are
  explicit actions on pluralintel.com.
- Organization admins can restrict which models members may use.

## Lock code and output

Source digests, artifact SHA-256 values, and receipts prove *what* ran. Remote
archives and OCI sources require a digest. None of these proves who made the code or
that it is safe: they aren't signatures or malware scans. Receipts are unsigned. A
local run's receipt says `self_reported`, and an imported run's says
`imported_unverified`. A result is trustworthy when its record is
[`attested`](../project/runtimes.md#verified): checked by pluralintel.com against what
Plural saw itself.

## Minimize capability

- Use a pinned image, modest compute and time limits, focused actions, and a read-only
  root where supported.
- Allow only the model endpoint and the services the Task needs. Or block the network
  with a Runtime that supports it.
- Grant optional Harness capabilities only when needed. Read
  [Harnesses](../project/harnesses.md#how-the-environment-limits-a-harness).

A hosted project's policy is one more limit, but it can't enforce a control that the
Runtime provider doesn't support. Before you process sensitive data, read
[Runtime](../project/environments.md#runtime) and
[Known limitations](../reference/limitations.md).
