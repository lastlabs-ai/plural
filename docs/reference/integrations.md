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

Each evaluation needs **a model to answer** and **a place to run the code**. You can
change one without changing the other:

- A **model provider** answers model requests. You reach every model through the Plural
  gateway, with one Plural API key.
- A **Runtime provider** (`SandboxProvider`) creates the Runtime where your code runs:
  your machine, a Docker container, or a remote service.

## Model endpoints

Agents and judge Verifiers name models by stable IDs from a `ModelCatalog`, shown on
pluralintel.com as the model Catalog. An entry says which upstream model an ID
resolves to, but doesn't give you access to it.

A Job makes every model call as an OpenAI-compatible `POST /chat/completions` to the
Plural gateway at `PLURAL_GATEWAY_URL`, with the catalog ID. The gateway routes the
call, bills the exact provider cost, and returns that cost and a `plural_request_id`
for the Trial. Anthropic, Google, Bedrock, and
Azure native APIs are not directly executed by Job; the gateway reaches those models.

Signed in, the service enforces your organization's model policy for runs, reruns,
and gateway calls, whatever the local catalog says. Read
[Find a model](../project/agents.md#find-a-model). To use a private endpoint:

1. Add a catalog entry in Python, as in
   [Load project resources](../running/jobs.md#load-project-resources).
2. Pass the catalog to `Job(..., catalog=...)` or `Workspace(project, catalog=...)`.
3. Run a small Job to test the connection.

### Request parameters each host takes

`response_format` works with every host. OpenAI-compatible hosts and Gemini take it
natively. Anthropic and Bedrock get it as a forced tool call whose input is the schema,
and the reply comes back as JSON content.

`seed` reaches OpenAI, Gemini, and every OpenAI-compatible host, such as Azure and
Fireworks. A seeded OpenAI request goes over chat completions, because the Responses
endpoint has no seed. Anthropic and Bedrock have no seed, so Plural doesn't send it,
and the same request can give different answers. A host that takes a seed still
doesn't promise the same answer every time.

## Route after evaluation

Set the quality bar for each workflow. Keep the candidates whose Benchmark results
meet it, and compare cost and latency. Evaluate hard or high-risk requests
separately.

Plural doesn't turn Job scores into a router. The separate inference API
[`Client`](../sdk/client.md) supports model selection, ordered fallbacks, and cost or
latency policies. A fallback handles a failed request, not a wrong answer:

<!-- example: not run, calls a model -->
```python
from plural import Client

response = Client().chat(
    model="openai/gpt-5.6-luna",
    models=["anthropic/claude-haiku-4-5"],
    messages=[{"role": "user", "content": "Hello."}],
)
```

`Client.chat` routes model calls only, so keep the instructions, tools, and Harness
behavior you evaluated. Track the model that answered. Evaluate again when Tasks,
models, or Harnesses change. If no candidate meets your target, run
`plural job inspect` on the failures, or consider [training](../running/training.md).

## Built-in Runtime providers

- `local`: a trusted subprocess on your machine, not a sandbox.
- `docker`: local containers with the limits in
  [Runtime](../project/environments.md#runtime).
- `daytona`: an optional remote adapter, from `plural[daytona]`.

## Connect your own sandbox service

For platform teams, subclass `SandboxProvider` and implement:

- truthful `capabilities()` and `doctor()` reports;
- a fresh `create(requirements)`;
- scoped `upload_files` and exact `download_files`;
- an argv-based `exec` with a working directory, environment variables, timeout, and
  captured logs;
- a forceful `cancel` and an idempotent `destroy`.

Register it in the process with `ProviderRegistry().register(PartnerProvider())` from
`plural.sandbox`, or declare an entry point:

```toml
[project.entry-points."plural.sandbox_providers"]
partner = "my_partner:PartnerProvider"
```

The base preflight compares `SandboxRequirements.required_capabilities()` with the
provider's declaration. Your preflight must also reject what it can't enforce: image
forms, network policy, compute controls, stdin, persistence, compose,
or filesystem behavior. Never silently widen network, filesystem, or credential
access. A provider registered locally doesn't appear in a hosted project's Runtimes, and must
fit the organization's Runtime policy.

## Plural Intel, CI, and OpenTelemetry

`plural run` runs on the machine that starts it. In a bound project you're signed in to,
it also records the Job in Plural Intel against pushed revisions. `--no-record` keeps it
local, and `--detach` runs it in a cloud sandbox. Read [Record runs and run in the cloud](../platform/runs.md).

In CI, use an API key limited to one project, as `PLURAL_API_KEY` or stored with
`plural auth login --api-key-stdin`. Then:

1. Validate the resources.
2. Run `plural run ... --dry-run` on the same inputs.
3. Pass `--no-record` until you accept the credentials and costs.

Install `plural[otel]` to export tracing-SDK spans to an existing collector.
OpenTelemetry is an observability sink, not the Job's artifact store or a replacement
for Trial receipts.
