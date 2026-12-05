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
Docker container, or a cloud sandbox. A **project Runtime** sets one up once, with its
provider, machine size, network access, and credentials, for many Environments to reuse.
It starts from a provider directly, or from a **Runtime template** that the account's
owners and admins approved.

| Provider | Runs on | Needs |
| --- | --- | --- |
| Daytona | Cloud sandbox | Nothing on Plural's account, or your own `DAYTONA_API_KEY` |
| Docker | The machine running the Job | Docker |
| Local | The machine running the Job | Nothing; no isolation |

E2B, Modal, Blaxel, Cloudflare, and deployments in your own cloud account are listed but
can't be used yet. To see every setting a provider takes, with an explanation of each:

```bash
plural runtime providers
plural runtime provider daytona
```

## Create a Runtime

The guided setup asks for each setting and prompts for credentials without echoing
them. In a script, name the provider or template and pass settings as `key=value`:

```bash
plural runtime create
plural runtime create "Big box" --provider daytona --set cpus=4 --set memory_mb=8192 --no-input
```

Or use a project's **Runtimes** page on pluralintel.com. Credentials are encrypted,
shown only by their last few characters, and never stored in an Environment.

**Plural's Daytona account or your own.** Without your own API key, a Daytona Runtime
starts sandboxes on Plural's account, through Plural, and the key never reaches your
machine. They are billed to your credits as compute, by vCPU, memory, and disk while
they run (see **Usage**). An idle sandbox stops after 30 minutes, and any is ended
after 6 hours. Custom API URLs and snapshots need your own key:

```bash
export DAYTONA_API_KEY=dtn_...
plural runtime create "Big box" --provider daytona --set cpus=4 --set memory_mb=8192 \
  --credentials-from-env --no-input
```

`--credentials-from-env` reads each credential the provider needs from the environment
variable of the same name; `--credential DAYTONA_API_KEY` prompts for one instead.
`plural runtime edit big-box --plural-credentials` switches back and deletes the saved
key.

**From a template.** Pass `--template`. The Runtime uses the template's credentials, and
you can change only the settings it leaves unlocked:

```bash
plural runtime create "Fast Daytona" --template daytona-us --set cpus=4
```

## Run an Environment on a Runtime

`plural runtime use` copies a Runtime's settings into an Environment's
`environment.yaml`, or choose one on the Environment's **Runtime** tab on
pluralintel.com:

```bash
plural runtime use big-box ticket-triage
plural env push ticket-triage
```

The `runtime` block then records `ref: big-box` beside the copied settings. They are
copied, not linked, so editing the Runtime later doesn't change a
saved Environment revision; run `plural runtime use` again and push to pick it up. The
Environment's [Runtime variables](environments.md#runtime-variables) are kept. When the
Runtime uses your own credentials and they aren't set in your shell, `plural run` fetches
them from the project Runtime, if you may use them, for that run only.

## Packages

When an App needs a package beyond Plural, such as `duckdb` or a warehouse client,
list it in the Environment's `runtime`, one `pip install` requirement per entry:

```yaml
runtime:
  provider: daytona
  python_packages:
    - duckdb>=1.1
    - snowflake-connector-python
```

Plural installs any that are missing when the Runtime starts and checks each one. A
Docker Runtime builds them into its image once.

On a project Runtime, use the **Python packages** field of its **Software** step, or
repeat `--set 'python_packages=duckdb>=1.1'`. The `local` Runtime installs nothing: a
Job names any package your Python lacks. Installing needs network access, so with
`network: no-network`, bake packages into the image with `dockerfile` or `image`.
`python_packages` is shorthand for `packages: {python: [...]}`.

## Trust tiers

Every Trial records how far its result can be trusted, from how it actually ran. It
shows on the Trial and in `plural job show`, and `plural benchmark validate` reports the
tier the default Runtime would give.

| Tier | When |
| --- | --- |
| `verified` | A sandbox kept the Agent away from the App host and Verifiers, the network was enforced, the image was pinned, the provider passed conformance, and the App host signed its report |
| `standard` | Isolated, but one of those is missing |
| `unverified` | The `local` Runtime, or a sandbox that could not isolate the App host |

A Trial lists the reasons it is not `verified`; one that failed before its episode
started has no tier. pluralintel.com recomputes the tier from the facts a Job reports,
so a Job can't claim more. On Daytona with the default settings, a recorded run is
`verified`.

**Isolation fails closed.** On every sandbox provider, a Trial whose sandbox can't run
the App host as a separate OS user (it needs passwordless `sudo` and `useradd`) does not
run. Set `isolation: best_effort` under `runtime` to run anyway, marked `unverified`;
the `local` Runtime is `best_effort` by default.

### Network

Leave `network` unset and a recorded run on a provider that can enforce an allowlist,
such as Daytona, may reach only Plural's model gateway, the Python package index during
setup, and the Environment's `allowed_hosts`. Any other run gets the open internet.
`network: public` keeps the open internet and makes the Trial `standard`.

### Conformance

Conformance is a suite of 14 probes that check, in a real sandbox, what a provider
promises: that the Agent's user can't read the App host's files or signal its
processes, that `network: no-network` and allowlists hold, and that a sandbox is deleted when
its time is up.

```bash
plural runtime doctor --conformance --provider daytona
plural runtime doctor --conformance --runtime plural-daytona
```

The report is cached for that provider version and shared to the account's
**Runtimes** page. A Trial is `verified` only while its provider's report passes, so
rerun it when the provider's SDK or Docker version changes. A Runtime on Plural's
Daytona account takes `--runtime` and has its own report, which also covers detached
runs it starts.

Every sandbox is labeled with its Job, Trial, and owner and given a lifetime, so the
provider deletes it even if `plural run` is killed. `plural runtime sweep` deletes your
sandboxes whose Job is no longer running, after asking.

## Runtime templates and policy

Owners and admins set up templates under **Runtimes** in the organization's settings,
or personal settings for a personal account:

```bash
plural runtime template create "Daytona US" --provider daytona --set target=us \
  --lock target --lock network --credentials-from-env
```

`--lock` stops project Runtimes from changing a setting. `--share-credentials` lets
members' local runs use the template's credentials; otherwise they supply their own.
`plural runtime template disable <template>` stops new Jobs from using a template; one
that project Runtimes still use can't be deleted.

The organization's **Runtime policy** decides what members may do:

```bash
plural runtime policy set --mode templates-only --allow daytona
```

`open`, the default, lets members configure any allowed provider directly.
`templates-only` allows only Runtimes from active templates. `--allow` limits which
providers may be used at all. `plural runtime policy` shows the current one. Plural
checks the policy when a Job is created, so an Environment that breaks it can be pushed
but not run in the organization's projects.

Every `plural runtime` command takes `--json`; `list`, `show`, `edit`, and `delete`
manage the project's Runtimes. See the [CLI reference](../cli/evaluation.md).
