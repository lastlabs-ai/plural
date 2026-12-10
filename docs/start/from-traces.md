---
route: /docs/start/from-traces
title: Start from traces
order: 32
description: "Turn conversations your agent already had into an Environment, Tasks, and a Benchmark, then run models on the same Tasks to compare."
audience: all
nav: true
nav_group: Build
---
<!-- examples: walkthrough -->

# Start from traces

Turn conversations your agent already had into an
[Environment](../project/environments.md), a [Task](../project/tasks.md) for each
one, and a [Benchmark](../project/benchmarks.md) for any model. Every tool call in
your traces goes into a recording that answers in place of your real tools. So
nothing real is called, and a drafted judge's scores compare across models.

## 1. Create a project and add your traces

```bash
plural init support
cd support
```

Each trace is one conversation, in the OpenAI chat format that most frameworks log.
Save these two as `conversations.json`:

```json
[
  {"trace_id": "t-1", "messages": [
    {"role": "user", "content": "Where is order 42?"},
    {"role": "assistant", "content": null, "tool_calls": [{"id": "c1", "type": "function",
      "function": {"name": "lookup_order", "arguments": "{\"order_id\": \"42\"}"}}]},
    {"role": "tool", "tool_call_id": "c1", "content": "Order 42 shipped on Monday."},
    {"role": "assistant", "content": "Your order shipped on Monday."}
  ]},
  {"trace_id": "t-2", "messages": [
    {"role": "user", "content": "Can I get a refund for order 7? It arrived broken."},
    {"role": "assistant", "content": null, "tool_calls": [{"id": "c1", "type": "function",
      "function": {"name": "lookup_order", "arguments": "{\"order_id\": \"7\"}"}}]},
    {"role": "tool", "tool_call_id": "c1", "content": "Order 7 delivered Friday, $40."},
    {"role": "assistant", "content": null, "tool_calls": [{"id": "c2", "type": "function",
      "function": {"name": "issue_refund", "arguments": "{\"order_id\": \"7\", \"amount\": 40}"}}]},
    {"role": "tool", "tool_call_id": "c2", "content": "Refund of $40 issued for order 7."},
    {"role": "assistant", "content": "I've refunded the full $40 for order 7."}
  ]}
]
```

The first **user** message becomes the Task's instructions. Each **tool** message,
matched to its call by `tool_call_id`, is the answer Plural replays to the same call.
Only `messages` is required, and a conversation with no tool calls works too. Plural
reads a JSON array, a `.jsonl` file, or a sequence of objects.

:::details Every field Plural reads
| Field | Required | What it's for |
| --- | --- | --- |
| `messages` | Yes | The conversation, oldest first. Plural keeps `system` messages, but they never become the instructions. |
| `trace_id` (or `id`) | No | Names the trace and its Task. Default: a stable name made from the conversation. |
| `tools` | No | The tools your agent had, in OpenAI or Anthropic form. Other models get the same names, descriptions, and parameters, including tools never called. |
| `model`, `metadata` | No | Kept with the trace. |

The `content` field can be a string or a list of parts, and `arguments` a JSON string
or an object. When no `tools` list defines a called tool, Plural infers its
parameters from its calls.
:::

:::details Several systems, or traces in another format
**Several systems.** Put the system's name and two underscores before each tool's
name, as in `orders__lookup_order`. Plural drafts one replay App for each system. Tools without a prefix go to one App named `tools`.

**Plural Traces.** Instead of `conversations.json`, pass Traces recorded with the
Plural tracing SDK, or a `TraceDataset`.

**Anthropic's Messages format.** Change each `tool_use` block to an OpenAI tool call,
with `id`, `name`, and `input` as JSON `arguments`. Change each `tool_result` block to
a `tool` message, with `tool_call_id` set to its `tool_use_id`. Anthropic tool
definitions can go in `tools` as they are.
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
```

Plural drafted an Environment with one **replay App**, `tools`, whose actions are the
tools the traces called. It also drafted one Task for each trace, a model-judge
Verifier, and a Benchmark with every Task. At most 50 traces become Tasks
(`--max-tasks`), picked to use every tool. Every trace's calls go into the recording.

A call with the same tool and arguments as a recorded call gets the recorded result.
With other arguments, it gets the closest recorded call's result. A call to a tool
never called gets a message that says so. Plural marks both steps `off_recording`,
where the comparison is approximate. To refuse every call without an exact
recording, set `fallback: error` under `replay:` in `environment.yaml`.

## 3. Review the drafts

Make sure each `tasks/*/instruction.md` says what the user wanted. Make the judge's
`checks` in `verifiers/support-judge/verifier.yaml` describe your policy, such as
"refunds over $50 need a manager". Then check the drafts with
`plural benchmark validate support`.

## 4. Run models and compare

```bash
plural run --benchmark support --model openai/gpt-5.6-luna
```

```text
Job job_3a3b71e85e95e020a05801b5 succeeded.
  gpt-5.6-luna: mean score 1.000 over 2 Trials, 2 succeeded, coverage 100%
```

Run as many models as you like. `plural job show <job-id>` lists each Trial's score,
and `plural trial show <trial-id>` shows the judge's evidence. To run your agent's
model behind an OpenAI-compatible API on the same Tasks, read
[Use your own endpoint](../project/agents.md#use-your-own-endpoint).

## 5. Bring newer traces

When your agent changes, such as when it gets a new tool, run the same command with
new traces:

```bash
plural env app add support --traces newer.json
```

Plural skips traces it already imported, by `trace_id`. New calls and tools join the
recording, a new system prefix becomes a new replay App, and new Tasks join the
Benchmark. Plural keeps your edited Tasks and judge, and doesn't change an App you
replaced with a real connection.

## Where you are now

You have a Benchmark, `support`, that you can run again on any model with
`plural run --benchmark support --model <model>`. To repeat a Job exactly, run
`plural job rerun <job-id>`. Next:

- Where a rule can decide, use a deterministic Verifier instead of the judge. Read
  [Verifiers](../project/verifiers.md).
- When recorded answers aren't enough, replace a replay App with the real system.
  Read [Start from a system](from-a-system.md).
- To train on these Trials, read [Training and RL](../running/training.md).
