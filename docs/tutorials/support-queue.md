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

In this tutorial you run a small, finished Plural project: a pretend support desk with
three open tickets. An AI reads each ticket, sends it to the right team (billing,
technical, or account), writes a reply, and closes it, and a grader checks the team.
You will run it offline and with a model, read and rerun the results, add a ticket,
and push the project.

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

Commands find the project by looking upward from the folder you are in.

## What is in the project

In the words of [Core concepts](../getting-started/concepts.md):

- **The world** (Environment): `support-queue`, the help desk and its rules.
- **Three assignments** (Tasks): `ticket-1`, `ticket-2`, and `ticket-3`, one ticket each.
- **The grader** (Verifier): `correct-category`, which checks the team and the reply.
- **The exam** (Benchmark): `support-triage`, the three tickets together.
- **Three contestants** (Agents): `careful` and `concise` use a real model with different
  instructions; `scripted` follows keyword rules and never calls a model.
- **One way of playing** (Harness): `scripted-triage`, the keyword rules `scripted` uses.

Each piece is a folder named after it, such as `tasks/ticket-1/`, and the pieces refer
to one another by those names. `project.yaml` names the project, and `plural.lock`
records hosted revisions; commit it. To list every piece Plural found:

```bash
plural project show support-queue
```

It reports `Hosted: not registered` until you push the project.

### The Environment

The Environment has one [App](../concepts/apps.md), `SupportQueue`, which knows each
ticket, including the right answer, and offers four actions: `inspect_ticket`,
`categorize`, `draft_response`, and `resolve`. `environment.yaml` names the App class
(`python: environment.py:SupportQueue`), the policy file placed in the world, and the
limits: 6 turns and 120 seconds. Its `local` runtime is a trusted subprocess on your
machine, not a sandbox; use `docker` for code you do not trust (see
[Runtimes](../project/runtimes.md)).

In `environment.py`, **State** holds the private truth, including the `expected`
category, and each action returns only what the AI may see:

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
`@action` method's docstring is the description the AI reads, and the episode ends when
`terminated()` sees the ticket resolved.

### The Tasks

Each Task opens one ticket by setting `ticket_id`, the State field marked with
`initial()`. `tasks/ticket-1/task.yaml`:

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

The model sees `instruction.md` and what its actions return, and nothing else.

### The Verifier

`verifier.yaml` declares two pass/fail checks, both gates, and `verify.py` grades them
from the final State, not from the AI's own claim, reading the private `expected`
category:

```yaml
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

Plural scores the attempt as the mean of the two checks, and it passes only when both
do. The file also returns human-readable `feedback`. `verifier.yaml` names a second
function, `reward`, which only a [training Job](../running/training.md) runs; the
evaluation runs here never call it.

### The Benchmark and Agents

`benchmarks/support-triage/benchmark.yaml` lists the Tasks and says how results are
ranked:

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

`careful` and `concise` are the same model (`openai/gpt-5.6-luna`) with different
`instructions`, on `native`, Plural's built-in loop. `scripted` runs the
`scripted-triage` Harness; its `model` is recorded but never called, and `auth: none`
says it needs no credential:

```yaml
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

`validate` also confirms that a do-nothing agent fails; its warnings about a missing
reference solution and the `local` runtime are expected here. The dry run shows the
plan and each input's content hash. Now run it:

```bash
plural run --benchmark support-triage --agent scripted
```

```text
Running benchmark/support-triage with scripted (openai/gpt-5.6-luna) locally: 3 Trials, 3 at a time (auto: every Trial at once).
  [1/3] trl_82a03f030d4baa8b0919c5dc  ticket-2  succeeded  score=1.000  | 1 succeeded, 0 failed, mean 1.000
  ...
Job job_2b7228c86c568fa5284de827 succeeded.
  scripted: score 1.00 (95% 1.00 to 1.00), success rate 100%, over 3 Tasks; isolation 3 none; model calls 3 reported; record 3 unattested
```

Your ids will differ. The run is one **Job**, and each attempt at one ticket is a
**Trial**. The summary gives the score with its 95% interval, the success rate, and
whether the Trials are [Verified](../project/runtimes.md#verified). Add `--attempts 3` to
run each Task three times and see how steady the scores are.

## Run it with a model

These runs call a model through the Plural gateway and can incur charges. Sign in with
`plural auth login`, or export a key from the web app's Keys page:

```bash
export PLURAL_API_KEY=...
plural run --task ticket-1 --model openai/gpt-5.6-luna
plural run --benchmark support-triage --agent careful
plural run --benchmark support-triage --agent concise
```

`--model` without `--harness` uses `native`. `plural model list` shows the models you
can run; `--all` shows the whole catalog.

## Read the results

Every run is a new Job under `.plural/jobs/<job-id>/`, with its inputs pinned by
content hash. Go from the overview down to one attempt:

```bash
plural job list
plural job show <job-id>
plural trial show <trial-id>
```

`job show` lists each Trial with its Task, status, and score. `trial show` prints the
score, how the episode stopped, the grader's evidence, and where the files are:

```text
Trial trl_82a03f030d4baa8b0919c5dc (local) succeeded
  Task:           ticket-2
  Score:          1.0
  Stopped:        environment_terminated
  Artifacts:      .../.plural/jobs/job_2b72.../trials/trl_82a0.../executions/0/artifacts
  Verifier correct-category: succeeded score=1.0
    - status=resolved
    - category=technical
    - correct=True
```

A Trial that succeeded can still score 0: the Agent chose the wrong team or closed the
ticket without a reply. When a score surprises you, read what the Agent did before you
change the model or its instructions. The Artifacts folder holds the Agent's turns
(`episode.jsonl`; `plural trial export TRIAL_ID --format chat` reads them as a
conversation), each step and State as the App host observed them (`steps.jsonl`,
`states.jsonl`), and the final State (`state.json`), including the `expected` category
the Agent never saw; see [Trials and trajectories](../running/trials.md).

## Rerun exactly

Because every Job pins its inputs, you can repeat one exactly, even after editing your
files:

```bash
plural job rerun <job-id>
plural trial rerun <trial-id>
```

A rerun creates a new Job linked to the original (`job show` prints
`Rerun of job <job-id>`); `trial rerun` makes a one-Trial Job. To use your latest
edits, run `plural run` again.

## Adapt it

Add a fourth ticket:

1. Add a `ticket-4` entry to `TICKETS` in `environments/support-queue/environment.py`,
   with the same fields as the other three.
2. Create the Task, then in its `task.yaml` replace `initial_state: {}` with
   `initial_state: {ticket_id: ticket-4}`, and replace the `PLURAL-TODO` comment in
   `instruction.md` (the text from `ticket-1` works for any ticket):

   ```bash
   plural task init ticket-4 --environment support-queue --verifier correct-category
   ```

3. Add it to the Benchmark and run:

   ```bash
   plural benchmark add ticket-4 --benchmark support-triage
   plural benchmark validate support-triage
   plural run --benchmark support-triage --agent scripted
   ```

You should see four Trials. `validate` does not run the Environment, so a missing
`ticket_id` or `TICKETS` entry shows up only as a failed Trial. For many tickets, write
them from a list with
[`plural task cases`](../project/tasks.md#write-many-tasks-from-a-list-of-cases).

To judge how *good* the reply is, add a
[judge Verifier](../project/verifiers.md#judge) or a
[human Verifier](../project/verifiers.md#human). A Trial with a human Verifier
waits as `awaiting_review` until a person grades its checks:

```bash
plural trial review list
plural trial review submit <trial-id> --verifier <name> --check <check>=<value>
```

See [Reviews](../running/reviews.md) for how the reviewed checks join the score.

### Build it from empty templates

You can also build the same project yourself, offline, one template per piece:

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

Each `init` after the first writes one folder and marks every place to fill in with
`PLURAL-TODO`, which `plural benchmark validate` lists. They don't stop a local run,
but `push` and `--record` refuse them.

## Push it and record runs

So far every run was recorded only on your machine. Pushing copies the project to a
private hosted project, so your team can see it and every recorded run under **Jobs**
in the web app. This needs a Plural account:

```bash
plural auth login
plural init support-queue --push
plural benchmark push support-triage --with-deps
plural agent push scripted --with-deps
plural run --benchmark support-triage --agent scripted --record
```

`plural auth login` signs you in with your browser and stores a 30-day API key outside
the project. `init --push` registers the existing project without changing any local
file and stores the connection in `.plural/project.json`; if the name is taken by your
own hosted project, add `--connect`. `--with-deps` pushes the Benchmark's Tasks,
Verifier, and Environment, and the Agent's Harness. `run --record` still runs on your
machine and records the Job as each Trial runs; with `--detach` it runs from a cloud
sandbox instead (see [Long runs](../running/jobs.md#long-runs-detach-interrupt-and-resume)).
Nothing becomes public until you list it on the Hub.

:::details How pushing behaves
- A push validates first and uploads nothing unless the whole push can succeed.
- Unchanged content reuses the existing revision. Each changed resource becomes its next
  numbered revision, and earlier results keep pointing at the revisions they ran.
  Plural updates `plural.lock` when you push.
- Push refuses files that look like credentials, such as `.env` or `id_rsa`, and
  manifest paths that point outside the resource directory.
- `plural run --record` first pushes any input the hosted project lacks. If someone
  else changed that resource since your checkout last synced, it stops rather than
  write over their work.
:::

## Next

Your Agents so far run inside Plural. If you already have an agent running as its own
service, [Bring your own agent](../guides/connect-external-agent.md) scores it on the
same kind of Benchmark. [Jobs](../running/jobs.md) covers attempts, concurrency, and
running from Python, and the [CLI guide](../cli/evaluation.md) every command.
