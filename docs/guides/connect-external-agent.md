---
route: /docs/guides/connect-external-agent
title: Connect an External Agent
order: 23
description: Benchmark an agent you built with any framework and run yourself. Serve it to Plural, write Tasks with answer keys in an Environment with no Apps, and run a Benchmark against it.
audience: all
nav: true
nav_group: Start
outcome: An agent running as your own service is scored on a Benchmark of your Tasks, with what Plural observed and what the agent reported side by side on each Trial.
---
# Connect an External Agent

This guide benchmarks an agent you already run, built with any framework, without
moving it: the agent stays a web service, Plural sends it one signed request per episode, and Verifiers score its
answers against answer keys it never sees.

The example is `support-bot`, which reads a ticket and replies with the team that
should handle it, the same triage as [Your first project](../tutorials/support-queue.md).
Its Environment has no Apps, so each Task is scored on the answer alone. The finished
project is
[`examples/bring-your-own-agent`](https://github.com/lastlabs-ai/plural/tree/main/examples/bring-your-own-agent),
with a keyword stand-in for your agent in `service/`. For agents that act on real
systems, see
[External Agents](../project/external-agents.md#a-worked-example-counting-doors-on-a-drawing).

There are two sides, often owned by different people: the agent's service, and the
project that holds the Tasks, answer keys, Verifier, and Benchmark.

## 1. Serve the agent

On the agent's side, install the package and generate its config:

```bash
pip install "plural[external]"
plural agent init support-bot --config --model support-bot/v1 \
  --external http://localhost:8765/plural
```

`plural-agent.yaml` holds the agent's name, version, model label, URL, and tracing
settings; with `production: false` under `tracing`, the service needs no Plural API
key. See [Trace an External Agent](../project/external-tracing.md).

Wrap the agent in the episode endpoint. Whatever `work` returns is its answer:

```python
# service.py
from plural.external import serve
from plural.external.langchain import PluralCallbackHandler

from support_bot import graph


def work(episode, run):
    state = graph.invoke(
        {"messages": [("user", episode.task.instructions)]},
        config={"callbacks": [PluralCallbackHandler()]},
    )
    return state["messages"][-1].content


app = serve.app(work)
```

The callback handler records the agent's own trace; use the
[adapter for your framework](../project/external-tracing.md#3-trace-the-agent), or
none. Make a signing key and start the service with it; the endpoint refuses any
request not signed with this key:

```bash
plural agent key
export PLURAL_SIGNING_KEY=whsec_...
uvicorn service:app --port 8765
```

## 2. Add the Agent to the project

On the project's side, create the Agent from the service's URL, with the same key:

```bash
plural agent init support-bot --external http://localhost:8765/plural
export SUPPORT_BOT_SIGNING_KEY=whsec_...
plural agent test support-bot
```

```text
✓ support-bot answered the signed ping with 200 in 0.03s over plain http.
```

`agent.yaml` names the secret holding the key, never the key; `plural secret set
SUPPORT_BOT_SIGNING_KEY` keeps it out of your shell. Bump
`external.version` with each release of the service. If the owner already
[registered the agent](../project/external-tracing.md#2-register-the-agent) in a hosted
project, run `plural agent pull support-bot` instead.

## 3. Make an Environment with no Apps

The Environment needs only a Runtime and limits. `environments/answers/environment.yaml`:

```yaml
name: answers
description: The agent replies with its answer. There are no Apps to act on.
readme: README.md
runtime:
  provider: local
limits:
  max_seconds: 120
```

Write a `README.md` saying what the agent is asked to do, and check both with
`plural env validate answers`.

## 4. Score the answer

A Verifier compares the agent's answer, `episode.answer`, with the Task's answer key,
`episode.expected`:

```bash
plural verifier init right-team --type code
```

Rename the starter check in `verifiers/right-team/verifier.yaml` to `right_team`, then:

```python
# verifiers/right-team/verify.py
from plural import Episode, VerifierOutput


def check(episode: Episode) -> VerifierOutput:
    answer = str(episode.answer or "").strip().lower()
    return VerifierOutput(
        checks={"right_team": answer == episode.expected},
        evidence=[f"answered {answer!r}, expected {episode.expected!r}"],
    )
```

For answers that can be right in more than one way, use a
[judge Verifier](../project/verifiers.md#what-a-judge-sees) whose check sets
`uses_expected: true`, so that check is shown the answer key as the reference.

## 5. Write the Tasks

```bash
plural task init duplicate-charge --environment answers --verifier right-team
```

Put the question in `tasks/duplicate-charge/instruction.md`:

```text
A customer was charged twice for invoice INV-102. Reply with the team that should
handle it: billing, shipping, or support.
```

Add the answer key to `tasks/duplicate-charge/task.yaml`:

```yaml
expected: billing
```

`expected` is never sent to the agent. `info` and `metadata` are, so a Job with an
External Agent refuses a Task whose `info` has a key such as `expected` or `score`.

Write the other two as copies of `duplicate-charge`, one line of `cases.jsonl` each:

```json
{"name": "lost-parcel", "instructions": "A customer says their parcel never arrived. Reply with the team that should handle it: billing, shipping, or support.", "expected": "shipping"}
{"name": "password-reset", "instructions": "A customer can't sign in after resetting their password. Reply with the team that should handle it: billing, shipping, or support.", "expected": "support"}
```

```bash
plural task cases duplicate-charge cases.jsonl
```

## 6. Make a Benchmark

```bash
plural benchmark init triage
plural benchmark add duplicate-charge lost-parcel password-reset --benchmark triage
```

Fill in its purpose and scoring in `benchmark.yaml`; see
[Benchmarks](../project/benchmarks.md).

## 7. Run it

```bash
plural run --benchmark triage --agent support-bot
```

`plural trial show` gives each Trial's evidence, such as
`answered 'billing', expected 'support'`. With `--record`, each Trial page in the
hosted project shows **Observed by Plural** beside the **Agent's own trace**, and where
they disagree. The Job serves episodes on `127.0.0.1`; for a service on another
machine, see [Run it](../project/external-agents.md#run-it).

## Troubleshooting

| Message | What to do |
| --- | --- |
| `Could not reach the external Agent` | Start the service at `external.url`, reachable from the Job. |
| `refused the episode with HTTP 401` | The two sides have different signing keys. |
| `The Task's info has 'expected'` | Move the answer from `info` to the Task's `expected`. |
| `did not finish within max_seconds` | Raise `limits.max_seconds`, or make `work` return sooner. |
| A score of 0 with `answered ''` | `work` returned nothing. Return the answer, or call `run.finish(answer)`. |

## Next

For long episodes, follow [Vending machine for a year](../tutorials/vending-sim.md);
for several Agents in one episode, [Negotiation](../tutorials/negotiation.md).
