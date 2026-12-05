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
reuse it for many [Tasks](tasks.md), so every Agent is tested on the same terms.

A support desk is a typical one. A CRM, reached through its MCP server, holds the
tickets, and a table of refund policies sits beside it. Each Task picks one ticket,
and a [Verifier](verifiers.md) checks whether the work was done.

The Agent works in a loop. It picks an action, the App that owns it runs it and may
change its private State, and what the action returns is the Agent's next
observation. That repeats until the work is done or a budget runs out. The Agent only
ever sees the Task's instructions and what its actions return, never an App's State,
a score, or a reward. That split controls what the model is shown; it is not a
security boundary, so use [Runtime](#runtime) isolation for code you don't trust.

Start small: one workflow, a few focused actions, the expected outcome in State where
a Verifier can read it, and a clear end. Add cases once a known good run passes and a
known bad run fails.

## Define the Environment

This example lets an Agent sort one support request into the right team. It is one
Python App in one Environment:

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

`Ticket` is the App's private State; each Task can set the fields marked `initial()`.
What `reset` returns is the first thing the Agent sees, and `terminated` tells Plural
the ticket is done. The App's name defaults to its class name in snake case,
`ticket_triage`; App names use lowercase letters, digits, and underscores. `runtime`
is required. [Apps](../concepts/apps.md#actions-in-a-python-app) covers actions,
return values, and errors; to use several Apps or an effect that spans them, see
[Compose Apps](../concepts/apps.md#compose-apps-into-an-environment).

The directory that contains the code is its source package, which Plural hashes and
copies into the Runtime. Keep credentials, caches, and results elsewhere.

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
them out. See [Getting started](../getting-started.md) for every way to begin.

To connect an existing system instead, run
`plural env app add NAME --mcp URL_OR_COMMAND` (or `--openapi SPEC`, `--traces FILE`,
`--files-server`) once per system; `plural env app list` and `plural env app remove`
manage them. See [Start from a system](../start/from-a-system.md).

`environment.yaml` holds everything else:

```yaml
name: support-queue
version: 1.0.0
description: A customer support queue with one open ticket per Task.
overview: Inspect a customer ticket, categorize it, draft a reply, and resolve it.
python: environment.py:SupportQueue
readme: README.md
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
  `on_step` spans the Apps listed in `apps`.
- `apps` lists the Apps: Python Apps (`python: apps/crm.py:CRM`, with optional
  `config`), or named `mcp`, `openapi`, or `replay` Apps. See
  [Apps](../concepts/apps.md).
- `resources` lists files to stage, relative to the folder. See [Resources](#resources).
- `runtime` picks a `provider`, such as `docker`, `local`, or `daytona`, and that
  provider's settings; `plural runtime provider PROVIDER` lists them.
  `plural runtime use RUNTIME ENVIRONMENT` fills it in from a project
  [Runtime](runtimes.md).
- `harness_policy`, `limits`, `guardrails`, and `metadata` take the same values as the
  Environment arguments of those names. See [How an episode ends](#how-an-episode-ends).
- `party` makes it an Environment several Agents share, such as `{min: 2, max: 8}`.
  See [Several Agents in one Task](multi-agent.md).

Every path must stay inside the folder. Check the Environment, then save it to your
hosted project:

```bash
plural env validate ticket-triage
plural env push ticket-triage
```

`validate` loads every App and prints its kind,
[control level](../concepts/apps.md#control-levels), actions, and secrets, then the
tools exactly as the model will see them. A push saves an unchangeable revision,
private to the project. It refuses files that look like credentials and paths that
escape the folder; list other files to leave out in a `.pluralignore`. Credentials are
supplied when a Job runs, as described in [Secrets](#secrets).

## How an episode ends

An **episode** is one play-through, from `reset` to the end. Every Agent action is one
step, which returns the same five values Gymnasium uses. You can drive an Environment
yourself, which is handy in tests:

```python
observation, info = environment.reset(initial_state={"expected": "billing"})
observation, reward, terminated, truncated, info = environment.step("categorize", category="billing")
```

Only the observation ever reaches the model. Plural records the rest on the episode.
`reward` is credit from the Task's Verifiers, and only a training Job runs them; see
[Reward each step](verifiers.md#reward-each-step).

An episode stops for one of three reasons, each recorded as the Trial's `stop_reason`
(the full set is `plural.STOP_REASONS`):

- **An App ends it.** `terminated()` returns true when the system reaches a success or
  failure state, and `truncated()` when it can't usefully continue but reached
  neither. Both default to `False`, and the episode ends when any App says so;
  override them on an `Environment` subclass to decide differently.
- **The Agent ends it.** Plural adds a `finish` tool. The Agent calls it when the work
  is done or it can't make progress, and its optional `summary` becomes the Trial's
  response.
- **A budget cuts it short.** `max_turns`, `max_seconds`, and `max_cost_usd` in
  `limits` truncate the episode instead of failing the Trial, so you still get a
  trajectory and Verifier results.

Leave `limits` out and there is no turn cap, and the run stops after 600 seconds. Set
them on the Environment:

```yaml
limits:
  max_turns: 40      # null, the default, means no cap
  max_seconds: 1800  # always applies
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

With a clock, Plural adds a `wait` action. A `wait` with no time runs the world to the
next thing that happens; `wait(until=12)` runs it to time 12. Every observation is
prefixed with the time, such as `Day 12`. With the default `pacing: event_driven`, time
moves only when the Agent waits; with `agent_paced`, each action also takes the time
its App's `action_duration()` returns.

An App takes part through three hooks:

- `self.schedule(at, kind, **data)` books an event, such as a delivery on day 9.
- `advance(until)` brings the App up to the new time and returns what happened. Each
  item is a step with `source: environment`, shown to the Agent with its time.
- `next_event_time()` says when the App next has something happen. A plain `wait` runs
  to the earliest of every App's.

`self.now` reads the clock. At the horizon the episode ends with
`stop_reason: horizon_reached`. Set `allow_finish: true` to offer `finish` in an
`autonomous` Environment anyway.

### Checkpoints and resume

A long run can be interrupted: the machine sleeps, the process is killed, the sandbox
is reclaimed. With `checkpoint_every`, the App host marks a run checkpoint every
period: each App's State and RNG state, the workspace, the clock, and the Agent's
context. An interrupted Trial shows as `interrupted` in `plural job show`, and
`plural trial resume TRIAL_ID` continues it from its latest checkpoint. The resumed
execution is the same Trial, not a Fork: its steps, States, metric points, cost, and
turns are carried over, and with the same seed it finishes as an uninterrupted run
would.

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
a resumed Trial replays the answer. A persona needs no clock, and a `script` lets it
answer without a model.

The Agent must not be able to tell it is dealing with a simulation. Plural keeps every
persona in character, and nothing Plural adds to what the Agent sees mentions Plural,
an evaluation, or a simulation. Return the persona's words as an ordinary observation,
with no persona name, role, or model details. A reply that breaks character shows a
[`sim_leak`](../operations/integrity.md#flag-suspicious-trials) finding on the Trial.

## Connect Tasks

For a useful benchmark, reuse the Environment with different case data. Each
[Task](tasks.md) supplies instructions, picks its case, and attaches
[Verifiers](verifiers.md):

- `initial_state` sets each App's starting State, keyed by App name, such as
  `{"crm": {...}, "policies": {...}}`. With one App, give its State directly.
- Only fields marked `initial()` can be set. Pass constraints such as `min_length=5`
  or `pattern=r"^[a-z]{5}$"` when a value must match a rule.
- Task `info` is public, so it can hold a ticket ID but not the answer key. An App
  reads it in `reset` as `self.task_info`.

The [support queue tutorial](../tutorials/support-queue.md) shows an App loading the
Task's ticket and Verifiers scoring the finished workflow.

## Display views

A view is what *people* see in the run viewer, separate from the observation the model
sees. Override `view()` on an App to control it. Plural records it after the reset and
every step, for display only; it never reaches the Agent and is not scored. With
several Apps, the viewer shows the App that just acted. A view is plain data with a
`schema` and a `kind` the viewer can draw, so a run never ships rendering code:

```python
def view(self):
    return {
        "schema": "plural.view/v1",
        "kind": "key-values",
        "title": "Ticket",
        "items": [{"label": "Category", "value": self.state.category or "none yet"}],
    }
```

:::details Every view kind
- `marks-grid` draws `rows` of `letters`, each letter marked `correct`, `present`, or
  `absent`, with an optional `title`, `columns`, `max_rows`, and `status`.
- `markdown` shows `markdown` as plain text.
- `key-values` shows `items`, a list of `{"label": ..., "value": ...}` pairs.

The viewer shows any other view, or one it can't read, as formatted JSON beside the
observation.
:::

Everyone who can read the run can see its view, so leave out anything they should
not, such as the answer.

## Runtime

The **Runtime** is where the Apps and the Agent run. Plural checks before running that
the provider can enforce every control you asked for, and fails if not.

```python
Runtime.local()                                  # your machine, trusted code only
Runtime.docker(image="my-org/eval:1", cpus=2, memory_mb=2048, read_only_root=True)
Runtime.daytona(image="python:3.12-slim")        # a cloud sandbox
```

- **Local** runs a subprocess in a temporary workspace on your machine, with no
  sandbox, network isolation, or compute limits. It sets `allow_unsafe_local`.
- **Docker** runs in a sealed container, by default `python:3.12-slim`. Pin an image
  digest for reproducible dependencies, or build one with
  `Runtime.docker(dockerfile="Dockerfile", build_context=".")`.
- **Daytona** runs in a cloud sandbox and needs an image or snapshot it can reach, not
  a local Dockerfile. [Runtimes](runtimes.md) covers setting one up once and reusing
  it, packages, and trust tiers.

`network` is `public`, `no-network`, or `allowlist` with `allowed_hosts`. Local can't
isolate the network, and Docker can block it but not enforce an allowlist. Model calls
run inside the Runtime, so it must reach the model endpoint; see
[Runtimes](runtimes.md#network) for what Plural chooses when you leave it unset.

No bundled provider keeps workspaces between Trials, so recreate what each Trial needs
in `reset`.

:::details Timeouts
The Environment's `max_seconds` governs the Harness, however long; the sandbox's
lifetime is set from it. The Runtime's `timeout_seconds`, 900 by default, governs
every other command: setup, uploads, the App host's start, and downloads. It never
cuts an episode short.

Plural's built-in Harness ends the episode itself at `max_seconds`, with the stop
reason `max_seconds`, and is allowed 30 seconds past it to finish. A Harness of your
own is told the deadline, in seconds, in `PLURAL_STOP_SECONDS`, and is killed at it;
that Trial fails with `harness_timeout`, and a Benchmark's
[`harness_timeout` rule](benchmarks.md#how-failures-are-scored) decides whether it
counts against the Agent.
:::

### Workspace snapshots

After every step, Plural snapshots the Agent's workspace files, so a Verifier can read
what the Agent left as `episode.workspace` and a Fork can put the files back as they
were after any step. Snapshots never hold the Environment's resources, a Harness's own
files, or an App's private files. `workspace_snapshot_mib` in `limits`, 512 by
default, caps their size per Trial; files past it are listed as skipped, and `0`
turns snapshots off. Snapshots need `git` in the Runtime.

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
`Write`, and every tool call is a step in the Trial. The `examples/bare-files` project
in the [Plural repository](https://github.com/lastlabs-ai/plural) is one.

## Forkable Environments

A Fork continues a Trial from the moment after one step, with every App's State put
back. An Environment is **forkable** when every App can do that. A Python App can,
unless its class sets `restorable = False`; override `restore(snapshot)` when loading
the snapshot into `self.state` isn't enough. An MCP or OpenAPI App can when it has
`snapshot` and `restore` commands and snapshots after every step. A `live` App never
can. `plural env validate` and the Environment's page say whether it is forkable, and
why not. See [Checkpoints and forks](../running/forks.md).

## Resources

**Resources** are the files the world starts with, such as a support policy. The
Environment's are shared by every Task; a Task may add its own, such as one customer's
invoice. A Trial reads both and changes neither. They sit side by side:

```text
/workspace/resources/
  environment-resources/   # The Environment's files, for every Task
    policies/refunds.md
  task-resources/          # This Task's files, when it has any
    invoice.csv
  manifest.json            # Every file's location and SHA-256 hash
```

`PLURAL_RESOURCES_DIR` holds the root. A FastMCP server reads the two folders with
`plural.mcp.environment_resources()` and `plural.mcp.task_resources()`; see
[Read files](../guides/connect-mcp-server.md#read-files). For files the Agent should
browse and query, add Plural's files server as an App. Files are never added to the
model's prompt: the Agent learns what a tool returns, and a Harness that can read
files, such as a coding agent, can read both folders directly.

A file next to your Environment code needs one line, a path under `resources` in
`environment.yaml`, or in Python:

```python
from plural.environments import Resource

policy = Resource("policies/refunds.md")  # kind="file", delivery="source"
```

Pass `resources=[policy]` when you create the Environment. A mapping in
`environment.yaml` takes the same fields as `Resource`.

:::details Saved text, packaged files, and data resolved at launch
**Saved text.** Pass `content=` (and optionally `content_type=`) to store a small
UTF-8 file, such as text, CSV, or JSON, with the Environment itself, up to 1 MiB of
characters. Plural hashes it and writes it before reset. It is stored with the
Environment, so never put credentials in it.

**Packaged files.** The short form is `Resource(kind="file", name=..., path=...,
delivery="source")`. The path must be inside the source package; files may be binary,
up to 16 MiB each. The manifest records the actual hash, and an optional `digest`
requires an exact match.

**Data resolved at launch.** For data that lives elsewhere, declare
`Resource(kind="data", name="ticket", path="ticket.json", delivery="resolver",
uri="support://tickets/ticket-123", resolver="support-ticket", config={...},
digest="sha256:...")`, and give the Job a function that returns its bytes:
`Job(task, agents=[agent], resource_resolvers={"support-ticket": load_ticket})`.
Resolvers run in the Job process before the Agent starts. Plural rejects missing
resolvers and mismatched hashes, and never fetches a URI on its own. Naming a resolver
in a manifest or the web app does not install it; register it in the process that
runs the Job.

**Descriptors.** A `Resource` with explicit fields and no `delivery` is only recorded;
no file is staged, and your code loads the data itself.
:::

## Secrets

An App never holds a credential's value; it lists the names it needs, and they are
supplied when a run starts, so nothing secret is saved with the Environment. A
**credential** is supplied by the Agent that runs, so each Agent acts with its own
token and scopes. A **secret** is supplied by the project, for setup only, such as a
reset hook's admin token.

A Job checks before starting anything that every credential and secret has a value,
and fails at once, naming the App and the name. A secret comes from your shell when
you exported it, and otherwise from the hosted project, where
`plural secret set NAME` stores it encrypted. See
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

Formats are `text`, `url`, `integer`, and `json`. A variable is required unless you
set `required=False`. Values go into the Apps' process, and declarations never hold
values. The Harness shares the Runtime and can read these variables, so put
credentials on Apps instead.

## Next

- [Tasks](tasks.md): add cases to your Environment.
- [Support queue](../tutorials/support-queue.md): inspect, categorize, answer, and
  resolve three tickets, end to end.
