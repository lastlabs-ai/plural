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
<!-- examples: first-project -->

# Agents

An **Agent** is a contestant: a model from the catalog, plus the instructions you give
it. It is what you evaluate, and what a leaderboard ranks.

```bash
plural agent init support-assistant --model openai/gpt-5.6-luna
```

```yaml
# agents/support-assistant/agent.yaml
name: support-assistant
model: openai/gpt-5.6-luna
instructions: >-
  Inspect the ticket and follow its support policy. Categorize it, draft a reply,
  and resolve it. Stop when the ticket is done.
```

```bash
plural agent validate support-assistant
plural run --task ticket-1 --agent support-assistant --dry-run
```

`init` creates `agent.yaml`, `validate` checks it, and `--dry-run` shows the plan
without a call to the model. Every Agent also has a [Harness](harnesses.md), the loop
it plays through. With `harness` unset, Plural uses its own loop.

Make one Agent per setup, and run all of them on the same Tasks and Verifiers. Then a
difference in results comes from the Agent. An Agent sees only the Task's instructions
and what its actions return. It never sees the score, the App
State, or anything a [Verifier](verifiers.md) knows.

## Find a model

```bash
plural model list
```

Signed out, you see Plural's own catalog. In an organization, you see its own
endpoints, its private models, and any model an admin allowed. If it set none of these,
you see the whole catalog. `plural model list --all` shows every catalog model.
It marks as `not permitted` each model your organization refuses for runs and gateway
calls. The model Catalog on the website shows model cards and prices. In Python,
`Client().catalog.models()` lists the same catalog.

## Create your Agent

In Python, `Agent(...)` takes the same fields as `agent.yaml`.

Task instructions describe one assignment. Agent instructions describe how to work in
general. Keep them clear, avoid rules that conflict, and say when to stop.

Push the Agent to save a private revision to your hosted project. `--with-deps` also
pushes each project Harness it uses that isn't hosted. A push never makes anything
public:

```bash
plural agent push support-assistant --with-deps
```

The other fields:

- `name` matches the folder name and the hosted slug. `title` sets a display name.
- `harness` names a Harness in `harnesses/`, or a built-in (`claude-code`, `codex`).
  `harness_config` sets its options, over the Harness's own `config:`. See
  [Harnesses](harnesses.md#build-a-custom-harness).
- `secrets` grants a subset of the variable names that a custom Harness declares.
- `auth: none` marks an Agent whose Harness never calls a model.
- `endpoint` and `endpoint_key` point at your own model server. See
  [Use your own endpoint](#use-your-own-endpoint).
- `external` points at a service that runs your agent. See
  [External Agents](external-agents.md).

`agent.yaml` never holds model keys or other credentials. The Job supplies model
authentication.

## Use your own endpoint

Give the Agent an OpenAI-compatible server to use your own provider key, a local
model, or a model that isn't in the catalog. That can be your
provider's API, such as `https://api.openai.com/v1`, or a server on your machine. Its
calls go there directly, not through the Plural gateway. The run works the same, and
its Trials show Not verified, because Plural has no copy of the calls:

```yaml
# agents/support-tuned/agent.yaml
name: support-tuned
model: support-tuned-v3
endpoint: https://models.example.com/v1
endpoint_key: TUNED_API_KEY
instructions: Follow the support policy and finish the ticket.
```

- `model` is the name your server expects. Plural doesn't check it in the catalog.
- Plural calls `{endpoint}/chat/completions`, which the Runtime must be able to reach.
- `endpoint_key`, optional, names the secret with the server's key. Export it, or store
  it with `plural secret set NAME`. Plural sends it only as the bearer token. A missing
  value stops the run before it starts.
- Only the native Harness, or a custom one that calls `agent.complete`, can use an
  endpoint. Such an Agent can't set `provider` or `fallback_models`.
- A Job whose Agents all use endpoints or `auth: none` needs no Plural API key.

Use this to check a trained model against your baseline's Benchmark. See
[Training and RL](../running/training.md).

A local server often answers to a name it doesn't have. So before the first run, Plural
asks it what it has loaded. It shows you the server, the weights, and a fingerprint.
It remembers a fingerprint you accept, as SSH remembers a host key, and asks again when
it changes. `plural run --yes` skips the question. In Python,
pass `Job(..., allow_local_models=True)`.

:::details How the fingerprint works, and what an endpoint costs
Plural reads what Ollama, vLLM, llama.cpp, and LM Studio report about the loaded model.
For other servers, such as `mlx_lm.server`, it fingerprints the model by its answers to
a few fixed prompts. On this machine, it also reads the named weights from the Hugging
Face cache, and warns when they don't match the name.

A changed fingerprint says whether the weights or only the server version changed. A
run stops when a model answers exactly like one you accepted under another name. Each
Trial records `TrialResult.model_identity`, and a Trial fails when its model changed
during the Job. This makes a mislabeled run visible, but can't prove what a server you
don't control runs.

An endpoint's calls never show on the **Usage** page, and never use credits. The Trial
records tokens from the server's `usage`. The cost is $0 for a server on this machine
or a private network, and unreported for a remote one. To have calls observed, an
organization admin adds the server under **Organization → Providers → Endpoints**.
Plural records calls routed there with `billing="organization"` and a reference cost.

A Trial whose Agent calls its own endpoint has [`direct`](runtimes.md#verified) model
calls, so it isn't Verified. Through an organization endpoint, the calls are
`plural_gateway`, because the gateway logs them.
:::

## Keep a long episode in context

A long episode outgrows any context window. A **context policy**, set in
`harness_config.context`, says how the Harness keeps the context within a limit:

```yaml
# part of agents/support-assistant/agent.yaml
harness_config:
  context:
    strategy: summarize
    max_tokens: 20000
    keep_last_turns: 6
    summary_instructions: >
      Keep each ticket's id, its category, and what is still pending.
```

Once the context is over `max_tokens`, `window` drops the oldest turns. `summarize`
replaces them with a summary that the Agent's own model writes, billed to the Agent.
`none`, the default, keeps everything. Both need `max_tokens`, 1000 or more. The
instructions and the last `keep_last_turns` turns (4 by default) always stay.

The native loop carries out all three strategies. Built-ins manage their own context,
and accept only `none`. A custom Harness accepts the strategies that it declares with
`context_strategies`. Validation refuses any other. An older Agent with `context:` at
the top level still loads, with the same hash.

Plural records each compaction. A checkpoint holds the context as it stood, so a fork
or a resumed Trial continues from it. When a compaction lost something the Agent
needed, `plural job inspect` names the cause `context` and tests it with a fork.

## Change what a tool says

`tool_overrides` changes the description of an action, or hides it, for one Agent:

```yaml
# part of agents/support-assistant/agent.yaml
tool_overrides:
  categorize: Assign billing, technical, or account after inspect_ticket.
  draft_response:
    hidden: true
```

Both change the Agent's content hash, not the Environment. Plural
records a call to a hidden tool as an `unknown_action` step, and never runs it. The
model is told that the action doesn't exist. External Agents describe their own tools.
`plural agent revise` writes overrides when a confirmed finding blames a tool. See
[Find out why an Agent fails](../running/inspector.md).

## Give the Agent credentials

When an App acts as a user of a real system, such as a CRM, it needs that user's token.
The Agent says which tokens it needs, and **each person saves their own**. So you and a
coworker can run the same Agent, each as yourself. Every Trial records whose token
acted.

```yaml
# part of agents/support-assistant/agent.yaml
credentials:
  CRM_TOKEN:
    scopes: [read:accounts, write:opportunities]
    description: Your Salesforce token.
```

Use the name that the App declares. Save your value one time, from the CLI or under
**Credentials** on your Profile:

```bash
plural secret set CRM_TOKEN --for agent
```

Plural encrypts the values, and only you can use yours. A value reaches only the
process that runs the Apps, never the model, its Harness, the project, or the Trial. A
run stops early when an App needs an undeclared credential or scope, or you have no
value.

:::details Where a value comes from, and what a Trial records
`plural run` uses a value saved to your account, and then one exported in your shell.
CI signs in with a project API key and can't read saved credentials, so export them
there. In Python, pass them by Agent name:
`Job(task, [agent], credentials={"sales-bot": {"CRM_TOKEN": token}})`.
`plural secret list --for agent` and `plural secret delete NAME --for agent` manage
your saved values.

For each credential, `plural trial show` prints the App, the Agent and its revision,
and the scopes. It also prints the source (`hosted`, `environment`, or `provided`), a
short fingerprint of the value, and who saved it. The system that issued the token
decides what it can do, not `scopes`.
:::

## Evaluate the Agent

Run a saved Agent, or try a model without saving one:

```bash
plural run --task ticket-1 --agent support-assistant
plural run --task ticket-1 --model openai/gpt-5.6-luna
```

Every run is a new Job, saved under `.plural/jobs/`, and recorded in the hosted
project when the folder is connected. A run through Plural's gateway needs a Plural API
key; one with your own endpoint doesn't. In Python, use
`Job(task, agents=[agent]).run()`.

To compare Agents across many Tasks, use a [Benchmark](benchmarks.md). To turn
conversations that your agent already had into Tasks, see
[Start from traces](../start/from-traces.md).

Change one thing at a time, and run repeated attempts. Read the Verifier's evidence,
not only the score. Leave `fallback_models` unset when you compare models, or another
model can finish the work and get the credit.
