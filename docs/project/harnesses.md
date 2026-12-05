---
route: /docs/project/harnesses
title: Harnesses
order: 60
description: A Harness is how your Agent plays, the loop that asks the model what to do next. Use Plural's built-in loop, a well-known one by name, or write your own. The Environment can take tools away from a Harness, but never runs the Agent's loop.
audience: all
nav: true
nav_group: Build
outcome: You can choose a built-in or custom Harness, understand where it runs, and know how an Environment limits it.
---
# Harnesses

A **Harness** is *how* the Agent plays: the loop around the model that shows it what
it can see, asks what to do, carries out the move, reports back, and decides when to
stop. It belongs to the [Agent](agents.md). The **Environment** is the world: its Apps
offer the actions and return what the Agent is shown. Like an exam room, it can say
"no phones", but it never answers the questions.

Two Agents with the same model can score very differently depending on how they play,
so comparing Harnesses answers "is this model better on its own, or inside Claude
Code?" without changing the Tasks or the grading. There are three options:

- **Plural's native loop**, used when you leave `harness` unset: an action loop when
  the Environment has actions, a chat loop otherwise. Every model plays the same way,
  which makes model comparisons fair.
- **A built-in Harness** by name: `claude-code` or `codex`, which Plural installs for
  you.
- **Your own Harness**, a small Python class.

An agent that already runs as its own service needs no Harness. Make it an
[External Agent](external-agents.md).

**The Harness runs in the Runtime of the Task's Environment**, usually a Docker
container. Built-in Harnesses install their tool there, not on your laptop.

## Attach a built-in Harness

Claude Code and Codex attach by name, as `harness=` and `harness_config=` on `Agent`
or in `agent.yaml`:

```yaml
name: support-claude
model: anthropic/claude-sonnet-5
harness: claude-code
harness_config:
  version: 2.1.236
  reasoning_effort: high
  permission_mode: acceptEdits
  max_turns: 40
  config: claude-settings.json
```

Built-ins are never folders in `harnesses/`. `plural agent validate support-claude`
checks the name and every option; `plural harness show claude-code --json` prints them
as JSON Schema.

### `harness_config` options

Every key is optional. Unknown names and invalid values fail before the Runtime
starts. Every built-in accepts:

| Key | Type | Allowed values |
| --- | --- | --- |
| `context` | mapping | `{strategy: none}` only: the tool manages its own context. See [Keep a long episode in context](agents.md#keep-a-long-episode-in-context). |
| `version` | string | A release of the tool, such as `2.1.236`, in place of the pinned one. Not an npm alias, URL, or path. |
| `config` | mapping, JSON text, or file path | The tool's own settings. A path to a JSON or YAML file is loaded first. The mapping is part of the Agent hash. |

Claude Code (`claude-code`, pinned to 2.1.236, Anthropic models only) also accepts:

| Key | Type | Allowed values |
| --- | --- | --- |
| `reasoning_effort` | string | `low`, `medium`, `high` |
| `permission_mode` | string | `default`, `acceptEdits`, `plan`, `bypassPermissions` |
| `max_turns` | integer | 1 or more. The most turns Claude Code takes in one Trial. |

Codex (`codex`, pinned to 0.153.2, OpenAI models only) also accepts:

| Key | Type | Allowed values |
| --- | --- | --- |
| `reasoning_effort` | string | `low`, `medium`, `high` |
| `sandbox` | string | `read-only`, `workspace-write`, `danger-full-access` |

By default Claude Code asks before it edits a file and Codex runs read-only, so an
Agent that writes files sets `permission_mode: acceptEdits` or
`sandbox: workspace-write`.

:::details What Plural installs and how it runs
1. Plural installs the pinned tool in the fresh Runtime, as root on Docker and
   Daytona if it needs system tools; the Harness then runs as the default user. A
   recorded run in a sandbox reaches only the model gateway, so use an image that
   already has the pinned tool, such as
   `ghcr.io/lastlabs-ai/plural-sandbox:py3.12-vendor`. Otherwise `python:3.12-slim` is
   enough. `Runtime.local()` uses a tool on PATH or installs into the workspace.
2. The tool starts from the Environment workspace, with its own configuration folder,
   so it uses no login, key, or settings from the machine.
3. Every model call goes through the Plural gateway, authenticated by
   `Job(client=...)` or `Job(api_key=...)`, even when a provider key is set. A local
   service forwards Claude Code's Messages and Codex's Responses requests there.
   Claude Code's prompt cache breakpoints reach Anthropic. Don't put model keys on
   `Agent.secrets` for a built-in.
4. Environment actions reach the tool through an MCP server Plural starts, already
   approved, since no one can answer a prompt during a Trial.
5. A Harness still running after `PLURAL_STOP_SECONDS` is killed, with the stop
   reason `harness_timeout`.
:::

## Build a custom Harness

A custom Harness is a Python class with one method, `run`. Plural hashes its folder,
runs it in the Environment's Runtime, and writes the standard artifacts. Create one:

```bash
plural harness init support-loop
```

This writes `harness.yaml`, `harness.py`, and `README.md` in `harnesses/support-loop/`.
Replace `harness.py` with:

```python
import json

from plural import Harness, HarnessResult


class SupportHarness(Harness):
    def run(self, task, agent, environment):
        observation = environment.reset()
        messages = [
            {"role": "system", "content": agent.instructions},
            {"role": "user", "content": task.instructions},
            {"role": "user", "content": f"Current observation: {observation}"},
        ]
        for turn in range(int(self.config.get("max_turns", 20))):
            completion = agent.complete(messages, tools=environment.tools())
            if not completion.tool_calls:
                return HarnessResult(response=completion.text)
            messages.append(
                {"role": "assistant", "content": completion.text,
                 "tool_calls": list(completion.tool_calls)}
            )
            for call in completion.tool_calls:
                function = call["function"]
                arguments = json.loads(function.get("arguments") or "{}")
                step = environment.step(function["name"], **arguments)
                messages.append(
                    {"role": "tool", "tool_call_id": call["id"],
                     "content": json.dumps(step.observation)}
                )
        return HarnessResult(response="Stopped at the turn limit.")
```

Each move runs in the Environment, and only its observation goes back to the model.
The `run` arguments are the same for every Harness:

- `task` exposes `id`, `name`, `instructions`, `info`, and `metadata`.
- `agent` exposes the model and instructions. `agent.complete(messages, tools=...)`
  calls the Job's model gateway. `agent.context` is the Agent's
  [context policy](agents.md#keep-a-long-episode-in-context), or `None`; override the
  classmethod `context_strategies()` to return the strategies your loop carries out.
- `environment` exposes `observation`, `reset()`, `step(action, **arguments)`, and
  `tools()`. `step` returns the transition's `observation`, `reward`, `terminated`,
  `truncated`, and `info`.

> **Important:** Send only the observation to the model. A reward or termination flag
> in the model's context can leak the expected outcome.

`run` may be async, and returns a `HarnessResult` (with optional trajectory events,
logs, metadata, and trace ID), a string, or a JSON-compatible mapping. Plural writes `result.json`, plus `trajectory.jsonl` and
`logs.txt` when present.

In Python, pass an instance to the Agent, with settings in the inherited `config`:

```python
agent = Agent(
    name="support-custom",
    model="openai/gpt-5.6-luna",
    harness=SupportHarness(config={"max_turns": 12}),
)
```

Every file in the class's folder is part of its content hash. Class attributes set
`name`, `version`, and `readme` (Markdown) for a Harness defined only in Python, and
declare `capabilities` (`HarnessCapability` values from `plural.common`), `models`,
such as `("openai/*",)`, and `secrets`, the variable names the loop reads. The Agent's
`secrets` grants a subset; a missing one stops the run, naming it but not its value.
Python dependencies must already be in the Runtime.

### Save the Harness in a project

`harness.yaml` names the class and supplies its settings:

```yaml
name: support-loop
version: 1.0.0
description: Tool loop that follows the support policy.
python: harness.py:SupportHarness
config:
  max_turns: 12
```

Its `name` and `version` replace the class's. The README is shown above the code on
the Harness page: say what the model sees each turn, when the loop stops, and what
each `config` key does. Unknown keys are errors:

| Field | Required | Type | Default | Allowed values |
| --- | --- | --- | --- | --- |
| `name` | Yes | string | | The folder name under `harnesses/`: lowercase letters, digits, and single hyphens, up to 63 characters. |
| `version` | No | string | `0.1.0` | A semantic version, such as `1.2.0` or `2.0.0-beta.1`. |
| `description` | No | string | `""` | One line on what the loop is for. |
| `python` | Yes | string | | The class as `file.py:ClassName`, inside the folder. |
| `config` | No | mapping | `{}` | JSON-compatible keys and values, read as `self.config`. Part of the Harness hash. |
| `readme` | No | string or `null` | `README.md` | A Markdown file in the folder. At the default, a missing file is skipped; named explicitly, it is an error. `null` turns it off. |
| `tools` | No | list | `[]` | The tools the loop brings itself, such as `bash`: each a name or `{name, description}`. Replaces the class's `tools()`. |
| `supports_resume` | No | boolean | `false` | `true` when the class reads `environment.resume` and continues a history as its own conversation. |
| `context_strategies` | No | list | the class's `context_strategies()` | The context policies the loop carries out: `window`, `summarize`, `none`. |

An Agent names the Harness in `agent.yaml`, and its `harness_config:` replaces the same
keys in `config:` for that Agent's runs, so two Agents can share one Harness:

```yaml
name: support-custom
model: openai/gpt-5.6-luna
harness: support-loop
harness_config:
  max_turns: 30
```

Push both, then try it on one Task, or inline without a saved Agent:

```bash
plural agent push support-custom --with-deps
plural run --task ticket-1 --agent support-custom --dry-run
plural run --task ticket-1 --model openai/gpt-5.6-luna --harness support-loop
```

A run with `--model` always expects a model credential. A Harness that never calls a
model needs a saved Agent with `auth: none`, like `scripted` in the
[support queue tutorial](../tutorials/support-queue.md).

## How the Environment limits a Harness

There are two kinds of tools:

- **Environment actions** are run by the Apps. The Agent always receives them, and
  they cannot be denied.
- **Harness tools**, such as web search, are run by the Harness. A denied one returns
  `{"error": "denied", "reason": ...}`, and the Trial continues. The native loop tells
  the model up front which tools are unavailable.

An Environment's `harness_policy` sets a ceiling. It never takes over the loop:

```yaml
harness_policy:
  mode: allowlist
  allowed_harnesses: [native, support-loop]
  denied_capabilities: [web_search]
```

Only the native loop and `support-loop` may play here, and neither may search the
web. `mode: allow_all`, the default, accepts any Harness; `allowlist`
refuses any Harness not named, before the run starts. `allowed_capabilities`, when
set, removes every capability not listed.

Plural starts from the capabilities the Harness declares and also removes `web_search`, `browser`, `network_fetch`, and `mcp` when the Runtime's
network is `no-network`; `web_search` and `browser` when it is `allowlist`; and
`file_edit` with a read-only root. The capabilities are `shell`, `file_read`,
`file_edit`, `code_execution`, `web_search`, `browser`, `network_fetch`, `mcp`,
`subagents`, and `persistence`. Each Trial records which were declared, granted, and
denied, with the reason. Nothing a Harness writes can add a score, a reward, or an
action.

> **Important:** Capability declarations describe the Harness; only the Runtime
> isolates code. Use Docker or a remote Runtime for a Harness you do not trust.

### One timeline for both

Every call of either kind is a step in the Trial's one timeline. The App host records
actions; a Harness reports its own tools: Claude Code through a hook, Codex from its
event stream, a custom Harness with `environment.record_tool(name, arguments,
output=...)`. With no Apps, the native loop brings `read_file`, `write_file`,
`list_files` (none reach outside `/workspace`), and `run`, a shell with the Agent's own
access.

A [fork](../running/forks.md) hands a history over as the Agent's own conversation
when the Harness declares the `tools` it used and `supports_resume: true`; otherwise
the history arrives as a transcript in the first message. Claude Code continues
natively; Codex gets a transcript. For [training](../running/training.md), the Harness
must capture the exact tokens in and out.

## Trajectories use ATIF

Plural derives `atif-trajectory.json` (ATIF `ATIF-v1.7`: an `agent` block, ordered
`steps`, optional `final_metrics`, Plural notes in `extra`) and `trajectory.json`, as
plain chat messages, from every Harness's `episode.jsonl`. A score is never an ATIF
step. `normalize_trajectory` reads ATIF and Plural's own JSON and JSONL trajectories.
