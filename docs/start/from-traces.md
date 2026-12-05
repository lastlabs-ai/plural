---
route: /docs/start/from-traces
title: Start from traces
order: 32
description: "Turn conversations your agent already had into an Environment, Tasks, and a Benchmark, then run models on the same Tasks to compare."
audience: all
nav: true
nav_group: Build
---

# Start from traces

**You start with** conversations an agent you already run has had.

**You end with** an Environment whose tools answer the way your real tools did, a Task
for each conversation, and a Benchmark you can run any model on.

Every tool call in your traces, with its result, goes into a recording that stands in
for your real tools. Each conversation becomes a Task, scored by a drafted judge. When
a model calls a tool, it gets the recorded result, so nothing real is called and the
same judge's scores compare across models.

## 1. Create a project and add your traces

```bash
plural init support
cd support
```

Each trace is one conversation in the OpenAI chat format most agent frameworks already
log. Save these two as `conversations.json`:

```json
[
  {
    "trace_id": "t-1",
    "messages": [
      {"role": "user", "content": "Where is order 42?"},
      {
        "role": "assistant",
        "content": null,
        "tool_calls": [
          {
            "id": "c1",
            "type": "function",
            "function": {"name": "lookup_order", "arguments": "{\"order_id\": \"42\"}"}
          }
        ]
      },
      {"role": "tool", "tool_call_id": "c1", "content": "Order 42 shipped on Monday."},
      {"role": "assistant", "content": "Your order shipped on Monday."}
    ]
  },
  {
    "trace_id": "t-2",
    "messages": [
      {"role": "user", "content": "Can I get a refund for order 7? It arrived broken."},
      {
        "role": "assistant",
        "content": null,
        "tool_calls": [
          {
            "id": "c1",
            "type": "function",
            "function": {"name": "lookup_order", "arguments": "{\"order_id\": \"7\"}"}
          }
        ]
      },
      {"role": "tool", "tool_call_id": "c1", "content": "Order 7 delivered Friday, $40."},
      {
        "role": "assistant",
        "content": null,
        "tool_calls": [
          {
            "id": "c2",
            "type": "function",
            "function": {
              "name": "issue_refund",
              "arguments": "{\"order_id\": \"7\", \"amount\": 40}"
            }
          }
        ]
      },
      {"role": "tool", "tool_call_id": "c2", "content": "Refund of $40 issued for order 7."},
      {
        "role": "assistant",
        "content": "I've refunded the full $40 for order 7. Sorry it arrived broken."
      }
    ]
  }
]
```

The first **user** message becomes the Task's instructions. Each **tool** message, matched
to its call by `tool_call_id`, is the answer Plural replays when another model makes the
same call. Only `messages` is required, and a conversation with no tool calls works too.
Plural reads a JSON array, a `.jsonl` file, or objects pretty-printed one after another.

:::details Every field Plural reads
| Field | Required | What it's for |
| --- | --- | --- |
| `messages` | Yes | The conversation, oldest first. `system` messages are kept but never become the instructions. |
| `trace_id` (or `id`) | No | Names the trace and its Task. Default: a name made from the conversation, so the same conversation always gets the same one. |
| `tools` | No | The tools your agent was offered, in OpenAI or Anthropic form. Other models get the same names, descriptions, and parameters, including tools your agent never called. |
| `model`, `metadata` | No | Kept with the trace. |

`content` may be a string or a list of parts, and `arguments` a JSON string or an
object. A called tool that no `tools` list defines gets parameters inferred from its
calls.
:::

:::details Your agent used several systems, or your traces are in another format
**Several systems.** Prefix each tool's name with its system and two underscores, as in
`orders__lookup_order` and `billing__issue_refund`. Plural drafts one replay App per
system. Tools without a prefix go to one App named `tools`.

**Plural Traces.** Pass Traces recorded with Plural's tracing SDK, or a `TraceDataset`,
in place of `conversations.json`.

**Anthropic's Messages format.** Convert it first: a `tool_use` block becomes an OpenAI
tool call (`id`, `name`, and `input` as JSON `arguments`), and a `tool_result` block
becomes a `tool` message with `tool_call_id` set to its `tool_use_id`. Anthropic tool
definitions can go in `tools` as they are.

**Anything else.** Write each conversation as the `messages` list your agent would have
sent an OpenAI-compatible model.
:::

## 2. Draft the Environment, Tasks, and a Benchmark

```bash
plural env app add support --traces conversations.json
```

```text
Created Environment support:
  environments/support/apps/tools/recordings.jsonl
  environments/support/environment.yaml
  verifiers/support-judge/verifier.yaml
  tasks/support-t-1/instruction.md
  tasks/support-t-2/instruction.md
  benchmarks/support/benchmark.yaml
  ...

App tools (replay, replayed) offers:
  lookup_order
  issue_refund
```

**What just happened.** Plural wrote an Environment with one **replay App**, `tools`,
whose actions are the tools the traces called; one Task per trace; a model-judge
Verifier; and a Benchmark holding every Task, all as ordinary project files. At most 50
traces become Tasks (`--max-tasks`), picked so every tool is exercised where possible,
but every trace's calls go into the recording.

:::details What the recording answers when a model does something new
- Same tool, same arguments as a recorded call: the recorded result.
- Same tool, different arguments: the result of the closest recorded call, with the
  step marked `off_recording`.
- A tool with no recorded calls: the model is told so, and the step is marked
  `off_recording`.

Many `off_recording` steps mean the comparison is approximate there. Add
`fallback: error` under `replay:` in `environment.yaml` to refuse any call without an
exact recording. To test behavior your agent never showed, connect the real system, as
in [Start from a system](from-a-system.md).
:::

## 3. Review the drafts

Make sure each `tasks/*/instruction.md` says what the user actually wanted. Sharpen the judge's `criteria` in
`verifiers/support-judge/verifier.yaml` until they describe your policy, such as
"refunds over $50 need a manager". Then check the draft:

```bash
plural benchmark validate support
```

## 4. Run models and compare

```bash
plural run --benchmark support --model openai/gpt-5.6-luna
```

```text
  [1/2] trl_444c014d7bfe1dfe3399aa6e  support-t-1  succeeded  score=1.000  | 1 succeeded, 0 failed, mean 1.000
  [2/2] trl_fecbf00bd3679d2eebad499d  support-t-2  succeeded  score=1.000  | 2 succeeded, 0 failed, mean 1.000
Job job_3a3b71e85e95e020a05801b5 succeeded.
  gpt-5.6-luna: mean score 1.000 over 2 Trials, 2 succeeded, coverage 100%
```

Run as many models as you like. `plural job show <job-id>` lists each Trial's score,
and `plural trial show <trial-id>` shows the judge's evidence. If your own agent's model
is served behind an OpenAI-compatible API, run it on the same Tasks as an Agent with
its own `endpoint`; see [Use your own endpoint](../project/agents.md#use-your-own-endpoint).

## 5. Bring newer traces

When your agent changes, such as gaining a tool, run the same command with new traces:

```bash
plural env app add support --traces newer.json
```

```text
Updated Environment support:
  App tools: 1 new action: reship_order; 1 new recorded call.
  Drafted 1 new Task and added it to Benchmark support.
```

Traces already imported, by `trace_id`, are skipped. New calls and tools join the
recording, a new system prefix becomes a new replay App, and an App you replaced with a
real connection is left alone. Your edited Tasks and judge are kept.

## Where you are now

You have a Benchmark, `support`, that you can rerun on any model with
`plural run --benchmark support --model <model>`, or repeat exactly with
`plural job rerun <job-id>`. The other paths in [Getting started](../getting-started.md)
end in the same place.

Next:

- Replace the judge with a deterministic Verifier where a rule can decide; see
  [Verifiers](../project/verifiers.md).
- Swap a replay App for the real system when recorded answers aren't enough; see
  [Start from a system](from-a-system.md).
- To train on these Trials, see [Training and RL](../running/training.md).
