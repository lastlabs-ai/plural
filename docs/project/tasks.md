---
route: /docs/project/tasks
title: Tasks
order: 40
description: "One assignment in an Environment: the instructions, the starting situation, any files that case needs, and the Verifiers that grade it."
audience: all
nav: true
nav_group: Build
outcome: You can supply starting State and files, expose them to the agent, and run the Task.
---
# Tasks

A **Task** is one assignment in an [Environment](environments.md). If the Environment
is a support desk, a Task is one support ticket. The Environment says how the world
*works*; the Task says what is true about *this case*: what the Agent should do, how
the world starts, which files it needs, and which [Verifiers](verifiers.md) grade it.

## What goes in a Task

| Field | What it is | Support desk example |
| --- | --- | --- |
| `instructions` and `goals` | What the Agent should accomplish | "Resolve the ticket" |
| `info` | Public case information, such as an identifier | `ticket_id: ticket-1` |
| `initial_state` | Hidden starting values for each App's State, keyed by App name | The ticket's issue |
| `expected` | The answer key, which only Verifiers read, as `episode.expected` | `billing` |
| `resources` | Files the case uses, which Environment code can read | The customer's invoice |
| `metadata` | Labels for you, such as an owner or a training or evaluation split | `owner: support-team` |
| `verifiers` | The graders that score the attempt | `correct-category` |

The Agent sees the instructions, `info`, `metadata`, and whatever actions return. Keep
answers out of all of them: put them in `expected`, or in `initial_state`, where they
become hidden State a Verifier can check. A Task played by several Agents, such as a
game of poker, can also give each seat `seat_instructions`; see
[Several Agents in one Task](multi-agent.md).

## Create a Task

In Python, using the `environment` and `verifier` from the
[support queue tutorial](../tutorials/support-queue.md), a `Task` runs directly with
`Job`:

```python
from plural import Task

task = Task(
    name="ticket-1",
    instructions="Inspect, categorize, answer, and resolve the ticket.",
    goals=("Follow the support policy.", "Leave the ticket resolved."),
    info={"ticket_id": "ticket-1"},
    environment=environment,
    verifiers=[verifier],
)
```

## Save a Task in a project

In a [project](../getting-started.md#2-create-a-project), each Task is a folder under
`tasks/`, named after the Task:

```bash
plural task init ticket-1 --environment support-queue --verifier correct-category
```

This creates `tasks/ticket-1/task.yaml` and `instruction.md`:

```yaml
name: ticket-1
version: 0.1.0
instructions: instruction.md
environment: support-queue
verifiers:
  - correct-category
initial_state:
  ticket_id: ticket-1
```

`plural task validate ticket-1` loads the Environment and each Verifier and reports
every problem, including placeholders a template left. In Python,
`Workspace(Project.find()).get("task", "ticket-1")`, from `plural.project`, loads the
saved Task.

### The manifest fields

`task.yaml` takes the fields in the table above, plus:

- `name` must match the folder name, which is also the Task's hosted slug and what
  Benchmarks, Jobs, and results call it. The optional `title` is its display name;
  changing it doesn't create a revision.
- `instructions` is the path of a UTF-8 file in the Task folder, `instruction.md` by
  default.
- `environment` names one Environment in `environments/`, and `verifiers` lists at
  least one Verifier in `verifiers/`, each once.
- `expected` is never sent to the Agent, and is where the answer goes in an Environment
  with no Apps.
- `resources` lists files and folders relative to the Task folder, and must stay inside
  it. It defaults to `resources`, and a missing folder is not an error.
- `reference` names a function that solves this Task, such as `reference.py:solve`, in
  place of its Environment's `reference`. `plural task validate` plays it to prove the
  Task can be solved; see [Integrity](../operations/integrity.md#a-reference-policy).
  It never reaches the Agent, and changing it does not create a new revision.
- `from_checkpoint` starts the Task from a Checkpoint saved as `TRIAL/NAME` with
  `plural trial checkpoint`. Each Trial restores every App's State and the workspace
  instead of resetting, and the Agent gets the earlier history as the
  [fork rule](../running/forks.md#how-the-history-reaches-the-agent) decides. The
  Task's hash includes the Checkpoint, so a Benchmark of such Tasks measures one hard
  moment exactly. The Environment must be
  [forkable](environments.md#forkable-environments), with the Checkpoint's Apps.

### Write many Tasks from a list of cases

When Tasks differ only in their data, write one by hand, then list the rest as cases.
Each line of a `.jsonl` file, or each item of a `.json` or `.yaml` list, names a Task and
sets any of `instructions`, `initial_state`, `expected`, `info`, `metadata`, and
`goals`:

```json
{"name": "refund-late", "initial_state": {"order": "C-3", "days_since_delivery": 45}}
{"name": "triage-lost-parcel", "instructions": "A parcel never arrived. Which team owns it?", "expected": "shipping"}
```

```bash
plural task cases ticket-1 cases.jsonl --benchmark support-triage
```

Each case becomes its own Task folder, a copy of `ticket-1` with the case's fields,
validated, pushed, and versioned like any other. Every case is checked before any folder
is written. After editing the cases, run the command again with `--replace`.

### Push and pull

```bash
plural task push ticket-1 --with-deps
plural task pull ticket-1
```

Pushing saves the Task as an unchangeable, private revision in the hosted project this
checkout is bound to. `--with-deps` also pushes the Environment and Verifiers when they
are not hosted yet; without it, each must already be pushed with identical content, or
nothing is uploaded. Unchanged content reuses the existing revision; changed content
becomes the next numbered revision, so you never bump `version`. Pushing never makes a
Task public.

Pull restores a hosted revision into `tasks/ticket-1/`, plus its Environment and
Verifiers if this project lacks them. It refuses to overwrite local files that differ
unless you pass `--force`, which keeps the old copy under `.plural/backups`.

## Set the initial State

The **State** is an App's hidden truth, such as the correct category for a ticket. Each
App marks the fields a Task may set with `initial()`, and constraints passed there, such
as `pattern=r"^[a-z]{5}$"`, apply to the Task's values. Plural checks the values against
the App's State schema and loads them before each Trial calls `reset`. A Task cannot set
unmarked fields, such as whether the episode is already solved.

With several Apps, key `initial_state` by App name; with one, give its fields directly:

```yaml
initial_state:
  crm:
    tickets: [{id: T-7, status: open}]
  billing:
    invoices: [{id: INV-101, status: paid}]
```

An MCP or OpenAPI App's `reset` hook receives its part and seeds the system; see
[Connect an MCP server](../guides/connect-mcp-server.md#5-make-a-remote-server-safe-to-benchmark).

## Resources

**Resources** are files the world starts with. A file every case shares, such as the
support policy, belongs to the Environment, under `resources` in `environment.yaml`. A
file for one case, such as a customer's invoice, goes in the Task's `resources/` folder
and reaches that Task's Trials only. Each Trial reads both, read-only, in separate
folders:

```text
/workspace/resources/
  environment-resources/resources/policy.md   # from the Environment
  task-resources/resources/invoice.csv        # from this Task only
```

`plural.mcp.environment_resources()` and `plural.mcp.task_resources()` return the two
folders, from a Python App or a [FastMCP server](../guides/connect-mcp-server.md); a
custom Harness finds them under `PLURAL_RESOURCES_DIR`. Files are not added to the
model's prompt: the Agent sees only what `reset` and the actions return, unless its
Harness attaches them with
[`files: attach`](harnesses.md#show-the-model-files-and-images), which puts the
Task's files in the first message. Then `plural task validate` warns about each file
of a kind no model reads, since it won't reach the model. A custom
Harness with filesystem access may read every staged file, so keep case-specific files
out of the Environment.

A Task file can be any type, up to 16 MiB each and 256 MiB together. A file of a kind
a model reads (PDF, Word, Excel, PowerPoint, CSV or TSV, text, an image, audio, or
video) must also be within the model gateway's caps, such as 8 MiB for a CSV or 100
pages for a PDF, or no model could be shown it: `plural task validate` refuses a Task
with one over a cap, and a Trial of it fails as the Task's error (`task_error`) before
the Agent runs, never as an Agent failure. Any other kind, such as a database or an
archive, is data for code and has no such cap. Text up to 1 MiB is
saved inside the Task; any other file is saved by the SHA-256 of its bytes, so changing
a file changes the Task's hash. `plural task push` uploads each file the hosted project
lacks. The files MCP server (`server: plural.mcp.files:server`) returns text by lines,
an image as an image a multimodal model can see, and any other file as bytes.

In Python, pass `resources=[...]` of `plural.environments.Resource`:
`Resource("invoice.csv", content=..., content_type="text/csv")` inline, or
`Resource.from_file("drawings/A-201.pdf")`. For data fetched when a run starts, use
`resolver` delivery; see [Environment resources](environments.md#resources).

## A worked example

This App reads the ticket's issue and answer from `initial_state`, the shared policy
from the Environment's resources, and the invoice from the Task's:

```python
from plural import App, State, action, initial
from plural.mcp import environment_resources, task_resources


class TicketState(State):
    issue: str = initial("", description="The support request for this Task.")
    expected: str = initial("", description="The category this ticket should receive.")
    category: str = ""


class TicketTriage(App[TicketState]):
    """A support queue with one ticket and its invoice."""

    def reset(self, initial_state):
        super().reset(initial_state)
        policy = (environment_resources() / "resources/policy.md").read_text()
        return f"{self.state.issue}\n\nPolicy:\n{policy}"

    @action(read_only=True)
    def read_invoice(self) -> str:
        """Read the invoice attached to this support case."""
        return (task_resources() / "resources/invoice.csv").read_text()

    @action
    def categorize(self, category: str) -> str:
        """Assign billing, technical, or account and finish the case."""
        self.state.category = category
        return f"Assigned to {category}."

    def terminated(self) -> bool:
        return bool(self.state.category)
```

The default `reset` loads the Task's `issue` and `expected` into State, so an override
should keep them; this one only adds what the Agent sees first. The Task supplies them:

```yaml
# tasks/duplicate-charge/task.yaml
name: duplicate-charge
version: 0.1.0
instructions: instruction.md
environment: ticket-triage
verifiers:
  - correct-team
initial_state:
  issue: I was charged twice for the same subscription.
  expected: billing
```

with the invoice at `tasks/duplicate-charge/resources/invoice.csv`, the policy listed
in `environments/ticket-triage/environment.yaml`, and the
[code Verifier example](verifiers.md#check-the-final-answer) as `correct-team`.
Validate, preview, then run it with a Plural API key (see [Jobs](../running/jobs.md)):

```bash
plural task validate duplicate-charge
plural run --task duplicate-charge --model openai/gpt-5.6-luna --dry-run
plural run --task duplicate-charge --model openai/gpt-5.6-luna
```

`plural trial show TRIAL_ID` prints the score, the Verifier's evidence, and the
artifacts folder, where `trajectory.jsonl` shows what reached the Agent and
`state.json` shows that the answer stayed hidden. The `local` runtime is a trusted
subprocess, not a sandbox; see [Runtime](environments.md#runtime). Collect Tasks into a
[Benchmark](benchmarks.md) to compare Agents.
