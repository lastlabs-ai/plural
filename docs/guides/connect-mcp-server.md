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
that names it as the one App (`mcp: {server: server.py:mcp}`); without `--bare`, also a
starter Task and Verifier. Replace the example tools in `server.py`:

```python
from fastmcp import FastMCP

import plural.mcp

mcp = FastMCP("support-desk")
TICKETS: list[dict] = []


@mcp.tool(annotations={"readOnlyHint": True})
def list_tickets(status: str = "open") -> list[dict]:
    """List tickets with this status."""
    return [ticket for ticket in TICKETS if ticket["status"] == status]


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
receives the starting state each episode (return text only if the Agent should see
it), and `snapshot` returns the state a Verifier reads. A Task sets the starting state
in `task.yaml`:

```yaml
initial_state:
  tickets:
    - {id: T-7, status: open, subject: Refund for a damaged order}
```

Plural starts a fresh copy of the server for every Trial, over standard input and
output. To try the tools from any MCP client, `plural env serve support-desk` serves
it at `http://127.0.0.1:3825/mcp`.

### Read files

An App reads the Environment's and the Task's read-only
[resources](../project/environments.md#resources) from a tool:

```python
@mcp.tool(annotations={"readOnlyHint": True})
def read_policy() -> str:
    """Read the refund policy."""
    return (plural.mcp.environment_resources() / "resources/policy.md").read_text()
```

List the Environment's files under `resources` in `environment.yaml`, and put a Task's
in its `resources/` folder. Outside a Trial, `environment_resources()` is the
Environment folder, so the same paths work while you develop.
`plural.mcp.task_resources()` is the Task's files, or `None`, and
`plural.mcp.scratch()` is a writable folder for this Trial only.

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
  server into the Environment, to edit like your own.
:::

### Work in a data lake or warehouse

Give the Agent a few tools that match how people use the data, such as a read-only
query with a row limit, over a snapshot kept in the Environment's files so every Trial
sees the same data. This one queries Parquet files with DuckDB:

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

List `duckdb` in the Environment's `runtime.python_packages`; see
[Packages](../project/runtimes.md#packages).

:::details Query the live lake instead
Mark the App `remote: true`, since a fresh server isn't a fresh lake, and pass the
Agent's own credential, which the server reads from `os.environ`:

```yaml
apps:
  - name: lake
    mcp:
      server: server.py:mcp
      remote: true
      env: {WAREHOUSE_TOKEN: "${WAREHOUSE_TOKEN}"}
      credentials: [WAREHOUSE_TOKEN]
```

The App is `live` ([step 5](#5-make-a-remote-server-safe-to-benchmark)) until a
`plural.mcp.reset` hook restores a sandbox schema. `network: allowlist` with
`allowed_hosts` limits where the Runtime may connect.
:::

## Connect an existing server

### 1. Add the server to an Environment

From inside a project, run `plural env app add` with the command that starts the server:

```bash
plural env app add memory --mcp "npx -y @modelcontextprotocol/server-memory" \
  --server-env 'MEMORY_FILE_PATH=${PLURAL_APP_DIR}/memory.jsonl'
```

Plural starts the server, prints its tools, and writes an `environment.yaml` and a
starter Task. The App is named after the server's package; `--app NAME` chooses. Run
the command again to add another system. Each server started with `command` gets a new
empty folder every episode, `${PLURAL_APP_DIR}` (`TMPDIR` points into it);
`--server-env` keeps this server's data file there, so no Trial sees what an earlier
one stored.

For a server reached over HTTP, pass its URL, with headers in single quotes so your
shell leaves `${NAME}` alone: `--mcp https://mcp.example.com/v1 --header
'Authorization=Bearer ${CRM_TOKEN}'`. Each `${NAME}` becomes a credential the Agent
supplies ([step 4](#4-supply-credentials)); export it first so Plural can list the
tools.

### 2. Check it

```bash
plural env validate memory
```

`validate` connects and prints each App's kind, control level, actions, credentials,
and secrets.

### 3. Choose the tools

An Agent does better with fewer tools. Under `mcp:`, set
`tools: [create_entities, search_nodes]` to offer only some (`--tool NAME` on the
command line), or `exclude: [delete_entities]` to drop a few. See
[What the Agent sees](../concepts/apps.md#what-the-agent-sees).

### 4. Supply credentials

A server's token belongs to the Agent that uses it, not to the App, so its scopes decide
what the Agent can do. Reference it as `${NAME}` in `headers` or `env` and list it
under `credentials`, as in step 5. The Agent declares it in its `agent.yaml`, with the
scopes the token grants, and you save your own value:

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

`--for agent` saves the value to your account (also under **Credentials** on your
Profile), so each coworker saves their own; CI can export it instead. A run stops
before it starts if the Agent doesn't declare a credential an App needs, lacks a scope
the App requires, or you have no value, so a `--model` run can't use such an App. The
value goes only to the process that runs the Apps; `plural trial show` prints whose
value acted, its scopes, and a short fingerprint.

**Setup secrets** belong to the project: the admin token a `reset` command uses, or a
key a Verifier needs. List them under `secrets` and store each with
`plural secret set CRM_ADMIN_TOKEN`, or export it. `reset` and `snapshot` commands get
these, never an Agent's credentials.

### 5. Make a remote server safe to benchmark

A remote server is shared, so one Trial's records are the next one's starting point.
With no way to reset it, the App is `live`: a training Job refuses it, and so does a
Benchmark if any tool changes state (see
[Control levels](../concepts/apps.md#control-levels)). Point it at a sandbox with a
`reset` hook and it becomes `sandboxed`. `reset` runs at the start of every episode,
with this App's starting state as JSON on stdin:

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

The script wipes the sandbox tenant and loads the Task's `initial_state`. Anything it
prints becomes the opening observation, so print nothing the Agent shouldn't see.

:::details Write the hooks in Python
Subclass `MCPApp` and override `reset` and `snapshot`, calling the server's tools with
`self.call_tool("create_ticket", **ticket)`, which acts with the running Agent's
credential. Point the Environment at the class with `python: apps/crm.py:CRM`, with the
server settings under `config`. `App.mcp(...)` takes the same settings in Python.
:::

### 6. Check the work in a Verifier

A Verifier should check what happened in the system, not what the Agent says happened.
Read the `snapshot` hook's output as `episode.apps["crm"].final`, or call a read-only
tool while the Trial's Runtime is still running:

```python
from plural import Episode, VerifierOutput


def ticket_closed(episode: Episode) -> VerifierOutput:
    ticket = episode.apps["crm"].query("get_ticket", id="T-7")
    return VerifierOutput(checks={"closed": ticket["status"] == "closed"})
```

`query` refuses a tool that changes state, and returns the tool's structured content
when the server sends some, or its text. See [Verifiers](../project/verifiers.md).

## Settings and troubleshooting

:::details Every setting under `mcp:`
| Setting | Meaning |
| --- | --- |
| `server`, `command`, `url` | Exactly one: a FastMCP server (`file.py:name` or `package.module:name`) or a command started in the Runtime, or a Streamable HTTP URL. |
| `headers`, `env` | HTTP headers for `url`; environment variables otherwise. Values may contain `${NAME}`, and `env` `${PLURAL_APP_DIR}`. |
| `cwd` | Working folder for `command`. |
| `remote` | `true` when a server in the Runtime works on an outside system. |
| `tools`, `exclude` | Offer only these tools, or never these. |
| `reset`, `snapshot` | Commands that seed the App from its starting state on stdin, and print its state as JSON. |
| `restore` | Command that puts the server back as `snapshot` printed it, so a Trial can be forked. Needs `snapshot_on_step`. |
| `snapshot_on_step` | Also snapshot around every action, at a call per step. Off by default. |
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
| `App 'crm' needs CRM_ADMIN_TOKEN` | `plural secret set CRM_ADMIN_TOKEN`, or export it. |
| `MCP server exited: exit code 1` | It crashed on startup; see its `server.log`. |
| `Cannot reach MCP server https://...` | Check the URL, and that it speaks Streamable HTTP. |
| `MCP server did not answer in time` | Raise `timeout_seconds`. |
:::
