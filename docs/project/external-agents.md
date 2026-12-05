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

Most Agents are a model plus a [Harness](harnesses.md) that Plural runs in the Task's
Runtime. An **External Agent** is an agent you already run elsewhere, as a web service.
Plural doesn't install it, hash its code, or see its prompts: it calls the service once
per episode, and the service works the Task through the same actions any Agent gets.
Use one to score an agent without handing over its code.

Built with LangGraph, the OpenAI Agents SDK, or OpenTelemetry? See
[Trace an External Agent](external-tracing.md). To score an agent that only answers,
on Tasks with answer keys and no Apps, follow
[Connect an External Agent](../guides/connect-external-agent.md).

## How an episode runs

1. `plural run` resets the Environment and opens a short-lived HTTPS address for the
   episode.
2. It sends the service one signed `POST` with the Task, the actions, the file names,
   that address, and a token for it.
3. The agent takes actions and reads files at that address. Each action runs through
   the App host, as a Harness's would, and Plural records it.
4. The agent reports its own trace, then finishes with its answer. It can also answer
   straight away in its reply to the first request.
5. The token stops working, and the Verifiers score the episode.

## A worked example: counting doors on a drawing

A construction company compares takeoff agents on counting doors in a drawing,
without seeing their code; the vendors never see the answer. An App holds what the
agent submits, and the Verifier compares it with the true count:

```python
from plural import App, DeterministicVerifier, Environment, Runtime, State, Task
from plural import VerifierOutput, action
from plural.environments import Resource


class Count(State):
    doors: int | None = None


class Takeoff(App[Count]):
    """Record what the drawing shows."""

    @action
    def submit(self, doors: int) -> str:
        """Submit the number of doors on the drawing."""
        self.state.doors = doors
        return "recorded"

    def terminated(self) -> bool:
        return self.state.doors is not None


def doors(episode) -> VerifierOutput:
    return VerifierOutput(score=float(episode.state.get("doors") == 12))


task = Task(
    name="count-doors-a201",
    instructions="Count the doors on drawing A-201 and submit the number.",
    environment=Environment(name="drawings", apps=[Takeoff()], runtime=Runtime.local()),
    resources=[Resource.from_file("drawings/A-201.pdf")],
    verifiers=[DeterministicVerifier(name="doors", check=doors)],
)
```

The drawing can be any [Task file](tasks.md): PDF, Word, images, code, or text.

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
- `signing_key` names the secret holding the key, never the key itself. Export it or
  store it with `plural secret set TAKEOFF_SIGNING_KEY`. The service keeps the same
  value as `PLURAL_SIGNING_KEY`.
- `version` is the service's release label. It and the `url` are the Agent's identity,
  so a new release or address is a new revision. The key is not part of it.
- `ca_bundle`, optional, is a CA file for a service with a private certificate.
- `supports_resume`, `false` by default, says the service can continue an episode under
  way. A [Fork](../running/forks.md) then sends `episode.start.resume`, with the step it
  continues after, a transcript, and the observation at that point. Without it, a Fork
  starts the service from the restored world with no history.
- `model` is the name the results show, unchecked against the catalog.

It takes no Harness, endpoint, provider, sampling settings, or secrets.
`plural agent test takeoff` sends a signed ping and reports the status, whether TLS was
used, and the time taken. Any `2xx` reply passes.

## Write the service

`plural.external` gives the service its half. This FastAPI handler verifies the
request, accepts it at once, and works the episode in the background:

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
  actions with their parameters, and the file names. `episode.tools()` describes the
  actions in the shape model APIs take for tool calls.
- `episode.act(name, **arguments)` takes one action and returns what it observed.
  After the action that ends the episode, `episode.done` is true.
- `episode.trace(document)` reports the agent's own trace as an ATIF document.
- `episode.finish(answer)` ends the episode, once. Verifiers read the answer as
  [`episode.answer`](verifiers.md#check-the-final-answer), so a Task with no Apps is
  scored on the answer alone.

An agent that speaks MCP can use the server at `episode.start.urls.mcp` instead, with
each action as a tool and the same token. With `--record`, `episode.start.gateway`
carries a gateway URL and a key for this episode only, never your own.

## Run it

```bash
plural run --task count-doors-a201 --agent takeoff
```

The Job serves the episode on `127.0.0.1`, which suits a service on the same machine.
For one elsewhere, serve on an address it can reach, with TLS; `--public-url` is the
address the service is told to use, for a Job behind a proxy:

```bash
plural run --task count-doors-a201 --agent takeoff \
  --listen 0.0.0.0:8443 --public-url https://runner.example.com:8443 \
  --tls-cert runner.pem --tls-key runner-key.pem
```

The Job refuses to listen beyond loopback without a certificate. External Agents run
single-Agent Tasks, in evaluation Jobs and Benchmarks. They can't take a seat in a
[multi-agent Task](multi-agent.md) or be trained.

## What the results show

Each Trial keeps what Plural observed apart from what the agent reported:

- **Observed:** every action, its arguments, and what it returned, from the App host.
  The score comes from the App's State, never from anything the agent says.
- **Self-reported:** the agent's trace, kept as `agent-trace.json` and shown as
  *Agent's own trace* on the Trial's Trajectory tab.

Each disagreement is listed as an integrity finding:

| Finding | Meaning |
| --- | --- |
| `no_trace` | The agent reported no trace. |
| `actions_not_observed` | The trace claims more calls of an action than Plural saw. |
| `actions_not_traced` | Plural saw calls of an action that the trace leaves out. |
| `answer_differs` | The trace's final message isn't the answer the agent submitted. |
| `trace_outside_episode` | Trace steps are timed outside the episode. |

They appear in `plural trial show` and on the Trial page as evidence for a person;
they never change a score. Results are marked **External** in Trial lists and
Benchmark results. See [Trials](../running/trials.md) for the rest of the record.

## Security

- **Every request is signed** with HMAC-SHA256 over its id, time, and body, in the
  Standard Webhooks format, so the service can tell it came from your Job and wasn't
  replayed.
- **Each episode has its own token**, 256 random bits, valid only for that episode's
  address until it finishes or times out. The Job stores only its hash and masks it
  everywhere it writes.
- **Nothing that grades reaches the agent.** The Apps, their State, the Verifiers,
  secrets, and the answer key (`expected`) stay in the Runtime your Job owns. A Task
  whose `info` has a key such as `expected` or `score` is refused before the episode
  starts, since `info` is sent to the agent.
- **Bodies are capped**, and the Job refuses redirects.
- **Your key stays yours.** A recorded run gives the agent a gateway key for that
  execution alone, revoked when it finishes. Without `--record`, it gets no gateway.
