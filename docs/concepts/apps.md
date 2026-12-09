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
they run in. Every App offers **actions**, moves the Agent can make, each with a
name, a description the Agent reads, and typed parameters; what an action returns is
the **observation**, the one thing the Agent sees next. An App keeps **State** the
Agent never sees, which a Verifier reads to check the work, and declares the
**credentials** it needs, such as `CRM_TOKEN`, whose values the running Agent supplies.

## Kinds of App

Most Apps are MCP servers. Pick the row that matches what you have:

| You have | Kind | Start with |
| --- | --- | --- |
| Nothing yet | `mcp`, a server you write with FastMCP | `plural env init` |
| A hosted MCP server, such as your CRM's | `mcp`, reached by URL | `plural env app add ENV --mcp URL` |
| Documents, CSV, JSON, or SQLite | `mcp`, Plural's files server | `plural env app add ENV --files-server` |
| An HTTP API with an OpenAPI document | `openapi` | `plural env app add ENV --openapi SPEC` |
| Recorded traces of an agent at work | `replay` | `plural env app add ENV --traces FILE` |
| A simulation, such as a game | Python, a subclass of `App` | `plural env init --python` |

In a [FastMCP](https://gofastmcp.com) server you write, every tool is an action, and
Plural starts a fresh copy for every Trial. A function marked `@plural.mcp.reset`
receives the Task's starting State, and one marked `@plural.mcp.snapshot` reports State
to Verifiers; neither is a tool. See [MCP servers](../guides/connect-mcp-server.md).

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

A Task may set the fields marked `initial()`. `reset(initial_state)` loads them, and
what it returns is the Agent's first observation. `terminated()` returning true ends
the episode. A returned string is shown as is; a dict, list, or Pydantic model as
JSON; `None` as nothing; an `Observation` through its `render()` method, with its
`parts` beside it. To show the model an image or a file, return a `FileContent`, a
list of them, or an `Observation` with `parts`:

```python
from plural import action
from plural.types import FileContent


@action
def photo(self, room: str) -> FileContent:
    """A photo of one room."""
    return FileContent.from_path(f"photos/{room}.jpg")
```

The model sees an image as an image, up to 16 per observation; the trace keeps each by
its SHA-256. When an
action raises `ValueError`, the Agent sees `Error: ` and the message, and the episode
continues; any other exception is a bug in the App and fails the Trial.
`read_only=True` says the action never changes state, and `timeout_seconds` limits
one call (default 30).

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

Paths are relative to the Environment's folder. Apps never call each other; for an
effect that spans them, override `on_step` on an `Environment` subclass. It runs after
each action, unseen by the Agent:

```python
from plural import Environment


class SupportDesk(Environment):
    def on_step(self, call, result, apps):
        if call.app == "orders" and call.action == "refund":
            apps["crm"].call("close_ticket", id=call.arguments["ticket"])
        return None
```

### What the Agent sees

Every Harness receives one flat list of tools from every App's actions, plus `finish`
in Plural's native loop. Each tool keeps its own name; only a clash is prefixed, so two
Apps' `search` become `crm__search` and `docs__search`, as does a tool named `reset`,
`step`, or `finish`. Names are made valid for every provider (`salesforce.query`
becomes `salesforce_query`, cut to 64 characters), and with several Apps each
description names its system, such as `[crm] Close one ticket.` `plural env validate`
prints the list exactly as the model receives it. Offer fewer tools with `tools:` or
`exclude:` on an App. A Harness may add its own tools, which
the Environment can deny; see [Harnesses](../project/harnesses.md).

## Control levels

How far Plural can trust an App's State decides where you can use it. Plural derives
each App's **control level** from its kind and settings; `plural env validate` prints
it.

| Level | Meaning | Examples |
| --- | --- | --- |
| `owned` | The State lives inside the Runtime, so every Trial starts fresh. | A FastMCP server, the files server, a Python App, an OpenAPI App with `local: true` |
| `sandboxed` | A remote system that a reset hook returns to the Task's starting State. | A remote MCP server whose `reset` command seeds a sandbox tenant |
| `live` | A remote, shared system Plural can't reset. | A remote server or API with no reset hook |
| `replayed` | The App answers from recordings. | A replay App |

A **Benchmark** refuses a `live` App with any action that changes state; one whose
actions only read is allowed, and the Benchmark is marked not reproducible. A
**training** Job refuses every `live` App. An action changes state unless it says
otherwise: an MCP `readOnlyHint` (the server's own claim, so review it), an OpenAPI
`GET`, `HEAD`, or `OPTIONS`, or `read_only` on a Python action. An MCP server started
in the Runtime that holds project `secrets` is treated as `remote: true`; set
`remote: false` when the secret only unlocks something inside the Runtime.

## State, snapshots, and Verifiers

At the start and end of each episode, Plural snapshots every App: a Python App's
`state`, what `@plural.mcp.snapshot` returns, or what an MCP App's `snapshot` command
prints. A Verifier reads them as `episode.apps[name].initial` and `.final`, and the
control level as `.control`; `episode.state` is the final snapshot with one App, or a
mapping by App name. `episode.apps["crm"].query("get_ticket", id="T-7")` calls a
read-only action on the still-running system, so a Verifier checks the real thing
instead of trusting the Agent; see
[Check the work in a Verifier](../guides/connect-mcp-server.md#6-check-the-work-in-a-verifier).
Apps hold facts and never judge them; in a training Job, per-step rewards come from a
Verifier's [`reward` function](../project/verifiers.md#rewards-for-training).

Draw random numbers from `self.rng`, not `random`. Its seed, `self.seed`, depends
only on the Task and the attempt, so every Agent on attempt 2 faces the same shuffle.
Outside a Job, pass `environment.reset(seed=7)`.

## Credentials and secrets

An App never holds a credential's value. It declares the names it needs, and `${NAME}`
stands for the value in headers and server variables:

- **Credentials** are what the Agent acts with, such as the CRM token of the user it
  works as. The Agent declares them, with their scopes, in `agent.yaml`, and each
  person who runs it saves their own value with `plural secret set NAME --for agent`.
  Each Trial records whose credential acted.
- **Secrets** come from the project, for setup only: a `reset` or `snapshot` command's
  admin token, or a key a Verifier needs, listed under `secrets`. Those commands never
  see an Agent's credentials.

Values reach only the process that runs the Apps; they are never stored, shown to the
model, or given to the Harness. See
[Supply credentials](../guides/connect-mcp-server.md#4-supply-credentials).

## Apps several Agents share

When an Environment has a party, several Agents act on the same Apps, each from a seat.
An App decides whose turn it is with `turn()`, reads the acting seat as `self.seat`,
and gives each seat its own view with `observe(seat)`. See
[Several Agents in one Task](../project/multi-agent.md).
