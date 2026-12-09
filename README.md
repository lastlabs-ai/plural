<p align="center">
  <a href="https://pluralintel.com">
    <picture>
      <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/lastlabs-ai/plural/main/.github/assets/logo-dark.svg">
      <img alt="Plural" src="https://raw.githubusercontent.com/lastlabs-ai/plural/main/.github/assets/logo-light.svg" width="300">
    </picture>
  </a>
</p>

<h3 align="center">Turning intelligence into measurable outcomes</h3>

<p align="center">
  <a href="https://pypi.org/project/plural/"><img alt="PyPI" src="https://img.shields.io/pypi/v/plural?color=6a30a8"></a>
  <a href="https://pypi.org/project/plural/"><img alt="Python" src="https://img.shields.io/pypi/pyversions/plural"></a>
  <a href="https://github.com/lastlabs-ai/plural/actions/workflows/ci.yml"><img alt="CI" src="https://github.com/lastlabs-ai/plural/actions/workflows/ci.yml/badge.svg"></a>
  <a href="LICENSE"><img alt="License" src="https://img.shields.io/badge/license-Apache--2.0-blue"></a>
</p>

<p align="center">
  <a href="https://pluralintel.com/docs/getting-started">Quickstart</a> |
  <a href="https://pluralintel.com/docs">Docs</a> |
  <a href="https://github.com/lastlabs-ai/plural/tree/main/examples">Examples</a> |
  <a href="https://pluralintel.com">pluralintel.com</a>
</p>

---

Plural evaluates AI agents on the work you care about. You describe the systems an
agent works with, write Tasks and the Verifiers that score them, and run any agent on
them: a model with Plural's built-in loop, Claude Code or Codex, or an agent you already
run as your own service. Every Trial keeps its full record, and when an agent fails,
Plural's Inspector finds the step where it went wrong and tests why.

- **Local or hosted.** Keep your evals in a folder and run them on your machine, or
  record them in a private project at [pluralintel.com](https://pluralintel.com) to
  compare runs with your team.
- **Runs where you need it.** On your machine, in Docker, or in remote sandboxes such as
  [Daytona](https://www.daytona.io) (`pip install "plural[daytona]"`).

## Get started

You need Python 3.10 or newer. Sign in to [pluralintel.com](https://pluralintel.com)
and run in a bound project with Docker running, and your Trials come out Verified with
nothing to configure. Your own provider keys,
[your own endpoint](https://pluralintel.com/docs/project/agents#use-your-own-endpoint),
or a model on your machine work just as well, with no account needed; their Trials say
Not verified and why.

```bash
pip install "plural[mcp]"
plural auth login

plural init my-eval && cd my-eval
plural env init support-desk
plural run --task support-desk-first --model openai/gpt-5.6-luna
```

```text
Running task/support-desk-first with gpt-5.6-luna (openai/gpt-5.6-luna) locally: 1 Trial, 1 at a time (auto: every Trial at once).
  [1/1] trl_6523ca3f8db536eaa894d2fb  support-desk-first  succeeded  score=1.000  | 1 succeeded, 0 failed, mean 1.000
Job job_168352e303f3330932a452c6 succeeded.
  gpt-5.6-luna: mean score 1.000 over 1 Trial, 1 succeeded, coverage 100%
```

That's a full measurement: `plural env init` wrote a small support desk (an
**Environment**), one assignment in it (a **Task**), and the code that grades it (a
**Verifier**), and `plural run` scored a model on it. Try another model with
`--model`, see what happened with `plural job show <job-id>`, then make it yours: the
run first lists each `PLURAL-TODO` in the new files, an example for you to replace.

## Or write it in Python

An App is a class whose actions are the agent's tools:

```python
# wordle.py
from plural import App, Environment, Runtime, State, action, initial

class Game(State):
    secret: str = initial("", description="The hidden word.")
    guesses: int = 0
    solved: bool = False

class Wordle(App[Game]):
    """Guess a hidden five-letter word."""

    @action
    def guess(self, word: str) -> str:
        """Guess a word. + is right, ? is elsewhere, - is absent."""
        secret = self.state.secret
        self.state.guesses += 1
        self.state.solved = word == secret
        return " ".join("+" if a == b else "?" if a in secret else "-" for a, b in zip(word, secret))

    def terminated(self) -> bool:
        return self.state.solved or self.state.guesses >= 6

environment = Environment(name="wordle", apps=[Wordle()], runtime=Runtime.local())
```

A Task sets the hidden State, and a Verifier, kept in its own file so the agent can't
read it, scores the result:

```python
# run.py
from plural import Agent, Check, CodeVerifier, Episode, Job, Task
from wordle import environment

def solved(episode: Episode) -> dict[str, bool]:
    return {"solved": episode.state["solved"]}

task = Task(
    name="crane",
    instructions="Find the hidden five-letter word.",
    environment=environment,
    initial_state={"secret": "crane"},
    verifiers=[
        CodeVerifier(name="solved", run=solved, checks=[Check(name="solved", pass_fail=True)])
    ],
)
result = Job(task, agents=[Agent(model="openai/gpt-5.6-luna")]).run()  # after plural auth login
print(result.aggregates[0].mean_score)
```

For a training loop, step the same Environment yourself, Gym-style. Rewards come
from Verifiers only in training; an evaluation ranks on the score:

```python
observation, info = environment.reset(initial_state={"secret": "crane"}, seed=0)
observation, reward, terminated, truncated, info = environment.step("guess", word="trace")
# {'text': '- + + ? +'} 0.0 False False
```

## The vocabulary

| | |
| --- | --- |
| **App** | One system the agent works with. Its actions are the agent's tools; its State stays hidden. |
| **Environment** | Apps, plus where they run and the episode's limits. |
| **Task** | One assignment in an Environment, with its starting State. |
| **Verifier** | The grader: `check` scores the finished episode and reports its Metrics. |
| **Agent** | A model, its instructions, and the harness that drives it. |
| **Benchmark** | A versioned set of Tasks and the rules for ranking results. |
| **Job / Trial** | A run of Agents on a Task or Benchmark / one attempt, with its full record. |

## See it in the web app

Connect your project folder to a private hosted project once, then add `--record` to
any run to see its Trials, trajectories, and costs at [pluralintel.com](https://pluralintel.com),
and to rank Agents on a Benchmark. Jobs run on your machine, or in a cloud sandbox with
`--detach`, and nothing is ever made public.

```bash
plural init my-eval --push         # from inside my-eval
plural run --task support-desk-first --model openai/gpt-5.6-luna --record
```

Runs are recorded once the starter's `PLURAL-TODO` examples are replaced.

## Learn more

- [Quickstart](https://pluralintel.com/docs/getting-started), then [Core concepts](https://pluralintel.com/docs/getting-started/concepts).
- [Your first project](https://pluralintel.com/docs/tutorials/support-queue): a support queue that runs offline with a scripted agent.
- [Bring your own agent](https://pluralintel.com/docs/guides/connect-external-agent): benchmark an agent that runs as your own service.
- [Run an evaluation](https://pluralintel.com/docs/running/jobs), [the Trial record](https://pluralintel.com/docs/running/trials), and [finding out why an Agent fails](https://pluralintel.com/docs/running/inspector).
- [CLI reference](https://pluralintel.com/docs/cli/evaluation) and [Python API](https://pluralintel.com/docs/reference/api).
- [Examples](https://github.com/lastlabs-ai/plural/tree/main/examples) and the [changelog](CHANGELOG.md).

## Development

```bash
uv sync --group dev --group docs
uv run ruff check . && uv run mypy src
uv run pytest tests/unit tests/contract
uv run python scripts/run_examples.py
uv run python scripts/check_docs.py
```

## License

[Apache-2.0](LICENSE)
