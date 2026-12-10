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

Use this page to send a trace of each run of your agent to Plural, from wherever it
runs. Your agent can use any framework.

```bash
pip install "plural[external]"
plural agent init support-bot --config --model acme/support-v3 \
  --external https://agents.acme.dev/plural
```

These commands install the tracer and write a commented `plural-agent.yaml`. A Job can then run the
same service as an [External Agent](external-agents.md).

## 1. Read the config

Commit the file beside your agent:

```yaml
# plural-agent.yaml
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

The file names variables and secrets, never values. `plural.api_key` names the
variable with your Plural API key. `agent.signing_key` names the Job project's secret
with the signing key, and can't start with `PLURAL_`. The service reads that key from
`PLURAL_SIGNING_KEY`. The tracer reads the file from the working
directory, or from `PLURAL_AGENT_CONFIG`.

Every trace has its id, the Agent's name and version, times, status, and each step's
source, time, and model. `capture` decides the rest. A field turned off never leaves
your service:

- `usage` is each model call's tokens, cost, and latency.
- `metadata` is the values from `run.metadata(...)`.
- `redact` replaces each match of its regular expressions with `[REDACTED]`. Your keys
  are always redacted.
- A trace over `max_trace_bytes` keeps its first steps and says how many it dropped.

`flush: end` sends the trace when the run ends. `interval:5` or `steps:10` also sends it
every 5 seconds or 10 steps. Each write replaces the last, and the final one is
immutable. Writes run on a background thread, so call `tracer().flush()` before a
short process exits.

:::details Override the file per deploy or per run
`PLURAL_TRACE_ENABLED`, `PLURAL_TRACE_PRODUCTION`, `PLURAL_TRACE_SAMPLE_RATE`, and
`PLURAL_TRACE_FLUSH` override the matching `tracing` fields. `PLURAL_AGENT_VERSION`
overrides `agent.version` on each release. In code,
`tracer().run(flush="steps:5", capture={"tool_results": False})` changes one run only.
:::

## 2. Register your agent

```bash
plural agent key
export PLURAL_API_KEY=YOUR_API_KEY PLURAL_SIGNING_KEY=YOUR_SIGNING_KEY
plural agent register
plural agent check
```

`register` creates the Agent from the config, or adds a revision when the version or
URL changed. `check` confirms that the config loads, the API key is set, the Agent is
registered, and the service answers a signed ping. Whoever runs Jobs then pulls
the Agent and stores the key:

```bash
plural agent pull support-bot
plural secret set SUPPORT_BOT_SIGNING_KEY
```

With `production: false`, the default, Plural traces only the episodes of Jobs. Each
trace goes to the Job with the episode's token, and needs no API key. Set
`production: true` to trace runs outside Jobs too. The tracer then refuses to start
without `PLURAL_API_KEY`.

## 3. Trace your agent

Each adapter turns a framework's run into one trace with its model calls, tool calls,
and answer. It uses `tracer()`, from `plural-agent.yaml`, unless you pass a
`Tracer`.

=== "OpenTelemetry"

    ```python
    from plural.external import otel

    otel.instrument()
    ```

    This adds a span processor to the global tracer provider. It installs a provider
    if there is none. It reads the GenAI semantic conventions, OpenLLMetry, and
    OpenInference. Each root span is one run, and failed if it ends in error.

=== "LangChain and LangGraph"

    ```python
    from langchain_core.runnables import RunnableLambda
    from plural.external.langchain import PluralCallbackHandler

    chain = RunnableLambda(lambda question: {"answer": question.upper()})
    chain.invoke("Where is my parcel?", config={"callbacks": [PluralCallbackHandler()]})
    ```

    Pass it to a LangGraph `graph.invoke` in the same way. The final answer is the last
    AI message of a LangGraph run, or the chain's `output`, `answer`, or `result`.

=== "OpenAI Agents SDK"

    ```python
    from plural.external import openai_agents

    openai_agents.install()
    ```

=== "Anything else"

    <!-- example: not run, calls a model -->
    ```python
    from openai import OpenAI
    from plural.external import ToolCall, tracer

    model = "openai/gpt-5.6-luna"
    messages = [{"role": "user", "content": "Where is order 42?"}]
    with tracer().run(input=messages[0]["content"]) as run:
        reply = OpenAI().chat.completions.create(model=model, messages=messages)
        run.llm(
            model=model,
            messages=messages,
            output=reply.choices[0].message.content,
            tool_calls=[ToolCall(id="c1", name="lookup", arguments={"id": 42})],
            usage={"prompt_tokens": 812, "completion_tokens": 64},
        )
        run.tool("lookup", arguments={"id": 42}, result={"status": "shipped"}, call_id="c1")
        run.finish("Order 42 has shipped.")
    ```

    A run that raises is failed, with the error.

## 4. Take episodes from Jobs

To run your agent on Tasks, serve the episode endpoint at `agent.url`:

```python
# service.py
from plural.external import serve


def work(episode, run):
    return my_agent.invoke(episode.task.instructions)


app = serve.app(work)  # uvicorn service:app
```

In an existing FastAPI or Starlette service, mount `serve.endpoint(work)` on a `POST`
route instead. The endpoint checks signatures and answers pings. It runs `work` in the
background for each episode, and its return value is the answer. Adapters inside
`work` record into that episode's run, which goes to the Job.

Use `episode.act(...)` when the Environment has Apps. With no Apps, a Verifier compares
[`episode.answer`](verifiers.md#check-the-final-answer) with the Task's answer key,
`episode.expected`, as in [Bring your own agent](../guides/connect-external-agent.md).

## What the Trial shows

On a Trial's Trajectory tab, **Observed by Plural** shows every action through the App
host. The score comes from it. **Agent's own trace** shows the service's prompts,
model calls, tool calls, and answer. Plural can't verify that trace, so the Overview
lists each disagreement as an
[integrity flag](external-agents.md#what-the-results-show). Production traces appear
under **Traces**, linked to the registered Agent. No trace ever holds either key.
