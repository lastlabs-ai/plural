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
You write the world once and add as many cases as you like.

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
become hidden State a Verifier can check.

A Task whose Environment has a party, such as a game of poker, is played by several
Agents; `seat_instructions` gives one seat instructions of its own. See
[Several Agents in one Task](multi-agent.md).

## Create a Task

In Python, using the `environment` and `verifier` from the
[support queue tutorial](../tutorials/support-queue.md):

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

A `Task` built in Python runs directly with `Job`, which is handy for scripting.

## Save a Task in a project

In a [project](../getting-started.md#2-create-a-project), each Task is a folder under
`tasks/`, named after the Task:

```bash
plural task init ticket-1 --environment support-queue --verifier correct-category
```

This creates `tasks/ticket-1/task.yaml` and `instruction.md`. Add a `resources/`
folder when the Task needs its own files. This is `task.yaml` from the support queue
tutorial:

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

Check the Task and everything it depends on:

```bash
plural task validate ticket-1
```

Validation loads the Environment and each Verifier and reports every problem it finds,
including placeholders a template left for you to fill in.

The CLI and the Python SDK read the same folders: `Workspace(Project.find()).get("task",
"ticket-1")`, from `plural.project`, loads the saved Task as an ordinary `Task`.

### The manifest fields

- `name` must match the folder name, which is also the Task's slug in the hosted
  project. Benchmarks, Jobs, and results call the Task by this name. The optional
  `title`, such as `title: Refund triage`, is its display name; changing it renames
  the hosted Task without changing its revision or hash.
- `instructions` is the path of a UTF-8 file in the Task folder, `instruction.md` by
  default.
- `environment` names one Environment in `environments/`, and `verifiers` lists at
  least one Verifier in `verifiers/`, each once.
- `initial_state`, `info`, `goals`, and `metadata` mean the same as the `Task` fields
  above.
- `expected` is the answer key. Verifiers read it as `episode.expected`, and it is never
  sent to the Agent. It is the place for the answer in an Environment with no Apps;
  with Apps, hidden values can also go in `initial_state`.
- `resources` lists files and folders to give the Task, relative to its folder. It
  defaults to `resources`, and a missing `resources/` folder is not an error. Paths must
  stay inside the Task folder. See [Resources](#resources).
- `reference` names a function that solves this Task, such as `reference.py:solve`, in
  place of its Environment's `reference`. `plural task validate` plays it to prove the
  Task can be solved; see [Integrity](../operations/integrity.md#a-reference-policy).
  It never reaches the Agent, and changing it does not create a new revision.
- `from_checkpoint` starts the Task partway through another Trial, from a Checkpoint
  saved as `TRIAL/NAME` with `plural trial checkpoint`. Each Trial restores every App's
  State and the workspace files from that moment instead of resetting, and the Agent
  gets the history before it as the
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

Every case becomes its own Task folder, a copy of `ticket-1` with the case's fields, so
it is validated, pushed, and versioned like any other Task. Every case is checked before
any folder is written. Run the command again with `--replace` after you edit the cases.

### Push and pull

Pushing saves the Task as an unchangeable, private revision in the hosted project this
checkout is bound to:

```bash
plural task push ticket-1 --with-deps
```

`--with-deps` also pushes the Environment and Verifiers when they are not hosted yet.
Without it, each dependency must already be pushed with identical content, or the push
stops before uploading anything. Unchanged content reuses the existing revision; changed
content becomes the next numbered revision and the Task's current one, so you never bump
`version`. Pushing never makes a Task public.

```bash
plural task pull ticket-1
```

Pull restores a hosted revision into `tasks/ticket-1/`, plus its Environment and
Verifiers if this project lacks them; a Task created in the web app is written from its
stored content. It refuses to overwrite local files that differ unless you pass
`--force`, which keeps the old copy under `.plural/backups`.

## Set the initial State

The **State** is an App's hidden truth, such as the correct category for a ticket. Use
`initial_state` when each Task should start the world differently.

Each App marks the State fields a Task may set with `initial()`. Constraints passed
there, such as `pattern=r"^[a-z]{5}$"`, are requirements on the value a Task saves.
Plural checks the values against the App's State schema and loads them before each
Trial calls `reset`. A Task cannot set unmarked fields, such as whether the episode is
already solved.

With several Apps, key `initial_state` by App name. With one, give its fields directly:

```yaml
initial_state:
  crm:
    tickets: [{id: T-7, status: open}]
  billing:
    invoices: [{id: INV-101, status: paid}]
```

For an MCP or OpenAPI App, the App's `reset` hook receives its part of `initial_state`
and seeds the system; see
[Connect an MCP server](../guides/connect-mcp-server.md#5-make-a-remote-server-safe-to-benchmark).

## Resources

**Resources** are files the world starts with. A file every case shares, such as the
support policy, belongs to the Environment, listed under `resources` in
`environment.yaml`. A file for one case, such as a customer's invoice, goes in the
Task's `resources/` folder and reaches that Task's Trials only. Each Trial reads both,
read-only, in separate folders, so the two never collide:

```text
/workspace/resources/
  environment-resources/resources/policy.md   # from the Environment
  task-resources/resources/invoice.csv        # from this Task only
```

`plural.mcp.environment_resources()` and `plural.mcp.task_resources()` return the two
folders, from a Python App or a [FastMCP server](../guides/connect-mcp-server.md).
Files are not added to the model's prompt automatically: the Agent sees only what
`reset` and the actions return. A custom Harness with filesystem access may read every
staged file, so package together only inputs that should be reachable together, and
keep case-specific files out of the Environment.

A Task file can be of any type: a PDF, a spreadsheet, a drawing, an image, code, or
text. Each may be up to 16 MiB, and a Task's files up to 256 MiB together. Text up to
1 MiB is saved inside the Task; any other file is saved once by the SHA-256 of its
bytes, and the Task records that digest and the file's type, so changing a file changes
the Task's hash. `plural task push` uploads each file the hosted project lacks, and
`plural pull` downloads them again. The web app previews PNG, JPEG, GIF, and WebP
images inline; every other file downloads.

The files MCP server (`server: plural.mcp.files:server`) lists each file's type and
size, and its `read_file` returns text by lines, an image as an image a multimodal
model can see, and any other file as bytes. A custom Harness can open the file under
`PLURAL_RESOURCES_DIR`.

A `Task` built in Python takes files as `resources=[...]` of
`plural.environments.Resource`: `Resource("invoice.csv", content=..., content_type="text/csv")`
inline, or `Resource.from_file("drawings/A-201.pdf")` from disk. A URI alone does not
fetch data; for data fetched when a run starts, use `resolver` delivery, as described in
[Environment resources](environments.md#resources).

## A worked example

This App reads both kinds of data: the ticket's issue and answer from `initial_state`,
the shared policy from the Environment's resources, and the invoice from the Task's:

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
        if category not in {"billing", "technical", "account"}:
            raise ValueError("Choose billing, technical, or account")
        self.state.category = category
        return f"Assigned to {category}."

    def terminated(self) -> bool:
        return bool(self.state.category)
```

The default `reset` loads the Task's `issue` and `expected` into State; the override
adds only what the Agent sees first. `expected` stays in State, where the Verifier reads
it and the Agent never sees it. Both are prepared before `reset`, so a `reset` override
should keep the State fields the Task set. The Task supplies them:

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
under `resources` in `environments/ticket-triage/environment.yaml`, and the
[DeterministicVerifier example](verifiers.md#deterministicverifier) as `correct-team`.
Validate, preview, then run it:

```bash
plural task validate duplicate-charge
plural run --task duplicate-charge --model openai/gpt-5.6-luna --dry-run
plural run --task duplicate-charge --model openai/gpt-5.6-luna
```

A live run needs a Plural API key (see [Jobs](../running/jobs.md)). `plural trial show
TRIAL_ID` prints the score, the Verifier's evidence, and the artifacts folder, where
`trajectory.jsonl` shows what reached the Agent and `state.json` shows that the answer
stayed in hidden State. The `local` runtime is a trusted subprocess, not a sandbox; see
[Runtime](environments.md#runtime).

Keep one clear outcome per Task. Include common cases and important failures, test your
Verifiers on known outcomes, and collect Tasks into a [Benchmark](benchmarks.md) to
compare Agents.
