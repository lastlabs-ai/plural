---
route: /docs/guides/connect-mcp-server
title: MCP servers
order: 31
description: Make an MCP server an App. Write your own with FastMCP, or connect a local or remote one.
audience: all
nav: true
nav_group: Build
---
<!-- examples: first-project -->

# MCP servers

Any MCP server can be an [App](../concepts/apps.md). Its tools become the Agent's
actions, and Plural manages the session, the credentials, and the record of each
call. Write one with [FastMCP](https://gofastmcp.com), or connect one that exists.

## Write your own server

```bash
pip install 'plural[mcp]'
plural env init support-queue --bare
```

This command writes `environments/support-queue/` with an `environment.yaml` and a
`server.py`. Without `--bare`, it also writes a starter Task and Verifier. Replace
the example tools in `server.py`:

```python
# environments/support-queue/server.py
from fastmcp import FastMCP

import plural.mcp

mcp = FastMCP("support-desk")
TICKETS: list[dict] = []


@mcp.tool(annotations={"readOnlyHint": True})
def list_tickets(status: str = "open") -> list[dict]:
    """List tickets with this status."""
    return [ticket for ticket in TICKETS if ticket["status"] == status]


@mcp.tool(annotations={"readOnlyHint": True})
def read_policy() -> str:
    """Read the refund policy."""
    return (plural.mcp.environment_resources() / "resources/policy.md").read_text()


@plural.mcp.reset(mcp)
def start(initial_state: dict) -> None:
    TICKETS[:] = [dict(ticket) for ticket in initial_state.get("tickets", [])]


@plural.mcp.snapshot(mcp)
def state() -> dict:
    return {"tickets": TICKETS}
```

The model reads the docstring, and the Agent sees what a tool returns or raises.
Mark a tool that changes nothing with `readOnlyHint`. Verifiers can call only those,
and a Benchmark treats every other tool as changing the system.

The `reset` hook receives the starting State each episode. Return text only if the
Agent should see it. The `snapshot` hook returns the State a Verifier reads.

The `environment.yaml` names the server as the one App:

```yaml
# environments/support-queue/environment.yaml
name: support-queue
apps:
  - name: support_queue
    mcp:
      server: server.py:mcp
```

A Task sets the starting State in `task.yaml`:

```yaml
# part of tasks/ticket-1/task.yaml
initial_state:
  tickets:
    - {id: T-7, status: open, subject: Refund for a damaged order}
```

Plural starts a fresh copy of the server for every Trial, over standard input and
output. To try the tools from an MCP client, run `plural env serve support-queue`,
which serves `http://127.0.0.1:3825/mcp`.

### Read files

A tool can read the Environment's and the Task's read-only
[resources](../project/environments.md#resources), as `read_policy` does. List the
Environment's files under `resources` in `environment.yaml`. A Task's files go in its
`resources/` folder. Outside a Trial, `environment_resources()` is the Environment
folder, so the same paths work while you develop.

`plural.mcp.task_resources()` returns the Task's files, or `None`.
`plural.mcp.scratch()` is a folder you can write to, for this Trial only.

### Start from Plural's files server

For documents and data files, you may need no code:

```yaml
# part of environments/support-queue/environment.yaml
apps:
  - name: files
    mcp:
      server: plural.mcp.files:server
```

It offers `list_files`, `read_file` (a range of lines at a time), and
`search_files`. `list_tables` lists every CSV, JSON, JSONL, and SQLite file as
tables, and `query` runs one read-only SQL `SELECT` over them.

:::details Writing, table names, and making it your own
- **Writing.** `plural.mcp.files:writable` adds `write_file`, which writes only to a
  `scratch/` folder. Its snapshot is every file written there.
- **Table names.** A CSV, JSON, or JSONL file is a table named after the file. A
  SQLite file's tables are `<file>.<table>`. A name both the Environment and the Task
  use becomes `environment_resources_<name>` and `task_resources_<name>`.
- **Your own copy.** `plural env app add support-queue --files-server --copy` copies
  the server into the Environment for you to edit.
:::

### Work in a data lake or warehouse

Give the Agent a few tools that match how people use the data, such as a read-only
query with a row limit. Keep a snapshot of the data in the Environment's files, so
every Trial sees the same rows. This server queries Parquet files with DuckDB:

```python
import duckdb
from fastmcp import FastMCP

import plural.mcp

mcp = FastMCP("lake")


@mcp.tool(annotations={"readOnlyHint": True})
def query(sql: str) -> list[dict]:
    """Run one SELECT and return at most 200 rows."""
    if not sql.lstrip().lower().startswith(("select", "with")):
        raise ValueError("Only SELECT queries are allowed.")
    db = duckdb.connect()
    for path in sorted((plural.mcp.environment_resources() / "lake").glob("*.parquet")):
        db.execute(f"CREATE VIEW {path.stem} AS SELECT * FROM read_parquet('{path}')")
    result = db.execute(sql)
    columns = [item[0] for item in result.description]
    return [dict(zip(columns, row)) for row in result.fetchmany(200)]
```

List `duckdb` in the Environment's
[`runtime.python_packages`](../project/runtimes.md#packages).

:::details Query the live lake instead
A fresh server isn't a fresh lake, so set `remote: true`. Pass the Agent's own
credential, which the server reads from `os.environ`:

<!-- example: not run, needs a WAREHOUSE_TOKEN credential -->
```yaml
# part of environments/support-queue/environment.yaml
apps:
  - name: lake
    mcp:
      server: server.py:mcp
      remote: true
      env: {WAREHOUSE_TOKEN: "${WAREHOUSE_TOKEN}"}
      credentials: [WAREHOUSE_TOKEN]
```

The App is `live` until a `plural.mcp.reset` hook restores a sandbox schema
([step 5](#5-make-a-remote-server-safe-to-benchmark)). To limit where the Runtime can
connect, set `network: allowlist` with `allowed_hosts`.
:::

## Connect an existing server

### 1. Add the server to an Environment

In a project, run `plural env app add` with the command that starts the server:

```bash
plural env app add support-queue --mcp "npx -y @modelcontextprotocol/server-memory" \
  --server-env 'MEMORY_FILE_PATH=${PLURAL_APP_DIR}/memory.jsonl'
```

Plural starts the server, prints its tools, and adds the App to `environment.yaml`,
with a new Environment and starter Task the first time. The App is named after
the server's package, or `--app NAME` chooses.

Each server started with `command` gets a new empty folder every episode,
`${PLURAL_APP_DIR}`, with `TMPDIR` inside it. Here, `--server-env` keeps the data file
there, so no Trial sees what an earlier one stored.

For a server reached over HTTP, pass its URL. Put headers in single quotes, so your
shell leaves `${NAME}` alone:
`--mcp https://mcp.example.com/v1 --header 'Authorization=Bearer ${CRM_TOKEN}'`.
Each `${NAME}` becomes a credential the Agent supplies
([step 4](#4-supply-credentials)). Export it first, so Plural can list the tools.

### 2. Check it

```bash
plural env validate support-queue
```

It connects and prints each App's kind, control level, actions, credentials, and
secrets.

### 3. Choose the tools

An Agent does better with [fewer tools](../concepts/apps.md#what-the-agent-sees). To
offer only some, set `tools: [create_entities, search_nodes]` under `mcp:`, or pass
`--tool NAME`. To drop a few, set `exclude: [delete_entities]`.

### 4. Supply credentials

A server's token belongs to the Agent that uses it, not to the App, so its scopes
limit the Agent. Write it as `${NAME}` in `headers` or `env`, and list
it under `credentials`, as in [step 5](#5-make-a-remote-server-safe-to-benchmark).
The Agent declares it in `agent.yaml`, with the scopes the token grants:

```yaml
# agents/sales-bot/agent.yaml
name: sales-bot
model: openai/gpt-5.6
credentials:
  CRM_TOKEN:
    scopes: [read:accounts, write:opportunities]
```

Save your value, then run the Agent:

```bash
plural secret set CRM_TOKEN --for agent
plural run --task close-deal --agent sales-bot
```

`--for agent` saves the value to your account, under **Credentials** on your Profile,
so each coworker saves their own. CI can export it instead.

A run stops before it starts if the Agent lacks a credential an App needs, or a scope
it requires, or you have no value. So a `--model` run can't use such an App. The value goes only to the process that runs the Apps.
`plural trial show` prints whose value acted, its scopes, and a short fingerprint.

**Setup secrets** belong to the project, such as the admin token a `reset` command
uses, or a key a Verifier needs. List them under `secrets`, and store each with
`plural secret set CRM_ADMIN_TOKEN` or export it. The `reset` and `snapshot` commands
get these, never an Agent's credentials.

### 5. Make a remote server safe to Benchmark

A remote server is shared, so one Trial's records are where the next one starts. With no way to reset it, the App is `live`. A training Job refuses it, and so
does a Benchmark if any tool changes the system
([control levels](../concepts/apps.md#control-levels)).

Point the App at a sandbox with a `reset` hook, and it becomes `sandboxed`. The
command runs at the start of every episode, with the App's starting State as JSON on
stdin. These settings go under the App's `mcp:` in `environment.yaml`, or into
`App.mcp(...)` in Python:

```python
from plural import App

crm = App.mcp(
    "crm",
    url="https://sandbox.mcp.example.com/v1",
    headers={"Authorization": "Bearer ${CRM_TOKEN}"},
    reset="python scripts/seed_crm.py",
    snapshot="python scripts/dump_crm.py",
    credentials=["CRM_TOKEN"],
    secrets=["CRM_ADMIN_TOKEN"],
)
```

The script clears the sandbox tenant and loads the Task's `initial_state`. Its output
becomes the first observation, so print nothing the Agent shouldn't see.

:::details Write the hooks in Python
Subclass `MCPApp` and override `reset` and `snapshot`. Call the server's tools with
`self.call_tool("create_ticket", **ticket)`, which acts with the running Agent's
credential. Point the Environment at the class with `python: apps/crm.py:CRM`, with
the server settings under `config`.
:::

### 6. Check the work in a Verifier

A [Verifier](../project/verifiers.md) should check what happened in the system, not
what the Agent says happened. Read the `snapshot` hook's output as `episode.apps["crm"].final`, or call a
read-only tool while the Trial's Runtime still runs:

```python
from plural import Episode, VerifierOutput


def ticket_closed(episode: Episode) -> VerifierOutput:
    ticket = episode.apps["crm"].query("get_ticket", id="T-7")
    return VerifierOutput(checks={"closed": ticket["status"] == "closed"})
```

`query` refuses a tool that changes the system. It returns the tool's structured
content when the server sends some, or its text.

## Settings and troubleshooting

:::details Every setting under `mcp:`
| Setting | Meaning |
| --- | --- |
| `server`, `command`, `url` | Exactly one: a FastMCP server (`file.py:name` or `package.module:name`), a command started in the Runtime, or a Streamable HTTP URL. |
| `headers`, `env` | HTTP headers for `url`; environment variables otherwise. Values can contain `${NAME}`, and `env` also `${PLURAL_APP_DIR}`. |
| `cwd` | Working folder for `command`. |
| `remote` | `true` when a server in the Runtime works on an outside system. |
| `tools`, `exclude` | Offer only these tools, or never these. |
| `reset`, `snapshot` | Commands that load the App's starting State from stdin, and print its State as JSON. |
| `restore` | Command that puts the server back as `snapshot` printed it, so you can fork a Trial. Needs `snapshot_on_step`. |
| `snapshot_on_step` | Also snapshot around every action, at a call per step. Off by default. |
| `actions` | Tool declarations to use instead of asking the server. |
| `timeout_seconds` | How long one tool call can run. Default 60. |
| `credentials`, `secrets` | Names the running Agent supplies, and names the project supplies. |
:::

:::details Common errors
`plural env validate` reports each of these, with the App's name.

| Error | What to do |
| --- | --- |
| `Agent 'gpt-5.6' does not carry: CRM_TOKEN` | Declare it in `agent.yaml` and run with `--agent`. |
| `declares CRM_TOKEN but has no value for it` | `plural secret set CRM_TOKEN --for agent`, or export it. |
| `App 'crm' needs CRM_ADMIN_TOKEN` | `plural secret set CRM_ADMIN_TOKEN`, or export it. |
| `MCP server exited: exit code 1` | It failed at startup; read its `server.log`. |
| `Cannot reach MCP server https://...` | Check the URL, and that it speaks Streamable HTTP. |
| `MCP server did not answer in time` | Increase `timeout_seconds`. |
:::
