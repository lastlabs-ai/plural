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
| Docker | The machine running the Job | Docker |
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

## Trust tiers

Every Trial records how far its result can be trusted, from how it actually ran, with
the reasons it is not `verified`. `plural benchmark validate` reports the tier the
default Runtime would give.

| Tier | When |
| --- | --- |
| `verified` | A sandbox kept the Agent away from the App host and Verifiers, the network was enforced, the image was pinned, the provider passed conformance, and the App host signed its report |
| `standard` | Isolated, but one of those is missing |
| `unverified` | The `local` Runtime, or a sandbox that could not isolate the App host |

pluralintel.com recomputes the tier from the facts a Job reports, so a Job can't
claim more. On Daytona with the default settings, a recorded run is `verified`.

Isolation fails closed: a Trial whose sandbox can't run the App host as a separate OS
user (it needs passwordless `sudo` and `useradd`) does not run, unless `runtime` sets
`isolation: best_effort`, the `local` default, which marks it `unverified`.

### Network

Leave `network` unset and a recorded run on a provider that can enforce an allowlist,
such as Daytona, may reach only Plural's model gateway, the Python package index during
setup, and the Environment's `allowed_hosts`. Any other run gets the open internet.
`network: public` keeps the open internet and makes the Trial `standard`.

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
**Runtimes** page. A Trial is `verified` only while its provider's report passes, so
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
