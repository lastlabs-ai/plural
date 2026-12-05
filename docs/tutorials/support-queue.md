---
route: /docs/tutorials/support-queue
title: Your first project
order: 22
description: Walk through a complete support-triage project, run its Benchmark offline and with a model, read and rerun the results, extend it, and push it to a private hosted project.
audience: all
nav: true
nav_group: Start
outcome: You can run, inspect, rerun, and adapt a three-ticket support Benchmark from the CLI, then push it and record runs in the hosted project.
---
# Your first project

In this tutorial you run a small, finished Plural project: a pretend customer support
desk with three open tickets. An AI reads each ticket, sends it to the right team
(billing, technical, or account), writes a reply, and closes it. A grader then checks
whether it picked the right team. You will run it offline and with a model, read and
rerun the results, add a ticket, and push the project to your private hosted project.

## Before you start

You need Plural installed; see the [Quickstart](../getting-started.md). No account or
key is needed until [Run it with a model](#run-it-with-a-model), and nothing contacts a
real support system.

[Download the project](../assets/first-project.zip) and unzip it, or copy
[`examples/first-project`](https://github.com/lastlabs-ai/plural/tree/main/examples/first-project)
from the Plural repository:

```bash
unzip first-project.zip
cd first-project
```

Commands find the project by looking upward from the folder you are in, so you can run
them from anywhere inside `first-project`.

## What is in the project

In the words of [Core concepts](../getting-started/concepts.md):

- **The world** (Environment): `support-queue`, the help desk and its rules.
- **Three assignments** (Tasks): `ticket-1`, `ticket-2`, and `ticket-3`, one ticket each.
- **The grader** (Verifier): `correct-category`, which checks the team and the reply.
- **The exam** (Benchmark): `support-triage`, the three tickets together.
- **Three contestants** (Agents): `careful` and `concise` use a real model with different
  instructions; `scripted` follows keyword rules and never calls a model.
- **One way of playing** (Harness): `scripted-triage`, the keyword rules `scripted` uses.

Each piece is a folder named after it, such as `tasks/ticket-1/` or
`agents/careful/`, and the pieces refer to one another by those names. `project.yaml`
names the project, and `plural.lock` records hosted revisions; commit it. To list
every piece Plural found, grouped by kind:

```bash
plural project show support-queue
```

It reports `Hosted: not registered` until you push the project.

### The Environment

The Environment is the help desk. It has one [App](../concepts/apps.md),
`SupportQueue`, which knows each ticket, including the right answer, and offers the AI
four moves: `inspect_ticket`, `categorize`, `draft_response`, and `resolve`.
`environments/support-queue/environment.yaml` names the App class
(`python: environment.py:SupportQueue`), the policy file placed in the world, and the
limits on each attempt: 6 turns and 120 seconds. Its `local` runtime runs the
Environment as a trusted subprocess on your machine. That is not a sandbox; use `docker`
for code you do not trust (see [Runtimes](../project/runtimes.md)).

`environment.py` holds the behavior. The key idea is the split between what the desk
knows and what the AI is shown. **State** is the App's private truth, including the
`expected` category. Each action returns only what the AI may see, which leaves
`expected` out:

```python
class QueueState(State):
    ticket_id: str = initial("", description="Which ticket this Task opens.")
    issue: str = ""
    expected: str = ""
    category: str = ""
    draft_reply: str = ""
    status: str = "open"
    done: bool = False
    # ...and customer_tier and policy


class SupportQueue(App[QueueState]):
    def _visible(self) -> dict:
        """What the Agent may see. The expected category stays hidden."""
        return {"ticket_id": self.state.ticket_id, "issue": self.state.issue}  # ...never "expected"

    @action
    def inspect_ticket(self) -> dict:
        """Read the ticket and the support policy that applies to it."""
        return self._visible()
```

`reset` looks up the Task's ticket in `TICKETS` and fills in the rest of State. Each
move is a method marked `@action`, and its docstring is the description the AI reads.
The episode ends when `terminated()` sees the ticket resolved. The App only reports
what happens; judging it is the Verifier's job.

### The Tasks

A Task is one assignment. Each Task here opens one ticket by setting `ticket_id`, the
State field marked with `initial()`. `tasks/ticket-1/task.yaml`:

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

The model sees `instruction.md` and what its actions return, and nothing else: not the
State and not the score.

### The Verifier

The Verifier decides what counts as good work. Its `check` judges the finished
attempt from the final State, not from the AI's own claim. `verify.py` reads the private
`expected` category and returns a score of 1 or 0 with evidence:

```python
from plural import Episode, VerifierOutput


def check(episode: Episode) -> VerifierOutput:
    """Score 1 when the ticket was resolved with the expected category and a reply."""
    state = episode.state
    drafted = bool(str(state.get("draft_reply") or "").strip())
    correct = bool(state.get("done") and state.get("category") == state.get("expected") and drafted)
    score = float(correct)
    return VerifierOutput(
        score=score,
        scores={"correct_category": score, "response_drafted": float(drafted)},
        evidence=[
            f"status={state.get('status')}",
            f"category={state.get('category')}",
            f"correct={correct}",
        ],
    )
```

The file also returns human-readable `feedback`, and `verifier.yaml` names a second
function, `reward`, which credits each move that advances the ticket. A reward runs
only in a [training Job](../running/training.md); the evaluation runs in this tutorial
never call it, and it never changes the score.

### The Benchmark and Agents

The Benchmark is the exam. `benchmarks/support-triage/benchmark.yaml` lists the Tasks
and says how results are ranked:

```yaml
name: support-triage
version: 1.0.0
tasks:
  - ticket-1
  - ticket-2
  - ticket-3
scoring:
  metric: Correctly triaged tickets
  description: Share of tickets resolved with the expected category and a drafted reply.
  aggregation: weighted_mean
  score_range: [0.0, 1.0]
  success_threshold: 1.0
  agent_failure: zero
  infrastructure_error: exclude
```

Each Agent's result is the share of tickets it got right. An attempt that fails because
of the Agent counts as 0; one lost to infrastructure is left out and reported
separately.

The Agents are the contestants. `careful` and `concise` are the same model
(`openai/gpt-5.6-luna`) with different `instructions`. They name no Harness, so they
use `native`, Plural's built-in tool loop. `scripted` runs the `scripted-triage` Harness, which sorts tickets by keyword. Its
`model` is recorded but never called, and `auth: none` says it needs no credential:

```yaml
name: scripted
version: 0.1.0
model: openai/gpt-5.6-luna
harness: scripted-triage
auth: none
```

## Run it offline

Start with `scripted`: it needs no account or key, so it checks the wiring. Validate the
Benchmark and everything it depends on, then preview the run:

```bash
plural benchmark validate support-triage
plural run --benchmark support-triage --agent scripted --dry-run
```

`validate` also confirms that a do-nothing agent and a copy-the-instructions agent both
fail. Its warnings about a missing reference solution and the `local` runtime are
expected here. The dry run shows the plan and each input's content hash, a fingerprint
of its exact files, without running anything. Now run it:

```bash
plural run --benchmark support-triage --agent scripted
```

```text
Running benchmark/support-triage with scripted (openai/gpt-5.6-luna) locally: 3 Trials, 3 at a time (auto: every Trial at once).
  [1/3] trl_82a03f030d4baa8b0919c5dc  ticket-2  succeeded  score=1.000  | 1 succeeded, 0 failed, mean 1.000
  [2/3] trl_29c84e22772abe1e5135c174  ticket-1  succeeded  score=1.000  | 2 succeeded, 0 failed, mean 1.000
  [3/3] trl_9a171ca778fda51f64d2f88a  ticket-3  succeeded  score=1.000  | 3 succeeded, 0 failed, mean 1.000
Job job_2b7228c86c568fa5284de827 succeeded.
  scripted: score 1.00 (95% 1.00 to 1.00), success rate 100%, over 3 Tasks; trust: 3 unverified
Details: plural job show job_2b7228c86c568fa5284de827
```

Your ids will differ, and Trials finish in any order. The whole run is one **Job**, and
each attempt at one ticket is a **Trial**. The summary gives the score with its 95%
interval, the success rate (the share of Trials that reached the success threshold),
and the Trials' [trust tier](../project/runtimes.md#trust-tiers). Add `--attempts 3` to
run each Task three times and see how steady the scores are.

## Run it with a model

These runs call a model through the Plural gateway and can incur charges. They need a
Plural API key: `plural auth login` stores one, or export a key from the web app's
Keys page:

```bash
export PLURAL_API_KEY=...
plural run --task ticket-1 --model openai/gpt-5.6-luna
plural run --benchmark support-triage --agent careful
plural run --benchmark support-triage --agent concise
```

`--model` without `--harness` uses `native`, the same loop `careful` and `concise` use.
`plural model list` shows the models you can run; `--all` shows the whole catalog.

## Read the results

Every run is saved as a new Job under `.plural/jobs/<job-id>/`, with its inputs pinned
by content hash. Three commands go from the overview down to one attempt:

```bash
plural job list
plural job show <job-id>
plural trial show <trial-id>
```

`job show` lists each Trial with its Task, status, and score. `trial show` prints the
score, how the episode stopped, the grader's evidence, and where the files are kept:

```text
Trial trl_82a03f030d4baa8b0919c5dc (local) succeeded
  Job:            job_2b7228c86c568fa5284de827
  Task:           ticket-2
  Score:          1.0
  Stopped:        environment_terminated
  Artifacts:      .../.plural/jobs/job_2b72.../trials/trl_82a0.../executions/0/artifacts
  Logs:           .../.plural/jobs/job_2b72.../trials/trl_82a0.../executions/0/logs
  Verifier correct-category: succeeded score=1.0
    - status=resolved
    - category=technical
    - correct=True
```

Ticket 2 was the app crash, and the grader confirms it went to `technical`.

A Trial that succeeded can still score 0. That means the Agent chose the wrong team or
closed the ticket without a reply, not that the run crashed. When a score surprises
you, read what the Agent actually did before you change the model or its instructions.

:::details What is in the Artifacts folder
- `trajectory.json`: the Agent's turns as chat messages, with what each action returned.
- `atif-trajectory.json`: the same turns in ATIF, with each call's tokens and cost.
- `steps.jsonl` and `states.jsonl`: each step as the App host observed it, and each
  App's State after it.
- `state.json`: the final State, including the `expected` category the Agent never saw.
- `result.json`: the Agent's final response.

An evaluation Job writes no `rewards.jsonl`. The Verifiers' scores and evidence are in
the Trial's own `result.json`, and `Logs` holds the run's and the Verifiers' standard
output and error. See [Trials and trajectories](../running/trials.md) for the full record.
:::

## Rerun exactly

Because every Job pins its inputs, you can repeat one exactly, even after editing your
files:

```bash
plural job rerun <job-id>
plural trial rerun <trial-id>
```

A rerun uses the pinned inputs, not your current files, and creates a new Job linked to
the original (`job show` prints `Rerun of job <job-id>`). `trial rerun` runs one Trial
again as a one-Trial Job. To use your latest edits, run `plural run` again.

## Adapt it

Add a fourth ticket in four steps.

**1. Add the ticket to the desk.** Add a `ticket-4` entry to `TICKETS` in
`environments/support-queue/environment.py`, with the same fields as the other three.

**2. Create the Task.** This writes `tasks/ticket-4/` with a starter `task.yaml` and
`instruction.md`:

```bash
plural task init ticket-4 --environment support-queue --verifier correct-category
```

In `task.yaml`, replace `initial_state: {}` with `initial_state: {ticket_id: ticket-4}`.

**3. Write the instructions.** Replace the `PLURAL-TODO` comment in `instruction.md`;
the text from `tasks/ticket-1/instruction.md` works for any ticket.

**4. Add it to the exam and run.**

```bash
plural benchmark add ticket-4 --benchmark support-triage
plural benchmark validate support-triage
plural run --benchmark support-triage --agent scripted
```

You should now see four Trials. `validate` does not run the Environment, so a missing
`initial_state.ticket_id` or `TICKETS` entry shows up only as a failed Trial. For many
tickets at once, list them as cases and write them with
[`plural task cases`](../project/tasks.md#write-many-tasks-from-a-list-of-cases).

To judge how *good* the reply is, not only whether there is one, add an
[AgentVerifier](../project/verifiers.md#agentverifier) with a rubric, or a
[HumanVerifier](../project/verifiers.md#humanverifier). A Trial with a HumanVerifier
waits as `awaiting_review` until a person scores it:

```bash
plural trial review list
plural trial review submit <trial-id> --verifier <name> --score <value>
```

See [Reviews](../running/reviews.md) for how the human score is combined.

### Build it from empty templates

You can also build the same project yourself, one template per piece. This works
offline:

```bash
plural init support-queue
cd support-queue
plural env init support-queue --python --bare
plural verifier init correct-category
plural task init ticket-1 --environment support-queue --verifier correct-category
plural benchmark init support-triage
plural benchmark add ticket-1 --benchmark support-triage
plural agent init careful --model openai/gpt-5.6-luna
```

`plural init` writes `project.yaml`, `plural.lock`, `pyproject.toml`, and a
`.gitignore` that leaves out `.plural/`, where Plural keeps your runs. Each later `init`
writes one folder and marks every place to fill in with `PLURAL-TODO`; the finished
files above show one way to fill each in. `plural benchmark validate` lists every
`PLURAL-TODO` left. They don't stop a local run, but `push` and `--record` refuse them.

## Push it and record runs

So far every run was recorded only on your machine. Pushing copies the project to a
private hosted project, so your team can see it and every recorded run in the web app
under **Jobs**. This needs a Plural account:

```bash
plural auth login
plural init support-queue --push
plural benchmark push support-triage --with-deps
plural agent push scripted --with-deps
plural run --benchmark support-triage --agent scripted --record
```

1. `plural auth login` signs you in with your browser and stores a 30-day API key in
   your OS keyring or user config directory, never in the project.
2. `plural init support-queue --push` registers the existing project as it is, without
   changing any local file: it creates a private hosted project, stores the connection
   in `.plural/project.json`, and selects it as your scope. If the name is taken by
   your own hosted project, add `--connect`.
3. `--with-deps` pushes the Benchmark's Tasks, Verifier, and Environment, and the
   Agent's Harness, along with them.
4. `run --record` runs the Benchmark on your machine, as before, and records the Job in
   the hosted project as each Trial runs.

The Job still runs from your machine; with `--detach` it runs from a cloud sandbox
instead (see [Long runs](../running/jobs.md#long-runs-detach-interrupt-and-resume)).
Pushing never makes anything public: listing on the Hub or publishing a Benchmark is a
separate, explicit step.

:::details How pushing behaves
- A push validates first and uploads nothing unless the whole push can succeed.
- Pushing unchanged content reuses the existing revision. Each changed resource becomes
  its next numbered revision, and earlier results keep pointing at the revisions they
  ran. Commit `plural.lock`; Plural updates it when you push.
- Push refuses files that look like credentials, such as `.env` or `id_rsa`, and
  manifest paths that point outside the resource directory.
- `plural run --record` first pushes any input the hosted project lacks. If someone
  else changed that resource in the hosted project since your checkout last synced, it
  stops rather than write over their work.
:::

## Where to go next

- [Bring your own agent](../guides/connect-external-agent.md) runs an agent you already
  have against the same kind of Benchmark.
- [Core concepts](../getting-started/concepts.md) explains every word used above.
- [Jobs](../running/jobs.md) covers attempts, concurrency, and running from Python.
- The [CLI guide](../cli/evaluation.md) covers each command in detail.
