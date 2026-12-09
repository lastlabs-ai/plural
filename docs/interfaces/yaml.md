---
route: /docs/interfaces/yaml
title: YAML and serialization
order: 125
description: Describe Environments, Tasks, Verifiers, Harnesses, Agents, and Benchmarks as short YAML files in a project, with Python files supplying any behavior.
audience: all
nav: true
nav_group: Reference
---
<!-- examples: first-project -->

# YAML and serialization

A Plural project keeps its settings in short YAML files. Code that must *do*
something is in Python files beside them. The CLI and the Python SDK build the same objects
from these files.

## One manifest per resource

Each resource is a folder with one YAML file named after its kind: the **manifest**.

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

`plural <kind> init <name>` writes each folder from a template. It adds a comment on
each field, and a `PLURAL-TODO` marker where you must fill something in. `push` and
`run --record` refuse until no marker is left.

Every manifest follows the same rules:

- `name` must match the folder name.
- `version` is optional, and asks for a release version on the next push. The hosted
  project numbers each pushed revision itself.
- Other resources are named, such as `environment: support-queue`.
- Python code is named as `file.py:Object`, relative to the manifest.
- File paths are relative to the manifest, and must stay inside the resource folder.
- Unknown keys are errors. Optional fields have the Python SDK's defaults.
- Credentials never belong in a manifest. Supply them when the run starts.

For completion and validation in your editor, download the JSON Schema: [project-schemas.json](../assets/project-schemas.json). The
[field catalog](../reference/fields.md) lists every field.

## Agents

An `agent.yaml` holds only the values you set, such as `model` and `instructions`.
Read [Agents](../project/agents.md#create-your-agent).

## Tasks and Benchmarks

A [Task](../project/tasks.md) names its one Environment and its Verifiers:

```yaml
# tasks/ticket-1/task.yaml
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

A [Benchmark](../project/benchmarks.md) lists its Tasks, with the rules for ranking
results, and needs a `README.md` beside it. Unset `scoring` fields take defaults:

```yaml
# benchmarks/support-triage/benchmark.yaml
name: support-triage
version: 1.0.0
description: Categorize and resolve support tickets according to policy.
purpose: Measures whether an Agent routes a ticket to the right team and closes it.
tasks: [ticket-1, ticket-2, ticket-3]
scoring:
  description: Share of tickets resolved with the expected category and a drafted reply.
```

There is no Job file. Choose what to run with [`plural run`](../cli/evaluation.md), or
build a `Job` in Python. This command plans six Trials, two for each Task:

```bash
plural run --benchmark support-triage --agent careful --attempts 2 --dry-run
```

## Environments, Harnesses, and Verifiers

An Environment is a set of [Apps](../concepts/apps.md). With one Python App, `python:`
names its class:

```yaml
# environments/support-queue/environment.yaml
name: support-queue
python: environment.py:SupportQueue
resources:
  - resources/policy.md
runtime:
  provider: local
```

With several Apps, or one that connects an existing system, list them under `apps:`.
Each is a Python App, or a named `mcp`, `openapi`, or `replay` App. A Task then keys
its `initial_state` by App name. Read
[Compose Apps](../concepts/apps.md#compose-apps-into-an-environment).

A Harness names its subclass and the `config` it reads:

```yaml
# harnesses/scripted-triage/harness.yaml
name: scripted-triage
version: 0.1.0
python: harness.py:ScriptedTriageHarness
config:
  keywords:
    billing: [charged, refund, invoice]
    technical: [crash, error, bug]
```

A code Verifier names its file, its functions, and its checks:

```yaml
# verifiers/correct-category/verifier.yaml
name: correct-category
type: code
run: verify.py
reward: verify.py:reward
checks:
  - name: correct_category
    pass_fail: true
    gate: true
  - name: response_drafted
    pass_fail: true
```

Plural hashes the whole resource folder, so helper modules and data files are part of
the content hash.
[Environments](../project/environments.md#save-the-environment-in-a-project) lists every
Environment manifest field.

## Load manifests from Python

`plural.project` loads and validates manifests, and returns SDK objects:

```python
from plural import Job
from plural.project import Project, Workspace

workspace = Workspace(Project.find())
benchmark = workspace.get("benchmark", "support-triage")
agent = workspace.get("agent", "scripted")
result = Job(benchmark, agents=[agent]).run()
```

`Project.find()` finds the nearest `project.yaml` in this folder or a parent.
`workspace.get` takes a kind name or its CLI noun, such as `"env"`. An invalid resource
raises `ProjectError`, which lists every problem. The Job has the same content hashes
as the same `plural run`, but isn't recorded under `.plural/jobs/`.

## Inspect the resolved resource

```bash
plural task validate ticket-1
plural task show ticket-1 --json
```

`validate` loads a resource and its dependencies, resolves names, and fills in defaults.
It prints the version and content hash. `show --json` adds the dependencies, and
whether the resource is pushed. The same commands work for every kind.
