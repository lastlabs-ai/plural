---
route: /docs/concepts/apps
title: Apps
order: 25
description: An App is one system an Agent works with, such as an MCP server you write with FastMCP, a hosted MCP server like a CRM's, an HTTP API, or a game. Its actions are the moves the Agent can make. An Environment is a set of Apps.
audience: all
nav: true
nav_group: Build
---
# Apps

An **App** is one system an Agent works with. A CRM reached through its MCP server is
an App whose tools are its actions; a game of Wordle is an App with one action,
`guess`. An [Environment](../project/environments.md) is a set of Apps plus the Runtime
they run in.

Every App does the same three things, whatever kind it is:

- **Offers actions.** An action is a move the Agent can make, with a name, a
  description the Agent reads, and typed parameters. What it returns is the
  **observation**, the one thing the Agent sees next.
- **Keeps State the Agent never sees.** A Verifier reads it to check the work.
- **Declares the credentials it needs,** such as `CRM_TOKEN`. The Agent that runs
  supplies the values.

## Kinds of App

Most Apps are MCP servers. Pick the row that matches what you have:

| You have | Kind | Start with |
| --- | --- | --- |
| Nothing yet; you want to write the system | `mcp`, a server you write with FastMCP | `plural env init` |
| A hosted MCP server, such as your CRM's | `mcp`, reached by URL | `plural env app add ENV --mcp URL` |
| Files: documents, CSV, JSON, or SQLite | `mcp`, Plural's files server | `plural env app add ENV --files-server` |
| An HTTP API with an OpenAPI document | `openapi` | `plural env app add ENV --openapi SPEC` |
| Recorded traces of an agent at work | `replay` | `plural env app add ENV --traces FILE` |
| A simulation you'd rather write as a class, such as a game | Python, a subclass of `App` | `plural env init --python` |

A server you write is an ordinary [FastMCP](https://gofastmcp.com) server. Every tool is
an action:

```python
from fastmcp import FastMCP

import plural.mcp

mcp = FastMCP("desk")
TICKETS: list[dict] = []


@mcp.tool(annotations={"readOnlyHint": True})
def list_tickets() -> list[dict]:
    """List open tickets."""
    return [ticket for ticket in TICKETS if ticket["status"] == "open"]


@plural.mcp.reset(mcp)
def start(initial_state: dict) -> None:
    TICKETS[:] = initial_state.get("tickets", [])


@plural.mcp.snapshot(mcp)
def state() -> dict:
    return {"tickets": TICKETS}
```

Plural starts a fresh copy for every Trial. `@plural.mcp.reset` receives the Task's
starting State and `@plural.mcp.snapshot` reports State to Verifiers; neither is a
tool. [Connect an MCP server](../guides/connect-mcp-server.md) covers writing a server,
reading files from it, and connecting a hosted one.

## Actions in a Python App

A Python App is a class. Mark each action with `@action`; the docstring is the
description, and the typed parameters are the arguments:

```python
from plural import App, State, action, initial


class Game(State):
    secret: str = initial("crane", description="The hidden word.")
    solved: bool = False


class Wordle(App[Game]):
    """Guess a hidden five-letter word."""

    @action
    def guess(self, word: str) -> str:
        """Guess one five-letter word."""
        if len(word) != 5:
            raise ValueError("Guess exactly five letters.")
        self.state.solved = word == self.state.secret
        return "solved" if self.state.solved else "not yet"

    def terminated(self) -> bool:
        return self.state.solved
```

Fields marked `initial()` are the ones a Task may set. `reset(initial_state)` loads
them, and what it returns is the Agent's first observation. `terminated()` returning
true ends the episode.

- **Return values.** A string is shown as is; a dict, list, or Pydantic model as JSON;
  `None` as nothing. An `Observation` is shown through its `render()` method, so you
  control the text exactly.
- **Errors.** When an action raises `ValueError`, the Agent sees `Error: ` and the
  message, and the episode continues. Any other exception is a bug in the App and
  fails the Trial.
- **Options.** `read_only=True` says the action never changes state.
  `timeout_seconds` limits one call; the default is 30.

After each action, the Environment's `on_step` hook runs, if it has one, and in a
training Job each Verifier's `reward` function rewards the action. The Agent sees
neither.

## Compose Apps into an Environment

An Environment lists its Apps, in Python with `Environment(apps=[...])` or in
`environment.yaml`:

```yaml
name: support-desk
apps:
  - name: desk
    mcp:
      server: server.py:mcp
  - name: crm
    mcp:
      url: https://mcp.example.com/v1
      headers: {Authorization: "Bearer ${CRM_TOKEN}"}
      credentials: [CRM_TOKEN]
  - name: orders
    openapi:
      spec: orders.json
      base_url: https://sandbox.example.com
runtime:
  provider: local
```

Paths such as `server` and `spec` are relative to the Environment's folder. Apps never
call each other. For an effect that spans them, such as a refund closing the CRM
ticket, override `on_step` on an `Environment` subclass:

```python
from plural import Environment


class SupportDesk(Environment):
    def on_step(self, call, result, apps):
        if call.app == "orders" and call.action == "refund":
            apps["crm"].call("close_ticket", id=call.arguments["ticket"])
        return None
```

What `on_step` does is never shown to the Agent and gives no reward.

### What the Agent sees

Every Harness receives one flat list of tools, built from every App's actions, and
Plural's native loop adds `finish`:

- **Each tool keeps its own name.** Only a clash is prefixed: two Apps' `search`
  become `crm__search` and `docs__search`, as does a tool named `reset`, `step`, or
  `finish`.
- **Every name works with every provider.** `salesforce.query` is offered as
  `salesforce_query`, and long names are cut to 64 characters. The App is still called
  by its own name.
- **Descriptions name the system** when there are several Apps, such as
  `[crm] Close one ticket.`, and parameter schemas are normalized for every provider.
- **Plural's hooks are never tools.**

`plural env validate` prints the list exactly as the model receives it. Offer fewer
tools with `tools:` or `exclude:` on an App. A Harness may add its own tools, which
the Environment can deny. See
[Harnesses](../project/harnesses.md).

## Control levels

How far Plural can trust an App's State decides where you can use it. Plural derives
each App's **control level** from its kind and settings; `plural env validate` prints
it.

| Level | Meaning | Examples |
| --- | --- | --- |
| `owned` | The State lives inside the Runtime, so every Trial starts fresh. | A FastMCP server, the files server, a Python App, an OpenAPI App with `local: true` |
| `sandboxed` | The system is remote, but a reset hook returns it to the Task's starting State. | A remote MCP server whose `reset` command seeds a sandbox tenant |
| `live` | The system is remote and shared, and Plural can't reset it. | A remote server or API with no reset hook |
| `replayed` | The App answers from recordings. | A replay App |

- A **Benchmark** refuses a `live` App with any action that changes state. A `live` App
  whose actions only read is allowed, and the Benchmark is marked not reproducible.
- A **training** Job refuses every `live` App.
- An action changes state unless it says otherwise: an MCP `readOnlyHint`, an OpenAPI
  `GET`, `HEAD`, or `OPTIONS`, or `read_only` on a Python action. A third-party
  server's annotation is its own claim, so review its tools first.
- An MCP server started in the Runtime that holds project `secrets` is treated as
  `remote: true`. Set `remote: false` when the secret only unlocks something inside the
  Runtime, such as a local database.

To use a remote system in a Benchmark, point it at a sandbox and give it a reset hook.

## State, snapshots, and Verifiers

At the start and end of each episode, Plural snapshots every App: a Python App's
`state`, what `@plural.mcp.snapshot` returns, or what an MCP App's `snapshot` command
prints. A Verifier reads them:

```python
from plural import Episode, VerifierOutput


def refunded(episode: Episode) -> VerifierOutput:
    ticket = episode.apps["crm"].query("get_ticket", id="T-7")
    return VerifierOutput(score=float(ticket["status"] == "closed"))
```

`episode.apps[name].initial` and `.final` are the snapshots, and `.control` is the
control level. `episode.state` is the final snapshot with one App, or a mapping by App
name. `query` calls a read-only action on the still-running system, so a Verifier
checks the real thing instead of trusting the Agent.

Apps hold facts and never judge them. In a training Job, per-step rewards come from a
Verifier's `reward` function; see
[Reward each step](../project/verifiers.md#reward-each-step).

Draw random numbers from `self.rng`, not `random`. Its seed, `self.seed`, depends
only on the Task and the attempt, so every Agent on attempt 2 faces the same shuffle.
Outside a Job, pass `environment.reset(seed=7)`.

## Credentials and secrets

An App never holds a credential's value. It declares the names it needs, and `${NAME}`
stands for the value in headers and server variables:

- **Credentials** are what the Agent acts with, such as the CRM token of the user it
  works as. The Agent declares them, with their scopes, in `agent.yaml`, and each
  person who runs it saves their own value with `plural secret set NAME --for agent`,
  so it acts as them. Each Trial records whose credential acted.
- **Secrets** come from the project, for setup only: a `reset` or `snapshot` command's
  admin token, or a key a Verifier needs. Those commands never see an Agent's
  credentials.

```python
crm = App.mcp(
    "crm",
    url="https://mcp.example.com/v1",
    headers={"Authorization": "Bearer ${CRM_TOKEN}"},
    credentials=["CRM_TOKEN"],
    reset="python scripts/seed.py",
    secrets=["CRM_ADMIN_TOKEN"],
)
```

Before anything starts, a Job checks that the Agent declares every credential and has a
value for each, and that any scopes the App requires are among the Agent's declared
ones. Values reach only the process that runs the Apps and Verifier queries made
through it; they are never stored, shown to the model, or given to the Harness. The
Trial keeps a short fingerprint instead, which `plural trial show` prints. See
[Supply credentials](../guides/connect-mcp-server.md#4-supply-credentials).

## Apps several Agents share

When an Environment has a party, several Agents act on the same Apps, each from a seat.
An App decides whose turn it is with `turn()`, reads the acting seat as `self.seat`,
and gives each seat its own view with `observe(seat)`. See
[Several Agents in one Task](../project/multi-agent.md).
