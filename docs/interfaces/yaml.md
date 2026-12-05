---
route: /docs/interfaces/yaml
title: YAML and serialization
order: 125
description: Describe Environments, Tasks, Verifiers, Harnesses, Agents, and Benchmarks as short YAML files in a project, with Python files supplying any behavior.
audience: all
nav: true
nav_group: Reference
---
# YAML and serialization

Most of a Plural project is plain settings: which model an Agent uses, which Tasks a
Benchmark holds, which Verifier grades a Task. You write those in short YAML files, and
anything that has to *do* something lives in a Python file beside it. The CLI and the
Python SDK read the same files and build the same objects from them.

## One manifest per resource

Each resource is a folder named after it, holding one YAML file named after its kind:
the resource's **manifest**.

```text
project.yaml                  project name and description
plural.lock                   written by Plural and updated by push; commit it, do not edit it
environments/<name>/          environment.yaml, server.py or environment.py, README.md, optional resources/
tasks/<name>/                 task.yaml, instruction.md, optional resources/
verifiers/<name>/             verifier.yaml, verify.py
harnesses/<name>/             harness.yaml, harness.py
agents/<name>/                agent.yaml
benchmarks/<name>/            benchmark.yaml, README.md
```

`plural <kind> init <name>` writes each folder from a template, with a comment on every
field and a `PLURAL-TODO` marker wherever you must fill something in. Validation
reports every marker left, and `push` and `run --record` refuse until none are.

Every manifest follows the same rules:

- `name` must match the folder name.
- `version` is optional. It asks for a release version on the next push; the hosted
  project numbers each pushed revision itself, so you never need to bump it.
- Other resources are referenced by name, such as `environment: support-queue`.
- Python behaviour is referenced as `file.py:Object`, relative to the manifest.
- File paths are relative to the manifest and must stay inside the resource folder.
- Unknown keys are errors. Optional fields use the same defaults as the Python SDK.
- Credentials never belong in a manifest; supply them when the run starts.

Download the JSON Schema for every manifest from
[project-schemas.json](../assets/project-schemas.json) for completion and validation in
your editor. The [field catalog](../reference/fields.md) lists every field.

## Agents

An `agent.yaml` holds only the values you set. With no `harness`, the Agent uses
`native`, Plural's built-in tool loop. To attach a built-in
[Harness](../project/harnesses.md), name it and set its options; a custom Harness in
the project's `harnesses/` folder is named the same way:

```yaml
name: support-claude
model: anthropic/claude-sonnet-5
instructions: Use the available actions and check the result before finishing.
harness: claude-code
harness_config:
  reasoning_effort: high
```

## Tasks and Benchmarks

A Task names its one Environment and its Verifiers. `tasks/ticket-1/task.yaml`:

```yaml
name: ticket-1
version: 0.1.0
instructions: instruction.md
environment: support-queue
verifiers:
  - correct-category
info:
  ticket_id: ticket-1
initial_state:
  ticket_id: ticket-1
```

A Benchmark lists its Tasks by name, with the rules for ranking results. It needs a
`README.md` beside `benchmark.yaml`, and unset `scoring` fields take their defaults:

```yaml
name: support-triage
version: 1.0.0
description: Categorize and resolve support tickets according to policy.
purpose: Measures whether an Agent routes a ticket to the right team and closes it.
tasks:
  - ticket-1
  - ticket-2
  - ticket-3
scoring:
  description: Share of tickets resolved with the expected category and a drafted reply.
```

A name that does not resolve is reported with the command that creates or restores it.
There is no Job file: choose what to run with [`plural run`](../cli/evaluation.md), or
construct a `Job` in Python. With three Tasks and one Agent,
`plural run --benchmark support-triage --agent careful --attempts 2` plans six Trials.

## Environments, Harnesses, and Verifiers

An Environment is a set of [Apps](../concepts/apps.md). With one Python App,
`environment.yaml` names the App class and the Runtime:

```yaml
name: support-queue
version: 1.0.0
python: environment.py:SupportQueue
readme: README.md
runtime:
  provider: local
```

With several Apps, or one that connects an existing system, list them under `apps`.
Each entry is a Python App or a named `mcp`, `openapi`, or `replay` App:

```yaml
name: support-desk
apps:
  - python: apps/queue.py:SupportQueue
  - name: crm
    mcp:
      url: https://sandbox.mcp.example.com/v1
      headers:
        Authorization: Bearer ${CRM_TOKEN}
      credentials: [CRM_TOKEN]
runtime:
  provider: local
```

A Harness names its subclass and the configuration it reads from `self.config`; a
deterministic Verifier names its function:

```yaml
# harnesses/support-loop/harness.yaml
name: support-loop
version: 1.0.0
python: harness.py:SupportHarness
config:
  max_turns: 12
```

```yaml
# verifiers/correct-category/verifier.yaml
name: correct-category
version: 0.1.0
kind: deterministic
check: verify.py:check
```

Plural imports the referenced object and hashes the whole resource folder, so helper
modules and data files beside it are part of the content hash. The `local` Runtime is a
trusted subprocess, not a sandbox; use `docker` for code you do not trust.
[Environments](../project/environments.md#save-the-environment-in-a-project) lists every
Environment manifest field.

## Load manifests from Python

`plural.project` loads the same manifests the CLI reads, validates them with their
dependencies, and returns ordinary SDK objects:

```python
from plural import Job
from plural.project import Project, Workspace

workspace = Workspace(Project.find())
benchmark = workspace.get("benchmark", "support-triage")
agent = workspace.get("agent", "careful")
result = Job(benchmark, agents=[agent]).run()
```

`Project.find()` walks up to the nearest `project.yaml`. `workspace.get` takes a kind
name or its CLI noun, such as `"env"`. An invalid resource raises `ProjectError`
listing every problem. A Job built this way uses the same resources and content hashes
as the equivalent `plural run`, but is not recorded under `.plural/jobs/`, so
`plural job list` does not show it.

## Inspect the resolved resource

To see exactly what Plural will use, after names are resolved and defaults filled in:

```bash
plural task validate ticket-1
plural task show ticket-1 --json
```

`validate` loads the resource and everything it depends on and prints its version and
content hash. `show --json` adds its dependencies and whether it has been pushed. The
same verbs exist for `env`, `verifier`, `harness`, `agent`, and `benchmark`.
