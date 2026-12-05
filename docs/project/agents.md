---
route: /docs/project/agents
title: "Agents"
order: 65
description: An Agent is a contestant you evaluate, a model plus its instructions. Pick a model, write the instructions, and run it on your Tasks.
audience: all
nav: true
nav_group: Build
outcome: You can find a model, create an Agent, and evaluate it on your Tasks.
---
# Agents

An **Agent** is a contestant: a model from the catalog plus the instructions you give
it. It is what you evaluate and what ends up on a leaderboard. Every Agent also has a
[Harness](harnesses.md), the loop it plays through; leave it unset and Plural uses its
own.

The point of an Agent is comparison. Create one per setup, such as `careful`,
`concise`, or `support-claude`, and run them all on the same Tasks with the same
grading, so any difference in the results comes from the Agent.

An Agent only ever sees the Task's instructions and what its actions return. It never
sees the score, the App State, or anything the grader knows.

## Find a model

```bash
plural model list
```

Signed out, you see the catalog bundled with Plural; signed in, the whole catalog. In
an organization, you see the models it offers: those it serves from its own endpoints,
its private models, and any an admin allowed, or the whole catalog if it has set none
of these. `plural model list --all` shows every catalog model, marking the ones your
organization doesn't permit as `not permitted`; the service refuses those for runs and
gateway calls. The web app's model Catalog shows model cards and prices.

From Python, `Client().catalog.models()` lists the same catalog, with a Plural API
key from `plural auth login` or `PLURAL_API_KEY`; see the
[Quickstart](../getting-started.md).

## Create your Agent

```python
from plural import Agent

agent = Agent(
    name="support-assistant",
    model="openai/gpt-5.6-luna",
    instructions=(
        "Inspect the ticket and follow its support policy. "
        "Use the available actions to categorize it, draft a reply, and resolve it. "
        "Stop when the Environment reports that the ticket is done."
    ),
)
```

Task instructions describe *this* assignment; Agent instructions describe how to
approach work in general. Keep them clear, avoid conflicting rules, and say when to
stop.

In a project, an Agent is a folder under `agents/` holding one `agent.yaml`, with the
same fields as `Agent`:

```bash
plural agent init support-assistant --model openai/gpt-5.6-luna
```

```yaml
name: support-assistant
version: 0.1.0
model: openai/gpt-5.6-luna
instructions: >-
  Inspect the ticket and follow its support policy. Use the available actions
  to categorize it, draft a reply, and resolve it. Stop when the Environment
  reports that the ticket is done.
```

Check it, then save a private revision to your hosted project, with any project
Harness it uses that is not hosted yet. Pushing never makes anything public:

```bash
plural agent validate support-assistant
plural agent push support-assistant --with-deps
```

The other fields:

- `name` matches the folder name and the hosted slug; `title` sets a display name.
- `harness` names a Harness in `harnesses/` or a built-in (`claude-code`, `codex`), and
  `harness_config` sets its options. A custom Harness reads them in `self.config`,
  over its own `config:`, so two Agents can share one Harness and differ only in
  options. See [Harnesses](harnesses.md#build-a-custom-harness).
- `secrets` grants a subset of the variable names a custom Harness declares. Model
  authentication comes from the Job, never the Agent.
- `auth: none` marks an Agent whose Harness never calls a model.
- `endpoint` and `endpoint_key` point at your own model server; see
  [Use your own endpoint](#use-your-own-endpoint).
- `external` points at an agent service you run yourself, which Plural calls once per
  episode instead of running a Harness; see [External Agents](external-agents.md).
Model keys and other credentials are never written in `agent.yaml`.

## Use your own endpoint

To evaluate a model that isn't in the catalog, such as a fine-tuned model you serve,
give the Agent the address of any OpenAI-compatible server. Its calls go straight
there, not through the Plural gateway:

```yaml
name: support-tuned
version: 0.1.0
model: support-tuned-v3
endpoint: https://models.example.com/v1
endpoint_key: TUNED_API_KEY
instructions: Follow the support policy and finish the ticket using the available tools.
```

- `model` is whatever name your server expects; it isn't checked against the catalog.
- Plural calls `{endpoint}/chat/completions`, which must be reachable from the Runtime.
- `endpoint_key` is optional and names the secret holding the server's key, never the
  key itself. Export it, or store it with `plural secret set NAME`. It is sent only as
  the bearer token, and a missing value stops the run before it starts.
- The Agent uses the native Harness, or a custom one, which reaches the endpoint
  through `agent.complete`. Built-ins call the gateway, so they can't use an endpoint.
- It can't set `provider` or `fallback_models`. A Job whose Agents all use endpoints, or
  `auth: none`, needs no Plural API key.

This is how you check a trained model against the Benchmark you used for the baseline;
see [Training and RL](../running/training.md).

Local servers often answer to a name they don't have, so Plural first asks the server
what it has loaded:

```console
$ plural run -b support-triage -a local
Agent local runs a local model you have not accepted yet:
  server: ollama 0.12.0 at http://localhost:11434/v1
  requested: qwen3:8b
  weights: ollama:qwen3:8b@500a1f067a9f
  parameters: 8.2B
  quantization: Q4_K_M
  fingerprint: SHA256:Rtzr8m0c... (from the model the server reports loaded)
Is this the model you mean to evaluate? [y/N]:
```

Plural remembers a fingerprint you accept, as SSH remembers a host key, and asks again
when it changes. `plural run --yes` skips the question; in Python, pass
`Job(..., allow_local_models=True)`.

:::details How the fingerprint works
Plural reads Ollama's, vLLM's, llama.cpp's, and LM Studio's reports of the loaded
model. For `mlx_lm.server` and other servers, it fingerprints the model by its answers
to a few fixed prompts. When the server runs on this machine, Plural also reads the
named weights from the Hugging Face cache and counts their parameters, and warns when
name and weights disagree. A remote server is identified by its answers alone.

A changed fingerprint says whether the weights or only the server version changed.
A model that answers exactly like one you accepted under another name stops the run.
Each Trial records
`TrialResult.model_identity`, and Plural checks the fingerprint again before each
Trial, failing one whose model changed mid-Job. This makes a mislabeled run visible;
it can't prove what a server you don't control runs.

An endpoint's calls bypass Plural, so they never appear on the **Usage** page or draw
on credits. The Trial still records tokens from the `usage` the server returns. A
server on this machine or a private network costs $0; a remote server's cost is left
unreported. To have calls observed, an organization admin can add the server under
**Organization → Providers → Endpoints**; calls the gateway routes there are recorded
with `billing="organization"` and a reference cost.
:::

## Keep a long episode in context

A long episode outgrows any context window. A **context policy**, set in
`harness_config.context`, says how the Harness keeps it within bounds:

```yaml
harness_config:
  context:
    strategy: summarize     # window, summarize, or none
    max_tokens: 20000       # compact once the context is over this
    keep_last_turns: 6      # the latest turns stay as they are
    summary_instructions: >
      Keep the standing orders, the supplier accounts, and what is still pending.
```

`window` drops the oldest turns; `summarize` replaces them with a summary the Agent's
own model writes, billed to the Agent. The instructions and latest turns always stay.
By default a summary keeps the task, the decisions made, and anything pending. With no
policy, the Harness keeps everything.

Validation refuses a strategy the Harness doesn't carry out. The native loop carries
out all three. Built-ins manage their own context, so they accept only `none`. A
custom Harness accepts none until it declares them with `context_strategies`. An
older Agent with `context:` at the top level still loads as `harness_config.context`,
with the same hash.

Each compaction is recorded, and a Checkpoint holds the context as it stood, so a
Fork or resumed Trial continues from it. When a compaction lost something the Agent
needed, `plural job inspect` names the cause `context` and tests it with a Fork.

## Change what a tool says

Every Agent reads the same action descriptions, but Agents differ in how they read
them. `tool_overrides` rewrites a description, or hides a tool, for one Agent alone:

```yaml
name: quote-bot
version: 1.1.0
model: openai/gpt-5.6-luna
tool_overrides:
  check_schedule: >-
    The earliest delivery date the mill can meet. Check it before every quote.
  reveal_answer:
    hidden: true
```

A string replaces the description; `hidden: true` leaves the tool out of what the
model is offered. Either is part of the Agent's content hash, and the Environment is
untouched. A call to a hidden tool is recorded as a step with `unknown_action`, never
run, and the model is told the action doesn't exist. External Agents describe their
own tools. `plural agent revise` writes overrides when a confirmed Finding blames a
tool; see [Find out why an Agent fails](../running/inspector.md).

## Give the Agent credentials

When an App acts as a user of a real system, such as a CRM, it needs that user's
token. The Agent says which tokens it needs, and **each person saves their own**, so
you and a coworker can run the same Agent each as yourselves. Every Trial records
whose token acted.

```yaml
name: sales-bot
version: 0.1.0
model: openai/gpt-5.6
credentials:
  CRM_TOKEN:
    scopes: [read:accounts, write:opportunities]
    description: Your Salesforce token.
```

Use the name the App declares. Save your value once, from the CLI or under
**Credentials** on your Profile:

```bash
plural secret set CRM_TOKEN --for agent
```

Values are encrypted, and only you can use yours. A value reaches only the process
that runs the Apps, never the model, its Harness, the project, or the Trial. A run
stops early when an App needs an undeclared credential or scope, or you have no
value.

:::details Where a value comes from, and what a Trial records
`plural run` uses a value saved to your account, then one exported in your
environment. CI signs in with a project API key and can't read saved credentials, so
export them there. In Python, pass them by Agent name:
`Job(task, [agent], credentials={"sales-bot": {"CRM_TOKEN": token}})`.
`plural secret list --for agent` shows your saved names, and
`plural secret delete NAME --for agent` deletes one.

Per credential, a Trial records the App, the Agent and revision, the scopes, the
source (`hosted`, `environment`, or `provided`), a short fingerprint of the value, and
who saved it. `plural trial show` prints it. `scopes` is what you declare; the issuing
system enforces what the token can really do.
:::

## Evaluate the Agent

Run a saved Agent on a Task, or try a model without saving one. Add `--dry-run` to see
the plan without calling a model:

```bash
plural run --task ticket-1 --agent support-assistant
plural run --task ticket-1 --model openai/gpt-5.6-luna
```

Every run is a new Job, recorded under `.plural/jobs/`, and with `--record` in the
hosted project. Model calls go through the Plural gateway, so a live run needs a
Plural API key. In Python:

```python
from plural import Job

result = Job(task, agents=[agent], client=client).run()
```

To compare Agents across many Tasks, use a [Benchmark](benchmarks.md). To turn
conversations an agent already had into Tasks, see
[Start from traces](../start/from-traces.md).

Change one thing at a time (the model, the instructions, or the Harness) so you know
what caused a difference. Run repeated attempts, and read the actions and the
grader's evidence, not just the score. Leave `fallback_models` unset when comparing
models, or another model can quietly finish the work and take the credit. Provider
setup is in [Providers and integrations](../reference/integrations.md).
