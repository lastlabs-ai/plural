---
route: /docs/project/runtimes
title: Runtimes
order: 35
description: "Choose where Environments run. Set up a sandbox provider once, reuse it across Environments, and let organization admins decide which providers members may use."
audience: all
nav: true
nav_group: Build
outcome: You can set up a Runtime, run an Environment on it, and, as an admin, control which Runtimes members use.
---
# Runtimes

A **Runtime** is where an [Environment](environments.md) runs. A **project Runtime**
sets one up once, with its provider, machine size, network access, and credentials,
for many Environments to reuse, either directly or from a **Runtime template** the
account's owners and admins approved.

| Provider | Runs on | Needs |
| --- | --- | --- |
| Daytona | Cloud sandbox | Nothing on Plural's account, or your own `DAYTONA_API_KEY` |
| Docker, the default | The machine running the Job | Docker |
| Local | The machine running the Job | Nothing; no isolation |

E2B, Modal, Blaxel, Cloudflare, and your own cloud account are listed but can't be
used yet. `plural runtime providers` lists them, and `plural runtime provider daytona`
explains every setting one takes.

## Create a Runtime

The guided setup prompts for each setting and credential. In a script, pass settings
as `key=value`:

```bash
plural runtime create
plural runtime create "Big box" --provider daytona --set cpus=4 --set memory_mb=8192 --no-input
```

Or use a project's **Runtimes** page on pluralintel.com. Credentials are encrypted and
never stored in an Environment.

**Plural's Daytona account or your own.** Without your own API key, a Daytona Runtime
starts sandboxes on Plural's account, billed to your credits by vCPU, memory, and disk
while they run. An idle
sandbox stops after 30 minutes, and any is ended after 6 hours. Custom API URLs and
snapshots need your own key: export `DAYTONA_API_KEY` and add `--credentials-from-env`,
which reads each credential the provider needs from the variable of the same name
(`--credential DAYTONA_API_KEY` prompts instead).
`plural runtime edit big-box --plural-credentials` switches back and deletes the saved
key.

**From a template.** Pass `--template`. The Runtime uses the template's credentials, and
you can change only the settings it leaves unlocked:

```bash
plural runtime create "Fast Daytona" --template daytona-us --set cpus=4
```

## Run an Environment on a Runtime

`plural runtime use` copies a Runtime's settings into an Environment's
`environment.yaml` (or choose one on the Environment's **Runtime** tab):

```bash
plural runtime use big-box ticket-triage
plural env push ticket-triage
```

The `runtime` block records `ref: big-box` beside the settings, which are copied, not
linked: to pick up a later edit, run `plural runtime use` again and push. The
Environment's [Runtime variables](environments.md#runtime-variables) are kept. Your
own credentials, when not set in your shell, are fetched from the project Runtime for
that run only, if you may use them.

## Packages

When an App needs a package beyond Plural, such as `duckdb`, list it in the
Environment's `runtime`, one `pip install` requirement per entry:

```yaml
runtime:
  provider: daytona
  python_packages:
    - duckdb>=1.1
    - snowflake-connector-python
```

Plural installs any that are missing when the Runtime starts; Docker builds them into
its image once, and `local` installs nothing but names any your Python lacks. With
`network: no-network`, bake them into the image instead. On a project Runtime, repeat
`--set 'python_packages=duckdb>=1.1'`.

## Verified

Every Trial and Job shows one word: **Verified** or **Not verified**. Not verified
always says why and how to fix it, such as "Docker isn't running (start Docker to
verify)" or "ran with your own OpenAI key (sign in with plural auth login to verify)".
Nothing is blocked or ranked lower for it, except publishing.

The default path is Verified with nothing to configure: `plural auth login`, then
`plural run` in a project bound to pluralintel.com, with Docker running. A bound run
you're signed in to records by default; `--no-record` keeps it on this machine.

Underneath are three facts, computed from what Plural observed while the Trial ran,
never from what the Harness reported. `plural trial show --json`, the API, the Trial
record, and exports carry them, each with the reasons it isn't at its top value.
`plural benchmark validate` and `plural runtime doctor` report the isolation a Runtime
gives.

| Fact | Values | Top value when |
| --- | --- | --- |
| Isolation | `sandbox`, `os_user`, `external`, `none` | `sandbox`: a provider that passed conformance ran the App host as its own OS user, with the network enforced. `os_user` keeps the separate users without the rest. `external` is an External Agent, which runs as its own service, so the answer key, the State and the Verifiers never leave Plural's side. `none` is the `local` Runtime, or an App host that shared the Agent's user |
| Model calls | `plural_gateway`, `direct` | `plural_gateway`: every call went through Plural's gateway, on a key minted for the Trial, so Plural has its own copy. Your own keys or endpoint, a local model, an External Agent that calls its provider itself, an unrecorded run, or a custom Harness on an open network are `direct` |
| Record | `attested`, `unattested`, `unreported` | `attested`: pluralintel.com registered the Trial when its Job started, matched its model calls call for call against the gateway's hash-chained log, and re-ran its code Verifiers in a sandbox with no network and no secrets, with the Plural version the Trial ran, and got the same result. A planned Trial that never reported is `unreported`, counted on its Job |

A Trial is Verified when it is `sandbox`, `os_user` or `external`, `plural_gateway`,
and `attested`. The hosted checks run once the Job finishes, and until then the Trial
says "waiting for Plural's checks". A whole Job is re-scored in one sandbox, each Trial
with its own Plural release, which pluralintel.com fetches from PyPI and checks against
PyPI's digest. A release it can't install, such as a development build, or a server
with no sandbox account, leaves the record `unattested` with "couldn't re-score" and
the reason.

Your own keys and local models are first-class: their Trials run, report, and count
like any other, and show "Not verified: ran with your own keys". Only a Trial that is
`sandbox`, `plural_gateway`, and `attested` counts toward a published Benchmark result,
on the Hub or a Benchmark's [public page](../architecture/benchmark-publications.md).

Isolation fails closed: a Trial whose sandbox can't run the App host as a separate OS
user (it needs passwordless `sudo` and `useradd`) does not run, unless `runtime` sets
`isolation: best_effort`, the `local` default, which leaves it Not verified.

An Environment with no `runtime` runs in Docker. When Docker isn't running, `plural run`
says so and runs it on this machine instead, Not verified. An Environment whose
`runtime` names a provider, or sets `isolation: required`, stops with instructions
instead.

### Network

Leave `network` unset and a recorded run on a provider that can enforce an allowlist,
such as Daytona, may reach only Plural's model gateway, the Python package index during
setup, and the Environment's `allowed_hosts`. Any other run gets the open internet.
`network: public` keeps the open internet, so isolation is `os_user`.

### Conformance

Conformance is a suite of 14 probes that check, in a real sandbox, what a provider
promises: that the Agent's user can't read the App host's files or signal its
processes, that `no-network` and allowlists hold, and that a sandbox is deleted when
its time is up. A Runtime on Plural's Daytona account takes `--runtime`:

```bash
plural runtime doctor --conformance --provider daytona
plural runtime doctor --conformance --runtime plural-daytona
```

The report is cached for that provider version and shared to the account's
**Runtimes** page. A Trial's isolation is `sandbox` only while its provider's report passes, so
rerun it when the provider's SDK or Docker version changes. Every sandbox gets a
lifetime, so the provider deletes it even if `plural run` is killed, and
`plural runtime sweep` deletes your sandboxes whose Job is no longer running.

## Runtime templates and policy

Owners and admins set up templates under **Runtimes** in the organization's (or a
personal account's) settings:

```bash
plural runtime template create "Daytona US" --provider daytona --set target=us \
  --lock target --lock network --credentials-from-env
```

`--lock` stops project Runtimes from changing a setting. `--share-credentials` lets
members' local runs use the template's credentials; otherwise they supply their own.
`plural runtime template disable <template>` stops new Jobs from using a template.

The organization's **Runtime policy** decides what members may do:

```bash
plural runtime policy set --mode templates-only --allow daytona
```

`open`, the default, lets members configure any allowed provider directly;
`templates-only` allows only Runtimes from active templates; `--allow` limits the
providers. `plural runtime policy` shows the current one. The policy is checked when a
Job is created, so an Environment that breaks it can be pushed but not run.
`plural runtime list`, `show`, `edit`, and `delete` manage the project's Runtimes; see
the [CLI reference](../cli/evaluation.md).
