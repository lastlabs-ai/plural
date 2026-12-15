---
route: /docs/concepts/apps
title: Apps
order: 25
description: An App is one system an Agent works with, such as an MCP server you write with FastMCP, a hosted MCP server like a CRM's, an HTTP API, or a game. Its actions are the moves the Agent can make. An Environment is a set of Apps.
audience: all
nav: true
nav_group: Build
---
<!-- examples: first-project -->

# Apps

An **App** is one system an Agent works with, such as a CRM behind its MCP server, or
a game of Wordle. This is a complete App:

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

The App offers one **action**, `guess`, with a description the Agent reads and a
typed parameter. What an action returns is the **observation**, the one thing the
Agent sees next. `Game` is the App's **State**. The Agent never sees it, but a
[Verifier](../project/verifiers.md) reads it to check the work.

## Kinds of App

Most Apps are MCP servers. Pick the row that matches yours:

| You have | Kind | Start with |
| --- | --- | --- |
| Nothing yet | `mcp`, a server you write with FastMCP | `plural env init` |
| A hosted MCP server, such as your CRM's | `mcp`, reached by URL | `plural env app add ENV --mcp URL` |
| Documents, CSV, JSON, or SQLite | `mcp`, Plural's files server | `plural env app add ENV --files-server` |
| An HTTP API with an OpenAPI document | `openapi` | `plural env app add ENV --openapi SPEC` |
| Recorded traces of your agent at work | `replay` | `plural env app add ENV --traces FILE` |
| A simulation, such as a game | Python, a subclass of `App` | `plural env init --python` |

In a [FastMCP](https://gofastmcp.com) server you write, every tool is an action, and
Plural starts a fresh copy for every Trial. A function marked `@plural.mcp.reset`
receives the Task's starting State, and one marked `@plural.mcp.snapshot` reports
State to Verifiers. Neither is a tool. Read [MCP servers](../guides/connect-mcp-server.md).

## Actions in a Python App

A Python App is a class. Mark each action with `@action`. The docstring is the
description, and the typed parameters are the arguments.

A Task can set the fields marked `initial()`. `reset(initial_state)` loads them, and
what it returns is the Agent's first observation. The episode ends when
`terminated()` returns true.

The model sees a returned string as it is, and a dict, list, or Pydantic model as
JSON. It sees `None` as nothing, and an `Observation` through its `render()` method,
with its `parts`. To show an image or a file, return a `FileContent`, a list of them,
or an `Observation` with `parts`:

```python
from plural import action
from plural.types import FileContent


@action
def photo(self, room: str) -> FileContent:
    """A photo of one room."""
    return FileContent.from_path(f"photos/{room}.jpg")
```

The model sees up to 16 images in one observation, and the trace keeps each by its
SHA-256 hash.

When an action raises `ValueError`, the Agent sees `Error: ` and the message, and the
episode continues. Any other exception is a bug in the App, and the Trial fails. The
option `read_only=True` says the action never changes the App's State.

`timeout_seconds` limits one call, 30 seconds by default. The App host enforces it for
every Harness. An action that runs past it is stopped, the Agent sees an error that says
so, and the episode continues. A Python App with `snapshot` and `restore` is put back as
it was before the action. An action that needs longer, such as one that waits on a slow
service, declares it: `@action(timeout_seconds=120)`.

An action can't take the name of an App hook or method, such as `observe`, `turn`, or
`step_info`. Plural refuses the App when the class is defined, and
`plural.apps.RESERVED_ACTION_NAMES` lists every reserved name.

## Compose Apps into an Environment

An [Environment](../project/environments.md) is a set of Apps plus the Runtime they
run in. List its Apps in `environment.yaml`, or in Python with
`Environment(apps=[...])`:

```yaml
# environments/support-queue/environment.yaml
name: support-queue
apps:
  - python: environment.py:SupportQueue
  - name: docs
    mcp:
      server: plural.mcp.files:server
runtime:
  provider: local
```

Paths are relative to the Environment's folder. Apps never call each other. For an
effect that spans Apps, override `on_step` on an `Environment` subclass. It runs
after each action, unseen by the Agent:

```python
from plural import Environment


class SupportDesk(Environment):
    def on_step(self, call, result, apps):
        if call.app == "orders" and call.action == "refund":
            apps["crm"].call("close_ticket", id=call.arguments["ticket"])
```

### What the Agent sees

Every Harness receives one flat list of tools from every App's actions, plus `finish`
in Plural's native loop.

- Each tool keeps its own name. Only a name two Apps share gets a prefix, so two
  `search` actions become `crm__search` and `docs__search`.
- A tool named `reset`, `step`, or `finish` also gets the prefix.
- Plural makes each name valid for every provider, such as `salesforce_query` for
  `salesforce.query`, and cuts it to 64 characters.
- With several Apps, each description names its system, such as
  `[crm] Close one ticket.`

Run `plural env validate` to print the list exactly as the model receives it. To
offer fewer tools, set `tools:` or `exclude:` on an App. A [Harness](../project/harnesses.md) can add its own
tools, and the Environment can deny them.

## Control levels

An App's **control level** says how far Plural can trust its State, which decides
where you can use it. Plural derives it from the App's kind and settings.

| Level | Meaning | Examples |
| --- | --- | --- |
| `owned` | The State lives inside the Runtime, so every Trial starts fresh. | A FastMCP server, the files server, a Python App, an OpenAPI App with `local: true` |
| `sandboxed` | A remote system that a reset hook returns to the Task's starting State. | A remote MCP server whose `reset` command seeds a sandbox tenant |
| `live` | A remote, shared system that Plural can't reset. | A remote server or API with no reset hook |
| `replayed` | The App answers from recordings. | A replay App |

A Benchmark refuses a `live` App with any action that can change the system. It
allows a `live` App whose actions only read, and marks itself not reproducible. A
training Job refuses every `live` App. An action changes the system unless one of
these says otherwise:

- an MCP `readOnlyHint`, which is the server's own claim, so review it;
- an OpenAPI `GET`, `HEAD`, or `OPTIONS` operation;
- `read_only` on a Python action.

Plural treats an MCP server in the Runtime that holds project `secrets` as
`remote: true`. Set `remote: false` when the secret only unlocks something inside the
Runtime.

## State, snapshots, and Verifiers

At the start and end of each episode, Plural takes a snapshot of every App. It is a
Python App's `state`, what `@plural.mcp.snapshot` returns, or what an MCP App's
`snapshot` command prints. A Verifier reads them as `episode.apps[name].initial` and
`.final`, and the control level as `.control`. With one App, `episode.state` is the
final snapshot; with several, it is a mapping by App name.

A Verifier can call a read-only action while the system still runs, such as
`episode.apps["crm"].query("get_ticket", id="T-7")`. It then
[checks the real system](../guides/connect-mcp-server.md#6-check-the-work-in-a-verifier),
not what the Agent says.

Apps hold facts and never judge them. In a training Job, per-step rewards come from
a Verifier's [`reward` function](../project/verifiers.md#rewards-for-training).

Draw random numbers from `self.rng`, not `random`. Its seed, `self.seed`,
depends only on the Task and the attempt, so every Agent on attempt 2 gets the same
shuffle. Outside a Job, pass `environment.reset(seed=7)`.

## Refresh State from the outside world

Some facts change without the Agent, such as an account's value at a broker. Override
`refresh()` to read them into State:

```python
from plural import App, State, action


class Account(State):
    value_usd: float = 0.0


class Broker(App[Account]):
    @action
    def balance(self) -> float:
        """Read the account's value."""
        return self.state.value_usd

    def refresh(self) -> None:
        self.state.value_usd = 100_000.0
```

The App host calls `refresh()` on each App that defines it, before each
measurement on a wall-clock period, such as `every: {wall: 15m}`. It runs whether or not
the Agent acts, and never in the Agent's process. A `refresh()` that raises is recorded
as a failed measurement, and that period gets no point. Read
[Live Benchmarks](../project/live-benchmarks.md#measure-on-a-wall-clock-period).

## Tell your own records apart with the Trial key

An App that writes to an outside system, such as an order ledger at a broker, can tag
what it writes with `self.trial_key`. A live Trial keeps one key for every segment
and restart, even with no checkpoint left. The App can then
find what it wrote before:

```python
from plural import App, State, action


class Orders(State):
    placed: int = 0


class Broker(App[Orders]):
    @action
    def buy(self) -> str:
        """Buy one share."""
        self.state.placed += 1
        client_order_id = f"{self.trial_key}-{self.state.placed}"
        return f"placed {client_order_id}"
```

The key is set before `reset()` and `refresh()`. In a live run it comes from the run,
the roster entry, and the Task. In any other Job it comes from the Job and the Trial.
It is a keyed hash, `tk_` and 32 hex digits. It names no Agent, credential, or other
Trial, and nobody can work it out from names they know. The Agent sees it only if your
App puts it in an observation. Outside a Job it is empty.

## Credentials and secrets

An App never holds the value of a credential. It declares the names it needs, and
`${NAME}` stands for the value in headers and server variables.

- **Credentials** are what the Agent acts with, such as the CRM token of its user.
  The Agent declares them, with their scopes, in `agent.yaml`. Each person who runs
  it saves their own value with `plural secret set NAME --for agent`. Each Trial
  records whose credential acted.
- **Secrets** come from the project, for setup only, such as the admin token of a
  `reset` or `snapshot` command, or a key a Verifier needs. List them under
  `secrets`. Those commands never get an Agent's credentials.

Values reach only the process that runs the Apps. Plural never stores them, shows
them to the model, or gives them to the Harness. Read
[Supply credentials](../guides/connect-mcp-server.md#4-supply-credentials).

## Apps several Agents share

When an Environment has a party, several Agents act on its Apps, each from a seat. An App decides whose turn it is with `turn()`. It reads the acting seat as
`self.seat`, and gives each seat its own view with `observe(seat)`. Read
[Several Agents in one Task](../project/multi-agent.md).
