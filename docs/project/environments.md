---
route: /docs/project/environments
title: Environments
order: 30
description: "The world an Agent works in: the Apps it can use, the Runtime they run in, and the limits of one attempt. Build one, save it, and choose where it runs."
audience: all
nav: true
nav_group: Build
---
<!-- examples: first-project -->

# Environments

An **Environment** is the world an Agent works in. It holds a set of
[Apps](../concepts/apps.md), their Runtime, their starting files, and the limits of
one attempt. Many [Tasks](tasks.md) reuse it, so every Agent works on the same terms.

## Define the Environment

This Environment lets an Agent sort one support request into the right team:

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

The Environment has one App, named `ticket_triage` after its class. `Ticket` is the
App's private State, and a Task can set the fields marked `initial()`. What `reset`
returns is the Agent's first observation, and `terminated` says when the ticket is
done. The `runtime` argument is required.

In a loop, the Agent picks an action, and the App that owns it runs it and can change
its State. The result is the next observation, until the work is done or a budget
runs out. The Agent never sees an App's State, a
score, or a reward. That split controls what the model sees, but it is not a security
boundary. For code you don't trust, use [Runtime](#runtime) isolation.

Start small, with one workflow and a clear end. Add cases once a known good run
passes and a known bad run fails. Read about
[actions and errors](../concepts/apps.md#actions-in-a-python-app) and
[several Apps](../concepts/apps.md#compose-apps-into-an-environment).

The code's folder is the Environment's source package. Plural hashes it and copies it
into the Runtime, so keep credentials, caches, and results elsewhere.

## Save the Environment in a project

In a project, an Environment is a folder under `environments/` with its name.
Create one from the standard template:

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

The App is the FastMCP server in `server.py`. With `--python`, it is a Python class
in `environment.py`. The template also writes a starter Task,
`ticket-triage-first`, and its Verifier, so
`plural run --task ticket-triage-first --model MODEL` works at once. Add `--bare` to
leave them out. To connect systems you have, run `plural env app add` once for each.
Read [Start from a system](../start/from-a-system.md).

The `environment.yaml` file holds everything else, as in this example:

```yaml
# environments/support-queue/environment.yaml
name: support-queue
version: 1.0.0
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
- `python` names one App class, as `file.py:Class`, or an `Environment` subclass
  whose `on_step` spans the Apps in `apps`.
- `apps` lists Python Apps, such as `python: apps/crm.py:CRM` with an optional
  `config`, and named `mcp`, `openapi`, and `replay` Apps.
- `runtime` picks a `provider`, such as `docker`, `local`, or `daytona`, and the
  settings that `plural runtime provider PROVIDER` lists. Or
  `plural runtime use RUNTIME ENVIRONMENT` copies them from a project
  [Runtime](runtimes.md).
- `harness_policy`, `limits`, `guardrails`, and `metadata` take the same values as
  the Python arguments with those names.
- `party`, such as `{min: 2, max: 8}`, lets [several Agents](multi-agent.md) share the
  Environment.

Every path, including [`resources`](#resources), must stay inside the folder. Check
it, then save it to your hosted project:

```bash
plural env validate support-queue
plural env push support-queue
```

The `validate` command loads each App and prints its kind,
[control level](../concepts/apps.md#control-levels), actions, and secrets. Then it
prints the tools exactly as the model sees them. A push saves a revision that can't
change, private to the project. It refuses files that look like credentials, and
paths outside the folder. List other files to leave out in `.pluralignore`.

## How an episode ends

An **episode** is one play-through, from `reset` to the end. Each Agent action is one
step, which returns the five values of Gymnasium. So you can drive an Environment
yourself in tests:

```python
observation, info = environment.reset(initial_state={"expected": "billing"})
observation, reward, terminated, truncated, info = environment.step("categorize", category="billing")
```

Only the observation reaches the model. The `reward` value is credit from the Task's
Verifiers, and only a [training Job](verifiers.md#rewards-for-training) computes it.

An episode stops for one of three reasons, recorded as the Trial's `stop_reason`. The
full set is `plural.verifiers.STOP_REASONS`.

- **An App ends it.** `terminated()` returns true at a success or failure State, and
  `truncated()` when the App can't usefully continue. Any App can end the episode. An
  `Environment` subclass can override both.
- **The Agent ends it** with `finish`, a tool Plural adds. Its optional `summary`
  becomes the Trial's response.
- **A budget ends it.** The `limits` truncate the episode instead of failing the
  Trial, so you still get a trajectory and Verifier results.

```yaml
# part of environments/support-queue/environment.yaml
limits:
  max_turns: 40      # null, the default, means no cap
  max_seconds: 1800  # always applies; 600 when limits is left out
  max_cost_usd: 2.0  # based on the usage the runner can measure
```

In Python, pass `limits=ExecutionLimits(max_turns=4, max_seconds=60)`, from
`plural.environments`. Plural records `terminated` and `truncated` apart from
`stop_reason`, because neither is set when the Agent chose to stop.

## Simulated time

Some worlds change on their own: customers arrive, deliveries land, and rent comes
due. Give the Environment a `clock`, and its Apps share one simulated time:

```yaml
# part of environments/support-queue/environment.yaml
clock:
  unit: day        # second, minute, hour, day, or week
  start: 1         # a number, or an ISO-8601 time that only labels the clock
horizon:
  sim_time: 365    # end the episode after a year; max_steps also works
autonomous: true   # the Agent can't call finish; a reply with no action waits
checkpoint_every:
  sim_time: 7      # mark a run checkpoint every simulated week
```

With a clock, Plural adds a `wait` action. With no time, `wait` runs the world to the
next event, and `wait(until=12)` runs it to time 12. Every observation starts
with the time, such as `Day 12`.

With the default `pacing: event_driven`, time moves only when the Agent waits. With
`agent_paced`, each action also takes the time its App's `action_duration()` returns.
An App takes part through three hooks:

- `self.schedule(at, kind, **data)` books an event, such as a delivery on day 9.
- `advance(until)` brings the App to the new time and returns what happened. Each
  item is a step with `source: environment`.
- `next_event_time()` says when the App next has something happen.

An App reads the clock as `self.now`. At the horizon, the episode ends with
`stop_reason: horizon_reached`. Set `allow_finish: true` to offer `finish` in an
`autonomous` Environment.

### Checkpoints and resume

With `checkpoint_every`, the App host marks a run checkpoint every period. It holds
each App's State and random number generators, the workspace, the clock, and the
Agent's context.
An interrupted Trial shows as `interrupted` in `plural job show`. Run
`plural trial resume TRIAL_ID` to continue it from its latest checkpoint. It stays the
same Trial, not a fork. Its steps, States, metric points, cost, and turns carry over.
With the same seed, it finishes as an uninterrupted run would.

### Simulated people

A **persona** is a simulated person an App asks for an answer, such as a supplier who
quotes a price. It is part of the world, not an Agent, so it is never ranked. Its
model cost is the Environment's cost, reported apart from the Agent's.

```python
from plural import App, State, action
from plural.sim import Persona


class Orders(State):
    thread: list[dict] = []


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

Plural seeds each call from the App's random number generator and records it in
`personas.jsonl`, so a fork or a resumed Trial replays the answer. A `script` lets a
persona answer without a model.

A persona's instructions are private, like State. They can hold what the Agent must
discover, such as a supplier's hidden price floor. A Verifier reads them as
`episode.personas["pinecrest"].instructions`, beside the persona's model and each call,
and the [Inspector](../running/inspector.md) reads them as evidence. They never reach
the Agent, its Harness, a published trace, or a chat export. The Environment's model
cost is `episode.usage.environment_cost_usd`.

Return the persona's words as an ordinary observation, with no name, role, or model
details. The Agent must not be able to tell that it talks to a simulation. A reply
that breaks character puts a
[`sim_leak`](../operations/integrity.md#flag-suspicious-trials) integrity flag on the
Trial.

## Real time

A live world, such as a market, doesn't wait for the Agent. Give the Environment
`wake` instead of a `clock`, and the Agent runs in real time for its whole session:

<!-- example: not run, a fragment of a real-time Environment -->
```yaml
# part of environments/market/environment.yaml
autonomous: true         # a reply with no action sleeps instead of ending the episode
wake:
  every: 30m             # a regular check-in
  at: ["09:35", "15:45"] # and these clock times each day
  timezone: America/New_York
```

Plural adds three actions:

- `wait(minutes=None, until=None)` sleeps until something needs the Agent, and
  returns why it woke and what happened meanwhile. A reply with no action does the
  same.
- `wake_me(note, minutes=None, at=None)` sets the Agent's own reminder, such as
  "recheck the SPY order at 11:00".
- `need(what, why)` tells the run's owner what the Agent lacks, such as a data
  source, and how it would change its decisions.

The Agent wakes on its schedule, on a `wake_me`, at the end of its session, and on an
App's events. An action with `every=` is one the App host also calls on its own while
the Agent sleeps. Each `Event` it returns goes to the Agent's inbox and wakes it:

```python
from plural import App, Event, State, action


class Book(State):
    filled: list[str] = []


class Broker(App[Book]):
    @action(read_only=True, every="30s")
    def fills(self) -> list[Event]:
        """Your orders that filled since you last looked."""
        return [Event(f"Filled {order}", key=order) for order in self.state.filled]
```

An event's `key` makes it one event however many times the action sees it. An event
with `wakes=False` waits for the Agent's next wake. The Agent can call the action
itself too, and reads the events as lines.

## Connect Tasks

Each [Task](tasks.md) reuses the Environment with its own instructions, case data,
and [Verifiers](verifiers.md). Its `initial_state` sets the starting State of each
App, keyed by App name, such as `{"crm": {...}}`. With one App, give the State
directly.

A Task can set only the fields marked `initial()`. Constraints such as `min_length=5`
or `pattern=r"^[a-z]{5}$"` make a value match a rule. The Task's `info` is public, so
it can hold a ticket ID but not the answer key. An App reads it in `reset` as
`self.task_info`.

## Display views

A view is what *people* see in the run viewer, recorded after the reset and every
step. It never reaches the Agent and is not scored. Leave out the answer, since
anyone who can read the run sees it. Override `view()` on an App to return plain
data:

```python
def view(self):
    return {
        "schema": "plural.view/v1",
        "kind": "key-values",
        "title": "Ticket",
        "items": [{"label": "Category", "value": self.state.category or "none yet"}],
    }
```

The other kinds are `markdown`, and `marks-grid` with `rows` of `letters`, each
`correct`, `present`, or `absent`. The viewer shows any other view as JSON. With
several Apps, it shows the App that acted last.

## Runtime

The **Runtime** is where the Apps and the Agent run. Before a run, Plural checks that
the provider can enforce every control you asked for, and fails if not.

```python
Runtime.local()                                  # your machine, trusted code only
Runtime.docker(image="my-org/eval:1", cpus=2, memory_mb=2048, read_only_root=True)
Runtime.daytona(image="python:3.12-slim")        # a cloud sandbox
```

- **Local** has no sandbox, network isolation, or compute limits, and sets
  `allow_unsafe_local`.
- **Docker** uses `python:3.12-slim` by default. Pin an image digest, or build an
  image with `dockerfile=` and `build_context=`.
- **Daytona** needs an image or snapshot it can reach, not a local Dockerfile.

The `network` setting is `public`, `no-network`, `allowlist` with
`allowed_hosts`, or `open` with `denied_hosts`. It also takes a block, such as
`network: {mode: open, deny: [model_providers]}`. Local can't isolate the network.
Docker can block it, but not enforce an allowlist or a deny list. Daytona enforces
both. Model calls run inside the Runtime, so it must reach the model
endpoint.

No bundled provider keeps workspaces between Trials, so create what each Trial
needs in `reset`. [Runtimes](runtimes.md) explains project Runtimes, packages, the
default [network](runtimes.md#network), and [Verified](runtimes.md#verified).

:::details Timeouts
The Environment's `max_seconds` controls the Harness and the sandbox's lifetime. The
Runtime's `timeout_seconds`, 900 by default, controls every other command: setup,
uploads, the App host's start, and downloads. It never ends an episode early.

Plural's built-in Harness ends the episode at `max_seconds`, with that stop reason,
and has 30 more seconds to finish. A Harness of your own gets the deadline in
`PLURAL_STOP_SECONDS`, and Plural stops it then. That Trial fails with
`harness_timeout`. A Benchmark's
[`harness_timeout` rule](benchmarks.md#how-failures-are-scored) decides if it counts
against the Agent.
:::

### Workspace snapshots

After every step, Plural takes a snapshot of the Agent's workspace files. It never
includes the Environment's resources, a Harness's own files, or an App's private
files. A Verifier reads the snapshots as `episode.workspace`, and a fork restores
them. The `limits` field `workspace_snapshot_mib`, 512 by default, caps their size
for each Trial, and lists files past it as skipped. Set it to `0` to turn snapshots
off. Snapshots need `git` in the Runtime.

## An Environment with no Apps

When the work is to answer a question or edit files, an Environment needs no Apps.
Give it `resources` and a `runtime`. Verifiers check the Agent's final answer and the
files it wrote:

<!-- example: not run, from examples/bare-files, which has invoices.csv -->
```yaml
# environments/files/environment.yaml
name: files
resources:
  - invoices.csv
runtime:
  provider: local
```

The Agent works with the tools of its Harness, such as Claude Code's `Read` and
`Write`. Every tool call is a step in the Trial. For a complete project, read
`examples/bare-files` in the [Plural repository](https://github.com/lastlabs-ai/plural).

## Forkable Environments

An Environment is **forkable** when every App can put its State back as it was after
any step. A [fork](../running/forks.md) can then continue from that step.

- A Python App is forkable, unless its class sets `restorable = False`. Override
  `restore(snapshot)` when loading the snapshot into `self.state` isn't enough.
- An MCP or OpenAPI App is forkable when it has `snapshot` and `restore` commands and
  takes a snapshot after every step.
- A `live` App is never forkable.

Run `plural env validate` to see if an Environment is forkable, and why not.

## Resources

**Resources** are the files the world starts with, such as a support policy. Every
Task shares the Environment's resources, and a Task can add its own, such as an
invoice. A Trial reads both and changes neither:

```text
/workspace/resources/
  environment-resources/   # The Environment's files, for every Task
    policies/refunds.md
  task-resources/          # This Task's files, when it has any
    invoice.csv
  manifest.json            # Every file's location and SHA-256 hash
```

The root is in `PLURAL_RESOURCES_DIR`. Plural never adds the files to the model's
prompt. An App [reads them](../guides/connect-mcp-server.md#read-files) for the Agent,
or you add Plural's files server. A Harness that can read files, such as Claude Code, can read both folders
directly.

List a file next to your Environment code under `resources` in `environment.yaml`. In
Python, pass `resources=[Resource("policies/refunds.md")]`, from
`plural.environments`. A mapping in `environment.yaml` takes the same fields as
`Resource`.

:::details Saved text, packaged files, and data resolved at launch
**Saved text.** `content=`, with an optional `content_type=`, stores a small UTF-8
file with the Environment itself, up to 1 MiB of characters. Never put credentials in
it.

**Packaged files.** `Resource("path")` is short for `Resource(kind="file", name=...,
path=..., delivery="source")`. The path must be inside the source package. Files can
be binary, up to 16 MiB each. An optional `digest` requires an exact hash.

**Data resolved at launch.** For data stored elsewhere, declare
`Resource(kind="data", name="ticket", path="ticket.json", delivery="resolver",
uri="support://tickets/ticket-123", resolver="support-ticket")`. Then register a
function that returns its bytes, in the process that runs the Job:
`Job(task, agents=[agent], resource_resolvers={"support-ticket": load_ticket})`.

Plural rejects missing resolvers and hashes that don't match. It never fetches a URI
itself. A `Resource` with no `delivery` is only recorded, and your code loads the data.
:::

## Secrets

An App never holds the value of a credential. It lists the names it needs, and a run
supplies the values when it starts, so nothing secret is saved with the Environment.

- A **credential** comes from the Agent that runs.
- A **secret** comes from the project, for setup only. Plural reads it from your
  shell, or else from `plural secret set NAME`.

A Job checks that every name has a value before it starts anything. Read about
[credentials and secrets](../concepts/apps.md#credentials-and-secrets).

By default, model calls go through Plural's gateway, which needs a Plural API key.
Get one from `plural auth login`, or export `PLURAL_API_KEY`. An Agent with your own
provider key or a local model needs no Plural key. Read
[Use your own endpoint](agents.md#use-your-own-endpoint).

### Runtime variables

Declare a setting that belongs to the Runtime, not to one App, on the Runtime. An
example is a service address that the code reads:

```python
from plural.environments import RuntimeVariable

runtime = Runtime.docker(variables=[
    RuntimeVariable(name="SUPPORT_API_URL", format="url", description="Base URL of the support API."),
])
```

Supply the values when the Job starts, as
`Job(task, agents=[agent], environ={"SUPPORT_API_URL": url})`. The formats are `text`,
`url`, `integer`, and `json`. A variable is required unless you set `required=False`.
The Harness can read these values, so put credentials on Apps instead.

## Next

- [Tasks](tasks.md): add cases to your Environment.
- [Support queue](../tutorials/support-queue.md): work three tickets from start to
  end.
