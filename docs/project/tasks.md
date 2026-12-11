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
<!-- examples: first-project -->

# Tasks

A **Task** is one assignment in an [Environment](environments.md). It says what the Agent
must do in one case, how the world starts, and which Verifiers grade the work.

```bash
plural task init ticket-1 --environment support-queue --verifier correct-category
```

This command creates `task.yaml`, `instruction.md`, and an empty `resources/` folder in
`tasks/ticket-1/`. Write the instructions in `instruction.md`, and the starting values
in `task.yaml`:

```yaml
# tasks/ticket-1/task.yaml
name: ticket-1
instructions: instruction.md
environment: support-queue
verifiers:
  - correct-category
initial_state:
  ticket_id: ticket-1
```

```bash
plural task validate ticket-1
```

`validate` loads the Environment and each [Verifier](verifiers.md). It reports every
problem, such as a `PLURAL-TODO` that `init` left. `plural validate` checks the whole
project at once: every Environment, Verifier, Harness, Task, Agent, and Benchmark,
then each valid Task's probes. Add `--no-probes` to check the files only.

## What goes in a Task

| Field | What it is | Support desk example |
| --- | --- | --- |
| `instructions` and `goals` | What the Agent must do | "Resolve the ticket" |
| `info` | Public case information, such as an identifier | `ticket_id: ticket-1` |
| `initial_state` | Hidden starting values for each App's State | The ticket's issue |
| `expected` | The answer key, which only Verifiers read, as `episode.expected` | `billing` |
| `resources` | Files for this case, which Environment code can read | An invoice |
| `metadata` | Labels for you, such as an owner or a data split | `owner: support-team` |
| `verifiers` | The Verifiers that grade the attempt | `correct-category` |

The Agent sees the instructions, `info`, `metadata`, and what actions return. Keep
answers out of all of them. Put an answer in `expected`, or in `initial_state` as hidden
State. A Task for several Agents can give each seat `seat_instructions`. See
[Several Agents in one Task](multi-agent.md).

## Create a Task

In Python, `Task` takes the same fields. This example uses the
[support queue](../tutorials/support-queue.md) project:

```python
from plural import Task
from plural.project import Project, Workspace

workspace = Workspace(Project.find())
environment = workspace.get("environment", "support-queue")
verifier = workspace.get("verifier", "correct-category")

task = Task(
    name="ticket-1",
    instructions="Inspect, categorize, answer, and resolve the ticket.",
    initial_state={"ticket_id": "ticket-1"},
    environment=environment,
    verifiers=[verifier],
)
```

`workspace.get("task", "ticket-1")` loads a saved Task. A `Job` runs a `Task`.

## Save a Task in a project

### The manifest fields

In a [project](../getting-started.md#2-create-a-project), `task.yaml` takes the fields in
[What goes in a Task](#what-goes-in-a-task):

- `name` must match the folder name. Benchmarks, Jobs, results, and the hosted slug use
  it. `title` is a display name.
- `instructions` is the path of a UTF-8 file in the Task folder, `instruction.md` by
  default.
- `environment` names one Environment in `environments/`.
- `verifiers` lists Verifiers in `verifiers/`, each one time. The Task's Benchmark can
  add more.
- `expected` never goes to the Agent. In an Environment with no Apps, put the answer
  here.
- `resources` lists files and folders inside the Task folder, `resources` by default. A
  missing folder is not an error.
- `reference` names a function that solves this Task, such as `reference.py:solve`, in
  place of the Environment's. `plural task validate` plays it to prove that the Task can
  be solved. It never reaches the Agent. See
  [Integrity](../operations/integrity.md#a-reference-policy).
- `from_checkpoint` starts the Task from a checkpoint that `plural trial checkpoint`
  saved as `TRIAL/NAME`.

A change to `title` or `reference` doesn't create a revision.

:::details Start a Task from a checkpoint
With `from_checkpoint`, each Trial restores every App's State and the workspace, in
place of a reset. The Agent gets the earlier history as the
[fork rule](../running/forks.md#how-the-history-reaches-the-agent) decides. The Task's
hash includes the checkpoint, so a Benchmark of such Tasks measures one hard moment
exactly. The Environment must be
[forkable](environments.md#forkable-environments), with the checkpoint's Apps.
:::

### Write many Tasks from a list of cases

When Tasks differ only in their data, write one Task by hand and list the others as
cases. A case is one line of a `.jsonl` file, or one item of a `.json` or `.yaml` list.
It names a Task, and can set `instructions`, `initial_state`, `expected`, `info`,
`metadata`, and `goals`:

```yaml
# cases.yaml
- name: lost-parcel
  instructions: A parcel never arrived. Which team owns it?
  expected: shipping
```

```bash
plural task cases ticket-1 cases.yaml --benchmark support-triage
```

Each case becomes a copy of `ticket-1` with the case's fields. `--benchmark` adds the
new Tasks to that Benchmark. Plural checks every case before it writes a folder. After you edit the cases, run the command
again with `--replace`.

### Push and pull

```bash
plural task push ticket-1 --with-deps
plural task pull ticket-1
```

`push` saves the Task as a private revision that can't change, in this checkout's
hosted project. `--with-deps` also pushes the Environment and Verifiers that are not
hosted yet. Without it, each must already be hosted with identical content, or nothing
uploads. Unchanged content uses the existing revision. Changed content becomes the next
numbered revision, so you never change `version`. A push never makes a Task public.

`pull` puts a hosted revision into `tasks/ticket-1/`, with its Environment and
Verifiers if this project lacks them. It refuses to write over local files that differ.
`--force` writes over them, and keeps the old copy under `.plural/backups`.

## Set the initial State

The **State** is an App's hidden truth, such as the correct category for a ticket. An
App marks the fields that a Task can set with `initial()`. A constraint there, such as
`pattern=r"^[a-z]{5}$"`, applies to the Task's values. Plural checks the values against
the State schema, and loads them before each Trial calls `reset`. A Task can't set an
unmarked field, such as whether the episode is already solved.

With one App, give its fields directly. With several Apps, key `initial_state` by App
name, such as `{crm: {tickets: [...]}, billing: {invoices: [...]}}`.

The `reset` hook of an MCP or OpenAPI App gets its part and puts it in the system. See
[Connect an MCP server](../guides/connect-mcp-server.md#5-make-a-remote-server-safe-to-benchmark).

## Resources

**Resources** are the files that the world starts with. List a file that every case
shares, such as the support policy, under `resources` in `environment.yaml`. Put a file
for one case, such as an invoice, in the Task's `resources/` folder. Each Trial gets
both, read-only, in separate folders:

```text
/workspace/resources/
  environment-resources/resources/policy.md   # from the Environment
  task-resources/resources/invoice.csv        # from this Task only
```

A Python App or a [FastMCP server](../guides/connect-mcp-server.md) gets them from
`plural.mcp.environment_resources()` and `plural.mcp.task_resources()`. A custom
Harness finds them under `PLURAL_RESOURCES_DIR`. A Harness with file system access can
read every file, so keep case-specific files out of the Environment.

The Agent sees only what `reset` and the actions return. A Harness with
[`files: attach`](harnesses.md#show-the-model-files-and-images) also puts the Task's files
in the first message. `plural task validate` then warns about each file no model reads.

:::details File types and size limits
- A Task file can be any type, up to 16 MiB. A Task's files can total 256 MiB.
- A model reads PDF, Word, Excel, PowerPoint, CSV, TSV, text, image, audio, and video.
  Such a file must also be within the model gateway's limits, such as 8 MiB for a CSV
  or 100 pages for a PDF. `plural task validate` refuses a Task with a file over a
  limit. Its Trial fails with `task_error` before the Agent runs, never as an Agent
  failure.
- Any other file, such as a database, is data for code, with no such limit.
- Text up to 1 MiB is saved inside the Task. Other files are saved by the SHA-256 of
  their bytes, so a changed file changes the Task's hash. `plural task push` uploads
  each file that the hosted project lacks.
- The files MCP server (`server: plural.mcp.files:server`) returns text by lines, an
  image as an image, and any other file as bytes.
:::

In Python, pass `resources=[...]` of `plural.environments.Resource`, such as
`Resource("invoice.csv", content=..., content_type="text/csv")` or
`Resource.from_file("drawings/A-201.pdf")`. For data fetched when a run starts, use
`resolver` delivery. See [Environment resources](environments.md#resources).

## A worked example

This example moves `ticket-1` to a new Environment. Its App reads the ticket from
`initial_state`, and the policy and invoice from resources:

```python
# environments/ticket-triage/environment.py
from plural import App, State, action, initial
from plural.mcp import environment_resources, task_resources


class TicketState(State):
    issue: str = initial("", description="The customer's request.")
    expected: str = initial("", description="The team this ticket belongs to.")
    category: str = ""


class TicketTriage(App[TicketState]):
    """A support queue with one ticket and its invoice."""

    def reset(self, initial_state):
        super().reset(initial_state)
        policy = (environment_resources() / "resources/policy.yaml").read_text()
        return f"{self.state.issue}\n\nPolicy:\n{policy}"

    @action(read_only=True)
    def read_invoice(self) -> str:
        """Read the invoice attached to this ticket."""
        return (task_resources() / "resources/invoice.csv").read_text()

    @action
    def categorize(self, category: str) -> str:
        """Assign billing, technical, or account, and finish the ticket."""
        self.state.category = category
        return f"Assigned to {category}."

    def terminated(self) -> bool:
        return bool(self.state.category)
```

The default `reset` loads `issue` and `expected` into State. This override keeps that,
and adds what the Agent sees first. The Environment lists the policy:

```yaml
# environments/ticket-triage/resources/policy.yaml
billing: Charges and refunds.
technical: Crashes and errors.
account: Profile changes.
```

```yaml
# environments/ticket-triage/environment.yaml
name: ticket-triage
python: environment.py:TicketTriage
readme: null
resources:
  - resources/policy.yaml
runtime:
  provider: local
```

A code Verifier compares the category with the hidden answer:

```python
# verifiers/correct-team/verify.py
from plural import Episode, VerifierOutput


def check(episode: Episode) -> VerifierOutput:
    category = episode.state["category"]
    return VerifierOutput(
        checks={"correct_team": category == episode.state["expected"]},
        evidence=[f"category: {category}"],
    )
```

```yaml
# verifiers/correct-team/verifier.yaml
name: correct-team
type: code
run: verify.py
checks:
  - name: correct_team
    pass_fail: true
    gate: true
    description: The ticket went to the expected team.
```

The Task supplies the case, and `tasks/ticket-1/resources/invoice.csv` holds the invoice:

```yaml
# tasks/ticket-1/task.yaml
name: ticket-1
instructions: instruction.md
environment: ticket-triage
verifiers:
  - correct-team
initial_state:
  issue: I was charged twice for the same subscription.
  expected: billing
```

Validate the Task, preview the plan, and run it with a Plural API key. See
[Jobs](../running/jobs.md).

```bash
plural task validate ticket-1
plural run --task ticket-1 --model openai/gpt-5.6-luna --dry-run
plural run --task ticket-1 --model openai/gpt-5.6-luna
```

`plural trial show TRIAL_ID` prints the score, the Verifier's evidence, and the
artifacts folder. There, `trajectory.jsonl` shows what reached the Agent, and
`state.json` shows that the answer stayed hidden. The `local` Runtime is a trusted
subprocess, not a sandbox; see [Runtime](environments.md#runtime). To compare Agents,
collect Tasks into a [Benchmark](benchmarks.md).
