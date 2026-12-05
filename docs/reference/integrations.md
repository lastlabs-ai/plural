---
route: /docs/reference/integrations
title: Providers and integrations
order: 230
description: How Plural reaches AI models and where it runs your code, plus how to use your results to pick a model for each kind of work in your own app.
audience: all
nav: true
nav_group: Reference
---
# Providers and integrations

Every evaluation needs **a model to answer** and **a place to run the code**. Plural
keeps them separate, so you can change one without touching the other:

- A **model provider** answers model requests. You reach every model through the Plural
  gateway with one Plural API key.
- A **Runtime provider** (a `SandboxProvider` in code) creates the Runtime where the
  Environment, Harness, and Verifier code runs: your machine, a Docker container, or a
  remote service.

## Model endpoints

Agents and agent Verifiers name models by stable IDs from a `ModelCatalog`, which you
can browse in the web app's model Catalog. A catalog entry says which upstream model an
ID resolves to; it does not by itself give you access to it.

A Job makes every model call as an OpenAI-compatible `POST /chat/completions` to the
Plural gateway at `PLURAL_GATEWAY_URL`, naming the catalog ID. The gateway routes the
call, bills it at the exact provider cost, and returns that cost and a
`plural_request_id` that links the call to its Trial. Anthropic, Google, Bedrock, and
Azure native APIs are not directly executed by Job; those models are reached through
the gateway.

`plural model list` shows the bundled catalog, filtered by your organization's model
policy when you are signed in (see [Find a model](../project/agents.md#find-a-model)).
Signed in, the service enforces that policy for runs, reruns, and gateway calls,
whatever the local catalog says.

For a private endpoint, add a catalog entry in Python as shown in
[Load project resources](../running/jobs.md#load-project-resources), pass the catalog
to `Job(..., catalog=...)` or `Workspace(project, catalog=...)`, and verify
connectivity with a small Job.

## Route after evaluation

Your Benchmark results tell you which model handles each kind of work best for the
price. Set the quality bar for the workflow, keep only the candidates that clear it,
and among those compare cost and latency. Evaluate difficult or high-risk requests
separately before choosing their route.

Plural does not turn Job scores into a router. Your application selects the approved
candidates and routing policy. [`Client`](../sdk/client.md), a separate inference API,
supports model selection, ordered fallbacks, and cost or latency policies; a fallback
handles a failed request, not an incorrect answer:

```python
from plural import Client

client = Client()
response = client.chat(model=selected_model_id, messages=messages)
```

`selected_model_id` and `messages` are your application's values. `Client.chat` routes
model calls only: your application must keep the instructions, tools, and Harness
behaviour you evaluated. Track the model actually used, with quality, cost, and
latency, and re-evaluate when Tasks, models, or Harnesses change. If no candidate meets
your target, inspect the failures with `plural job inspect` or consider
[training](../running/training.md).

## Built-in Runtime providers

- `local`: a trusted subprocess on your machine, not a sandbox.
- `docker`: local containers with the limits documented in
  [Runtime](../project/environments.md#runtime).
- `daytona`: an optional remote adapter, installed with `plural[daytona]`.

## Sandbox provider extensions

For platform teams connecting Plural to their own sandbox service. Subclass
`SandboxProvider` and implement:

- truthful `capabilities()` and `doctor()` reports;
- fresh `create(requirements)`;
- scoped `upload_files` and exact `download_files`;
- argv-based `exec` with cwd, environment, timeout, and captured logs;
- forceful `cancel` and idempotent `destroy`.

Register it in-process, or declare an entry point:

```python
from plural.sandbox import ProviderRegistry
from my_partner import PartnerProvider

registry = ProviderRegistry()
registry.register(PartnerProvider())
```

```toml
[project.entry-points."plural.sandbox_providers"]
partner = "my_partner:PartnerProvider"
```

The base preflight compares `SandboxRequirements.required_capabilities()` with the
provider's declaration. Provider-specific preflight must also reject image forms,
network policy, compute controls, stdin, persistence, compose, or filesystem behaviour
it cannot enforce. Never silently broaden network, filesystem, or credential access.

The provider must also support the Environment's execution target and fit the
organization's Runtime policy. Registering a provider locally does not add it to the
Runtimes a hosted project offers.

## Plural Intel, CI, and OpenTelemetry

`plural run` runs from the machine that starts it; `--record` also records the Job in
Plural Intel against pushed revisions, and `--detach` runs it in a cloud sandbox
instead. See [Record runs and run in the cloud](../platform/runs.md).

In CI, use an API key limited to the one project, set as `PLURAL_API_KEY` or stored
with `plural auth login --api-key-stdin`. Validate the resources, run
`plural run ... --dry-run` on the same inputs, and run with `--record` only when
credentials and costs are intentional, so every evaluation appears in the web app.

Install `plural[otel]` to export tracing-SDK spans to an existing collector.
OpenTelemetry is an observability sink, not the Job's artifact store or a replacement
for Trial receipts.
