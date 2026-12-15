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
<!-- examples: first-project -->

# Harnesses

A **Harness** is how an [Agent](agents.md) plays: the loop around the model. It shows
the model what it can see, asks what to do, makes the move, and decides when to stop.

```yaml
# agents/support-claude/agent.yaml
name: support-claude
model: anthropic/claude-sonnet-5
harness: claude-code
harness_config:
  reasoning_effort: high
  permission_mode: acceptEdits
  max_turns: 40
```

```bash
plural agent validate support-claude
```

This Agent plays through Claude Code, and `validate` checks each option.

The Harness belongs to the Agent. The [Environment](environments.md) is the world: its
Apps offer the actions and return what the Agent sees. Like an exam room, it
can say "no phones", but it never answers the questions.

The same model can score differently in different Harnesses. A comparison answers "is
this model better alone, or inside Claude Code?" The choices are:

- **Plural's native loop**, when you leave `harness` unset. It is an action loop when
  the Environment has actions, and a chat loop when it doesn't. Every model plays the
  same way, so model comparisons are fair.
- **A built-in Harness** by name: `claude-code` or `codex`.
- **`self`**, a loop the Agent keeps in its Volume and may rewrite. Read
  [Let an Agent change its own loop](live-benchmarks.md#let-an-agent-change-its-own-loop).
- **Your own Harness**, a small Python class.

The Harness runs in the Runtime of the Task's Environment, usually a Docker container.
If your agent already runs as its own service, it needs no Harness. Make it an
[External Agent](external-agents.md).

## Attach a built-in Harness

`plural harness show claude-code --json` prints the options of `harness_config` as JSON
Schema. Every key is optional. Claude Code and Codex accept:

| Key | Type | Allowed values |
| --- | --- | --- |
| `context` | mapping | `{strategy: none}` only: the tool manages its own context. See [Keep a long episode in context](agents.md#keep-a-long-episode-in-context). |
| `version` | string | A release of the tool, such as `2.1.236`, in place of the pinned one. Not an npm alias, URL, or path. |
| `config` | mapping, JSON text, or file path | The tool's own settings. Plural loads a JSON or YAML file first. Part of the Agent hash. |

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

The Agent's own loop (`self`, version 1.1.0, any model) needs `volume: true`. It takes no
`version`, `config`, or `toolkits`, and accepts:

| Key | Default | What it does |
| --- | --- | --- |
| `reflection` | `true` | Write a journal entry at the end of each segment. |
| `reflection_turns` | 2 | The most model calls for it, 1 to 5. |
| `reflection_max_tokens` | 600 | The most tokens each of those calls writes, 64 to 4000. |
| `reflection_seconds` | 60 | Seconds kept for it, 10 to 600. |
| `check_timeout_seconds` | 30 | The time a new loop has to load in its check, 5 to 120. |
| `probation_turns` | 3 | Model calls a new loop makes before it counts as working, 1 to 20. |
| `tools` | `full` | The seed's own tools. `minimal` leaves out `web_fetch`, for an Agent that should build what it needs. |

Read [Let an Agent change its own loop](live-benchmarks.md#let-an-agent-change-its-own-loop).

By default, Claude Code asks before it edits a file, and Codex runs read-only. An Agent
that writes files sets `permission_mode: acceptEdits` or
`sandbox: workspace-write`.

:::details What Plural installs and how it runs
- Plural installs the pinned tool in the new Runtime, and the Harness runs as the
  default user. A recorded run in a sandbox reaches only the model gateway. So use an
  image that has the tool, such as
  `ghcr.io/lastlabs-ai/plural-sandbox:py3.12-vendor`. `Runtime.local()` uses a tool on
  `PATH`, or installs it into the workspace.
- The tool uses its own configuration folder, never a login, key, or settings from the
  machine.
- Every model call goes through the Plural gateway, with the Job's authentication, even
  when a provider key is set. Don't put model keys on `Agent.secrets` for a built-in.
- Environment actions reach the tool through an MCP server that Plural starts. They are
  already approved, because no one can answer a prompt during a Trial.
- Plural stops a Harness that still runs after `PLURAL_STOP_SECONDS`, with the stop
  reason `harness_timeout`.
:::

## Show the model files and images

An App action or a Harness tool can return images and files, not only text. The model sees
them as images. Claude Code and Codex get them through their MCP server, and an
[External Agent](external-agents.md) in its episode. Traces and checkpoints
keep each one by its SHA-256, with the bytes under `blobs/` in the Trial's artifacts.

These options decide how the model sees a Task's files. They are `harness_config` keys
on a built-in, or fields of a [`loop:` Harness](#name-a-built-in-loop-in-a-project):

| Key | Type | Allowed values |
| --- | --- | --- |
| `toolkits` | list | `pdf_viewer`: tools that Plural ships, beside the Harness's own. Claude Code and Codex get each kit as an MCP server. |
| `files` | string | `workspace` (the default): the files are in the workspace for the Agent to open. `attach`: they are also in the first message. Native loop only. |
| `pdf_as` | string | With `files: attach`. `file` (the default) sends a PDF as a PDF. `images` sends each page as a PNG, even to a model that reads PDFs. So "raw pages" means the same for every model. |
| `dpi` | integer | With `pdf_as: images`: 36 to 300, default 100. |

`pdf_viewer` shows a PDF in the workspace, and keeps its place between calls. Its tools:

- `open`: a path relative to the working folder;
- `go_to_page`;
- `zoom`: 1 shows the whole page, up to 16, centered at `x` and `y` as fractions of the
  page;
- `pan`: by fractions of the screen;
- `search`: each hit's page and position, as fractions of the page;
- `screenshot`: what is on the screen, as a 1024 by 768 PNG.

The native loop names them `pdf_viewer_open` and so on. The viewer renders with a
pinned PDFium, pypdfium2 5.15.2. So the same view gives the same image on every Linux
Runtime, and macOS draws small text a little differently. The viewer needs
`plural[files]`, which Plural installs in a Runtime for an Agent with a kit.

With `files: attach`, the first message leaves out and names each file that no model
reads, such as a CAD drawing. `plural task validate` warns about each such
file when an Agent or Harness in the project attaches files.

### Name a built-in loop in a project

A project Harness can name a built-in loop, with options, in place of a class:

```yaml
# harnesses/viewer/harness.yaml
name: viewer
loop: native
toolkits: [pdf_viewer]
```

It has no code, so you never push it. Each Agent that names it runs the
loop with its options, which are part of the Agent's hash. `loop` is `native`,
`claude-code`, `codex`, or `self`. `config` holds the loop's other options. An Agent's own
`harness_config` wins over both.

`files`, `pdf_as`, and `dpi` belong to the native loop. Plural refuses a `claude-code`
or `codex` loop that sets them, because those tools read the Task's files from the
workspace.

`plural run --model openai/gpt-5.6-luna --harness viewer` names its Agent
`gpt-5.6-luna-viewer`, as a grid does. The name means the same Agent in every run. A
detached run plans it from the same files. The hosted Job records it under that name,
with its options.

### Compare models and Harnesses in one run

Give `--model` and `--harness` more than once. `plural run` makes one Agent for each
pair, such as `gpt-5.6-luna-viewer`, and runs them all in one Job:

```bash
plural run -b drawings \
  --model openai/gpt-5.6-luna --model anthropic/claude-haiku-4-5 \
  --harness pages --harness viewer
plural job report JOB_ID
```

`plural job report` shows the grid. Each cell has the mean score, or the Benchmark's
`primary_metric`, and the cost and turns per Trial on dev Tasks. Each Harness gets a
paired verdict against the first in its row. Each model gets one against the first in
its column. The `examples/drawings` project compares raw pages with the viewer this way.

## Build a custom Harness

A custom Harness is a Python class with one method, `run`.
`plural harness init support-loop` writes `harness.yaml`, `harness.py`, and `README.md`
in `harnesses/support-loop/`. Replace `harness.py` with this:

```python
# harnesses/support-loop/harness.py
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

- `task` has `id`, `name`, `instructions`, `info`, and `metadata`.
- `agent.complete(messages, tools=...)` calls the Job's model gateway. The completion
  has `text`, `tool_calls`, `usage`, `cost_usd`, and `budget`. `agent.budget()` reads
  the budget at any time, and `agent.child(name)` makes a sub-agent that draws on it.
  Read [Know what you spend](live-benchmarks.md#know-what-you-spend).
- `agent.context` is the Agent's
  [context policy](agents.md#keep-a-long-episode-in-context), or `None`. To declare the
  strategies your loop carries out, override the classmethod `context_strategies()`.
- `environment` has `observation`, `reset()`, `step(action, **arguments)`, and
  `tools()`. `step` returns `observation`, `reward`, `terminated`, `truncated`, and
  `info`. Send only the observation to the model, because anything else can leak the
  expected outcome.

`run` can be async. It returns a `HarnessResult`, with optional trajectory events,
logs, metadata, and trace ID. It can also return a string or a JSON-compatible mapping.

In Python, pass an instance, with settings in its inherited `config`:
`Agent(..., harness=SupportHarness(config={"max_turns": 12}))`.

Every file in the class's folder is part of its content hash. Python dependencies must
already be in the Runtime. Class attributes declare:

- `capabilities`: `HarnessCapability` values from `plural.common`;
- `models`, such as `("openai/*",)`;
- `secrets`: the variable names that the loop reads. The Agent's `secrets` grants a
  subset, and a missing one stops the run.

A Harness defined only in Python also sets `name`, `version`, and `readme` as class
attributes.

### Save the Harness in a project

`harness.yaml` names the class and gives its settings. Its `name` and `version` replace
the class's:

```yaml
# harnesses/support-loop/harness.yaml
name: support-loop
version: 1.0.0
python: harness.py:SupportHarness
config:
  max_turns: 12
```

The README shows on the Harness page. It says what the model sees each turn, when the
loop stops, and what each `config` key does. Unknown keys are errors:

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

An Agent names the Harness with `harness: support-loop`:

```yaml
# agents/support-custom/agent.yaml
name: support-custom
model: openai/gpt-5.6-luna
harness: support-loop
```

An Agent's `harness_config` replaces the same keys in `config` for its runs, so two
Agents can share one Harness. Push both, then try the Agent, or run the Harness without
a saved Agent:

```bash
plural agent push support-custom --with-deps
plural run --task ticket-1 --agent support-custom --dry-run
plural run --task ticket-1 --model openai/gpt-5.6-luna --harness support-loop
```

A Harness that never calls a model needs a saved Agent with `auth: none`. An example is
`scripted` in the [support queue tutorial](../tutorials/support-queue.md). `--model`
always expects a model credential.

## How the Environment limits a Harness

The Apps run **Environment actions**, which nothing can deny. The Harness runs
**Harness tools**, such as web search, which an Environment's `harness_policy` limits. A denied tool returns `{"error": "denied", "reason": ...}`, and the Trial
continues.

```yaml
# part of environments/support-queue/environment.yaml
harness_policy:
  mode: allowlist
  allowed_harnesses: [native, support-loop]
  denied_capabilities: [web_search]
```

Only the native loop and `support-loop` can play here, and neither can search the web.
`mode: allow_all`, the default, accepts any Harness. `allowed_capabilities`, when set,
removes every capability that it doesn't list.

The capabilities are `shell`, `file_read`, `file_edit`, `code_execution`, `web_search`,
`browser`, `network_fetch`, `mcp`, `subagents`, and `persistence`. Plural starts from those
that the Harness declares, and removes some for the Runtime:

- `web_search`, `browser`, `network_fetch`, and `mcp` when the network is `no-network`;
- `web_search` and `browser` when the network is `allowlist`;
- `file_edit` with a read-only root.

Each Trial records which were declared, granted, and denied. Declarations describe the
Harness, but only the Runtime isolates code. Use Docker or a remote Runtime for a
Harness you don't trust.

### One timeline for both

Every call of either kind is a step in the Trial's timeline. The App host records
actions. A Harness reports its own tools. Claude Code uses a hook, and Codex its
event stream. A custom Harness calls
`environment.record_tool(name, arguments, output=...)`. With no Apps, the native loop
brings `read_file`, `write_file`, and `list_files`, limited to `/workspace`. It also
brings `run`, a shell with the Agent's own access.

A [fork](../running/forks.md) gives the Agent a history as its own conversation when the
Harness declares its `tools` and `supports_resume: true`. If not, the
history arrives as a transcript in the first message. Claude Code continues natively,
and Codex gets a transcript. For [training](../running/training.md), the Harness must
capture the exact tokens in and out.

## Trajectories use ATIF

Plural reads every Harness's `episode.jsonl` as ATIF (`ATIF-v1.7`) or as chat messages.
Use `plural trial export --format atif|chat`, or the trace viewer. A score is never an
ATIF step. `normalize_trajectory` reads
ATIF and Plural's own JSON and JSONL trajectories.
