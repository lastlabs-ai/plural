---
route: /docs/project/environments
title: Environments
order: 30
description: "The world an Agent works in: the Apps it can use, the Runtime they run in, and the limits of one attempt. Build one, save it, and choose where it runs."
audience: all
nav: true
nav_group: Build
---
# Environments

An **Environment** is the world an Agent works in: a set of
[Apps](../concepts/apps.md), the systems the Agent can use, plus the Runtime they run
in, the files they start with, and the limits of one attempt. You build it once and
reuse it for many [Tasks](tasks.md), so every Agent is tested on the same terms. In a
support desk, say, a CRM reached through its MCP server holds the tickets, each Task
picks one, and a [Verifier](verifiers.md) checks whether the work was done.

The Agent works in a loop. It picks an action, the App that owns it runs it and may
change its private State, and what the action returns is the Agent's next
observation, until the work is done or a budget runs out. The Agent never sees an
App's State, a score, or a reward. That split controls what the model is shown; it is
not a security boundary, so use [Runtime](#runtime) isolation for code you don't trust.
Start small, with one workflow and a clear end, and add cases once a known good run
passes and a known bad run fails.

## Define the Environment

This example lets an Agent sort one support request into the right team:

```python
from plural import App, Environment, Runtime, State, action, initial


class Ticket(State):
    issue: str = initial("I was charged twice.", description="The customer's message.")
    expected: str = initial("billing", description="The category this ticket should receive.")
    category: str = ""


class TicketTriage(App[Ticket]):
    """Sort a support request into the right team."""

    def reset(self, initial_state):
        super().reset(initial_state)
        return f"{self.state.issue}\nChoose billing, technical, or account."

    @action
    def categorize(self, category: str) -> str:
        """Assign the ticket to billing, technical, or account."""
        if category not in {"billing", "technical", "account"}:
            raise ValueError("Choose billing, technical, or account")
        self.state.category = category
        return f"Category: {category}"

    def terminated(self) -> bool:
        return bool(self.state.category)


environment = Environment(name="ticket-triage", apps=[TicketTriage()], runtime=Runtime.local())
```

`Ticket` is the App's private State, and a Task can set the fields marked `initial()`.
`reset` returns the Agent's first observation, and `terminated` says the ticket is
done. The App's name defaults to its class name in snake case, `ticket_triage`.
`runtime` is required. [Apps](../concepts/apps.md#actions-in-a-python-app) covers
actions and errors, and [Compose Apps](../concepts/apps.md#compose-apps-into-an-environment)
several Apps. The directory that contains the code is its source package, which Plural
hashes and copies into the Runtime, so keep credentials, caches, and results elsewhere.

## Save the Environment in a project

In a project, an Environment is a folder under `environments/`, named after the
Environment. Create one from the standard template:

```bash
plural env init ticket-triage
```

```text
environments/ticket-triage/
├── environment.yaml
├── server.py
├── README.md
└── resources/policy.md
```

The App is the FastMCP server in `server.py`; with `--python` it is a Python App class
in `environment.py` instead. The template also writes a starter Task,
`ticket-triage-first`, and its Verifier, so
`plural run --task ticket-triage-first --model MODEL` works at once; `--bare` leaves
them out. To connect an existing system instead, run `plural env app add` once per
system; see [Start from a system](../start/from-a-system.md).

`environment.yaml` holds everything else:

```yaml
name: support-queue
version: 1.0.0
description: A customer support queue with one open ticket per Task.
python: environment.py:SupportQueue
resources:
  - resources/policy.md
runtime:
  provider: local
harness_policy:
  mode: allow_all
limits:
  max_turns: 6
  max_seconds: 120
```

- `name` must match the folder name.
- `python` names one App class, as `file.py:Class`, or an `Environment` subclass whose
  `on_step` spans the Apps in `apps`, which lists Python Apps
  (`python: apps/crm.py:CRM`, with optional `config`) or named `mcp`, `openapi`, or
  `replay` [Apps](../concepts/apps.md).
- `runtime` picks a `provider`, such as `docker`, `local`, or `daytona`, and the
  settings `plural runtime provider PROVIDER` lists, or
  `plural runtime use RUNTIME ENVIRONMENT` fills it in from a project
  [Runtime](runtimes.md).
- `harness_policy`, `limits`, `guardrails`, and `metadata` take the same values as the
  Environment arguments of those names, and `party`, such as `{min: 2, max: 8}`, lets
  [several Agents](multi-agent.md) share it.

Every path, including [`resources`](#resources), must stay inside the folder. Check
the Environment, then save it to your hosted project:

```bash
plural env validate ticket-triage
plural env push ticket-triage
```

`validate` loads every App and prints its kind,
[control level](../concepts/apps.md#control-levels), actions, and secrets, then the
tools exactly as the model will see them. A push saves an unchangeable revision,
private to the project. It refuses files that look like credentials and paths that
escape the folder; list other files to leave out in a `.pluralignore`.

## How an episode ends

An **episode** is one play-through, from `reset` to the end. Every Agent action is one
step, which returns Gymnasium's five values, so you can drive an Environment yourself
in tests:

```python
observation, info = environment.reset(initial_state={"expected": "billing"})
observation, reward, terminated, truncated, info = environment.step("categorize", category="billing")
```

Only the observation ever reaches the model. `reward` is credit from the Task's
Verifiers, and only a training Job computes it; see
[Reward each step](verifiers.md#rewards-for-training). An episode stops for one of three
reasons, recorded as the Trial's `stop_reason` (the full set is `plural.STOP_REASONS`):

- **An App ends it.** `terminated()` returns true at a success or failure state, and
  `truncated()` when the App can't usefully continue. The episode ends when any App
  says so; an `Environment` subclass can override both.
- **The Agent ends it** by calling `finish`, a tool Plural adds. Its optional `summary`
  becomes the Trial's response.
- **A budget cuts it short.** The `limits` below truncate the episode instead of
  failing the Trial, so you still get a trajectory and Verifier results.

```yaml
limits:
  max_turns: 40      # null, the default, means no cap
  max_seconds: 1800  # always applies; 600 when limits is left out
  max_cost_usd: 2.0  # based on the usage the runner can measure
```

In Python, pass `limits=ExecutionLimits(max_turns=4, max_seconds=60)`, from
`plural.environments`. `terminated` and `truncated` are recorded apart from
`stop_reason`, because neither is set when the Agent chose to stop.

## Simulated time

Some worlds change on their own: customers arrive, deliveries land, rent comes due.
Give the Environment a `clock` and its Apps share one simulated time:

```yaml
clock:
  unit: day        # second, minute, hour, or day
  start: 1         # a number, or an ISO-8601 time that only labels the clock
horizon:
  sim_time: 365    # end the episode after a year; max_steps also works
autonomous: true   # the Agent can't call finish; a reply with no action waits
checkpoint_every:
  sim_time: 7      # mark a run checkpoint every simulated week
```

With a clock, Plural adds a `wait` action: with no time it runs the world to the next
event, and `wait(until=12)` runs it to time 12. Every observation is prefixed with the
time, such as `Day 12`. With the default `pacing: event_driven`, time moves only when
the Agent waits; with `agent_paced`, each action also takes the time its App's
`action_duration()` returns. An App takes part through three hooks:
`self.schedule(at, kind, **data)` books an event, such as a delivery on day 9;
`advance(until)` brings the App to the new time and returns what happened, each item
a step with `source: environment`; and `next_event_time()` says when the App next has
something happen. `self.now` reads the clock. At the horizon the episode ends with
`stop_reason: horizon_reached`. `allow_finish: true` offers `finish` in an
`autonomous` Environment anyway.

### Checkpoints and resume

With `checkpoint_every`, the App host marks a run checkpoint every period: each App's
State and RNG state, the workspace, the clock, and the Agent's context. An interrupted
Trial shows as `interrupted` in `plural job show`, and `plural trial resume TRIAL_ID`
continues it from its latest checkpoint. It stays the same Trial, not a Fork: its
steps, States, metric points, cost, and turns carry over, and with the same seed it
finishes as an uninterrupted run would.

### Simulated people

A **persona** is a simulated person an App asks for an answer, such as a supplier who
quotes a price. It is part of the world, not an Agent: it is never ranked, and its
model cost is the Environment's cost, reported apart from the Agent's.

```python
from plural import App, action
from plural.sim import Persona


class Suppliers(App[Orders]):
    pinecrest = Persona(
        "pinecrest",
        "You sell snacks wholesale. Quote $0.40 a unit; deliveries take 3 days.",
        model="openai/gpt-5.6-luna",
    )

    @action
    def email(self, supplier: str, message: str) -> str:
        """Write to a supplier; their reply comes back."""
        return self.pinecrest.reply(self, message, history=self.state.thread)
```

Each call is seeded from the App's RNG and recorded in `personas.jsonl`, so a Fork or
a resumed Trial replays the answer. A `script` lets a persona answer without a model.
Return its words as an ordinary observation, with no name, role, or model details:
the Agent must not be able to tell it is dealing with a simulation. A reply that
breaks character shows a
[`sim_leak`](../operations/integrity.md#flag-suspicious-trials) finding on the Trial.

## Connect Tasks

Each [Task](tasks.md) reuses the Environment with its own instructions, case data, and
[Verifiers](verifiers.md). Its `initial_state` sets each App's starting State, keyed
by App name, such as `{"crm": {...}}`; with one App, give the State directly. Only
fields marked `initial()` can be set, and constraints such as `min_length=5` or
`pattern=r"^[a-z]{5}$"` make a value match a rule. Task `info` is public, so it can
hold a ticket ID but not the answer key; an App reads it in `reset` as
`self.task_info`.

## Display views

A view is what *people* see in the run viewer, recorded after the reset and every
step. It never reaches the Agent and is not scored, so leave out the answer: everyone
who can read the run can see it. Override `view()` on an App to return plain data:

```python
def view(self):
    return {
        "schema": "plural.view/v1",
        "kind": "key-values",
        "title": "Ticket",
        "items": [{"label": "Category", "value": self.state.category or "none yet"}],
    }
```

The other kinds are `markdown` and `marks-grid` (`rows` of `letters`, each `correct`,
`present`, or `absent`). The viewer shows any other view as JSON, and with several
Apps it shows the App that just acted.

## Runtime

The **Runtime** is where the Apps and the Agent run. Plural checks before running that
the provider can enforce every control you asked for, and fails if not.

```python
Runtime.local()                                  # your machine, trusted code only
Runtime.docker(image="my-org/eval:1", cpus=2, memory_mb=2048, read_only_root=True)
Runtime.daytona(image="python:3.12-slim")        # a cloud sandbox
```

Local has no sandbox, network isolation, or compute limits, and sets
`allow_unsafe_local`. Docker defaults to `python:3.12-slim`; pin an image digest, or
build one with `dockerfile=` and `build_context=`. Daytona needs an image or snapshot
it can reach, not a local Dockerfile.

`network` is `public`, `no-network`, or `allowlist` with `allowed_hosts`. Local can't
isolate the network, and Docker can block it but not enforce an allowlist. Model calls
run inside the Runtime, so it must reach the model endpoint. No bundled provider keeps
workspaces between Trials, so recreate what each Trial needs in `reset`.
[Runtimes](runtimes.md) covers project Runtimes, packages, the default
[network](runtimes.md#network), and [trust labels](runtimes.md#trust-labels).

:::details Timeouts
The Environment's `max_seconds` governs the Harness and sets the sandbox's lifetime.
The Runtime's `timeout_seconds`, 900 by default, governs every other command (setup,
uploads, the App host's start, downloads) and never cuts an episode short. Plural's
built-in Harness ends the episode at `max_seconds`, with that stop reason, and has 30
seconds past it to finish. A Harness of your own is told the deadline in
`PLURAL_STOP_SECONDS` and killed at it; that Trial fails with `harness_timeout`, and a
Benchmark's [`harness_timeout` rule](benchmarks.md#how-failures-are-scored) decides
whether it counts against the Agent.
:::

### Workspace snapshots

After every step, Plural snapshots the Agent's workspace files, never the
Environment's resources, a Harness's own files, or an App's private files. A Verifier
reads them as `episode.workspace`, and a Fork restores them. `workspace_snapshot_mib`
in `limits`, 512 by default, caps their size per Trial (files past it are listed as
skipped), and `0` turns them off. Snapshots need `git` in the Runtime.

## An Environment with no Apps

When the work is answering a question or editing files, an Environment needs no Apps.
Give it resources and a Runtime, and Verifiers check the Agent's final answer and the
files it wrote:

```yaml
name: files
resources:
  - invoices.csv
runtime:
  provider: local
```

The Agent works with its Harness's own tools, such as Claude Code's `Read` and
`Write`, and every tool call is a step in the Trial. See the `examples/bare-files`
project in the [Plural repository](https://github.com/lastlabs-ai/plural).

## Forkable Environments

An Environment is **forkable** when every App can put its State back as it was after
any step, so a [Fork](../running/forks.md) can continue from there. A Python App can,
unless its class sets `restorable = False`; override `restore(snapshot)` when loading
the snapshot into `self.state` isn't enough. An MCP or OpenAPI App can when it has
`snapshot` and `restore` commands and snapshots after every step. A `live` App never
can. `plural env validate` says whether it is forkable, and why not.

## Resources

**Resources** are the files the world starts with, such as a support policy. The
Environment's are shared by every Task; a Task may add its own, such as one customer's
invoice. A Trial reads both and changes neither:

```text
/workspace/resources/
  environment-resources/   # The Environment's files, for every Task
    policies/refunds.md
  task-resources/          # This Task's files, when it has any
    invoice.csv
  manifest.json            # Every file's location and SHA-256 hash
```

`PLURAL_RESOURCES_DIR` holds the root. Files are never added to the model's prompt:
an App reads them for the Agent (see
[Read files](../guides/connect-mcp-server.md#read-files), or add Plural's files
server), and a Harness that can read files, such as a coding agent, can read both
folders directly.

List a file next to your Environment code under `resources` in `environment.yaml`, or
pass `resources=[Resource("policies/refunds.md")]`, from `plural.environments`, in
Python. A mapping in `environment.yaml` takes the same fields as `Resource`.

:::details Saved text, packaged files, and data resolved at launch
**Saved text.** `content=` (and optionally `content_type=`) stores a small UTF-8 file
with the Environment itself, up to 1 MiB of characters. Never put credentials in it.

**Packaged files.** `Resource("path")` is short for `Resource(kind="file", name=...,
path=..., delivery="source")`. The path must be inside the source package; files may
be binary, up to 16 MiB each. An optional `digest` requires an exact hash.

**Data resolved at launch.** For data that lives elsewhere, declare
`Resource(kind="data", name="ticket", path="ticket.json", delivery="resolver",
uri="support://tickets/ticket-123", resolver="support-ticket")`, and register a
function that returns its bytes in the process that runs the Job:
`Job(task, agents=[agent], resource_resolvers={"support-ticket": load_ticket})`.
Plural rejects missing resolvers and mismatched hashes, and never fetches a URI on its
own. A `Resource` with no `delivery` is only recorded; your code loads the data itself.
:::

## Secrets

An App never holds a credential's value; it lists the names it needs, and they are
supplied when a run starts, so nothing secret is saved with the Environment. A
**credential** comes from the Agent that runs; a **secret** comes from the project,
for setup only, from your shell or else from `plural secret set NAME`. A Job checks
that every name has a value before starting anything. See
[Credentials and secrets](../concepts/apps.md#credentials-and-secrets).

Model calls go through the Plural gateway, so `plural run` needs a Plural API key, from
`plural auth login` or an exported `PLURAL_API_KEY`. An Agent that calls its own
OpenAI-compatible endpoint needs none; see [Agents](agents.md).

### Runtime variables

Settings that belong to the Runtime rather than one App, such as the address of a
service the Environment's code reads, are declared on the Runtime and supplied when
the Job starts:

```python
import os
from plural import Job, Runtime
from plural.environments import RuntimeVariable

runtime = Runtime.docker(variables=[
    RuntimeVariable(name="SUPPORT_API_URL", format="url", description="Base URL of the support API."),
])

job = Job(task, agents=[agent], environ={"SUPPORT_API_URL": os.environ["SUPPORT_API_URL"]})
```

Formats are `text`, `url`, `integer`, and `json`, and a variable is required unless
you set `required=False`. The Harness shares the Runtime and can read these values,
so put credentials on Apps instead.

## Next

- [Tasks](tasks.md): add cases to your Environment.
- [Support queue](../tutorials/support-queue.md): inspect, categorize, answer, and
  resolve three tickets, end to end.
