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

Each Runtime draws the line in a different place:

- `local` runs the Environment, Harness, and Verifiers as a trusted subprocess under
  your user account. It is not a sandbox; use it only for code you trust.
- Docker adds container controls but trusts the host and the Docker daemon.
- Daytona delegates isolation to an external service and its SDK.
- A third-party `SandboxProvider` is trusted to report and enforce its capabilities
  truthfully.

Plural refuses to start a run when the provider cannot enforce a declared control, but
it cannot detect every provider bug or malicious implementation. On every sandbox
provider, a Trial runs only if the App host can run as its own OS user. Each Trial
records [trust labels](../project/runtimes.md#trust-labels) from how it actually ran,
and `plural runtime doctor --conformance` checks a provider in real sandboxes. For
shortcuts an Agent might take, see [Integrity](integrity.md).

**Opening a project runs its code.** Commands that load an Environment, such as
`plural env validate` and `plural run --dry-run`, import its Python files, start its
MCP servers, and fetch its OpenAPI documents on your machine, before any Runtime is
involved. Run `plural` only in projects whose code you trust.

## Separate information

Scores, rewards, termination flags, State, and Verifier data never enter the model's
context. A Runtime with Apps also keeps the Harness, the code under test, away from
the grading:

- **The App host runs as its own OS user.** On Docker and Daytona, the process that
  runs the Apps, their secrets, and, in a training Job, the Verifiers' `reward`
  functions is a separate user from the Harness, with files only it can read. Each
  Trial records this as `app_isolation`.
- **The host signs what it reports** with a per-Trial key the Harness never gets, so a
  process pretending to be the host fails the Trial. The Harness reaches the Apps only
  by calling actions.
- **The host's record is the one that counts.** Observations, rewards, and whether the
  episode ended come from the host's `steps.jsonl`, never from files the Harness
  writes. A step the Harness reports that the host never ran is marked unverified.
- **The episode ends when the Harness's run does.** Plural kills the Harness's
  processes and the host refuses further actions, so nothing can act while the
  Verifiers run. A Harness that timed out after an action is not retried, so it cannot
  re-roll a bad episode.
- **Declared files are read as regular files** inside the Harness's folder, never
  through a symlink.
- **Each App's process sees only its own values.** An MCP server or OpenAPI hook gets
  only the credentials and secrets that App declares, and a remote MCP server may not
  redirect.
- **Verifier `check` code runs outside the Runtime**, after the Harness has finished.
- **Harness setup runs first.** A Harness's `setup` commands run as root, before any
  secret, seat token, or App file is in the Runtime. For the strongest boundary, bake
  those tools into the image and leave `setup` empty.
- **Seats in a party are kept apart**, each Harness as its own OS user, unless the
  party chooses `shared` seats (`seat_isolation: none`). See
  [What each seat sees](../project/multi-agent.md#what-each-seat-sees-and-what-it-cannot).

On the `local` Runtime the Harness and the Apps share your user account, so each Trial
records `app_isolation: none`. Use Docker or Daytona for scores you rely on. Daytona
isolation needs `sudo` and `useradd` in the image, and an Agent user that cannot use
`sudo`.

Verifiers receive the full final Episode, including State. Isolate untrusted Verifier
code and avoid capturing secrets.

## Handle secrets

`plural auth login` keeps your credential in your OS keyring or a private file in your
user config directory, and a push refuses files that look like credentials, such as
`.env` files and private keys. Supply every other value when the Job runs:

- **Credentials**, such as a CRM token, belong to the person running the Agent. Each
  person saves their own with `plural secret set --for agent` or on their Profile;
  values are encrypted, and only that person's sign-in can use them, so CI exports
  them instead. They reach only the App host.
- **App secrets** are declared by name on the App. Plural reads the values from the
  Job's environment or the hosted project's secrets (`plural secret set`), and gives
  them only to the App host and Verifier queries. A missing value stops the run before
  it starts.
- **Runtime variables** (`RuntimeVariable`) are readable by the Harness, so keep
  credentials on Apps instead.
- **Harness secrets** are names a custom Harness declares and an Agent grants; an
  undeclared name fails before any value is forwarded.
- **Model keys** are passed by the Job to the Harness and agent Verifiers; you do not
  list them.

Never put values in YAML, Task info, State, action results, resources, logs, or
artifacts. Plural replaces the exact values of injected secrets in the logs, step
records, States, snapshots, and error messages it captures. It cannot catch an encoded
or transformed secret, and it does not redact files the Harness writes or data your
code sends elsewhere.

## Hosted access

- `plural auth scope` selects where hosted commands go. It never changes what your
  credential may do.
- A browser login stores a 30-day API key for the one account selected in the browser
  that approved it, listed under **Keys** and deleted by `plural auth logout`. A key
  limited to one project reaches only that project; use one for CI.
- Listing a resource on the Hub and
  [publishing a Benchmark release](../architecture/benchmark-publications.md) are
  explicit actions in the web app.
- Organization admins can restrict which models members may use.

## Lock code and output

Source digests (required for remote archives and OCI sources), artifact SHA-256
values, and receipts prove *what* ran, not who made it or whether it is safe: they are
not signatures or malware scanning. Receipts are unsigned; a local run's receipt says
`self_reported`, and an imported run's `imported_unverified`. What makes a result
trustworthy is its record label: pluralintel.com `attested` it by checking it against
what Plural saw itself (see [trust labels](../project/runtimes.md#trust-labels)).

## Minimize capability

- Use a pinned image, modest compute and time limits, focused actions, and a read-only
  root where supported.
- Allow only the model endpoint and the services the Task needs, or block networking
  with a Runtime that supports it.
- Grant optional Harness capabilities only when needed; see
  [Harnesses](../project/harnesses.md#how-the-environment-limits-a-harness).

A hosted project's policy is an additional ceiling; it cannot enforce a control the
Runtime provider does not support. Before processing sensitive data, read
[Runtime](../project/environments.md#runtime) and
[Known limitations](../reference/limitations.md).
