---
route: /docs/start/from-a-system
title: Start from a system
order: 33
description: "Add the systems your work happens in, such as an MCP server, an HTTP API, or a database, to an Environment as Apps. Then write a Verifier that checks the systems themselves and run models against it."
audience: all
nav: true
nav_group: Build
---
# Start from a system

**You start with** the systems the work happens in: Salesforce behind an MCP server, an
HTTP API with an OpenAPI document, or data in files or a database.

**You end with** an Environment with each system as an App, a Verifier that checks
the systems themselves rather than the Agent's claims, and a Benchmark you can run
any model on.

This page uses the open-source memory MCP server, so every command runs as written. It
needs [Node.js](https://nodejs.org).

## 1. Pick the connection type

| Your system offers | Add it with |
| --- | --- |
| An MCP server, started locally or reached at a URL | `plural env app add ENV --mcp URL_OR_COMMAND` |
| An HTTP API with an OpenAPI document | `plural env app add ENV --openapi SPEC` |
| Recorded conversations of an agent using it | `plural env app add ENV --traces FILE`; see [Start from traces](from-traces.md) |
| Files: documents, CSV, JSON, JSONL, or SQLite | `plural env app add ENV --files-server`; see [Plural's files server](../guides/connect-mcp-server.md#start-from-plurals-files-server) |
| A database, warehouse, or data lake | Your own FastMCP server; see [Work in a data lake](../guides/connect-mcp-server.md#work-in-a-data-lake-or-warehouse) |
| Nothing an Agent can call yet | `plural env init`, then write the tools; see [MCP servers](../guides/connect-mcp-server.md) |

Each `plural env app add` adds one system as an App, creating the Environment the
first time; on pluralintel.com, use **Add system** on the Environment's Apps tab.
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

Plural created the `office` Environment with one App, `memory`, whose actions are the
server's tools; `[read-only]` marks tools that say they change nothing. `--server-env`
keeps the graph in `${PLURAL_APP_DIR}`, a new empty folder every episode, so no Trial
sees another's data. The drafted starter Task, `office-first`, only reads and is
judged by a model.

## 3. Give the Agent its credentials

The memory server needs none. A system that does, such as a CRM added with
`--header 'Authorization=Bearer ${CRM_TOKEN}'`, takes the credential of the Agent that
runs, so each Agent acts as its own user with its own scopes. The Agent declares
`CRM_TOKEN` under `credentials:` in its `agent.yaml`, and you save your own value:

```bash
plural agent init sales-bot
plural secret set CRM_TOKEN --for agent
```

Runs that use the App then take `--agent sales-bot`; a `--model` run carries no
credentials. See [Supply credentials](../guides/connect-mcp-server.md#4-supply-credentials).

## 4. Choose a control level

`plural env validate office` prints each App's
[control level](../concepts/apps.md#control-levels), which decides where it can be
used. A server started with `command` or `server`, like this one, is `owned`: fresh
for every Trial. A remote server is `live`, which training refuses and a Benchmark
allows only if every action reads, until a `reset` hook on a sandbox makes it
`sandboxed`; see
[Make a remote server safe to benchmark](../guides/connect-mcp-server.md#5-make-a-remote-server-safe-to-benchmark).

## 5. Write a Verifier that queries the App

A Verifier grades the finished episode on its checks, and Plural computes the score
Benchmarks rank on from them.

```bash
plural verifier init remembered --type code
```

In `verifiers/remembered/verifier.yaml`, rename the starter check `done` to
`remembered`, and replace `verifiers/remembered/verify.py` with:

```python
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

`query` calls one of the App's read-only tools while the Trial's Runtime is still
running, so the Verifier checks what is actually in the system. An App with a
`snapshot` hook also offers `episode.apps["memory"].final`. See
[Verifiers](../project/verifiers.md).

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

Fill in each `PLURAL-TODO` in `benchmarks/memory/`, then check:

```bash
plural benchmark validate memory
```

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

When the work spans systems, add each to the same Environment. Every
`plural env app add` appends an App and keeps everything already there:

```bash
plural env app add support --mcp https://mcp.example.com/v1 --app crm \
  --header 'Authorization=Bearer ${CRM_TOKEN}'
plural env app add support --openapi billing.yaml \
  --header 'Authorization=Bearer ${BILLING_TOKEN}'
```

The Agent gets one list of tools from all of them, which `plural env validate` shows
exactly as the model will; only a name two Apps share is prefixed, such as
`crm__search`. Each App keeps its own control level and credentials, and one `check`
can query both `episode.apps["crm"]` and `episode.apps["billing"]`. For a rule such as
"a refund also closes the ticket", see
[Compose Apps](../concepts/apps.md#compose-apps-into-an-environment).

## Where you are now

You have a Benchmark, `memory`, that you can rerun on any model with
`plural run --benchmark memory --model <model>`, or repeat exactly with
`plural job rerun <job-id>`. Next, add Tasks for the work you care about.
