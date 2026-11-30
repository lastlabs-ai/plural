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

A **Runtime** is where an [Environment](environments.md) runs: your own machine, a
Docker container, or a cloud sandbox. Every Environment has one. A project Runtime
lets you set one up once, with its provider, machine size, network access, and
credentials, and then reuse it across many Environments.

There are three layers:

| Layer | Who manages it | What it holds |
| --- | --- | --- |
| **Provider** | Plural | A place sandboxes can start, such as Daytona or Docker, and the settings and credentials it needs |
| **Runtime template** | Account owners and admins | An approved configuration of one provider, credentials included. Some settings can be locked |
| **Project Runtime** | Anyone who can edit the project | What Environments use. Starts from a template, or from a provider directly when the account allows it |

## Providers

| Provider | Runs on | Needs |
| --- | --- | --- |
| Daytona | Cloud sandbox | Nothing on Plural's account, or your own `DAYTONA_API_KEY` |
| Docker | The machine running the Job | Docker |
| Local | The machine running the Job | Nothing; no isolation |

E2B, Modal, Blaxel, and Cloudflare sandboxes are coming soon, as are deployments in
your own AWS, Google Cloud, or Azure account. They are listed so you can see what each
will need, but Runtimes can't be created on them yet.

See every setting a provider takes, with an explanation of each:

```bash
plural runtime providers
plural runtime provider daytona
```

## Create a Runtime

The quickest way is the guided setup. It asks for each setting, explains it, and
prompts for credentials without echoing them:

```bash
plural runtime create
```

In a script, name the provider or template and pass settings as `key=value`:

```bash
plural runtime create "Big box" --provider daytona --set cpus=4 --set memory_mb=8192 --no-input
```

### Plural's Daytona account or your own

A Daytona Runtime starts its sandboxes on Plural's Daytona account unless you give it
your own API key. You don't need a Daytona account, and sandboxes are billed to your
credits as compute usage, by the vCPU, memory, and disk they use for as long as they
run. The **Usage** page shows compute separately from model usage.

On Plural's account, `plural run` asks Plural to start each sandbox and relays commands
and files to it. The API key never reaches your machine. A sandbox that sits idle for
30 minutes is stopped, and one that runs for 6 hours is ended. Custom API URLs and
snapshots need your own key, because they belong to your Daytona organization.

To use your own Daytona account instead, pass credentials, or `--own-credentials`:

```bash
export DAYTONA_API_KEY=dtn_...
plural runtime create "Big box" --provider daytona --set cpus=4 --set memory_mb=8192 \
  --credentials-from-env --no-input
```

`plural runtime edit big-box --plural-credentials` switches back and deletes the saved
key.

`--credentials-from-env` reads every credential the provider needs from environment
variables of the same name. `--credential DAYTONA_API_KEY` prompts for one value
without echoing it.

To start from an organization's template instead, pass `--template`. The Runtime uses
the template's credentials, and you can change only the settings the template leaves
unlocked:

```bash
plural runtime create "Fast Daytona" --template daytona-us --set cpus=4
```

You can do the same from the **Runtimes** page of a project on pluralintel.com.
Credentials are encrypted when saved. Plural shows only their last few characters
afterwards, and never stores them in an Environment.

## Run an Environment on a Runtime

`plural runtime use` copies a Runtime's settings into an Environment's
`environment.yaml`:

```bash
plural runtime use big-box ticket-triage
plural env push ticket-triage
```

The `runtime` block then records which Runtime it came from:

```yaml
runtime:
  provider: daytona
  ref: big-box
  image: python:3.12-slim
  cpus: 4
  memory_mb: 8192
  network: public
  timeout_seconds: 300
```

The settings are copied, not linked. A saved Environment revision never changes, so
editing a Runtime later does not change Environments that already use it. Run
`plural runtime use` again, then push, to pick up the change. The Environment's
[Runtime variables](environments.md#runtime-variables) are kept.

On pluralintel.com, open an Environment, go to its **Runtime** tab, and choose a
project Runtime.

When a Runtime uses your own credentials and they are not already set in your shell, `plural run` fetches them from the project Runtime, if you are allowed
to use them. They are used only for that run and are never saved in the Job.

## Packages

When an App needs a package beyond Plural, such as `duckdb` or a warehouse client,
list it in the Environment's `runtime`:

```yaml
runtime:
  provider: daytona
  python_packages:
    - duckdb>=1.1
    - snowflake-connector-python
```

Each entry is one requirement, as you would give it to `pip install`. Plural installs
them alongside itself when the Runtime starts, skips any already installed, and checks
afterwards that each one is. A Docker Runtime builds them into its image once and reuses it.

- On a project Runtime, add them in the **Python packages** field of its **Software**
  step on pluralintel.com, one per line, or from the CLI by repeating `--set`:

  ```bash
  plural runtime create big-box --provider daytona \
    --set 'python_packages=duckdb>=1.1' --set python_packages=polars
  ```

  `plural runtime use` copies them into `environment.yaml` with the other settings.
- The `local` Runtime installs nothing. It runs in your own Python, so a Job checks
  first and names any package that Python lacks, for you to install.
- Installing needs network access from the Runtime. With `network: none`, bake the
  packages into the image with `dockerfile` or `image` instead.

:::details Other package managers
`python_packages` is shorthand for `packages: {python: [...]}`. Python is the only
package manager today; others will be added beside it under `packages`.
:::

## Trust tiers

Every Trial records how far its result can be trusted, from how it actually ran. The
tier appears on the Trial, in `plural job show`, and as a badge in the Trial table.
`plural benchmark validate` reports the tier the default Runtime would give, before
you run anything.

| Tier | When |
| --- | --- |
| `verified` | A sandbox kept the Agent away from the App host and Verifiers, the network was enforced, the image was pinned, the provider passed conformance, and the App host signed its report |
| `standard` | Isolated, but at least one of those is missing: an open network, an unpinned image, no conformance report, or an unsigned report |
| `unverified` | The `local` Runtime on your machine, or a sandbox that could not isolate the App host |

A Trial lists the reasons it is not `verified`. A Trial that failed before its
episode started has no tier. pluralintel.com recomputes the tier from the facts a Job
reports, so a Job cannot claim a tier its facts don't support.

On Daytona with the default settings, a recorded run is
`verified`: Daytona's default snapshot is pinned, the App host runs as its own user,
and the network is limited to Plural's gateway.

### Isolation fails closed

On every sandbox provider, a Trial whose sandbox cannot run the App host as a separate
OS user does not run. It fails with a message that names what the image lacks, which
is passwordless `sudo` and `useradd`. To run anyway for a quick check, accept a weaker
result:

```yaml
runtime:
  provider: docker
  isolation: best_effort # the Trial runs and is marked unverified
```

The `local` Runtime is `best_effort` by default, since it runs everything as you.

### Network

Leave `network` unset and Plural chooses. A recorded run on a provider that can
enforce an allowlist, such as Daytona, may reach only Plural's model gateway, the
Python package index used during setup, and the Environment's `allowed_hosts`. Any
other run gets the open internet. Set `network`
explicitly to override this. `public` keeps the open internet and makes the Trial
`standard`.

### Conformance

Conformance is a suite of 14 probes that check, in a real sandbox, what a provider
promises: that the Agent's user can't read the App host's files or signal its
processes, that `network: none` and allowlists hold (even for an address resolved
outside the sandbox), and that a sandbox stops and is deleted when its time is up.

```bash
plural runtime doctor --conformance --provider daytona
```

The report is cached for that provider version, and when you are signed in it is also
shared to the account's **Runtimes** page. A Trial is `verified` only while its
provider's cached report passes. Run the suite again after the provider's SDK or
Docker version changes.

A project Runtime on Plural's Daytona account starts its sandboxes through Plural,
so it has a report of its own. Run the suite through Plural, from the project:

```bash
plural runtime doctor --conformance --runtime plural-daytona
```

Its report is cached for that Runtime, so its Trials, and those of a detached run
it starts, are `verified` while it passes.

### Sandboxes left behind

Every sandbox a Trial starts is labeled with its Job, Trial, and owner, and is given a
lifetime, so the provider deletes it even if `plural run` is killed.
`plural runtime sweep` deletes your sandboxes whose Job is no longer running, after
asking first.

## Runtime templates and policy

Owners and admins of an account set up Runtime templates under **Runtimes** in the
organization's settings, or in personal settings for a personal account. A template
is a provider configuration that members can build project Runtimes from.

```bash
plural runtime template create "Daytona US" --provider daytona --set target=us \
  --lock target --lock network --credentials-from-env
```

- `--lock` stops project Runtimes from changing a setting, such as the region or
  network access.
- `--share-credentials` lets members' local runs use the template's credentials.
  Without it, members supply their own credentials for local runs.
- `plural runtime template disable <template>` stops new Jobs from using a template
  without deleting it. A template that project Runtimes still use cannot be deleted.

The organization's **Runtime policy** decides what members may do:

```bash
plural runtime policy
plural runtime policy set --mode templates-only --allow daytona
```

- `open`, the default, lets members configure any allowed provider directly.
- `templates-only` lets members create Runtimes only from the organization's
  templates. Hosted Jobs then run only on Environments whose Runtime comes from an
  active template.
- `--allow` limits which providers may be used at all. Leave it out to allow every
  provider.

Plural checks the policy when a Job is created, so an Environment that breaks it can
still be pushed but cannot run in the organization's projects.

## Commands

| Command | What it does |
| --- | --- |
| `plural runtime providers` | List providers and what each needs |
| `plural runtime provider <provider>` | Explain one provider's credentials and settings |
| `plural runtime list` | List the project's Runtimes |
| `plural runtime show <runtime>` | Show a Runtime's settings and where its credentials come from |
| `plural runtime create [name]` | Add a Runtime to the project |
| `plural runtime edit <runtime>` | Change settings or credentials |
| `plural runtime delete <runtime>` | Delete a Runtime and its saved credentials |
| `plural runtime use <runtime> <environment>...` | Copy a Runtime into Environments |
| `plural runtime template ...` | Manage the account's templates (admins) |
| `plural runtime policy [set]` | Show or set the organization's policy |
| `plural runtime doctor [--conformance]` | Check providers, or run the conformance suite |
| `plural runtime sweep` | Delete your sandboxes that no running Job is using |

Every command takes `--json`. See the [CLI reference](../cli/evaluation.md) for all
options.
