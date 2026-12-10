---
route: /docs/running/forks
title: Checkpoints and forks
order: 87
description: Continue a finished Trial from any step with another Agent, a change, or nothing changed, and see whether the difference is real.
audience: all
nav: true
nav_group: Run
---
<!-- examples: quoting -->
# Checkpoints and forks

A **fork** is a new [Trial](trials.md) that starts after one step of a finished Trial.
Use forks to test a cause without running the earlier steps again.

```bash
plural trial fork trl_5adfefe943e4 --step 4 --agent quote-bot-v2 --attempts 3
```

This command starts a fork [Job](jobs.md) with three **candidate** Trials of
`quote-bot-v2` after step 4. It also runs three **control** Trials of the original
Agent from the same point, to show how often the failure comes back by chance.

A **checkpoint** holds everything that a fork needs:

- the State of each App, with its random number generators;
- the turn counter and the elapsed time;
- the files in the Agent's workspace;
- the Agent's context, such as its messages so far.

Plural builds the checkpoint from the Trial's record when you fork.

## Fork a Trial

Repeat `--agent` for several Agents. `--attempts` sets the candidates for each Agent,
and as many controls, 3 by default. To fork into a model, use `--model` with
`--harness`.

For each Agent, the command prints how many candidates and controls passed. A Trial
passes when every gate passes, or, with no gates, when its score is 1. The verdict
is `likely_matters` when the 95% interval of the difference excludes zero. It is
`no_clear_effect` when it doesn't, and `too_few` under three Trials a side. The
command also prints how often the controls reproduced the original outcome. If
they rarely do, the failure is mostly chance.

To test a fix for one of several failures, judge both sides only on its gates:

```bash
plural trial fork trl_5adfefe943e4 --step 4 --agent quote-bot-v2 --gate price_correct
```

Repeat `--gate` for several. Plural refuses an unknown gate before anything runs.

`--checkpoint NAME` forks from a saved checkpoint instead of `--step`. `--record`
records the fork Job in your hosted project, where the original Trial lists its forks.
On the website, `Fork from here` on a finished Trial's page builds the command. Run
it in any folder linked to that hosted project, and Plural downloads what it needs.

## How the history reaches the Agent

The new Agent's memory of the first *k* steps depends on what it accepts:

1. **Native.** With every tool the history used, it gets the history as its own
   conversation, as if it had made those calls.
2. **Transcript.** Without some of those tools, such as a Claude Code history forked
   into Codex, it gets the history as text in its first message. Plural prints which
   tools were missing.
3. **None.** When it can't accept a history, it starts from the restored world only.
   An example is an [External Agent](../project/external-agents.md) that doesn't
   declare `supports_resume`. Plural prints why.

Each fork Trial records which kind it got. Compare forks of the same kind when you
can. A [Harness](../project/harnesses.md) declares `supports_resume` and the tools it
brings itself.

## Change one thing at the fork point

A fork into another Agent tests a change that you can ship. A **diagnostic** fork
changes one moment of the episode instead, to find a cause. You never ship it:

```bash
plural trial fork trl_5adfefe943e4 --step 4 --change message \
  --payload '{"text": "Quotes round to the nearest cent, half up."}'
```

The controls run unchanged.

| Change | Payload | What it does |
| --- | --- | --- |
| `observation` | `{text}` | Replaces what the Agent sees after step *k*. |
| `message` | `{text}` | Adds a note to the Agent's next turn. |
| `action` | `{action, arguments}` | Takes this action as the next step, recorded as an intervention. |
| `tool_description` | `{tool, description}` | Writes a new description for one tool. |
| `context` | `{mode: trim, keep}`, `{mode: summarize, summary}`, or `{mode: fresh}` | Keeps only the last messages, replaces the history with a summary, or removes it. |
| `oracle_tool` | `{name, description, path}`, and `app` when there are several | Offers a tool that returns the value at `path` in an App's State, such as `today` or `booked.0`. It never reads the Task's answer key. |

In a Task with seats, `--seat` names the seat to replace. The other seats keep their
Agents and histories.

## Save a checkpoint

```bash
plural trial checkpoint trl_5adfefe943e4 --step 4 --name before-rounding
```

Plural saves it with the Trial. Fork from it with
`--checkpoint before-rounding`. A [Task](../project/tasks.md) starts there with
`from_checkpoint: trl_5adfefe943e4/before-rounding`. Plural doesn't restore a
background process that the Agent left running, such as a dev server, and the
checkpoint says so.

## What a fork needs

- **Restorable Apps.** A Python App restores its State by default. An MCP or OpenAPI
  App needs `snapshot` and `restore` commands, and a snapshot after every step. A
  `live` App never restores. See [Environments](../project/environments.md).
- **Step records:** the Trial's steps, App States, and workspace snapshots. Every
  local run keeps them, and a recorded run uploads them.
- **A Trial that isn't held out.**

Limits count the whole episode, so a fork after step 4 of a 10-turn limit has 6 turns
left. The fork inherits the steps and metric values of the first *k* steps. Verifiers
measure only the new steps.

`assert_restorable` checks that an Environment restores exactly at every step:

```python
from plural.project import Project, Workspace
from plural.testing import assert_restorable

workspace = Workspace(Project.find())
assert_restorable(
    workspace.get("env", "quoting"),
    workspace.get("task", "quote-002"),
    [("lookup_price", {"grade": "A572-50"}), ("check_stock", {"grade": "A572-50", "tons": 15})],
)
```
