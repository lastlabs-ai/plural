---
route: /docs/guides/connect-external-agent
title: Bring your own agent
order: 23
description: Score an agent that runs as your own service on a Benchmark of your Tasks, and read how reliably it answers each category.
audience: all
nav: true
nav_group: Start
outcome: Your agent, still running as your own service, is scored on a Benchmark of your Tasks, and plural job report shows pass^k for each category of Task.
---
# Bring your own agent

Use this page to score an agent that you already run as a web service. The agent can
use any framework, and it stays where it is. For each episode, Plural sends the agent
one signed request. A Verifier then compares the agent's answer with an answer key
that the agent never sees.

The example agent is `support-bot`. It reads a support ticket and replies with the team
that handles it. The finished project is
[`examples/bring-your-own-agent`](https://github.com/lastlabs-ai/plural/tree/main/examples/bring-your-own-agent).

There are two sides. The agent's side is your service. The project's side holds the
Tasks, the answer keys, the Verifier, and the Benchmark.

## 1. Install Plural and create a project

```bash
pip install "plural[external]" uvicorn
plural init triage-project
```

## 2. Serve the agent

Do this step in a separate folder, on the agent's side. Write the agent's config:

```bash
plural agent init support-bot --config --external http://localhost:8765/plural
```

Wrap the agent in the episode endpoint. Whatever `work` returns is the answer. This
stand-in routes by keyword. Replace the body of `work` with a call to your agent:

```python
# service.py
from plural.external import serve


def work(episode, run):
    ticket = episode.task.instructions.lower()
    if "charged" in ticket:
        return "billing"
    if "parcel" in ticket:
        return "shipping"
    return "support"


app = serve.app(work)
```

Make a signing key, and start the service with it. The service refuses any request
that is not signed with this key.

```bash
plural agent key
export PLURAL_SIGNING_KEY=whsec_...
uvicorn service:app --port 8765
```

## 3. Add the Agent to the project

Do the remaining steps in `triage-project`. Create the Agent from the service's URL,
and give it the same key:

```bash
plural agent init support-bot --external http://localhost:8765/plural
export SUPPORT_BOT_SIGNING_KEY=whsec_...
plural agent test support-bot
```

```text
✓ support-bot answered the signed ping with 200 in 0.03s over plain http.
```

## 4. Make an Environment and a Verifier

The agent only answers, so its Environment has no Apps:

```bash
plural env init answers --no-apps
plural verifier init right-team --type code
```

Replace `verifiers/right-team/verifier.yaml` with one check:

```yaml
name: right-team
type: code
run: verify.py
checks:
  - name: right_team
    pass_fail: true
    gate: true
    description: The agent named the team in the answer key.
```

Replace `verifiers/right-team/verify.py`. It reads the answer as `episode.answer` and
the answer key as `episode.expected`:

```python
from plural import Episode, VerifierOutput


def check(episode: Episode) -> VerifierOutput:
    answer = str(episode.answer or "").strip().lower()
    return VerifierOutput(
        checks={"right_team": answer == episode.expected},
        evidence=[f"answered {answer!r}, expected {episode.expected!r}"],
    )
```

## 5. Write the Tasks

```bash
plural task init duplicate-charge --environment answers --verifier right-team
```

Write the ticket in `tasks/duplicate-charge/instruction.md`:

```text
A customer was charged twice for invoice INV-102. Reply with the team that should
handle it: billing, shipping, or support.
```

In `tasks/duplicate-charge/task.yaml`, set the answer key:

```yaml
expected: billing
```

Plural never sends `expected` to the agent. Add two more Tasks as copies of this one.
Put one Task on each line of `cases.jsonl`:

```json
{"name": "lost-parcel", "instructions": "A customer says their parcel never arrived. Reply with the team that should handle it: billing, shipping, or support.", "expected": "shipping"}
{"name": "password-reset", "instructions": "A customer can't sign in after resetting their password. Reply with the team that should handle it: billing, shipping, or support.", "expected": "support"}
```

```bash
plural task cases duplicate-charge cases.jsonl
```

## 6. Make a Benchmark with categories

```bash
plural benchmark init triage
plural benchmark add duplicate-charge lost-parcel password-reset --benchmark triage
```

In `benchmarks/triage/benchmark.yaml`, fill in `description`, `purpose`, and
`scoring.description`. Then group the Tasks into categories:

```yaml
categories:
  - id: billing
    name: Billing
    tasks: [duplicate-charge]
  - id: accounts
    name: Accounts and orders
    tasks: [lost-parcel, password-reset]
```

Replace the `PLURAL-TODO` in `benchmarks/triage/README.md`. Then check the Benchmark
with `plural benchmark validate triage`.

## 7. Run it and read the report

Run each Task three times:

```bash
plural run --benchmark triage --agent support-bot --attempts 3
plural job report JOB_ID
```

```text
- pass^3: 100% (3 of 3 Tasks)
- pass^3 by category:
  - Billing: 100% (1 of 1 Task)
  - Accounts and orders: 100% (2 of 2 Tasks)
```

pass^3 is the share of Tasks where all three attempts reached the success threshold.
It shows which kinds of Task the agent handles reliably. The report also lists every
number with the Trials it came from. `plural trial show TRIAL_ID` gives one Trial's
evidence, such as `answered 'billing', expected 'support'`.

The run is Not verified yet. Step 8 shows how to make it Verified.

## 8. Optional: make it Verified

An External Agent's run is Verified when its model calls go through Plural's gateway.
The agent already runs as its own service, so the answer key, the State and the
Verifier never leave Plural's side.

Sign in, and register the project with pluralintel.com. Then each run is recorded:

```bash
plural auth login
plural init triage-project --push
```

In a recorded run, each episode carries the gateway's URL and a key for that Trial
alone, as `episode.gateway`. Call your model through it:

```python
# service.py
from openai import OpenAI
from plural.external import serve


def work(episode, run):
    gateway = episode.gateway
    client = OpenAI(base_url=gateway.url, api_key=gateway.key)
    reply = client.chat.completions.create(
        model="openai/gpt-5.6-luna",
        messages=[{"role": "user", "content": episode.task.instructions}],
    )
    return reply.choices[0].message.content.strip().lower()


app = serve.app(work)
```

Restart the service, and run the Benchmark again. When pluralintel.com has checked the
run, `plural job show JOB_ID` shows Verified. If the agent calls its provider
directly, the run shows "Not verified: model calls went directly to your provider
(route them through Plural's gateway to verify)".

## Troubleshooting

| Message | What to do |
| --- | --- |
| `Could not reach the external Agent` | Start the service at `external.url`. |
| `refused the episode with HTTP 401` | Give both sides the same signing key. |
| `The Task's info has 'expected'` | Move the answer from `info` to `expected`. |
| `did not finish within max_seconds` | Raise `limits.max_seconds`, or make `work` return sooner. |
| A score of 0 with `answered ''` | Return the answer from `work`. |

## Where to go next

- [Start from traces](../start/from-traces.md): turn your agent's real conversations
  into Tasks.
- [Hold Tasks out](../project/benchmarks.md#hold-tasks-out): keep Tasks back to
  confirm a fix.
- [Find out why an Agent fails](../running/inspector.md): inspect the failed Trials.
- [External Agents](../project/external-agents.md) and
  [Trace an External Agent](../project/external-tracing.md): agents that act on Apps,
  services on another machine, and the agent's own trace.
