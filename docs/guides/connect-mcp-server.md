---
route: /docs/guides/connect-mcp-server
title: MCP servers
order: 31
description: Make an MCP server an App. Write your own with FastMCP, or connect an existing local or remote server, with Agent credentials, a sandbox reset, and Verifiers that check the system.
audience: all
nav: true
nav_group: Build
---
# MCP servers

Any MCP server can be an [App](../concepts/apps.md). Its tools become the Agent's
actions, and Plural handles the session, the credentials, and the record of every call.
Write your own server with [FastMCP](https://gofastmcp.com), or connect one that exists.

## Write your own server

```bash
pip install 'plural[mcp]'
plural env init support-desk --bare
```

This writes `environments/support-desk/` with a `server.py` and an `environment.yaml`
that names it as the Environment's one App. Without `--bare` it also writes a starter
Task and Verifier.

```yaml
apps:
  - name: support_desk
    mcp:
      server: server.py:mcp
```

Replace the example tools in `server.py`:

```python
from fastmcp import FastMCP

import plural.mcp

mcp = FastMCP("support-desk")
TICKETS: list[dict] = []


@mcp.tool(annotations={"readOnlyHint": True})
def list_tickets(status: str = "open") -> list[dict]:
    """List tickets with this status."""
    return [ticket for ticket in TICKETS if ticket["status"] == status]


@mcp.tool
def close_ticket(id: str, resolution: str) -> str:
    """Close one ticket, saying how it was resolved."""
    for ticket in TICKETS:
        if ticket["id"] == id:
            ticket.update(status="closed", resolution=resolution)
            return f"Closed {id}."
    raise ValueError(f"No ticket {id}.")


@plural.mcp.reset(mcp)
def start(initial_state: dict) -> None:
    TICKETS[:] = [dict(ticket) for ticket in initial_state.get("tickets", [])]


@plural.mcp.snapshot(mcp)
def state() -> dict:
    return {"tickets": TICKETS}
```

The docstring is what the model reads, and what a tool returns or raises is what the
Agent sees next. Mark a tool that changes nothing with `readOnlyHint`: Verifiers may
call only those, and a Benchmark treats every other tool as changing state. `reset`
receives this App's starting state each episode (return text only if the Agent should
see it), and `snapshot` returns the state a Verifier reads as
`episode.apps["support_desk"].final`. The Agent is offered neither. A Task gives the
starting state in `task.yaml`:

```yaml
initial_state:
  tickets:
    - {id: T-7, status: open, subject: Refund for a damaged order}
```

Plural starts a fresh copy of the server for every Trial and talks to it over standard
input and output. To call the tools by hand from any MCP client,
`plural env serve support-desk` serves it at `http://127.0.0.1:3825/mcp` (`--port` to
change).

### Read files

The Environment can carry files, and so can each Task. In a Trial they sit side by
side, read-only, under `/workspace/resources/environment-resources/` and
`/workspace/resources/task-resources/`. Read them from a tool:

```python
@mcp.tool(annotations={"readOnlyHint": True})
def read_policy() -> str:
    """Read the refund policy."""
    return (plural.mcp.environment_resources() / "resources/policy.md").read_text()
```

:::details Where files come from, and the other helpers
List the Environment's files under `resources` in `environment.yaml`, and put a Task's
in its `resources/` folder. Outside a Trial, `environment_resources()` is the
Environment folder, so the same paths work while you develop.
`plural.mcp.task_resources()` is the running Task's files, or `None`.
`plural.mcp.scratch()` is a writable folder for this Trial only; report what the
server keeps there from `snapshot` if a Verifier should check it. A Harness that reads
files can read both folders through `PLURAL_RESOURCES_DIR`.
:::

### Start from Plural's files server

For documents and data files, you may not need to write anything:

```yaml
apps:
  - name: files
    mcp:
      server: plural.mcp.files:server
```

It offers `list_files`, `read_file` (a range of lines at a time), `search_files`,
`list_tables`, which lists every CSV, JSON, JSONL, and SQLite file as tables, and
`query`, one read-only SQL `SELECT` over them.

:::details Writing, table names, and making it your own
- **Writing.** `plural.mcp.files:writable` adds `write_file`, which writes only to a
  `scratch/` folder. Its snapshot is every file written there.
- **Table names.** A CSV, JSON, or JSONL file is a table named after the file; a SQLite
  file's tables are `<file>.<table>`. A name both the Environment and the Task use
  becomes `environment_resources_<name>` and `task_resources_<name>`.
- **Your own copy.** `plural env app add support-desk --files-server --copy` copies the
  server into the Environment as `files_server.py`, to edit like your own.
:::

### Work in a data lake or warehouse

Give the Agent a few tools that match how people use the data, such as listing tables
and a read-only query with a row limit. Query a snapshot kept in the Environment's
files to compare models and to train, since every Trial sees the same data. This server
queries Parquet files with DuckDB:

```python
import duckdb
from fastmcp import FastMCP

import plural.mcp

mcp = FastMCP("lake")


def connect() -> duckdb.DuckDBPyConnection:
    db = duckdb.connect()
    for path in sorted((plural.mcp.environment_resources() / "lake").glob("*.parquet")):
        db.execute(f"CREATE VIEW {path.stem} AS SELECT * FROM read_parquet('{path}')")
    return db


@mcp.tool(annotations={"readOnlyHint": True})
def list_tables() -> list[str]:
    """List the tables you can query."""
    return [row[0] for row in connect().execute("SHOW TABLES").fetchall()]


@mcp.tool(annotations={"readOnlyHint": True})
def query(sql: str) -> list[dict]:
    """Run one SELECT and return at most 200 rows."""
    if not sql.lstrip().lower().startswith(("select", "with")):
        raise ValueError("Only SELECT queries are allowed.")
    result = connect().execute(sql)
    columns = [item[0] for item in result.description]
    return [dict(zip(columns, row)) for row in result.fetchmany(200)]
```

A package beyond Plural and FastMCP, such as `duckdb`, goes in the Environment's
`runtime.python_packages`; see [Packages](../project/runtimes.md#packages).

:::details Query the live lake instead
Mark the App `remote: true`, so Plural knows a fresh server isn't a fresh lake, and pass
the Agent's own credential to the server:

```yaml
apps:
  - name: lake
    mcp:
      server: server.py:mcp
      remote: true
      env: {WAREHOUSE_TOKEN: "${WAREHOUSE_TOKEN}"}
      credentials: [WAREHOUSE_TOKEN]
```

The server reads `os.environ["WAREHOUSE_TOKEN"]`, so each Agent queries with its own
grants. The App is `live` ([step 5](#5-make-a-remote-server-safe-to-benchmark)) until a
`plural.mcp.reset` hook restores a sandbox schema. To limit where the Runtime may
connect, set `network: allowlist` and `allowed_hosts`; see
[Runtimes](../project/runtimes.md).
:::

## Connect an existing server

### 1. Add the server to an Environment

From inside a project, run `plural env app add` with the command that starts the server:

```bash
plural env app add memory --mcp "npx -y @modelcontextprotocol/server-memory" \
  --server-env 'MEMORY_FILE_PATH=${PLURAL_APP_DIR}/memory.jsonl'
```

```text
App memory (mcp, owned) offers:
  create_entities
  ...
  read_graph  [read-only]
  search_nodes  [read-only]
```

Plural started the server, listed its tools, and wrote an ordinary `environment.yaml`
and a starter Task. The App is named after the server's package; pass `--app NAME` to
choose. Run the command again to add another system.

Each server started with `command` gets a new empty folder every episode,
`${PLURAL_APP_DIR}`. `--server-env` points this server's data file there, so no Trial
sees what an earlier one stored. Check your server's README for where it keeps data;
`TMPDIR` already points into the folder.

For a server reached over HTTP, pass its URL, with headers in single quotes so your
shell leaves `${NAME}` alone: `--mcp https://mcp.example.com/v1 --header
'Authorization=Bearer ${CRM_TOKEN}'`. Each `${NAME}` becomes a credential the Agent
supplies ([step 4](#4-supply-credentials)); export it first so Plural can list the
server's tools.

### 2. Check it

```bash
plural env validate memory
```

`validate` connects to the server and prints each App's kind, control level, actions,
credentials, and secrets, and where each secret comes from, never its value.

### 3. Choose the tools

An Agent does better with fewer, well-described tools. Under `mcp:`, set
`tools: [create_entities, search_nodes]` to offer only some, or `exclude: [delete_entities]`
to drop a few (`--tool NAME` on the command line). Each tool keeps its name; only a name
another App also offers is prefixed, such as `memory__search`. See
[What the Agent sees](../concepts/apps.md#what-the-agent-sees).

### 4. Supply credentials

A server's token belongs to the Agent that uses it, not to the App, so its scopes decide
what the Agent can do and every Trial records whose token acted. Reference it as
`${NAME}` in `headers` or `env`, and list it under `credentials`:

`credentials: [CRM_TOKEN]`, as in the example under step 5. Plural refuses an App that
references a name it doesn't list. Then the Agent declares it in its `agent.yaml`, with
the scopes the token grants, and you save your own value:

```yaml
# agents/sales-bot/agent.yaml
name: sales-bot
model: openai/gpt-5.6
credentials:
  CRM_TOKEN:
    scopes: [read:accounts, write:opportunities]
```

```bash
plural secret set CRM_TOKEN --for agent
plural run --task close-deal --agent sales-bot
```

`plural secret set --for agent` prompts without echoing and saves the value to your
account (also under **Credentials** on your Profile). Each coworker saves their own;
CI can export the value instead. A run stops before it starts if the Agent doesn't
declare a credential an App needs or you have no value for it. A `--model` run declares
none, so it can't use such an App.

The value goes only to the process that runs the Apps: never to the project, the
Trial, the model, or its Harness. `plural trial show` prints whose value acted, its
declared scopes, and a short fingerprint. The system that issued the token enforces
the scopes.

**Setup secrets** belong to the project: the admin token a `reset` command uses, or a
key a Verifier needs. List them under `secrets` and store each once with
`plural secret set CRM_ADMIN_TOKEN`, or export it. `reset` and `snapshot` commands get
the App's secrets and never an Agent's credentials.

### 5. Make a remote server safe to benchmark

A server started with `server` or `command` runs in the Runtime, fresh for every Trial,
so it is `owned`. One that holds project `secrets` is treated as reaching an outside
system unless you mark it `remote: false`.

A remote server is shared, so one Trial's records are the next one's starting point.
With no way to reset it, the App is `live`: a Benchmark refuses it if any tool changes
state, and otherwise marks itself not reproducible. A training Job refuses it.

Point the App at a sandbox with a `reset` hook and it becomes `sandboxed`. `reset` runs
at the start of every episode, with this App's starting state as JSON on stdin:

```yaml
apps:
  - name: crm
    mcp:
      url: https://sandbox.mcp.example.com/v1
      headers:
        Authorization: Bearer ${CRM_TOKEN}
      reset: python scripts/seed_crm.py
      snapshot: python scripts/dump_crm.py
      credentials: [CRM_TOKEN]
      secrets: [CRM_ADMIN_TOKEN]
```

The script wipes the sandbox tenant and loads the records in the Task's
`initial_state` (keyed by App name, which one App may leave out). Anything it prints
becomes the opening observation, so print nothing the Agent shouldn't see.

:::details Write the hooks in Python
Subclass `MCPApp` and override `reset` and `snapshot`, calling the server's tools with
`self.call_tool("create_ticket", **ticket)`. Those calls act with the running Agent's
credential; use a `reset` command with a setup secret when the reset needs more rights.
Point the Environment at the class with `python: apps/crm.py:CRM`, and pass the server
settings (`url`, `headers`, `credentials`) under `config`. `App.mcp(...)` takes the
same settings for an Environment built in Python.
:::

### 6. Check the work in a Verifier

A Verifier should check what happened in the system, not what the Agent says happened.
Read the `snapshot` hook's output as `episode.apps["crm"].final`, or call a read-only
tool while the Trial's Runtime is still running:

```python
from plural import Episode, VerifierOutput


def ticket_closed(episode: Episode) -> VerifierOutput:
    ticket = episode.apps["crm"].query("get_ticket", id="T-7")
    return VerifierOutput(score=float(ticket["status"] == "closed"))
```

`query` refuses a tool that changes state. It returns the tool's structured content
when the server sends some, and its text otherwise. Each call the Agent makes is
recorded on the Trial as an `environment.step`, with the App, tool, arguments, and
result. See [Verifiers](../project/verifiers.md).

## Settings and troubleshooting

:::details Every setting under `mcp:`
| Setting | Meaning |
| --- | --- |
| `server`, `command`, `url` | Exactly one: a FastMCP server (`file.py:name` or `package.module:name`) or a command, started in the Runtime, or a Streamable HTTP URL. |
| `headers`, `env` | HTTP headers for a `url` server; environment variables for the others. Values may contain `${NAME}`, and `env` may use `${PLURAL_APP_DIR}`. |
| `cwd` | Working folder for a `command` server. |
| `remote` | `true` when a server in the Runtime works on an outside system. |
| `tools`, `exclude` | Offer only these tools, or never these. |
| `reset`, `snapshot` | Commands that seed the App from its starting state on stdin, and print its state as JSON. |
| `restore` | Command that puts the server back as `snapshot` printed it, so a Trial can be forked from any step. Needs `snapshot_on_step`. |
| `snapshot_on_step` | Also snapshot before and after every action. Off by default; it costs a call per step. |
| `actions` | Tool declarations to use instead of asking the server. |
| `timeout_seconds` | How long one tool call may run. Default 60. |
| `credentials`, `secrets` | Names the running Agent supplies, and names the project supplies. |
:::

:::details Common errors
`plural env validate` reports each of these, naming the App.

| Error | What to do |
| --- | --- |
| `Agent 'gpt-5.6' does not carry: CRM_TOKEN` | Declare it in `agent.yaml` and run with `--agent`. |
| `declares CRM_TOKEN but has no value for it` | `plural secret set CRM_TOKEN --for agent`, or export it. |
| `App 'crm' needs CRM_ADMIN_TOKEN` | Store the setup secret with `plural secret set`, or export it. |
| `MCP server exited: exit code 1` | It crashed on startup, often for a missing variable; see its `server.log`. |
| `Cannot reach MCP server https://...` | Check the URL, and that it speaks Streamable HTTP. |
| `MCP server did not answer in time` | Raise `timeout_seconds`. |
:::
