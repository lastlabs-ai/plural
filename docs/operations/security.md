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

Your work stays private: a push saves a private revision, and nothing becomes public
unless you publish it in the web app. The Agent sees only the Task's instructions and
the observations its actions return. Plural checks the safety controls you ask for and
records what ran; you still decide which code, model providers, and people you trust.

## Choose the process boundary

A Runtime is where the Environment runs, and each option draws the line in a
different place:

- `local` runs the Environment, Harness, and Verifiers as a trusted subprocess under
  your user account. It is not a sandbox; use it only for code you trust.
- Docker adds container controls but trusts the host and the Docker daemon.
- Daytona delegates isolation to an external service and its SDK.
- A third-party `SandboxProvider` is trusted to report and enforce its capabilities
  truthfully.

Plural refuses to start a run when the provider cannot enforce a declared control. It
cannot detect every provider bug or malicious implementation. On every sandbox
provider, a Trial does not run unless the App host can run as its own OS user. Each
Trial records a [trust tier](../project/runtimes.md#trust-tiers) from how it actually
ran, and `plural runtime doctor --conformance` checks in real sandboxes that a provider
keeps the promises a `verified` result depends on. To find out whether an Agent could
have won by a shortcut, see [Integrity](integrity.md).

**Opening a project runs its code.** Commands that load an Environment, such as
`plural env validate` and `plural run --dry-run`, import its Python files, start its
MCP servers, and fetch its OpenAPI documents on your machine, before any Runtime is
involved. Run `plural` only in projects whose code you trust.

## Separate information

After each action the Agent sees only what the action returned. Scores, rewards,
termination flags, State, and Verifier data never enter the model's context. A Runtime
with Apps also keeps the Harness, which is the code under test, away from the grading:

- **The App host runs as its own OS user.** On Docker and Daytona the process that runs
  the Apps, their secrets, and, in a training Job, the Verifiers' `reward` functions
  runs as a separate user from the Harness. Its files live in a folder only that user
  can read, and Plural deletes them from the shared workspace once it starts. Each
  Trial records this as `app_isolation`.
- **The host signs what it reports.** The Harness reaches the Apps only by calling
  actions. Starting the host, collecting its records, and ending it are signed with a
  per-Trial key the Harness never gets, so a process pretending to be the host fails
  the Trial.
- **The host's record is the one that counts.** Observations, rewards, and whether the
  episode ended come from the host's `steps.jsonl`, never from files the Harness
  writes. A step the Harness reports that the host never ran is marked unverified, and
  nothing falls back to an `observation.json`, `state.json`, or `view.json` the Harness
  wrote.
- **The episode ends when the Harness's run does.** Plural kills every process the
  Harness's users still run and the host refuses further actions, so nothing can act
  while the Verifiers run. A Harness that timed out after an action is not retried, so
  it cannot re-roll a bad episode.
- **Declared files are read as regular files only**, inside the Harness's folder:
  never a symlink or a path into the host's folder.
- **Each App's process sees only its own values.** An MCP server or OpenAPI hook gets
  only the credentials and secrets that App declares. Remote MCP servers may not
  redirect, so a credential header never follows a redirect elsewhere.
- **Verifier `check` code never runs in the Runtime.** It runs outside, after the
  Harness has finished.
- **Harness setup runs first.** A Harness's `setup` commands run as root, before any
  secret, seat token, or App file is in the Runtime. For the strongest boundary, bake
  those tools into the image and leave `setup` empty.
- **Seats in a party are kept apart.** Each seat's Harness runs as its own OS user, in
  a folder no other seat can open, unless the party chooses `shared` seats, recorded
  as `seat_isolation: none`. See
  [What each seat sees](../project/multi-agent.md#what-each-seat-sees-and-what-it-cannot).

On the `local` Runtime the Harness and the Apps share your user account, so there is
no OS boundary and each Trial records `app_isolation: none`. Use Docker or Daytona for
scores you rely on. Daytona isolation needs `sudo` and `useradd` in the image, and an
Agent user that cannot use `sudo`; without them the Trial records
`app_isolation: none`.

Verifiers receive the full final Episode, including State. Isolate untrusted Verifier
code and avoid capturing secrets.

## Handle secrets

`plural auth login` keeps your credential in your OS keyring or a private file in your
user config directory, and a push refuses files that look like credentials, such as
`.env` files and private keys. Supply every other value when the Job runs:

- **Credentials.** An App's credentials, such as a CRM token, belong to the person
  running the Agent. Each person saves their own with `plural secret set --for agent`
  or on their Profile; values are encrypted, and only that person's sign-in can use
  them. A project API key, as in CI, cannot, so CI exports them instead. They reach
  only the App host.
- **App secrets.** An App declares the names of the secrets it needs; declarations
  never hold values. At run time Plural reads the values from the Job's environment or
  the hosted project's secrets (`plural secret set`), and gives them only to the App
  host and to Verifier queries, never to the Agent or its Harness. A missing value
  stops the run before it starts, naming the App.
- **Runtime variables.** `RuntimeVariable` declarations carry settings into the
  Runtime, where the Harness can read them, so keep credentials on Apps instead.
- **Harness secrets.** A custom Harness lists the names it reads in `secrets`, and an
  Agent grants a subset with `secrets`. Granting an undeclared name fails before any
  value is forwarded.
- **Model keys.** A Job passes model credentials to the Harness and to agent Verifiers
  itself; you do not list them.

Never put values in YAML, Task info, State, action results, resources, logs, or
artifacts. Plural replaces the exact values of injected secrets in the Harness and
Verifier logs it captures, in the App host's step record, in the States and snapshots
it stores, and in a Trial's error message. It cannot catch an encoded or transformed
secret, and it does not redact files the Harness writes or data your code sends
elsewhere.

## Hosted access

- `plural auth scope` selects where hosted commands go. It never changes what your
  credential may do.
- A browser login stores a 30-day API key for the one account, personal or an
  organization, selected in the browser that approved it. It appears under **Keys** in
  that account, and `plural auth logout` deletes it. A key limited to one project
  reaches only that project; use one for CI.
- Listing a resource on the Hub and
  [publishing a Benchmark release](../architecture/benchmark-publications.md) are
  explicit actions in the web app.
- Organization admins can restrict which models members may use, for runs, reruns,
  and gateway calls.

## Lock code and output

Source digests (required for remote archives and OCI sources), artifact SHA-256
values, and receipts detect changes. They prove *what* ran, not who made it or whether
it is safe: they are not signatures, attestations, or malware scanning. Receipts are
unsigned; a local run reports `self_reported` trust, and an imported run
`imported_unverified`.

## Minimize capability

- Use a pinned image, modest compute and time limits, focused actions, and a read-only
  root where supported.
- Allow only the model endpoint and the services the Task needs. For a fully offline
  workflow, block networking with a Runtime that supports it.
- Grant optional Harness capabilities only when the workflow needs them; see
  [Harnesses](../project/harnesses.md#how-the-environment-limits-a-harness).

A hosted project's policy is an additional ceiling. It cannot enforce a control the
Runtime provider does not support. Before processing sensitive data, read
[Runtime](../project/environments.md#runtime), [Trials](../running/trials.md), and
[Known limitations](../reference/limitations.md).
