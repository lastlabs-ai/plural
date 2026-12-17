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
<!-- examples: first-project -->

# Runtimes

A **Runtime** is where an [Environment](environments.md) runs: where its Agent runs,
however the Job is started. `runtime: daytona` means a Daytona sandbox, whether you run
the Job from your machine, [detach it](../running/jobs.md#long-runs-detach-interrupt-and-resume),
or run a [live Benchmark](live-benchmarks.md). A **project Runtime**
sets one up once, for many Environments to reuse:

```bash
plural runtime create "Big box" --provider daytona --set cpus=4 --set memory_mb=8192 --no-input
```

This command saves a Runtime's provider and machine size. A Runtime can also hold
network access and credentials, or come from an approved **Runtime template**.

| Provider | Runs on | Needs |
| --- | --- | --- |
| Daytona | Cloud sandbox | Nothing on Plural's account, or your own `DAYTONA_API_KEY` |
| Docker, the default | The machine running the Job | Docker |
| Local | The machine running the Job | Nothing; no isolation |

E2B, Modal, Blaxel, Cloudflare, and your own cloud account are listed, but not usable
yet. `plural runtime providers` lists them, and
`plural runtime provider daytona` explains every setting one takes.

## Create a Runtime

With no arguments, `plural runtime create` asks for each setting and credential. In
a script, pass settings as `key=value`. Or use a project's **Runtimes** page on
pluralintel.com. Plural encrypts credentials and never stores them in an Environment.

**Plural's Daytona account or your own.** Without your own API key, Daytona sandboxes
run on Plural's account. Your credits pay for their vCPU, memory, and disk while they
run. An idle sandbox stops after 30 minutes, and any
sandbox ends after 6 hours.

Custom API URLs and snapshots need your own key. Export `DAYTONA_API_KEY` and add
`--credentials-from-env`, which reads each credential the provider needs from the
variable of the same name. `--credential DAYTONA_API_KEY` asks for it instead. Run
`plural runtime edit big-box --plural-credentials` to switch back and delete the
saved key.

**From a template.** Pass `--template`. The Runtime uses the template's credentials,
and you can change only the settings it leaves unlocked:

```bash
plural runtime create "Fast Daytona" --template daytona-us --set cpus=4
```

## Run an Environment on a Runtime

`plural runtime use` copies a Runtime's settings into an Environment's
`environment.yaml`. You can also choose one on the Environment's **Runtime** tab.

```bash
plural runtime use big-box support-queue
plural env push support-queue
```

The `runtime` block records `ref: big-box` beside the copied settings. To get a later
edit, run `plural runtime use` again and push. The Environment's
[Runtime variables](environments.md#runtime-variables) are kept. If your shell
doesn't set your own credentials, Plural gets them from the project Runtime. It does
this for one run only, if you may use them.

## Packages

List each package an App needs beyond Plural, such as `duckdb`, in the Environment's
`runtime`. Each entry is one `pip install` requirement:

```yaml
# part of environments/support-queue/environment.yaml
runtime:
  provider: daytona
  python_packages:
    - duckdb>=1.1
    - snowflake-connector-python
```

Plural installs any missing package when the Runtime starts, and Docker builds them
into its image once. The `local` provider installs nothing, but names any that your
Python lacks. It runs the App host and Plural's own commands with the Python that runs
`plural`, even when another `python` comes first on your `PATH`. A Python inside the
sandbox folder that comes first is kept. With `network: no-network`, build them into the image instead. On a project
Runtime, repeat `--set 'python_packages=duckdb>=1.1'`.

## Verified

Every Trial and Job shows one word: **Verified** or **Not verified**. Not verified
always says why and how to fix it, such as "Docker isn't running (start Docker to
verify)". Nothing is blocked or ranked lower for it, except publishing.

The default path is Verified. Run `plural auth login`, then `plural run` in a project
bound to pluralintel.com, with Docker running. A bound run
you're signed in to records by default, and `--no-record` keeps it on this machine.

Verified rests on three facts, computed from what Plural observed while the Trial
ran, never from what the Harness reported. `plural trial show --json`, the API,
the Trial record, and exports carry them, each with the reasons it isn't at its top
value. `plural benchmark validate` and `plural runtime doctor` report the isolation a
Runtime gives.

- **Isolation** is `sandbox` when a provider that passed conformance ran the App
  host as its own OS user, with the network enforced. It is `os_user` with the
  separate users but not the rest. It is `external` for an External Agent, which runs
  as its own service. The answer key, the State, and the Verifiers never leave
  Plural's side. It is `none` for the `local` Runtime, or an App host that shared the
  Agent's user.
- **Model calls** are `plural_gateway` when every call used Plural's gateway, on a
  key made for the Trial. Plural then has its own copy. Your own keys or endpoint, a
  local model, and an unrecorded run are `direct`. So are an External Agent that
  calls its provider itself, and a custom Harness on an open network.
- **Record** (`attested`, `unattested`, or `unreported`) is `attested` when
  pluralintel.com registered the Trial as its Job started. It also matched the model calls one for one against the gateway's
  hash-chained log. And it ran the code Verifiers again with the same result. That
  run used a sandbox with no network or secrets, and the Trial's Plural version. A
  planned Trial that never reported is
  `unreported`, counted on its Job.

A Trial is Verified when it is `sandbox`, `os_user`, or `external`, and also
`plural_gateway` and `attested`. A Trial on an open network with a deny list is
**Verified (open network)** under a stricter rule, in
[Verified with an open network](#verified-with-an-open-network). The hosted checks run once the Job finishes. Until
then, the Trial says "waiting for Plural's checks". A whole Job is scored again in
one sandbox, each Trial with its own Plural release. Each release comes from PyPI and
is checked against its digest. A release that can't be installed, such as a
development build, leaves the record `unattested`. So does a server with no sandbox
account. The record then says "couldn't re-score", with the reason.

Your own keys and local models are first-class. Their Trials run, report, and count
like any other, and show "Not verified: ran with your own keys". A published Benchmark
result, on the Hub or a Benchmark's
[public page](../architecture/benchmark-publications.md), counts only Trials that are
`sandbox`, `plural_gateway`, and `attested`.

Isolation fails closed. A Trial doesn't run if its sandbox can't run the App host as
a separate OS user. That needs passwordless `sudo` and `useradd`. The exception is
`isolation: best_effort` in `runtime`, the `local` default, which leaves the Trial
Not verified.

An Environment with no `runtime` runs in Docker. When Docker isn't running,
`plural run` says so, and runs the Environment on this machine, Not verified. When
`runtime` names a provider or sets `isolation: required`, the run stops with
instructions instead.

### Network

Leave `network` unset on a provider that can enforce an allowlist, such as Daytona.
A recorded run can then reach only Plural's model gateway, the package index during
setup, and the Environment's `allowed_hosts`. Any other run gets the open internet. `network: public` keeps the open internet, so isolation is `os_user`.

`network` also takes a block, which names the mode and its hosts together:

```yaml
# part of environments/support-queue/environment.yaml
runtime:
  provider: daytona
  network:
    mode: open
    deny: [model_providers, paper-api.alpaca.markets]
```

`mode: allowlist` takes `allow:` the same way, and means exactly what
`network: allowlist` with `allowed_hosts` means. The two forms give the same
Environment hash, and an Environment that never denies anything keeps the hash it had.

`mode: open` is the open internet with a **deny list**. An entry is one of these:

- a host name, which also matches its subdomains;
- `*.example.com`, for subdomains only;
- a pattern within labels, such as `bedrock-runtime.*.amazonaws.com`;
- an address or CIDR range;
- the group `model_providers`.

That group is every model provider host Plural knows. It covers each catalog host and
each provider adapter's API host. It also covers the regional Azure, Bedrock and Vertex
endpoints, and OpenRouter. Use it when an Agent should browse the web but
reach models only through Plural's gateway.

A hostname deny list on an open network is best effort. An allowed host can relay
to a denied one, and some CDNs serve many names from one address. The real guard is
that provider keys never reach the Agent's user. The gateway key Plural makes for the
Trial is the only model credential the Agent holds. A Trial that hands the Agent a
provider key is not Verified.

How it is enforced: before the App host starts, Plural runs as root in the sandbox.
It starts a small proxy as root, and adds iptables rules that match the Agent's
user, and each seat's, by owner. Their outbound ports 80 and 443 are redirected to
the proxy. Every other outbound port is refused, except DNS to the sandbox's
resolvers. The proxy reads the host from the TLS ClientHello's server name, or the
HTTP `Host` header, without terminating TLS. It refuses a denied host, and a
connection that names no host. It also refuses an address that serves a denied name,
unless the name it was given resolves there. So the Agent can't reach a denied host
by its address. Everything else passes through unchanged. The App host's user and
root are never redirected, so Apps and Verifiers keep the open internet. If the rules
can't be installed, the Trial stops. They need iptables, `NET_ADMIN`, and the App
host as its own OS user. Plural's sandbox image includes iptables.

Limits:

- A wildcard or pattern entry is matched by name only, never by address.
- Only the first request on a kept-alive HTTP connection is read.
- A site behind a shared CDN address can be reached by naming a neighbor at that
  address.
- DNS goes only to the sandbox's resolvers, but DNS over HTTPS on port 443 is allowed.
- The Harness's setup isn't filtered. It runs as root, because it installs system
  packages, and root is never redirected. Installing the rules earlier wouldn't
  change that. Setup runs before the Task, the Agent's user, or any key reaches
  the sandbox. Verified (open network) rests on what setup can't change: no
  provider key reaches the Agent's user, and every model call goes through the
  gateway. Like App isolation, it assumes setup leaves the Agent no way to root.
- The `local` Runtime on your machine refuses `mode: open` with a deny list.
  Nothing there could hold the Agent to it, and an unenforced list would look like
  protection. Docker refuses it too: Plural's Docker sandboxes drop `NET_ADMIN`. An
  External Agent refuses it, because the Agent runs where the list can't reach.

In a detached run, every Trial plays on the `local` Runtime inside one Daytona
sandbox. That sandbox has one deny list: every Environment's list, joined. Each
Trial's Agent runs as the same user, so a Trial without a deny list in that run is
filtered too. In a live run, each roster Agent has an OS user of its own, and the list
covers every one of them. Before each Trial's Agent starts, Plural installs the same proxy and
rules for the Agent's user, and each seat's, through `sudo`. The App host's user
and root are left alone. Installing again keeps a running proxy and the rules, and
adds only a missing user, so Trials running at once are never cut off. After the
sandbox stops and starts again, the rules and the proxy are gone, and the next
install puts them back. A detached sandbox whose network isn't public refuses a
deny list, and so does a Trial that denies a host the sandbox doesn't.

A runner that starts the Agent itself, outside `plural run`, calls the same
install first, and again whenever the sandbox resumes:

```python
from plural.sandbox.egress import NetworkEnforcement
from plural.sandbox.network import install_open_network, open_network_users


async def before_the_agent_starts(deny: list[str]) -> NetworkEnforcement:
    agent_uids, exempt_uids = open_network_users(seats=0)
    return await install_open_network(
        deny=deny, agent_uids=agent_uids, exempt_uids=exempt_uids
    )
```

### Verified with an open network

An open network can still be Verified. A Trial shows **Verified (open network)**
when all of these hold:

- model calls are `plural_gateway`: every call went through Plural's gateway, and the
  gateway logged it;
- the deny list includes `model_providers`, and Plural enforced it in the sandbox;
- no model provider key reached the Agent;
- the provider passed the open-network conformance checks (NET-4 and NET-5);
- the App host's report was signed;
- and everything Verified already needs: the App host as its own OS user, the
  provider's conformance, and an `attested` record.

Its isolation is then `sandbox`, so a published Benchmark counts it. Short of any of
these, the Trial is Not verified, with the reason. A Trial on an open network is
never plain Verified with `os_user` isolation.

A [live Benchmark](live-benchmarks.md) can refuse open networks with
`live: {network: allowlist}`: each Task must then use `allowlist` or `no-network`.

### Conformance

Conformance is a suite of 14 probes that check, in a real sandbox, what a provider
promises. A provider that enforces deny lists also runs two open-network probes.
NET-4: the Agent's user reaches a public page but not a denied host, while the App
host reaches both. NET-5: the Agent can't reach the denied host's address under
another server name, or with none, or any port other than 80, 443 and DNS. The Agent's user must not read the App host's files or signal its
processes. The settings `no-network` and allowlists must hold. A sandbox must be
deleted when its time is up. For a Runtime on Plural's Daytona account,
use `--runtime`:

```bash
plural runtime doctor --conformance --provider daytona
plural runtime doctor --conformance --runtime plural-daytona
```

Plural caches the report per provider version, and shares it to the account's
**Runtimes** page. A Trial's isolation is `sandbox` only while its provider's report
passes. So run the probes again when the provider's SDK or Docker version changes.
Every sandbox gets a lifetime, so the provider deletes it even if `plural run` is
stopped. `plural runtime sweep` deletes your sandboxes whose Job no longer runs.

## Runtime templates and policy

Owners and admins set up templates under **Runtimes** in the organization's, or a
personal account's, settings:

```bash
plural runtime template create "Daytona US" --provider daytona --set target=us \
  --lock target --lock network --credentials-from-env
```

- `--lock` stops project Runtimes from changing a setting.
- `--share-credentials` lets members' local runs use the template's credentials;
  otherwise they supply their own.
- `plural runtime template disable <template>` stops new Jobs from using a template.

The organization's **Runtime policy** decides what members may do:

```bash
plural runtime policy set --mode templates-only --allow daytona
```

- `open`, the default, lets members configure any allowed provider directly.
- `templates-only` allows only Runtimes from active templates.
- `--allow` limits the providers.

`plural runtime policy` shows the current policy. Plural checks it when a Job is
created. So you can push an Environment that breaks it, but not run it. To manage
the project's Runtimes, use `plural runtime list`, `show`, `edit`, and `delete`
([CLI reference](../cli/evaluation.md)).
