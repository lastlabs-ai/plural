---
route: /docs/start/from-a-system
title: Start from a system
order: 33
description: "Add the systems your work happens in, such as an MCP server, an HTTP API, or a database, to an Environment as Apps. Then write a Verifier that checks the systems themselves and run models against it."
audience: all
nav: true
nav_group: Build
---
<!-- examples: walkthrough -->

# Start from a system

Add the systems your work happens in to an [Environment](../project/environments.md)
as [Apps](../concepts/apps.md), such as Salesforce behind an MCP server, an HTTP API,
or a database. Then write a [Verifier](../project/verifiers.md) that checks the
systems, not what the Agent says, and run models on a Benchmark.

This page uses the open-source memory MCP server, which needs
[Node.js](https://nodejs.org), so every command runs as written.

## 1. Pick the connection type

| Your system offers | Add it with |
| --- | --- |
| An MCP server, started locally or reached at a URL | `plural env app add ENV --mcp URL_OR_COMMAND` |
| An HTTP API with an OpenAPI document | `plural env app add ENV --openapi SPEC` |
| Recorded conversations of your agent using it | `plural env app add ENV --traces FILE`; read [Start from traces](from-traces.md) |
| Files: documents, CSV, JSON, JSONL, or SQLite | `plural env app add ENV --files-server`; read [Plural's files server](../guides/connect-mcp-server.md#start-from-plurals-files-server) |
| A database, warehouse, or data lake | Your own FastMCP server; read [Work in a data lake](../guides/connect-mcp-server.md#work-in-a-data-lake-or-warehouse) |
| Nothing an Agent can call yet | `plural env init`, then write the tools; read [MCP servers](../guides/connect-mcp-server.md) |

Each `plural env app add` adds one system as an App, and creates the Environment the
first time. On pluralintel.com, use **Add system** on the Environment's Apps tab.
Create a project:

```bash
plural init notes
cd notes
```

## 2. Add the system

```bash
plural env app add office \
  --mcp "npx -y @modelcontextprotocol/server-memory" \
  --server-env 'MEMORY_FILE_PATH=${PLURAL_APP_DIR}/memory.jsonl'
```

```text
Created environment office:
  environments/office/environment.yaml
  tasks/office-first/task.yaml
  verifiers/office-check/verifier.yaml
  ...

App memory (mcp, owned) offers:
  create_entities
  ...
  search_nodes  [read-only]
```

Plural created the `office` Environment with one App, `memory`. Its actions are
the server's tools, and `[read-only]` marks tools that say they change nothing.
`--server-env` keeps the graph in `${PLURAL_APP_DIR}`, a new empty folder every
episode, so no Trial sees another's data. A model judges the drafted starter
Task, `office-first`, which only reads.

## 3. Give the Agent its credentials

The memory server needs none. A system that does, such as a CRM added with
`--header 'Authorization=Bearer ${CRM_TOKEN}'`, takes the credential of the Agent that
runs. So each Agent acts as its own user, with its own scopes. Create the Agent and
save your value:

```bash
plural agent init sales-bot --model openai/gpt-5.6-luna
plural secret set CRM_TOKEN --for agent
```

The Agent declares it in `agent.yaml`:

```yaml
# part of agents/sales-bot/agent.yaml
credentials:
  CRM_TOKEN:
    scopes: [read:accounts, write:opportunities]
```

Runs that use the App take `--agent sales-bot`. A `--model` run carries no
credentials. Read [Supply credentials](../guides/connect-mcp-server.md#4-supply-credentials).

## 4. Choose a control level

`plural env validate office` prints the
[control level](../concepts/apps.md#control-levels) of each App, which decides where
you can use it. A server started with `command` or `server`, like this one, is
`owned`: fresh for every Trial.

A remote server is `live`: training refuses it, and a Benchmark allows it only if
every action reads. A `reset` hook on a sandbox makes it `sandboxed`. Read how
to [make a remote server safe](../guides/connect-mcp-server.md#5-make-a-remote-server-safe-to-benchmark).

## 5. Write a Verifier that queries the App

A Verifier grades the finished episode on its checks, and Plural computes the score
Benchmarks rank on from them.

```bash
plural verifier init remembered --type code
```

In `verifiers/remembered/verifier.yaml`, rename the starter check `done` to
`remembered`. Replace `verifiers/remembered/verify.py` with:

```python
# verifiers/remembered/verify.py
import json

from plural import Episode, VerifierOutput


def check(episode: Episode) -> VerifierOutput:
    """Grade the finished episode by asking the memory server, not the Agent's reply."""
    found = episode.apps["memory"].query("search_nodes", query="Ada Lovelace")
    graph = found if isinstance(found, dict) else json.loads(found)
    stored = [item for item in graph.get("entities", []) if item["name"] == "Ada Lovelace"]
    notes = " ".join(" ".join(item.get("observations", [])) for item in stored).lower()
    return VerifierOutput(
        checks={"remembered": "mathematician" in notes}, evidence=[json.dumps(stored)]
    )
```

`query` calls one of the App's read-only tools while the Trial's Runtime still runs,
so the Verifier checks what is in the system. An App with a `snapshot` hook also
offers `episode.apps["memory"].final`.

## 6. Write a Task and a Benchmark

```bash
plural task init remember-ada --environment office --verifier remembered
plural benchmark init memory
plural benchmark add remember-ada --benchmark memory
```

Replace `tasks/remember-ada/instruction.md` with what the Agent must do:

```text
Store this in memory: Ada Lovelace is a person. Add the observation that she was a
mathematician who wrote the first published algorithm.
```

Fill in each `PLURAL-TODO` in `benchmarks/memory/`, then run
`plural benchmark validate memory`.

## 7. Run a Job

```bash
plural run --benchmark memory --model openai/gpt-5.6-luna
plural trial show trl_25307cebd405ee1f5018590a
```

```text
  Verifier remembered: succeeded score=1.0
    - [{"entityType": "person", "name": "Ada Lovelace", "observations": ["She was a mathematician who wrote the first published algorithm."]}]
```

The evidence is the server's answer, not the model's.

## Several systems in one Environment

When the work spans systems, add each to the same Environment. Each
`plural env app add` adds an App and keeps the Apps already there:

```bash
plural env app add support --mcp https://mcp.example.com/v1 --app crm \
  --header 'Authorization=Bearer ${CRM_TOKEN}'
plural env app add support --openapi billing.yaml \
  --header 'Authorization=Bearer ${BILLING_TOKEN}'
```

The Agent gets one list of tools from all Apps. `plural env validate` shows the
list exactly as the model sees it. Only a name two Apps share gets a prefix,
such as `crm__search`. Each App keeps its own control level and credentials. One
`check` can query both `episode.apps["crm"]` and `episode.apps["billing"]`. For a
rule such as "a refund also closes the ticket", read
[Compose Apps](../concepts/apps.md#compose-apps-into-an-environment).

## Where you are now

You have a Benchmark, `memory`, that you can run again on any model with
`plural run --benchmark memory --model <model>`. To repeat a Job exactly, run
`plural job rerun <job-id>`. Next, add Tasks for the work you care about.
