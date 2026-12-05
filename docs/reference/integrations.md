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

Every evaluation needs **a model to answer** and **a place to run the code**, and you
can change one without touching the other:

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
Azure native APIs are not directly executed by Job; the gateway reaches those models.

Signed in, the service enforces your organization's model policy for runs, reruns, and
gateway calls, whatever the local catalog says; see
[Find a model](../project/agents.md#find-a-model). For a private endpoint, add a
catalog entry in Python as shown in
[Load project resources](../running/jobs.md#load-project-resources), pass the catalog
to `Job(..., catalog=...)` or `Workspace(project, catalog=...)`, and verify
connectivity with a small Job.

## Route after evaluation

Set the quality bar for each workflow, keep only the candidates whose Benchmark results
clear it, and among those compare cost and latency. Evaluate difficult or high-risk
requests separately before choosing their route.

Plural does not turn Job scores into a router. [`Client`](../sdk/client.md), a separate
inference API, supports model selection, ordered fallbacks, and cost or latency
policies; a fallback handles a failed request, not an incorrect answer:

```python
from plural import Client

response = Client().chat(model=selected_model_id, messages=messages)
```

`Client.chat` routes model calls only: your application must keep the instructions,
tools, and Harness behaviour you evaluated. Track the model actually used, and
re-evaluate when Tasks, models, or Harnesses change. If no candidate meets your
target, run `plural job inspect` on the failures or consider
[training](../running/training.md).

## Built-in Runtime providers

- `local`: a trusted subprocess on your machine, not a sandbox.
- `docker`: local containers with the limits in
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

Register it in-process with `ProviderRegistry().register(PartnerProvider())` from
`plural.sandbox`, or declare an entry point:

```toml
[project.entry-points."plural.sandbox_providers"]
partner = "my_partner:PartnerProvider"
```

The base preflight compares `SandboxRequirements.required_capabilities()` with the
provider's declaration. Provider-specific preflight must also reject image forms,
network policy, compute controls, stdin, persistence, compose, or filesystem behaviour
it cannot enforce. Never silently broaden network, filesystem, or credential access.
Registering a provider locally does not add it to the Runtimes a hosted project
offers, and it must fit the organization's Runtime policy.

## Plural Intel, CI, and OpenTelemetry

`plural run` runs from the machine that starts it; `--record` also records the Job in
Plural Intel against pushed revisions, and `--detach` runs it in a cloud sandbox
instead. See [Record runs and run in the cloud](../platform/runs.md).

In CI, use an API key limited to the one project, set as `PLURAL_API_KEY` or stored
with `plural auth login --api-key-stdin`. Validate the resources, run
`plural run ... --dry-run` on the same inputs, and add `--record` once credentials and
costs are intentional.

Install `plural[otel]` to export tracing-SDK spans to an existing collector.
OpenTelemetry is an observability sink, not the Job's artifact store or a replacement
for Trial receipts.
