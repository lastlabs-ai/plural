---
route: /docs/project/external-agents
title: "External Agents"
order: 66
description: Evaluate an agent that already runs as its own service. Plural calls it once per episode, observes every action it takes, and scores its answer.
audience: all
nav: true
nav_group: Build
outcome: You can point an Agent at your own agent service, run it on your Tasks, and read what Plural observed next to what the agent reported.
---
<!-- examples: drawings -->
# External Agents

An **External Agent** is your agent, running as its own web service. Use this page to
run that service on your Tasks and score what it does.

```bash
plural agent init takeoff --external https://agents.acme.dev/plural
plural agent key
plural run --task door-schedule --agent takeoff
```

The first command creates the Agent. The second makes a signing key for the Agent
and its service. The third sends the service one episode of the `door-schedule` Task.
Plural doesn't install the service, hash its code, or see its prompts. The service
works the Task through the same actions that any Agent gets.

For framework adapters, read [Trace an External Agent](external-tracing.md). For
your agent if it only answers, on Tasks with answer keys and no Apps, read
[Bring your own agent](../guides/connect-external-agent.md).

## How an episode runs

1. `plural run` resets the Environment. It sends the service one signed `POST` with
   the Task, the actions, and the file names. The request also holds a short-lived
   address and token for the episode.
2. The service takes actions and reads files at that address. Each action runs through
   the App host, as a Harness's action does, and Plural records it.
3. The service reports its own trace and finishes with its answer. It can also answer
   at once, in its reply to the first request.
4. The token stops working, and the Verifiers score the episode.

## Point an Agent at the service

`plural agent init` writes this file:

```yaml
# agents/takeoff/agent.yaml
name: takeoff
version: 0.1.0
model: acme/takeoff
external:
  url: https://agents.acme.dev/plural
  signing_key: TAKEOFF_SIGNING_KEY
  version: 0.1.0
```

- `url` is where the Job sends each episode. Use `https`, or `http` only on
  `localhost`. Don't put a user name or password in it.
- `signing_key` names the secret that holds the key. Store the key with
  `plural secret set TAKEOFF_SIGNING_KEY`, or export it. Give the service the same
  value as `PLURAL_SIGNING_KEY`.
- `version` is the service's release label. It and `url` are the Agent's identity. A
  change to either makes a new revision.
- `ca_bundle` is optional. It names a CA file for a service with a private certificate.
- `supports_resume: true` says that the service can continue an episode under way. A
  [fork](../running/forks.md) then sends `episode.start.resume`, with the step, a
  transcript, and the observation at that point. Without it, a fork starts the service
  in the restored world with no history.
- `model` is the name that the results show. Plural doesn't check it against the
  catalog.

An External Agent takes no Harness, endpoint, provider, sampling settings, or secrets.
`plural agent test takeoff` sends a signed ping and reports the status, TLS, and
latency. Any `2xx` reply passes.

## Write the service

This FastAPI handler uses `plural.external`. It verifies the request, accepts it at
once, and works the episode in the background:

```python
from fastapi import BackgroundTasks, FastAPI, HTTPException, Request, Response
from plural.external import Episode, SignatureError, verify_request

app = FastAPI()


def read_doors(episode: Episode) -> None:
    drawing = episode.read("task-resources/A-201.pdf")
    doors = my_takeoff_model(drawing)
    episode.trace(my_trace_as_atif())
    episode.finish(doors)


@app.post("/plural")
async def plural(request: Request, background: BackgroundTasks) -> Response:
    try:
        message = verify_request(await request.body(), request.headers)
    except SignatureError:
        raise HTTPException(status_code=401)
    if message.type == "episode.start":
        background.add_task(read_doors, Episode(message))
    return Response(status_code=202)
```

- `verify_request` refuses a request that isn't signed with `PLURAL_SIGNING_KEY`. It
  also refuses a request older than five minutes, or one sent again.
- `episode.task`, `episode.actions`, and `episode.files` hold the instructions, the
  actions, and the file names. `episode.tools()` describes the actions as model tool
  definitions.
- `episode.act(name, **arguments)` takes one action and returns what it observed.
  `episode.done` becomes true after the action that ends the episode.
- An action that returns images or files is observed as `{"text": ..., "parts": [...]}`.
  Each part has its `name`, `media_type`, `sha256`, and base64 `data`. Over MCP, they
  arrive as MCP images and embedded resources.
- `episode.trace(document)` reports the service's own trace as an ATIF document.
- `episode.finish(answer)` ends the episode, once. Verifiers read the answer as
  [`episode.answer`](verifiers.md#check-the-final-answer).

A service that speaks MCP can use the server at `episode.start.urls.mcp` instead, with
the same token.

## Make it Verified

An External Agent's isolation is always `external`. The answer key, the State, and the
Verifiers never leave Plural's side, so `external` counts as isolated for
[Verified](runtimes.md#verified). Its Trial is Verified when its model calls also go
through Plural's gateway, and pluralintel.com attests the record.

A recorded run sends each episode the gateway's URL and a key, as `episode.gateway`.
`episode.gateway.env()` returns them as `PLURAL_GATEWAY_URL` and `PLURAL_GATEWAY_KEY`:

```python
from openai import OpenAI


def work(episode, run):
    gateway = episode.gateway
    client = OpenAI(base_url=gateway.url, api_key=gateway.key)
    reply = client.chat.completions.create(
        model="openai/gpt-5.6-luna",
        messages=[{"role": "user", "content": episode.task.instructions}],
    )
    return reply.choices[0].message.content
```

The key belongs to that Trial alone and calls chat completions only. Plural revokes it
when the Trial's execution ends, and it lives at most 48 hours. A run that isn't
recorded sends no key, so `episode.gateway` is `None`.

Model calls through the gateway are `plural_gateway`. Calls that go around it are
`direct`. The Trial then shows "Not verified: model calls went directly to your provider
(route them through Plural's gateway to verify)".

An External Agent's result can be Verified, but you can't publish it. Publishing needs
`sandbox` isolation.

## Run it

The Job serves the episode on `127.0.0.1`. A service on another machine needs an
address that it can reach. Beyond loopback, the Job requires TLS. `--public-url` is the
address that the service is told to use, for a Job behind a proxy:

```bash
plural run --task door-schedule --agent takeoff \
  --listen 0.0.0.0:8443 --public-url https://runner.example.com:8443 \
  --tls-cert runner.pem --tls-key runner-key.pem
```

External Agents run single-Agent Tasks, in evaluation Jobs and Benchmarks. They can't
take a seat in a [multi-agent Task](multi-agent.md), and you can't train them.

## What the results show

Each Trial keeps what the App host **observed**: every action, with its arguments and
result. The Trial keeps the service's **self-reported** trace apart, as
`agent-trace.json`. The Trajectory tab shows it as *Agent's own trace*. The score comes
from the App's State and the answer, never from what the trace says.

Each disagreement between the two is an [integrity flag](../operations/integrity.md):

| Integrity flag | Meaning |
| --- | --- |
| `no_trace` | The service reported no trace. |
| `actions_not_observed` | The trace claims more calls of an action than Plural saw. |
| `actions_not_traced` | Plural saw calls of an action that the trace leaves out. |
| `answer_differs` | The trace's final message isn't the answer that the service submitted. |
| `trace_outside_episode` | Trace steps are timed outside the episode. |
| `model_calls_differ` | The trace's model call count differs from what the gateway saw. |

Integrity flags are evidence for a person. `plural trial show` and the Trial page show
them, and they never change a score. Trial lists and Benchmark results mark these
results **External**.

## Security

- Every request is signed with HMAC-SHA256 over its id, time, and body, in the
  Standard Webhooks format. Bodies have a size limit, and the Job refuses redirects.
- Each episode's token has 256 random bits. It works only at that episode's address,
  until the episode finishes or times out. The Job stores only its hash and masks it
  everywhere.
- The Apps, their State, the Verifiers, secrets, and the answer key (`expected`) stay
  in the Runtime that your Job owns.
- Plural refuses a Task whose `info` has a key such as `expected` or `score`, because
  the service receives `info`.
- A recorded run gives the service a gateway key for that Trial alone. A run that
  isn't recorded gets none.
