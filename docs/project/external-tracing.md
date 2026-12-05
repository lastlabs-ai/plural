---
route: /docs/project/external-tracing
title: "Trace an External Agent"
order: 67
description: Register an agent built with any framework, trace its runs to Plural from wherever it runs, and evaluate it on your Tasks with nothing to rewrite.
audience: all
nav: true
nav_group: Build
outcome: Your agent is registered with Plural, its runs are traced with the fields you chose, and the same code answers Plural Jobs as an External Agent.
---
# Trace an External Agent

An agent built with LangGraph, the OpenAI Agents SDK, or your own code can stay where
it runs. Add `plural[external]`, one config file, and a line or two of setup, and
Plural records each run as a trace. Point a Job at the same service and it becomes an
[External Agent](external-agents.md), scored on your Tasks.

```bash
pip install "plural[external]"
```

This is the agent's half of Plural: the config, a tracer, framework adapters, and an
endpoint that takes episodes from Jobs. It never needs your Tasks, Verifiers, or Apps.

## 1. Generate the config

```bash
plural agent init support-bot --config --model acme/support-v3 \
  --external https://agents.acme.dev/plural
```

This writes `plural-agent.yaml`, with a comment on every field. Commit it beside the
agent:

```yaml
agent:
  name: support-bot
  version: 0.1.0
  model: acme/support-v3
  url: https://agents.acme.dev/plural
  signing_key: SUPPORT_BOT_SIGNING_KEY
  ca_bundle: null

plural:
  api_key: PLURAL_API_KEY
  project: null
  api_url: null

tracing:
  enabled: true
  production: true
  sample_rate: 1.0
  flush: end
  capture:
    messages: true
    system_prompt: true
    reasoning: true
    tool_arguments: true
    tool_results: true
    usage: true
    metadata: true
  redact: []
  max_trace_bytes: 4000000
  tags: {}
```

The file names variables and secrets, never values. `plural.api_key` is the variable
holding your Plural API key. `agent.signing_key` is the secret the Job's project keeps
the signing key in; it defaults to the agent's name and can't start with `PLURAL_`. The
service reads the same key from `PLURAL_SIGNING_KEY`. The tracer reads
`plural-agent.yaml` from the working directory, or the path in `PLURAL_AGENT_CONFIG`.

Every trace carries its id, `agent.name` and `agent.version`, start and end times,
status, and each step's source, time, and model. `capture` decides the rest: message
text, the system prompt, model reasoning, tool arguments and results, each model
call's tokens, cost, and latency (`usage`), and values from `run.metadata(...)`. A
field turned off never leaves your service. `redact` takes regular expressions and
replaces every match with `[REDACTED]`; your API key and signing key are always
redacted. A trace over `max_trace_bytes` keeps its first steps and says how many it
dropped.

`flush` decides when the trace is sent: `end`, the default, once the run finishes;
`interval:5` also every 5 seconds; `steps:10` also every 10 steps. An earlier write is
marked in progress and replaced by the next; the final one can't be replaced. Writes
run on a background thread. Call `tracer().flush()` before a short-lived process
exits.

:::details Override the file per deploy or per run
| Variable | Overrides |
| --- | --- |
| `PLURAL_TRACE_ENABLED` | `tracing.enabled` |
| `PLURAL_TRACE_PRODUCTION` | `tracing.production` |
| `PLURAL_TRACE_SAMPLE_RATE` | `tracing.sample_rate` |
| `PLURAL_TRACE_FLUSH` | `tracing.flush` |
| `PLURAL_AGENT_VERSION` | `agent.version`, for setting it on each release |

In code, `tracer().run(flush="steps:5", capture={"tool_results": False})` changes one
run only.
:::

## 2. Register the agent

```bash
plural agent key
export PLURAL_API_KEY=... PLURAL_SIGNING_KEY=whsec_...
plural agent register
plural agent check
```

`register` creates the Agent in your project from the config, or adds a revision when
the version or URL changed; it needs `agent.url` and `agent.model`. `check` confirms
the config loads, the API key is set, the Agent is registered, and the service answers
a signed ping. Whoever runs Jobs then pulls the Agent and stores the same key:

```bash
plural agent pull support-bot
plural secret set SUPPORT_BOT_SIGNING_KEY
```

Production tracing needs `PLURAL_API_KEY` wherever the agent runs; without it the
tracer refuses to start and names the variable. With `production: false`, only the
episodes of Plural Jobs are traced, sent to the Job with each episode's own token, so
the service needs no API key.

## 3. Trace the agent

Each adapter turns a framework's run into one trace, with its model calls, tool calls,
and final answer. Every adapter takes an optional `Tracer`, and otherwise uses
`tracer()`, the one for `plural-agent.yaml`.

=== "OpenTelemetry"

    For any framework that emits OpenTelemetry spans, including OpenLLMetry and
    OpenInference instrumentations:

    ```python
    from plural.external import otel

    otel.instrument()
    ```

    This adds a span processor to the global tracer provider, installing one if there
    is none. It reads the GenAI semantic conventions, OpenLLMetry's `gen_ai.prompt`,
    and OpenInference's `llm.input_messages`. Each root span is one run; one that ends
    in error is a failed run.

=== "LangChain and LangGraph"

    ```python
    from plural.external.langchain import PluralCallbackHandler

    graph.invoke(state, config={"callbacks": [PluralCallbackHandler()]})
    ```

    The final answer is the last AI message of a LangGraph state, or the chain's
    `output`, `answer`, or `result`.

=== "OpenAI Agents SDK"

    ```python
    from plural.external import openai_agents

    openai_agents.install()
    ```

=== "Anything else"

    Record the run yourself, as the adapters do underneath:

    ```python
    from plural.external import ToolCall, tracer

    with tracer().run(input=question) as run:
        reply = client.chat.completions.create(model=model, messages=messages)
        run.llm(
            model=model,
            messages=messages,
            output=reply.choices[0].message.content,
            tool_calls=[ToolCall(id="c1", name="lookup", arguments={"id": 42})],
            usage={"prompt_tokens": 812, "completion_tokens": 64},
        )
        run.tool("lookup", arguments={"id": 42}, result=order, call_id="c1")
        run.finish(answer)
    ```

    A run that raises is recorded as failed, with the error.

## 4. Take episodes from Jobs

To evaluate the agent on Tasks, serve the episode endpoint at `agent.url`:

```python
from plural.external import serve


def work(episode, run):
    return my_agent.invoke(episode.task.instructions)


app = serve.app(work)  # uvicorn service:app
```

In an existing FastAPI or Starlette app, mount `serve.endpoint(work)` on a `POST`
route instead. The endpoint checks signatures, answers pings, and runs `work` in the
background for each episode; what it returns is the agent's answer. Inside `work`,
every adapter records into that episode's run, so the trace reaches the Job with
nothing more to set up.

Use `episode.act(...)` when the Environment has Apps. With no Apps, the answer is all
there is to score: a Verifier compares
[`episode.answer`](verifiers.md#check-the-final-answer) with the Task's answer key,
`episode.expected`. [Connect an External Agent](../guides/connect-external-agent.md)
walks through a Benchmark of such Tasks.

## What the Trial shows

On a Trial's Trajectory tab, **Observed by Plural** shows every action through the App
host, which is what the score comes from. **Agent's own trace** shows the agent's
prompts, model calls, tool calls, and answer. Plural can't verify that one, so the
Overview lists every disagreement; see
[What the results show](external-agents.md#what-the-results-show). Production traces
appear under **Traces**, linked to the registered Agent.

Neither key is ever written to a trace, and nothing that grades, such as scores, App
State, or Verifier code, reaches the agent.
