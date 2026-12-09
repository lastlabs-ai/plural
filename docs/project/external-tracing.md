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
it runs. Add `plural[external]` and one config file, and Plural records each run as a
trace. Point a Job at the same service and it becomes an
[External Agent](external-agents.md), scored on your Tasks. The agent never needs your
Tasks, Verifiers, or Apps.

```bash
pip install "plural[external]"
```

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
  production: false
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

The file names variables and secrets, never values: `plural.api_key` is the variable
holding your Plural API key, and `agent.signing_key` the secret the Job's project keeps
the signing key in (it can't start with `PLURAL_`). The service reads the same key from
`PLURAL_SIGNING_KEY`. The tracer reads the file from the working directory, or the path
in `PLURAL_AGENT_CONFIG`.

Every trace carries its id, the agent's name and version, times, status, and each
step's source, time, and model. `capture` decides the rest; a field turned off never
leaves your service. `usage` is each model call's tokens, cost, and latency, and
`metadata` the values from `run.metadata(...)`. `redact` takes regular expressions and
replaces every match with `[REDACTED]`; your API key and signing key are always
redacted. A trace over `max_trace_bytes` keeps its first steps and says how many it
dropped.

`flush` sends the trace at the `end` of the run, and with `interval:5` or `steps:10`
also every 5 seconds or 10 steps; each earlier write is replaced by the next, and the
final one is immutable. Writes run on a background thread, so call `tracer().flush()`
before a short-lived process exits.

:::details Override the file per deploy or per run
`PLURAL_TRACE_ENABLED`, `PLURAL_TRACE_PRODUCTION`, `PLURAL_TRACE_SAMPLE_RATE`, and
`PLURAL_TRACE_FLUSH` override the matching `tracing` fields, and
`PLURAL_AGENT_VERSION` overrides `agent.version`, for setting it on each release. In
code, `tracer().run(flush="steps:5", capture={"tool_results": False})` changes one run
only.
:::

## 2. Register the agent

```bash
plural agent key
export PLURAL_API_KEY=... PLURAL_SIGNING_KEY=whsec_...
plural agent register
plural agent check
```

`register` creates the Agent in your project from the config, or adds a revision when
the version or URL changed. `check` confirms the config loads, the API key is set, the
Agent is registered, and the service answers a signed ping. Whoever runs Jobs then
pulls the Agent and stores the same key:

```bash
plural agent pull support-bot
plural secret set SUPPORT_BOT_SIGNING_KEY
```

With `production: false`, the default, only the episodes of Plural Jobs are traced,
sent to the Job with each episode's own token, and no API key is needed. Set
`production: true` to trace runs outside Jobs too; it needs `PLURAL_API_KEY`
wherever the agent runs, or the tracer refuses to start.

## 3. Trace the agent

Each adapter turns a framework's run into one trace, with its model calls, tool calls,
and final answer, using `tracer()`, the one for `plural-agent.yaml`, unless you pass a
`Tracer`.

=== "OpenTelemetry"

    ```python
    from plural.external import otel

    otel.instrument()
    ```

    This adds a span processor to the global tracer provider, installing one if there
    is none. It reads the GenAI semantic conventions, OpenLLMetry, and OpenInference.
    Each root span is one run; one that ends in error is a failed run.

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
background for each episode; what it returns is the agent's answer. Every adapter
inside `work` records into that episode's run, so the trace reaches the Job with
nothing more to set up.

Use `episode.act(...)` when the Environment has Apps. With no Apps, a Verifier
compares [`episode.answer`](verifiers.md#check-the-final-answer) with the Task's answer
key, `episode.expected`; see
[Bring your own agent](../guides/connect-external-agent.md).

## What the Trial shows

On a Trial's Trajectory tab, **Observed by Plural** shows every action through the App
host, which is what the score comes from. **Agent's own trace** shows the agent's
prompts, model calls, tool calls, and answer; Plural can't verify it, so the Overview
lists every disagreement (see
[What the results show](external-agents.md#what-the-results-show)). Production traces
appear under **Traces**, linked to the registered Agent. Neither key is ever written to
a trace.
