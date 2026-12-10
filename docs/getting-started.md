---
route: /docs/getting-started
title: Quickstart
order: 20
description: "Install Plural, build a small Wordle Benchmark, score a model on it, and see the run in the web app. Or start from an MCP server, an HTTP API, or traces."
audience: all
nav: true
nav_group: Start
---
<!-- examples: walkthrough -->

# Quickstart

In about twenty minutes, you build a small Wordle game and score a model on two
puzzles. Then you open the results in the web app. Every block runs as it is. You need
an account only at step 8. If you already have a system or traces, see
[Start from what you have](#start-from-what-you-have).

## 1. Install

You need Python 3.10 or newer, and [Docker](https://docs.docker.com/get-docker/)
running for the default Runtime:

:::tabs
:::tab pip
```bash
python -m pip install "plural[mcp]"
```
:::tab uv
```bash
uv tool install "plural[mcp]"
```
:::

The `mcp` extra lets Plural run MCP servers. In a uv project, use
`uv add "plural[mcp]"`. Two other extras are `daytona`, for the Daytona Runtime, and
`keyring`, for the OS keyring.

## 2. Create a project

A project is a folder that holds everything you build:

```bash
plural init wordle
cd wordle
plural env init wordle --python --bare
```

This writes a template Environment in `environments/wordle/`. The `--bare` option
leaves out the starter Task and Verifier, because you write your own.

## 3. Write the game

An **App** is one system that the Agent works with. Its **actions** are the moves the
Agent can make. Replace `environments/wordle/environment.py` with this file:

```python
# environments/wordle/environment.py
"""A small Wordle: guess a hidden five-letter word in six tries."""

from plural import App, State, action, initial


class Game(State):
    secret: str = initial("", description="The hidden five-letter word.")
    remaining: int = 6
    solved: bool = False


class Wordle(App[Game]):
    """Guess a hidden five-letter word in six tries."""

    def reset(self, initial_state):
        super().reset(initial_state)
        return "6 guesses left. Guess any five-letter word."

    @action
    def guess(self, word: str) -> str:
        """Guess one word. + is correct, ? is elsewhere in the word, - is absent."""
        word = word.strip().lower()
        if len(word) != 5 or not word.isalpha():
            raise ValueError("guess exactly five letters")
        marks = " ".join(
            "+" if letter == self.state.secret[i] else "?" if letter in self.state.secret else "-"
            for i, letter in enumerate(word)
        )
        self.state.remaining -= 1
        self.state.solved = word == self.state.secret
        status = "solved" if self.state.solved else f"{self.state.remaining} guesses left"
        return f"{word}  {marks}\n{status}"

    def terminated(self) -> bool:
        return self.state.solved or self.state.remaining <= 0
```

`Game` is the App's **State**, and the Agent never sees it. `initial()` marks `secret`
as a field that each Task sets. The model reads the docstring of `guess`. It sees only
what `guess` returns or raises. The App grades nothing.

## 4. Describe the Environment

An **Environment** is the App, where it runs, and the limits on each attempt. Write
its README first:

```bash
echo "Guess a hidden five-letter word in six tries." > environments/wordle/README.md
```

Then replace `environments/wordle/environment.yaml` with:

```yaml
# environments/wordle/environment.yaml
name: wordle
description: Guess a hidden five-letter word in six tries.
overview: Each guess is marked correct, present, or absent. The secret stays on State.
python: environment.py:Wordle
readme: README.md
limits:
  max_turns: 6
  max_seconds: 120
```

The Environment names no **Runtime**, so each Trial runs in its own Docker container.
There the App runs as its own OS user, which the Agent can't read. The first run takes
longer while Docker gets the image. If Docker isn't running, Plural runs the game on
this machine instead. It says why, and that those Trials can't be Verified.

Check the Environment. Validation prints the one tool that the Agent sees, `guess`:

```bash
plural env validate wordle
```

## 5. Write a Verifier

A **Verifier** decides what counts as good work. Create one:

```bash
plural verifier init solved --type code
```

A Verifier declares **checks**. Replace `verifiers/solved/verifier.yaml` with one
pass/fail check. With `gate: true`, the check is a **gate**, which every attempt must
pass:

```yaml
# verifiers/solved/verifier.yaml
name: solved
version: 0.1.0
type: code
run: verify.py
checks:
  - name: solved
    pass_fail: true
    gate: true
    description: The secret word was found within six guesses.
```

Then replace `verifiers/solved/verify.py` with:

```python
# verifiers/solved/verify.py
"""Grade the game from its final State."""

from plural import Episode


def check(episode: Episode) -> dict[str, bool]:
    """Read the final State, which the Agent never saw."""
    return {"solved": bool(episode.state.get("solved"))}
```

`check` returns a value for each check. It grades what happened, not what the model
claims. Plural computes the
**score** from the checks, and a Benchmark ranks on the score. See
[how checks make a score](project/verifiers.md#checks).

## 6. Write two Tasks

A **Task** is one problem for the Agent. Here, each Task is one puzzle with its own
secret:

```bash
for word in crane slate; do
  plural task init $word --environment wordle --verifier solved
  echo "Guess the hidden five-letter word. Use the marks from each guess to choose the next." > tasks/$word/instruction.md
done
```

Then set each secret. Replace `tasks/crane/task.yaml` with:

```yaml
# tasks/crane/task.yaml
name: crane
instructions: instruction.md
environment: wordle
verifiers:
  - solved
initial_state:
  secret: crane
```

The `initial_state` field sets the App's `secret`. Write the same file for `slate`,
and check both Tasks:

```bash
sed 's/crane/slate/' tasks/crane/task.yaml > tasks/slate/task.yaml
plural task validate crane
plural task validate slate
```

## 7. Group the Tasks into a Benchmark

A **Benchmark** is a fixed set of Tasks and the rules for ranking results:

```bash
plural benchmark init wordle
echo "Two Wordle puzzles. A score is the share solved in six guesses." > benchmarks/wordle/README.md
```

Replace `benchmarks/wordle/benchmark.yaml` with:

```yaml
# benchmarks/wordle/benchmark.yaml
name: wordle
description: Two Wordle puzzles.
purpose: Whether an Agent can use feedback to find a hidden word.
tasks: [crane, slate]
scoring:
  description: Share of puzzles solved within six guesses.
```

```bash
plural benchmark validate wordle
```

Validation also checks two things. An Agent that does nothing must fail, and no answer
key may be visible to the Agent.

## 8. Sign in and run it

By default, the model calls go through Plural's gateway, on your Plural account. Sign
up at [pluralintel.com](https://pluralintel.com), then sign in through the browser:

```bash
plural auth login
```

The login creates an API key for one organization. Plural keeps the key in your OS
keyring or user config folder, never in a project. In CI, set `PLURAL_API_KEY`
instead. A project key is best there, because it reaches only one project. Model calls
are billed to your credits at the provider's price.

Your own provider key or a local model works the same way, with no Plural account.
Point an Agent at it, as in [Use your own endpoint](project/agents.md#use-your-own-endpoint).
Its Trials show Not verified, because Plural has no copy of the model calls.

A **Job** runs the Benchmark. Each attempt at one Task is a **Trial**:

```bash
plural run --benchmark wordle --model openai/gpt-5.6-luna
```

The command prints one line per Trial with its score. Then it prints a summary, which
includes "Not verified: not recorded". That is expected here, because Plural records
a run only once the folder is connected, in step 9. Look closer with these commands:

```bash
plural job show <job-id>        # each Trial, its status and score
plural trial show <trial-id>    # the score, each check, and the logs
plural job inspect <job-id>     # why each failed Trial failed
```

Add `--dry-run` to preview a run without calling a model. `plural model list` shows
the other models. Plural saves the Job under `.plural/jobs/`, and
`plural job rerun <job-id>` repeats it with exactly the same inputs.

## 9. See it in the web app

Connect this folder to a private hosted project once, then run again:

```bash
plural init wordle --push
plural run --benchmark wordle --model openai/gpt-5.6-luna
```

The `--push` option registers the folder as a hosted project. It changes nothing on
your machine. When you are signed in, `plural run` records every run of a connected
project. Use `--no-record` to keep a run local.

The Job still runs on your machine, and Plural records it as it runs. The summary now
says "Not verified: waiting for Plural's checks". Once pluralintel.com has checked the run, its
Trials show **Verified**. Open **Jobs** at [pluralintel.com](https://pluralintel.com) to
see each Trial's guesses, checks, and cost. Nothing becomes public. To run Trials in cloud sandboxes, see
[Track runs and run in the cloud](platform/runs.md).

## Start from what you have

Inside a project, one command turns a system you have into an Environment. It also
writes a starter Task and Verifier:

| You start with | Run |
| --- | --- |
| An MCP server | `plural env app add NAME --mcp URL_OR_COMMAND` |
| An HTTP API | `plural env app add NAME --openapi SPEC`, one action per operation |
| Your agent's traces | `plural env app add NAME --traces FILE`, a replay App, one Task per trace, and a Benchmark |

```bash
plural env app add office --mcp "npx -y @modelcontextprotocol/server-memory"
plural run --task office-first --model openai/gpt-5.6-luna
```

The starter Task calls one read-only tool, so it is safe against a live system. Then
replace it with the work you want to measure. See
[Connect an MCP server](guides/connect-mcp-server.md),
[Start from a system](start/from-a-system.md), and
[Start from traces](start/from-traces.md).

## Next

[Core concepts](getting-started/concepts.md) explains each word you met here. Then
[Your first project](tutorials/support-queue.md) builds a complete project and runs
several Agents on it.
