---
route: /docs/getting-started
title: Quickstart
order: 20
description: "Install Plural, build a small Wordle Benchmark, score a model on it, and see the run in the web app. Or start from an MCP server, an HTTP API, or traces."
audience: all
nav: true
nav_group: Start
---
# Quickstart

In about twenty minutes you'll build a small Wordle game, score a model on two puzzles,
and open the results in the web app. Every block pastes as it is; you need an account
only at step 8. Already have a system or traces? See
[Start from what you have](#start-from-what-you-have).

## 1. Install

You need Python 3.10 or newer:

:::tabs
:::tab pip
```bash
python -m pip install "plural[mcp]>=0.22.1"
```
:::tab uv
```bash
uv tool install "plural[mcp]>=0.22.1"
```
:::

`[mcp]` lets Plural run MCP servers; `daytona` adds the Daytona Runtime and `keyring`
the OS keyring. In a uv project, use `uv add "plural[mcp]>=0.22.1"`.

## 2. Create a project

A project is a folder that holds everything you build:

```bash
plural init wordle
cd wordle
plural env init wordle --python --bare
```

This writes a template Environment in `environments/wordle/`. `--bare` leaves out the
starter Task and Verifier, since you'll write your own.

## 3. Write the game

An **App** is a system the Agent works with, and its **actions** are the Agent's
moves. Replace `environments/wordle/environment.py` with:

```python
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

`Game` is the App's **State**, which the Agent never sees; `initial()` marks `secret`
as a field each Task sets. The model reads `guess`'s docstring and sees only what it
returns or raises. The App grades nothing.

## 4. Describe the Environment

An **Environment** is the App plus where it runs. Replace
`environments/wordle/environment.yaml` with:

```yaml
name: wordle
description: Guess a hidden five-letter word in six tries.
overview: Each guess is marked correct, present, or absent. The secret stays on State.
python: environment.py:Wordle
readme: README.md
runtime:
  provider: local
limits:
  max_turns: 6
  max_seconds: 120
```

The `local` **Runtime** runs the game on your machine as a trusted subprocess. Write
its README and check it; validation prints the one tool the Agent sees, `guess`:

```bash
echo "Guess a hidden five-letter word in six tries." > environments/wordle/README.md
plural env validate wordle
```

## 5. Write two Tasks

A **Task** is one problem to solve; here, one puzzle with its own secret:

```bash
for word in crane slate; do
  plural task init $word --environment wordle --verifier solved
  echo "Guess the hidden five-letter word. Use the marks from each guess to choose the next." > tasks/$word/instruction.md
  printf 'name: %s\ninstructions: instruction.md\nenvironment: wordle\nverifiers:\n  - solved\ninitial_state:\n  secret: %s\n' $word $word > tasks/$word/task.yaml
done
```

Each `task.yaml` names the Environment and Verifier, and `initial_state` sets the
App's `secret`.

## 6. Write a Verifier

A **Verifier** decides what counts as good work:

```bash
plural verifier init solved --type code
```

A Verifier is a list of **checks**. Replace `verifiers/solved/verifier.yaml` with one
pass/fail check that every attempt must pass, a **gate**:

```yaml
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

and `verifiers/solved/verify.py` with:

```python
"""Grade the game from its final State."""

from plural import Episode, VerifierOutput


def check(episode: Episode) -> VerifierOutput:
    """Read the final State, which the Agent never saw."""
    solved = bool(episode.state.get("solved"))
    used = 6 - int(episode.state.get("remaining", 6))
    return VerifierOutput(checks={"solved": solved}, evidence=[f"solved={solved} after {used} guesses"])
```

`check` grades what happened, not the model's claim that it won. Plural computes the
**score** a Benchmark ranks on from the checks; see [Checks](project/verifiers.md#checks).

## 7. Group the Tasks into a Benchmark

A **Benchmark** is a fixed set of Tasks and the rules for ranking results:

```bash
plural benchmark init wordle
```

Replace `benchmarks/wordle/benchmark.yaml` with:

```yaml
name: wordle
description: Two Wordle puzzles.
purpose: Whether an Agent can use feedback to find a hidden word.
tasks: [crane, slate]
scoring:
  metric: Success rate
  description: Share of puzzles solved within six guesses.
```

```bash
echo "Two Wordle puzzles. A score is the share solved in six guesses." > benchmarks/wordle/README.md
plural benchmark validate wordle
```

Validation also checks that a do-nothing Agent fails and that no answer key is visible
to the Agent.

## 8. Sign in and run it

Calling a model needs an account. Sign up at [pluralintel.com](https://pluralintel.com),
then sign in through the browser. The API key it mints is kept in your OS keyring or
user config folder, never in a project:

```bash
plural auth login
```

In CI, set `PLURAL_API_KEY` instead, ideally to a project key: one that reaches only
that project. A login acts for one organization. Model calls are billed to your credits
at the provider's price. A **Job** runs the Benchmark; each attempt at one Task is a
**Trial**:

```bash
plural run --benchmark wordle --model openai/gpt-5.6-luna
```

It prints one line per Trial with its score, then the Job's id. Then:

```bash
plural job show <job-id>        # each Trial, its status and score
plural trial show <trial-id>    # the score, the Verifier's evidence, and the logs
plural job inspect <job-id>     # why each failed Trial failed
```

`--dry-run` previews a run without calling a model, and `plural model list` shows
other models. The Job is saved under `.plural/jobs/`; `plural job rerun <job-id>`
repeats it with exactly the same inputs.

## 9. See it in the web app

Connect this folder to a private hosted project once, then run again:

```bash
plural init wordle --push
plural run --benchmark wordle --model openai/gpt-5.6-luna
```

`--push` registers the folder as a hosted project without changing anything local.
`plural run` records by default in a bound project when you're signed in; use
`--no-record` to keep a run local. The Job still runs here and is recorded as it runs; open **Jobs** at
[pluralintel.com](https://pluralintel.com) to see each Trial's guesses, evidence, and
cost. Nothing becomes public. To run Trials in cloud sandboxes, see
[Track runs and run in the cloud](platform/runs.md).

## Start from what you have

Inside a project, one command turns a system you have into an Environment with a
starter Task and Verifier:

| You start with | Run |
| --- | --- |
| An MCP server | `plural env app add NAME --mcp URL_OR_COMMAND` |
| An HTTP API | `plural env app add NAME --openapi SPEC`, one action per operation |
| An agent's traces | `plural env app add NAME --traces FILE`, a replay App, one Task per trace, and a Benchmark |

```bash
plural env app add office --mcp "npx -y @modelcontextprotocol/server-memory"
plural run --task office-first --model openai/gpt-5.6-luna
```

The starter Task calls one read-only tool, so it is safe against a live system. Then
replace it with the work you want to measure; see [Connect an MCP server](guides/connect-mcp-server.md),
[Start from a system](start/from-a-system.md), and
[Start from traces](start/from-traces.md).

## Next

[Core concepts](getting-started/concepts.md) explains each word you met here. Then
[Your first project](tutorials/support-queue.md) walks through a complete project with
several Agents.
