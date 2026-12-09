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
# External Agents

An **External Agent** is an agent you already run elsewhere, as a web service. Plural
doesn't install it, hash its code, or see its prompts: it calls the service once per
episode, and the service works the Task through the same actions any Agent gets.

For framework adapters, see [Trace an External Agent](external-tracing.md). For an
agent that only answers, on Tasks with answer keys and no Apps, see
[Bring your own agent](../guides/connect-external-agent.md).

## How an episode runs

1. `plural run` resets the Environment and sends the service one signed `POST` with
   the Task, the actions, the file names, and a short-lived address and token for the
   episode.
2. The agent takes actions and reads files at that address. Each action runs through
   the App host, as a Harness's would, and Plural records it.
3. The agent reports its own trace and finishes with its answer, or answers straight
   away in its reply to the first request.
4. The token stops working, and the Verifiers score the episode.

## A worked example: counting doors on a drawing

A construction company compares vendors' takeoff agents without seeing their code;
the vendors never see the answer. An App holds the count the agent submits, and the
Verifier compares it with the true count:

```python
from plural import App, Check, CodeVerifier, Environment, Runtime, State, Task
from plural import VerifierOutput, action
from plural.environments import Resource


class Count(State):
    doors: int | None = None


class Takeoff(App[Count]):
    @action
    def submit(self, doors: int) -> str:
        """Submit the number of doors on the drawing."""
        self.state.doors = doors
        return "recorded"

    def terminated(self) -> bool:
        return self.state.doors is not None


def doors(episode) -> VerifierOutput:
    return VerifierOutput(checks={"right_count": episode.state.get("doors") == 12})


task = Task(
    name="count-doors-a201",
    instructions="Count the doors on drawing A-201 and submit the number.",
    environment=Environment(name="drawings", apps=[Takeoff()], runtime=Runtime.local()),
    resources=[Resource.from_file("drawings/A-201.pdf")],
    verifiers=[
        CodeVerifier(name="doors", run=doors, checks=[Check(name="right_count", pass_fail=True)])
    ],
)
```

## Point an Agent at the service

Create the Agent and a signing key, then give the key to the service:

```bash
plural agent init takeoff --external https://agents.acme.dev/plural
plural agent key
```

This writes `agents/takeoff/agent.yaml`:

```yaml
name: takeoff
version: 0.1.0
model: acme/takeoff
external:
  url: https://agents.acme.dev/plural
  signing_key: TAKEOFF_SIGNING_KEY
  version: 0.1.0
```

- `url` is where the Job sends each episode: `https`, or `http` only on `localhost`,
  with no user name or password.
- `signing_key` names the secret holding the key; store it with
  `plural secret set TAKEOFF_SIGNING_KEY` or export it. The service keeps the same
  value as `PLURAL_SIGNING_KEY`.
- `version`, the service's release label, and `url` are the Agent's identity: change
  either and you have a new revision.
- `ca_bundle`, optional, is a CA file for a service with a private certificate.
- `supports_resume: true` says the service can continue an episode under way: a
  [Fork](../running/forks.md) then sends `episode.start.resume`, with the step, a
  transcript, and the observation at that point. Otherwise a Fork starts the service
  from the restored world with no history.
- `model` is the name the results show, unchecked against the catalog.

It takes no Harness, endpoint, provider, sampling settings, or secrets.
`plural agent test takeoff` sends a signed ping and reports the status, TLS, and
latency; any `2xx` reply passes.

## Write the service

This FastAPI handler, using `plural.external`, verifies the request, accepts it at
once, and works the episode in the background:

```python
from fastapi import BackgroundTasks, FastAPI, HTTPException, Request, Response
from plural.external import Episode, SignatureError, verify_request

app = FastAPI()


def count_doors(episode: Episode) -> None:
    drawing = episode.read("task-resources/A-201.pdf")
    doors = my_takeoff_model(drawing)
    episode.act("submit", doors=doors)
    episode.trace(my_trace_as_atif())
    episode.finish(f"{doors} doors")


@app.post("/plural")
async def plural(request: Request, background: BackgroundTasks) -> Response:
    try:
        message = verify_request(await request.body(), request.headers)
    except SignatureError:
        raise HTTPException(status_code=401)
    if message.type == "episode.start":
        background.add_task(count_doors, Episode(message))
    return Response(status_code=202)
```

- `verify_request` refuses a request not signed with `PLURAL_SIGNING_KEY`, older than
  five minutes, or replayed.
- `episode.task`, `episode.actions`, and `episode.files` hold the instructions, the
  actions, and the file names; `episode.tools()` describes the actions as model tool
  definitions.
- `episode.act(name, **arguments)` takes one action and returns what it observed;
  `episode.done` turns true after the action that ends the episode. An action that
  returns images or files is observed as `{"text": ..., "parts": [...]}`, each part with
  its `name`, `media_type`, `sha256` and base64 `data`; over MCP they arrive as MCP
  images and embedded resources.
- `episode.trace(document)` reports the agent's own trace as an ATIF document.
- `episode.finish(answer)` ends the episode, once. Verifiers read the answer as
  [`episode.answer`](verifiers.md#check-the-final-answer).

An agent that speaks MCP can use the server at `episode.start.urls.mcp` instead, with
the same token.

## Make it Verified

An External Agent's isolation is `external`: it runs as its own service, so the
answer key, the State and the Verifiers never leave Plural's side. Its Trial is
Verified when its model calls also go through Plural's gateway, and pluralintel.com
attests the record. A recorded run sends each episode the gateway's URL and a key for
that Trial alone, as `episode.gateway`. `episode.gateway.env()` gives them as
`PLURAL_GATEWAY_URL` and `PLURAL_GATEWAY_KEY`:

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

The key calls chat completions only. It lasts as long as the Trial, at most 48 hours,
and is revoked when the Trial ends. A run that isn't recorded sends no key, so
`episode.gateway` is `None`. A Trial whose agent called its provider directly shows
"Not verified: model calls went directly to your provider (route them through Plural's
gateway to verify)".

## Run it

```bash
plural run --task count-doors-a201 --agent takeoff
```

The Job serves the episode on `127.0.0.1`. For a service on another machine, listen on
an address it can reach, with TLS, which the Job requires beyond loopback;
`--public-url` is the address the service is told to use, for a Job behind a proxy:

```bash
plural run --task count-doors-a201 --agent takeoff \
  --listen 0.0.0.0:8443 --public-url https://runner.example.com:8443 \
  --tls-cert runner.pem --tls-key runner-key.pem
```

External Agents run single-Agent Tasks, in evaluation Jobs and Benchmarks. They can't
take a seat in a [multi-agent Task](multi-agent.md) or be trained.

## What the results show

Each Trial keeps what the App host **observed**, every action with its arguments and
result, apart from the agent's **self-reported** trace, kept as `agent-trace.json` and
shown as *Agent's own trace* on the Trajectory tab. The score comes from the App's
State, never from anything the agent says. Its model calls are
[`direct`](runtimes.md#verified), since the agent makes them where Plural can't
see, so its Trials aren't Verified. Each disagreement is an integrity finding:

| Finding | Meaning |
| --- | --- |
| `no_trace` | The agent reported no trace. |
| `actions_not_observed` | The trace claims more calls of an action than Plural saw. |
| `actions_not_traced` | Plural saw calls of an action that the trace leaves out. |
| `answer_differs` | The trace's final message isn't the answer the agent submitted. |
| `trace_outside_episode` | Trace steps are timed outside the episode. |

They are evidence for a person, shown in `plural trial show` and on the Trial page,
and never change a score. Results are marked **External** in Trial lists and
Benchmark results.

## Security

- Every request is signed with HMAC-SHA256 over its id, time, and body, in the
  Standard Webhooks format. Bodies are capped, and the Job refuses redirects.
- Each episode's token, 256 random bits, works only at that episode's address until it
  finishes or times out. The Job stores only its hash and masks it everywhere.
- The Apps, their State, the Verifiers, secrets, and the answer key (`expected`) stay
  in the Runtime your Job owns. A Task whose `info` has a key such as `expected` or
  `score` is refused, since `info` is sent to the agent.
- A recorded run gives the agent a gateway key for that Trial alone. It calls chat
  completions only, lasts at most 48 hours, and is revoked when the Trial ends. A run
  that isn't recorded gets none.
