---
route: /docs/project/harnesses
title: Harnesses
order: 60
description: A Harness is how your Agent plays, the loop that asks the model what to do next. Use Plural's native loop, Claude Code or Codex, or write your own.
audience: all
nav: true
nav_group: Build
outcome: You can choose a built-in or custom Harness, understand where it runs, and know how an Environment limits it.
---
# Harnesses

A **Harness** is *how* the Agent plays: the loop around the model that shows it what
it can see, asks what to do, carries out the move, and decides when to stop. It belongs
to the [Agent](agents.md). The **Environment** is the world: its Apps offer the actions
and return what the Agent is shown. Like an exam room, it can say "no phones", but it
never answers the questions.

The same model can score very differently in different Harnesses, so comparing them
answers "is this model better on its own, or inside Claude Code?" There are three
options:

- **Plural's native loop**, used when you leave `harness` unset: an action loop when
  the Environment has actions, a chat loop otherwise. Every model plays the same way,
  which keeps model comparisons fair.
- **A built-in Harness** by name: `claude-code` or `codex`.
- **Your own Harness**, a small Python class.

The Harness runs in the Runtime of the Task's Environment, usually a Docker container.
An agent that already runs as its own service needs no Harness; make it an
[External Agent](external-agents.md).

## Attach a built-in Harness

Claude Code and Codex attach by name, as `harness` and `harness_config` on `Agent` or
in `agent.yaml`:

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

`plural agent validate support-claude` checks every option, and
`plural harness show claude-code --json` prints them as JSON Schema. Every key is
optional. Every built-in accepts:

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
- Plural installs the pinned tool in the fresh Runtime; the Harness then runs as the
  default user. A recorded run in a sandbox reaches only the model gateway, so use an
  image that already has the tool, such as
  `ghcr.io/lastlabs-ai/plural-sandbox:py3.12-vendor`. `Runtime.local()` uses a tool on
  PATH or installs into the workspace.
- The tool uses its own configuration folder, never a login, key, or settings from the
  machine.
- Every model call goes through the Plural gateway, authenticated by the Job, even when
  a provider key is set. Don't put model keys on `Agent.secrets` for a built-in.
- Environment actions reach the tool through an MCP server Plural starts, already
  approved, since no one can answer a prompt during a Trial.
- A Harness still running after `PLURAL_STOP_SECONDS` is killed, with the stop reason
  `harness_timeout`.
:::

## Show the model files and images

What an App action or a Harness tool returns may include images and files, not only
text, and they reach the model as images: in the native loop, through the MCP server
Claude Code and Codex use, and in an [External Agent](external-agents.md)'s episode.
Traces and checkpoints keep each one by its SHA-256, with the bytes under `blobs/` in
the Trial's artifacts.

Two options decide how the model sees a Task's files. They are `harness_config` keys
on any built-in, or fields of a [`loop:` Harness](#name-a-built-in-loop-in-a-project):

| Key | Type | Allowed values |
| --- | --- | --- |
| `toolkits` | list | `pdf_viewer`: tools Plural ships, beside the Harness's own. Claude Code and Codex get each kit as an MCP server. |
| `files` | string | `workspace` (the default): the files are in the workspace for the Agent to open. `attach`: they are also in the first message. Native loop only. |
| `pdf_as` | string | With `files: attach`. `file` (the default) sends a PDF as a PDF; `images` sends each page as a PNG, even to a model that reads PDFs, so "raw pages" means the same thing for every model. |
| `dpi` | integer | With `pdf_as: images`: 36 to 300, default 100. |

`pdf_viewer` is a viewer over a PDF in the workspace that keeps its place between
calls: `open` (a path relative to the working folder), `go_to_page`, `zoom` (1 shows
the whole page, up to 16, centred at `x` and `y` as fractions of the page), `pan` (by
fractions of the screen), `search` (each hit's page and position, as fractions of the
page) and `screenshot` (what's on screen, a 1024 by 768 PNG). The native loop names
them `pdf_viewer_open` and so on. It renders with a pinned PDFium, pypdfium2 5.15.2,
so the same view is the same image on every Linux Runtime; macOS anti-aliases small
text a little differently. It needs `plural[files]`, which Plural installs in a Runtime
for an Agent that carries a kit.

With `files: attach`, a file of a kind no model reads, such as a CAD drawing, is left
out of the first message, and the message says so. `plural task validate` warns about
each such file when an Agent or Harness in the project attaches files.

### Name a built-in loop in a project

A project Harness can name a built-in loop, with options, in place of a class. It has
no code, so it is never pushed: each Agent that names it runs the loop with its
options, which are part of the Agent's hash:

```yaml
# harnesses/viewer/harness.yaml
name: viewer
version: 1.0.0
description: The native loop, with a PDF viewer it can zoom and pan.
loop: native
toolkits: [pdf_viewer]
```

`loop` is `native`, `claude-code` or `codex`; `config` holds the loop's other options,
and an Agent's own `harness_config` wins over both. `files`, `pdf_as` and `dpi` are
the native loop's; a `claude-code` or `codex` loop that sets them is refused, since
those CLIs read the Task's files from the workspace.

`plural run --model openai/gpt-5.6-luna --harness viewer` names its Agent
`gpt-5.6-luna-viewer`, as a grid does. The name means the same Agent in every run: a
detached run plans it from the same project files, and the hosted Job records it
under that name with its options.

### Compare models and Harnesses in one run

Pass `--model` and `--harness` more than once, and `plural run` makes one Agent per
pair, named for both, such as `gpt-5.6-luna-viewer`, and runs them all in one Job:

```bash
plural run -b drawings \
  --model openai/gpt-5.6-luna --model anthropic/claude-haiku-4-5 \
  --harness pages --harness viewer
plural job report JOB_ID
```

`plural job report` then shows the grid: each cell's mean score (or the Benchmark's
`primary_metric`), cost and turns per Trial on dev Tasks, and a paired verdict for each
Harness against the row's first and each model against the column's first. The
`examples/drawings` project compares raw pages with the viewer this way.

## Build a custom Harness

A custom Harness is a Python class with one method, `run`.
`plural harness init support-loop` writes `harness.yaml`, `harness.py`, and
`README.md` in `harnesses/support-loop/`. Replace `harness.py` with:

```python
import json

from plural import Harness, HarnessResult


class SupportHarness(Harness):
    def run(self, task, agent, environment):
        observation = environment.reset()
        messages = [
            {"role": "system", "content": agent.instructions},
            {"role": "user", "content": f"{task.instructions}\n\n{observation}"},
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

- `task` exposes `id`, `name`, `instructions`, `info`, and `metadata`.
- `agent.complete(messages, tools=...)` calls the Job's model gateway.
  `agent.context` is the Agent's
  [context policy](agents.md#keep-a-long-episode-in-context), or `None`; override the
  classmethod `context_strategies()` to return the strategies your loop carries out.
- `environment` exposes `observation`, `reset()`, `step(action, **arguments)`, and
  `tools()`. `step` returns `observation`, `reward`, `terminated`, `truncated`, and
  `info`. Send only the observation to the model: anything else can leak the expected
  outcome.

`run` may be async, and returns a `HarnessResult` (with optional trajectory events,
logs, metadata, and trace ID), a string, or a JSON-compatible mapping.

In Python, pass an instance to the Agent, with settings in the inherited `config`:
`Agent(..., harness=SupportHarness(config={"max_turns": 12}))`.

Every file in the class's folder is part of its content hash, and Python dependencies
must already be in the Runtime. Class attributes declare `capabilities`
(`HarnessCapability` values from `plural.common`), `models`, such as `("openai/*",)`,
and `secrets`, the variable names the loop reads; the Agent's `secrets` grants a
subset, and a missing one stops the run. A Harness defined only in Python also sets
`name`, `version`, and `readme` as class attributes.

### Save the Harness in a project

`harness.yaml` names the class and supplies its settings. Its `name` and `version`
replace the class's:

```yaml
name: support-loop
version: 1.0.0
description: Tool loop that follows the support policy.
python: harness.py:SupportHarness
config:
  max_turns: 12
```

The README, shown on the Harness page, should say what the model sees each turn, when
the loop stops, and what each `config` key does. Unknown keys are errors:

| Field | Required | Type | Default | Allowed values |
| --- | --- | --- | --- | --- |
| `name` | Yes | string | | The folder name: lowercase letters, digits, and single hyphens, up to 63 characters. |
| `version` | No | string | `0.1.0` | A semantic version, such as `2.0.0-beta.1`. |
| `description` | No | string | `""` | One line on what the loop is for. |
| `python` | One of `python` or `loop` | string | | The class as `file.py:ClassName`, inside the folder. |
| `loop` | One of `python` or `loop` | string | | `native`, `claude-code` or `codex`: a [built-in loop](#name-a-built-in-loop-in-a-project) with options, in place of a class. |
| `toolkits`, `files`, `pdf_as`, `dpi` | No | | | With `loop`: see [Show the model files and images](#show-the-model-files-and-images). |
| `config` | No | mapping | `{}` | JSON-compatible values, read as `self.config`. Part of the hash. |
| `readme` | No | string or `null` | `README.md` | A Markdown file in the folder. A missing default is skipped; a missing named file is an error. `null` turns it off. |
| `tools` | No | list | `[]` | The tools the loop brings itself, such as `bash`: each a name or `{name, description}`. Replaces the class's `tools()`. |
| `supports_resume` | No | boolean | `false` | `true` when the class reads `environment.resume` and continues a history as its own conversation. |
| `context_strategies` | No | list | the class's `context_strategies()` | The context policies the loop carries out: `window`, `summarize`, `none`. |

An Agent, here `support-custom`, names it with `harness: support-loop`; its
`harness_config` replaces the same keys in `config` for that Agent's runs, so two
Agents can share one Harness. Push both, then try it, or run it without a saved Agent:

```bash
plural agent push support-custom --with-deps
plural run --task ticket-1 --agent support-custom --dry-run
plural run --task ticket-1 --model openai/gpt-5.6-luna --harness support-loop
```

A Harness that never calls a model needs a saved Agent with `auth: none`, like
`scripted` in the [support queue tutorial](../tutorials/support-queue.md); `--model`
always expects a model credential.

## How the Environment limits a Harness

**Environment actions**, run by the Apps, can't be denied. **Harness tools**, such as
web search, are run by the Harness, and an Environment's `harness_policy` caps them. A
denied one returns `{"error": "denied", "reason": ...}`, and the Trial continues.

```yaml
harness_policy:
  mode: allowlist
  allowed_harnesses: [native, support-loop]
  denied_capabilities: [web_search]
```

Only the native loop and `support-loop` may play here, and neither may search the
web. `mode: allow_all`, the default, accepts any Harness. `allowed_capabilities`, when
set, removes every capability not listed.

The capabilities are `shell`, `file_read`, `file_edit`, `code_execution`,
`web_search`, `browser`, `network_fetch`, `mcp`, `subagents`, and `persistence`.
Plural starts from those the Harness declares, and also removes `web_search`,
`browser`, `network_fetch`, and `mcp` when the Runtime's network is `no-network`;
`web_search` and `browser` when it is `allowlist`; and `file_edit` with a read-only
root. Each Trial records which were declared, granted, and denied. Declarations
describe the Harness; only the Runtime isolates code, so use Docker or a remote
Runtime for a Harness you do not trust.

### One timeline for both

Every call of either kind is a step in the Trial's one timeline. The App host records
actions; a Harness reports its own tools: Claude Code through a hook, Codex from its
event stream, a custom Harness with `environment.record_tool(name, arguments,
output=...)`. With no Apps, the native loop brings `read_file`, `write_file`, and
`list_files`, confined to `/workspace`, and `run`, a shell with the Agent's own access.

A [Fork](../running/forks.md) hands a history over as the Agent's own conversation
when the Harness declares the `tools` it used and `supports_resume: true`; otherwise
it arrives as a transcript in the first message. Claude Code continues natively; Codex
gets a transcript. For [training](../running/training.md), the Harness must capture
the exact tokens in and out.

## Trajectories use ATIF

Every Harness's `episode.jsonl` reads as ATIF (`ATIF-v1.7`) or as plain chat
messages, built when it is read: `plural trial export --format atif|chat`, or the
trace viewer. A score is never an ATIF step. `normalize_trajectory` reads ATIF and Plural's own JSON and JSONL trajectories.
