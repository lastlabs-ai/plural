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

Create one Agent per setup and run them all on the same Tasks with the same grading,
so any difference in the results comes from the Agent. An Agent only ever sees the Task's instructions and what its actions return,
never the score, the App State, or anything the grader knows.

## Find a model

```bash
plural model list
```

Signed out, you see the catalog bundled with Plural. In an organization, you see the
models it offers: its own endpoints, its private models, and any an admin allowed, or
the whole catalog if it has set none of these. `plural model list --all` shows every
catalog model, marking the ones your organization refuses for runs and gateway calls as
`not permitted`. The web app's model Catalog shows model cards and prices; from Python,
`Client().catalog.models()` lists the same catalog.

## Create your Agent

In a project, an Agent is a folder under `agents/` holding one `agent.yaml`. In Python,
`Agent(...)` takes the same fields.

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

Task instructions describe *this* assignment; Agent instructions describe how to
approach work in general. Keep them clear, avoid conflicting rules, and say when to
stop.

Check it, then save a private revision to your hosted project, with any project
Harness it uses that is not hosted yet. Pushing never makes anything public:

```bash
plural agent validate support-assistant
plural agent push support-assistant --with-deps
```

The other fields:

- `name` matches the folder name and the hosted slug; `title` sets a display name.
- `harness` names a Harness in `harnesses/` or a built-in (`claude-code`, `codex`), and
  `harness_config` sets its options, over the Harness's own `config:`. See
  [Harnesses](harnesses.md#build-a-custom-harness).
- `secrets` grants a subset of the variable names a custom Harness declares.
- `auth: none` marks an Agent whose Harness never calls a model.
- `endpoint` and `endpoint_key` point at your own model server; see
  [Use your own endpoint](#use-your-own-endpoint).
- `external` points at an agent service you run yourself; see
  [External Agents](external-agents.md).

Model keys and other credentials are never written in `agent.yaml`; the Job supplies
model authentication.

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
- `endpoint_key`, optional, names the secret holding the server's key. Export it, or
  store it with `plural secret set NAME`. It is sent only as the bearer token, and a
  missing value stops the run before it starts.
- Only the native Harness, or a custom one calling `agent.complete`, can use an
  endpoint. It can't set `provider` or `fallback_models`.
- A Job whose Agents all use endpoints, or `auth: none`, needs no Plural API key.

This is how you check a trained model against the Benchmark you used for the baseline;
see [Training and RL](../running/training.md).

Local servers often answer to a name they don't have, so before the first run Plural
asks the server what it has loaded and shows you the server, the weights, and a
fingerprint. It remembers a fingerprint you accept, as SSH remembers a host key, and
asks again when it changes. `plural run --yes` skips the question; in Python, pass
`Job(..., allow_local_models=True)`.

:::details How the fingerprint works, and what an endpoint costs
Plural reads Ollama's, vLLM's, llama.cpp's, and LM Studio's reports of the loaded
model. For other servers, such as `mlx_lm.server`, it fingerprints the model by its
answers to a few fixed prompts. For a server on this machine, it also reads the named
weights from the Hugging Face cache and warns when name and weights disagree.

A changed fingerprint says whether the weights or only the server version changed. A
model that answers exactly like one you accepted under another name stops the run.
Each Trial records `TrialResult.model_identity`, and a Trial whose model changed
mid-Job fails. This makes a mislabeled run visible; it can't prove what a server you
don't control runs.

An endpoint's calls never appear on the **Usage** page or draw on credits. The Trial
records tokens from the server's `usage`; cost is $0 for a server on this machine or a
private network, and unreported for a remote one. To have calls observed, an
organization admin can add the server under **Organization → Providers → Endpoints**,
and calls routed there are recorded with `billing="organization"` and a reference
cost. A Trial whose Agent calls its own endpoint has model calls
[`direct`](runtimes.md#verified), so it isn't Verified; one routed through an
organization endpoint is `plural_gateway`, since the gateway logs its calls.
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
With no policy, the Harness keeps everything.

The native loop carries out all three strategies; built-ins manage their own context
and accept only `none`; a custom Harness accepts those it declares with
`context_strategies`. Validation refuses any other. An older Agent with `context:` at
the top level still loads, with the same hash.

Each compaction is recorded, and a Checkpoint holds the context as it stood, so a Fork
or resumed Trial continues from it. When a compaction lost something the Agent needed,
`plural job inspect` names the cause `context` and tests it with a Fork.

## Change what a tool says

`tool_overrides` rewrites an action's description, or hides it, for one Agent alone:

```yaml
tool_overrides:
  check_schedule: >-
    The earliest delivery date the mill can meet. Check it before every quote.
  reveal_answer:
    hidden: true
```

Either is part of the Agent's content hash, and the Environment is untouched. A call
to a hidden tool is recorded as an `unknown_action` step, never run, and the model is
told the action doesn't exist. External Agents describe their own tools.
`plural agent revise` writes overrides when a confirmed Finding blames a tool; see
[Find out why an Agent fails](../running/inspector.md).

## Give the Agent credentials

When an App acts as a user of a real system, such as a CRM, it needs that user's
token. The Agent says which tokens it needs, and **each person saves their own**, so
you and a coworker can run the same Agent each as yourselves. Every Trial records
whose token acted.

```yaml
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
stops early when an App needs an undeclared credential or scope, or you have no value.

:::details Where a value comes from, and what a Trial records
`plural run` uses a value saved to your account, then one exported in your
environment. CI signs in with a project API key and can't read saved credentials, so
export them there. In Python, pass them by Agent name:
`Job(task, [agent], credentials={"sales-bot": {"CRM_TOKEN": token}})`.
`plural secret list --for agent` and `plural secret delete NAME --for agent` manage
your saved values.

Per credential, `plural trial show` prints the App, the Agent and revision, the scopes,
the source (`hosted`, `environment`, or `provided`), a short fingerprint of the value,
and who saved it. The issuing system, not `scopes`, decides what the token can do.
:::

## Evaluate the Agent

Run a saved Agent on a Task, or try a model without saving one. Add `--dry-run` to see
the plan without calling a model:

```bash
plural run --task ticket-1 --agent support-assistant
plural run --task ticket-1 --model openai/gpt-5.6-luna
```

Every run is a new Job, recorded under `.plural/jobs/`, and with `--record` in the
hosted project. A live run needs a Plural API key. In Python,
`Job(task, agents=[agent]).run()`.

To compare Agents across many Tasks, use a [Benchmark](benchmarks.md). To turn
conversations an agent already had into Tasks, see
[Start from traces](../start/from-traces.md).

Change one thing at a time, run repeated attempts, and read the grader's evidence,
not just the score. Leave
`fallback_models` unset when comparing models, or another model can quietly finish the
work and take the credit.
