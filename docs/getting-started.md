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
and open the results in the web app. Every block can be pasted as it is, and you need
an account only at step 8. [Core concepts](getting-started/concepts.md) explains the
words. Already have a system or traces? See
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

`[mcp]` lets Plural run MCP servers. Other extras: `daytona` for the Daytona Runtime
and `keyring` to keep credentials in your OS keyring. In a uv project, use
`uv add "plural[mcp]>=0.22.1"`.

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

`Game` is the App's **State**, its private truth, which the Agent never sees;
`initial()` marks `secret` as a field each Task sets. The model reads `guess`'s
docstring and sees only what it returns, or the `ValueError` message. The App grades
nothing; that is the Verifier's job.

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

Then write its README and check it:

```bash
echo "Guess a hidden five-letter word in six tries." > environments/wordle/README.md
plural env validate wordle
```

It prints the content hash and the one tool the Agent sees, `guess`. The `local`
**Runtime** runs the game on your machine as a trusted subprocess.

## 5. Write two Tasks

A **Task** is one problem to solve. Each Wordle Task is one puzzle, with its own secret:

```bash
for word in crane slate; do
  plural task init $word --environment wordle --verifier solved
  echo "Guess the hidden five-letter word. Use the marks from each guess to choose the next." > tasks/$word/instruction.md
  printf 'name: %s\ninstructions: instruction.md\nenvironment: wordle\nverifiers:\n  - solved\ninitial_state:\n  secret: %s\n' $word $word > tasks/$word/task.yaml
done
```

Each `task.yaml` names the Environment and Verifier, and `initial_state` sets the
App's `secret`, so the Agent sees only the instructions and what each guess returns.

## 6. Write a Verifier

A **Verifier** decides what counts as good work. Create one:

```bash
plural verifier init solved
```

Replace `verifiers/solved/verify.py` with:

```python
"""Score 1 when the secret was guessed."""

from plural import Episode, VerifierOutput


def check(episode: Episode) -> VerifierOutput:
    """Read the final State, which the Agent never saw."""
    solved = bool(episode.state.get("solved"))
    used = 6 - int(episode.state.get("remaining", 6))
    return VerifierOutput(score=float(solved), evidence=[f"solved={solved} after {used} guesses"])
```

`check` grades what actually happened, not the model's claim that it won. Its
**score** is what a Benchmark ranks on. A Verifier can also declare
[Metrics and gates](project/verifiers.md#declare-metrics).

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

Validation also checks that a do-nothing Agent fails, and that no answer key is in a
file the Agent can see.

## 8. Sign in and run it

Calling a model needs an account. Sign up at [pluralintel.com](https://pluralintel.com)
(during early access, an invitation from your organization skips the waitlist). The
short tour ends by creating an **API key**, shown once. Sign in with it; it is stored
in your user config folder, never in a project:

```bash
plural auth login --api-key-stdin
```

Without a flag, `plural auth login` signs in through the browser; `plural auth status`
checks it. In CI, set `PLURAL_API_KEY`. A login acts for one organization; to switch,
select another in the web app and log in again.

Model calls are billed to your credits at the provider's price. A **Job** runs the
Benchmark; each attempt at one Task is a **Trial**:

```bash
plural run --benchmark wordle --model openai/gpt-5.6-luna
```

```text
  [1/2] trl_a3c4c32fe982f553d6eaf682  crane  succeeded  score=1.000  | 1 succeeded, 0 failed, mean 1.000
  [2/2] trl_7141ed163cc5f72c17a5c3a4  slate  succeeded  score=1.000  | 2 succeeded, 0 failed, mean 1.000
Job job_a9ecd47fc78ca7293e5bc68a succeeded.
```

The model played both puzzles through `guess`, and the Verifier scored each one:

```bash
plural job show <job-id>        # each Trial, its status and score
plural trial show <trial-id>    # the score, the Verifier's evidence, and the logs
plural job inspect <job-id>     # why each failed Trial failed
```

`plural model list` shows other models, and `--dry-run` shows what a run would do
without calling one. The Job is saved under `.plural/jobs/`, and
`plural job rerun <job-id>` repeats it with exactly the same inputs.

## 9. See it in the web app

Connect this folder to a private hosted project once, then run with `--record`:

```bash
plural init wordle --push
plural run --benchmark wordle --model openai/gpt-5.6-luna --record
```

`--push` registers the folder as a hosted project; nothing local is overwritten.
`--record` still runs here, and records the Job as it runs. Open **Jobs** at
[pluralintel.com](https://pluralintel.com) to see each Trial's score, every guess, the
evidence, and the cost. Nothing becomes public.

To run each Trial in a cloud sandbox, set the Environment's `runtime` to
`provider: daytona` and run the same command. Sandboxes start on Plural's Daytona
account and are billed to your credits. Trials on `local` are unverified; see
[Track runs and run in the cloud](platform/runs.md).

## Start from what you have

You don't have to write an App from scratch. Inside a project, one command creates an
Environment with a starter Task and Verifier that run at once:

| You start with | Run |
| --- | --- |
| Nothing yet | `plural env init NAME`, a FastMCP server to fill in (`--python` for an `App` class) |
| An MCP server | `plural env app add NAME --mcp URL_OR_COMMAND` |
| An HTTP API | `plural env app add NAME --openapi SPEC`, one action per operation |
| An agent's traces | `plural env app add NAME --traces FILE`, a replay App, one Task per trace, and a Benchmark |

```bash
plural env app add office --mcp "npx -y @modelcontextprotocol/server-memory"
plural run --task office-first --model openai/gpt-5.6-luna
```

The starter Task asks the Agent to call one read-only tool, and a model judges the
answer, so it is safe against a live system. Then replace it with the work you want to
measure, and the judge with a Verifier that queries the system:
[Connect an MCP server](guides/connect-mcp-server.md),
[Start from a system](start/from-a-system.md), and
[Start from traces](start/from-traces.md) show how. Run `plural env app add` again to
add another App to the same Environment.

## Next

Read [Core concepts](getting-started/concepts.md), then build the
[support queue](tutorials/support-queue.md), or
[connect an External Agent](guides/connect-external-agent.md) you already run.
