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
<!-- examples: first-project -->

# Your first project

In this tutorial, you run a small, finished Plural project: a pretend support desk with
three open tickets. An AI reads each ticket and sends it to the right team: billing,
technical, or account. Then it writes a reply and closes the ticket. A Verifier checks
the team and the reply.

You run the project offline and then with a model. You read and rerun the results, add
a ticket, and push the project.

## Before you start

You need Plural installed. See the [Quickstart](../getting-started.md). You need no
account or key until [Run it with a model](#run-it-with-a-model). Nothing contacts a
real support system.

[Download the project](../assets/first-project.zip) and unzip it. Or copy
[`examples/first-project`](https://github.com/lastlabs-ai/plural/tree/main/examples/first-project)
from the Plural repository:

```bash
unzip first-project.zip
cd first-project
```

Commands find the project by looking upward from the folder you are in.

## What is in the project

In the words of [Core concepts](../getting-started/concepts.md), the project has these
parts:

- **The world** (Environment): `support-queue`, the help desk and its rules.
- **Three assignments** (Tasks): `ticket-1`, `ticket-2`, and `ticket-3`, one ticket each.
- **The grading rules** (Verifier): `correct-category`, which checks the team and the
  reply.
- **The exam** (Benchmark): `support-triage`, the three tickets together.
- **Three contestants** (Agents): `careful` and `concise` use a real model with
  different instructions. `scripted` follows keyword rules and never calls a model.
- **One way of playing** (Harness): `scripted-triage`, the keyword rules that
  `scripted` uses.

Each part is a folder with the part's name, such as `tasks/ticket-1/`. The parts refer
to one another by those names. `project.yaml` names the project. `plural.lock` records
hosted revisions, so commit it. To list every part that Plural found:

```bash
plural project show support-queue
```

It reports `Hosted: not registered` until you push the project.

### The Environment

The Environment has one [App](../concepts/apps.md), `SupportQueue`. The App knows each
ticket, including the right answer. It offers four actions: `inspect_ticket`,
`categorize`, `draft_response`, and `resolve`.

`environment.yaml` names the App class, `python: environment.py:SupportQueue`. It also
names the policy file in the world, and the limits: 6 turns and 120 seconds. Its
`local` Runtime is a trusted subprocess on your machine, not a sandbox. Use `docker`
for code that you don't trust. See [Runtimes](../project/runtimes.md).

In `environment.py`, **State** holds the private truth, including the `expected`
category. Each action returns only what the AI may see:

```python
from plural import App, State, action, initial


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

`reset` looks up the Task's ticket in `TICKETS` and fills in the rest of State. The
docstring of each `@action` method is the description that the AI reads. The episode
ends when `terminated()` sees that the ticket is resolved.

### The Tasks

Each Task opens one ticket. It sets `ticket_id`, the State field marked with
`initial()`. This is `tasks/ticket-1/task.yaml`:

```yaml
# tasks/ticket-1/task.yaml
name: ticket-1
version: 0.1.0
instructions: instruction.md
environment: support-queue
verifiers:
  - correct-category
initial_state:
  ticket_id: ticket-1
```

The model sees `instruction.md` and what its actions return, and nothing else.

### The Verifier

`verifier.yaml` declares two pass/fail checks, and both are gates:

```yaml
# part of verifiers/correct-category/verifier.yaml
type: code
run: verify.py
checks:
  - name: correct_category
    pass_fail: true
    gate: true
  - name: response_drafted
    pass_fail: true
    gate: true
```

`verify.py` grades both checks from the final State, not from the AI's own claim. It
reads the private `expected` category:

```python
from plural import Episode, VerifierOutput


def check(episode: Episode) -> VerifierOutput:
    """Whether the ticket was resolved with the expected category, and a reply drafted."""
    state = episode.state
    drafted = bool(str(state.get("draft_reply") or "").strip())
    correct = bool(state.get("done") and state.get("category") == state.get("expected"))
    return VerifierOutput(
        checks={"correct_category": correct, "response_drafted": drafted},
        evidence=[f"category={state.get('category')}", f"drafted={drafted}"],
    )
```

Plural scores the attempt as the mean of the two checks. The attempt passes only when
both checks pass. The real file also returns `feedback` for people to read.

`verifier.yaml` also names a second function, `reward`. Only a
[training Job](../running/training.md) runs it. The Jobs on this page never call it.

### The Benchmark and Agents

`benchmarks/support-triage/benchmark.yaml` lists the Tasks and says how to rank
results:

```yaml
# part of benchmarks/support-triage/benchmark.yaml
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

Each Agent's result is the share of tickets that it got right. An attempt that fails
because of the Agent counts as 0. An attempt lost to infrastructure is left out, and
reported separately.

`careful` and `concise` use the same model, `openai/gpt-5.6-luna`, with different
`instructions`. Both run on `native`, Plural's built-in loop.

`scripted` runs the `scripted-triage` Harness. Plural records its `model` but never
calls it. `auth: none` says that the Agent needs no credential:

```yaml
# agents/scripted/agent.yaml
name: scripted
version: 0.1.0
model: openai/gpt-5.6-luna
harness: scripted-triage
auth: none
```

## Run it offline

Start with `scripted`, which needs no account, to check the wiring. Validate the
Benchmark and everything it depends on, then preview the run:

```bash
plural benchmark validate support-triage
plural run --benchmark support-triage --agent scripted --dry-run
```

`validate` also confirms that an Agent that does nothing fails. It warns that the
`local` Runtime gives Trials no isolation. That's expected here.

The dry run shows the plan and the content hash of each input. Now run it:

```bash
plural run --benchmark support-triage --agent scripted
```

```text
Running benchmark/support-triage with agent/scripted (openai/gpt-5.6-luna) locally: 3 Trials, 3 at a time (auto: every Trial at once).
  [1/3] trl_23e77316365462b67aa16bf7  ticket-2  succeeded  score=1.000  | 1 succeeded, 0 failed, mean 1.000
  ...
Job job_7148633e89ef072cfabc59f2 succeeded.
  scripted: score 1.00 (95% 1.00 to 1.00), success rate 100%, over 3 Tasks; Not verified: ran on the local Runtime, under your own user account with no sandbox (use Docker to verify); ...
```

Your ids will differ. The run is one **Job**, and each attempt at one ticket is a
**Trial**. The summary gives the score with its 95% interval, and the success rate.

It also says whether the Trials are [Verified](../project/runtimes.md#verified). These
aren't, and each reason says what to change. Add `--attempts 3` to run each Task three
times, and see how steady the scores are.

## Run it with a model

These runs call a model through the Plural gateway, and they can cost money. Sign in
with `plural auth login`. Or export a key from the Keys page of the web app:

```bash
export PLURAL_API_KEY=...
plural run --task ticket-1 --model openai/gpt-5.6-luna
plural run --benchmark support-triage --agent careful
plural run --benchmark support-triage --agent concise
```

`--model` without `--harness` uses `native`. `plural model list` shows the models that
you can run, and `--all` shows the whole catalog.

## Read the results

Every run is a new Job under `.plural/jobs/<job-id>/`, with its inputs pinned by
content hash. Go from the overview down to one attempt:

```bash
plural job list
plural job show <job-id>
plural trial show <trial-id>
```

`job show` lists each Trial with its Task, status, and score. `trial show` prints the
score, how the episode stopped, the Verifier's evidence, and where the files are:

```text
Trial trl_1192d872a783e96b16469564 (local) succeeded
  Task:           ticket-3
  Score:          1.0
  Stopped:        environment_terminated
  Artifacts:      .../.plural/jobs/job_7148.../trials/trl_1192.../executions/0/artifacts
  Trust:          Not verified: ran on the local Runtime, under your own user account with no sandbox (use Docker to verify); ...
  Verifier correct-category: succeeded score=1.0
    - status=resolved
    - category=account
    - correct=True
    - drafted=True
```

A Trial that succeeded can still score 0. For example, the Agent chose the wrong team,
or closed the ticket without a reply. When a score surprises you, read what the Agent
did before you change the model or its instructions.

The Artifacts folder holds these files:

- `episode.jsonl`: the Agent's turns. `plural trial export TRIAL_ID --format chat`
  shows them as a conversation.
- `steps.jsonl` and `states.jsonl`: each step and State, as the App host observed them.
- `state.json`: the final State, including the `expected` category that the Agent
  never saw.

See [Trials and trajectories](../running/trials.md).

## Rerun exactly

Every Job pins its inputs, so you can repeat one exactly, even after you edit your
files:

```bash
plural job rerun <job-id>
plural trial rerun <trial-id>
```

A rerun creates a new Job that links to the original. `job show` prints
`Rerun of job <job-id>`. `trial rerun` makes a Job with one Trial. To use your latest
edits, run `plural run` again.

## Adapt it

Add a fourth ticket:

1. Add a `ticket-4` entry to `TICKETS` in
   `environments/support-queue/environment.py`, with the same fields as the others.
2. Create the Task:

   ```bash
   plural task init ticket-4 --environment support-queue --verifier correct-category
   ```

   In its `task.yaml`, replace `initial_state: {}` with
   `initial_state: {ticket_id: ticket-4}`. In `instruction.md`, replace the
   `PLURAL-TODO` comment. The text from `ticket-1` works for any ticket.
3. Add the Task to the Benchmark, and run it:

   ```bash
   plural benchmark add ticket-4 --benchmark support-triage
   plural benchmark validate support-triage
   plural run --benchmark support-triage --agent scripted
   ```

You should see four Trials. `validate` doesn't run the Environment. So a missing
`ticket_id` or `TICKETS` entry shows up only as a failed Trial. To write many tickets
from a list, see
[`plural task cases`](../project/tasks.md#write-many-tasks-from-a-list-of-cases).

To judge how *good* the reply is, add a
[judge Verifier](../project/verifiers.md#judge) or a
[human Verifier](../project/verifiers.md#human). A Trial with a human Verifier waits as
`awaiting_review` until a person grades its checks:

```bash
plural trial review list
plural trial review submit <trial-id> --verifier <name> --check <check>=<value>
```

See [Reviews](../running/reviews.md) for how the reviewed checks join the score.

### Build it from empty templates

You can also build the same project yourself, offline, with one template for each part:

```bash
plural init support-queue
cd support-queue
plural env init support-queue --python --bare
plural verifier init correct-category --type code
plural task init ticket-1 --environment support-queue --verifier correct-category
plural benchmark init support-triage
plural benchmark add ticket-1 --benchmark support-triage
plural agent init careful --model openai/gpt-5.6-luna
```

Each `init` after the first writes one folder. It marks every place to fill in with
`PLURAL-TODO`, and `plural benchmark validate` lists them. They don't stop a local run.
But a push refuses them, and a run with them isn't recorded.

## Push it and record runs

So far, every run stayed on your machine. Connect the project to a private hosted
project to share it with your team. They see it, and every recorded run, under
**Jobs** in the web app. This needs a Plural account:

```bash
plural auth login
plural init support-queue --push
plural run --benchmark support-triage --agent scripted
```

`plural auth login` signs you in with your browser. It stores an API key for 30 days,
outside the project.

`init --push` registers the existing project and pushes every resource in it, without
changing any local file. It stores the connection in `.plural/project.json`. If your own hosted project already
has the name, add `--connect`.

In a connected project that you're signed in to, `plural run` records the Job as each
Trial runs. The Job still runs on your machine. `--no-record` keeps a run local. With
`--detach`, the Job runs from a cloud sandbox instead. See
[Long runs](../running/jobs.md#long-runs-detach-interrupt-and-resume). Nothing becomes
public until you list it on the Hub.

To push again after a change, run `plural push`: it pushes whatever changed, and
reuses the revision of anything that didn't. To push one Benchmark, use
`plural benchmark push support-triage --with-deps`, which also pushes its Tasks,
Verifier, and Environment.

:::details How pushing behaves
- A push validates first, and uploads nothing unless the whole push can succeed.
- Unchanged content reuses the existing revision. Each changed resource becomes its
  next numbered revision. Earlier results keep pointing at the revisions they ran.
  Plural updates `plural.lock` when you push.
- A push refuses files that look like credentials, such as `.env` or `id_rsa`. It also
  refuses manifest paths that point outside the resource folder.
- A recorded run first pushes any input that the hosted project lacks. Someone else
  may have changed that resource since your checkout last synced. Then the run stops,
  so that it doesn't write over their work.
:::

## Next

So far, your Agents ran inside Plural. Your agent may already run as its own service.
Then [Bring your own agent](../guides/connect-external-agent.md) scores it on the same
kind of Benchmark. [Jobs](../running/jobs.md) covers attempts, concurrency, and running
from Python. The [CLI guide](../cli/evaluation.md) covers every command.
