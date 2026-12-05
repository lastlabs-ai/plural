---
route: /docs/running/forks
title: Checkpoints and forks
order: 87
description: Continue a finished Trial from any step with another Agent, a change, or nothing changed, and see whether the difference is real.
audience: all
nav: true
nav_group: Run
---
# Checkpoints and forks

A **Fork** continues a finished Trial from the moment after one of its steps. The world
is put back exactly as it stood (every App's State and random number generators, the
step and turn counters, and the Agent's workspace files) and an Agent carries on. You
can ask "if the Agent had known the rounding rule at step 4, would it have quoted
correctly?" without rerunning steps 1 to 4.

A **Checkpoint** is that moment, everything needed to restart the Trial after step
*k*. Plural builds one from the Trial's record whenever you fork.

## Fork a Trial

```bash
plural trial fork trl_5adfefe943e4 --step 4 --agent quote-bot-v2 --attempts 3
```

This runs a fork Job. For each `--agent`, it runs `--attempts` **candidate** Trials from
step 4, and as many **control** Trials, the original Agent unchanged from the same
Checkpoint, to show how often the failure comes back on its own. `--model` with
`--harness` forks into a model instead of a saved Agent.

For each candidate Agent the command prints how many forks and controls passed (every
gate passing, or a score of 1 without gates), and a verdict: `likely_matters` when the
95% interval of the difference in pass rate excludes zero, `no_clear_effect` when it
does not, `too_few` under three Trials a side. It also prints how often the controls
reproduced the original outcome; if they rarely do, the failure is mostly chance.

To test a fix for one of several failures, judge both sides only on the gates it should
fix (repeat `--gate` for several; an unknown gate is refused before anything runs):

```bash
plural trial fork trl_5adfefe943e4 --step 4 --agent quote-bot-v2 --gate price_correct
```

`--checkpoint NAME` forks from a saved Checkpoint instead of `--step`. `--record`
records the fork Job in your hosted project, where the original Trial lists its forks.
On a finished Trial's page in the web app, **Fork from here** builds the command; run
it in any folder linked to that hosted project, and Plural downloads what it needs.

## How the history reaches the Agent

The Agent's memory of the first *k* steps depends on what the new Agent accepts:

1. **Native.** Offered every tool the history used, it gets the history as its own
   conversation and carries on as if it had made those calls.
2. **Transcript.** Missing some of those tools, such as a Claude Code history forked
   into Codex, it gets the history as a transcript in its first message. Plural prints
   which tools were missing.
3. **None.** Unable to accept a history, such as an External Agent that doesn't
   declare `supports_resume`, it starts from the restored world alone. Plural prints
   why.

Each fork Trial records which one it got; compare forks with the same kind when you
can. A Harness declares `supports_resume` and the tools it brings itself; see
[Harnesses](../project/harnesses.md).

## Change one thing at the fork point

A fork into another Agent tests a change you could ship. A **diagnostic** fork changes
one moment of the episode instead, to find what caused a failure, and is never shipped:

```bash
plural trial fork trl_5adfefe943e4 --step 4 --change message \
  --payload '{"text": "Quotes round to the nearest cent, half up."}'
```

The change applies to the candidates only; the controls run unchanged.

| Change | Payload | What it does |
| --- | --- | --- |
| `observation` | `{text}` | Replaces what the Agent sees after step *k*. |
| `message` | `{text}` | Adds a note to the Agent's next turn. |
| `action` | `{action, arguments}` | Takes this action as the next step, recorded as an intervention. |
| `tool_description` | `{tool, description}` | Rewrites one tool's description. |
| `context` | `{mode: trim, keep}`, `{mode: summarize, summary}`, or `{mode: fresh}` | Keeps only the last messages, replaces the history with a summary, or drops it. |
| `oracle_tool` | `{name, description, path}`, and `app` when there are several | Offers one more tool that returns the value at `path` in an App's State, such as `today` or `booked.0`. It never reads the Task's answer key. |

In a Task with seats, `--seat` names the seat whose Agent is replaced; the other seats
keep their Agents and histories.

## Save a Checkpoint

```bash
plural trial checkpoint trl_5adfefe943e4 --step 4 --name before-rounding
```

The Checkpoint is saved with the Trial. Fork from it with
`--checkpoint before-rounding`, or start a Task there with
`from_checkpoint: trl_5adfefe943e4/before-rounding`; see [Tasks](../project/tasks.md).
A background process the Agent left running, such as a dev server, is not restored,
and the Checkpoint says so.

## What a fork needs

- **Restorable Apps.** A Python App restores its State by default; an MCP or OpenAPI
  App needs `snapshot` and `restore` commands and a snapshot after every step; a `live`
  App never can. See [Environments](../project/environments.md).
- **Step records**: the Trial's steps, App States, and workspace snapshots. Every local
  run keeps them, and a recorded run uploads them.
- **A Trial that isn't held out.**

Limits count the whole episode, so a fork after step 4 of a 10-turn limit has 6 turns
left. Steps and metric values from the first *k* steps are copied to the fork as
inherited; Verifiers measure only the new steps.

`assert_restorable` checks that an Environment restores exactly at every step:

```python
from plural.testing import assert_restorable

assert_restorable(
    environment,
    task,
    [("lookup_price", {"grade": "1018"}), ("check_stock", {"grade": "1018", "tons": 12})],
)
```
