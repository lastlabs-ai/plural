# Working in this repository

`README.md` covers what Plural is, and `CONTRIBUTING.md` covers setup, the checks CI runs,
and the definition of done for a public symbol. This file covers the conventions that are
easy to violate: what is generated, where the docs are published, and which words mean
what.

## Generated files: never edit these by hand

CI fails on drift in every one of these, so regenerate rather than patch.

| File | Command |
| --- | --- |
| `src/plural/schemas/trace.v3.json`, `schemas/trace.v3.json`, `docs/schemas/trace.v3.json` | `uv run python scripts/generate_trace_schema.py` |
| `src/plural/schemas/packages/**` | `uv run python scripts/generate_package_schemas.py` |
| The reference section of `docs/cli/evaluation.md` | `uv run python scripts/generate_cli_reference.py` |
| `docs/reference/fields.md`, `docs/assets/project-schemas.json` | `uv run python scripts/generate_docs_fields.py` |
| `docs/reference/api.md` | `uv run python scripts/generate_docs_api.py` |
| `docs/assets/first-project.zip` | `uv run python scripts/sync_docs_starter.py` |

Each takes `--check` to report drift without writing. CI also runs
`uv run mypy --strict src/plural tests/typing/consumer.py` and the test suite on every
supported Python, from 3.10 up, so code under `examples/` must run on 3.10 too.

## Docs and examples are published elsewhere

`docs/` is the canonical product documentation. pluralintel.com mirrors it, along with
the six projects in `examples/`, so a page or example changed here changes the website
at the next sync. `scripts/check_docs.py` validates every page's frontmatter, internal
links and anchors, the CLI commands in `bash` fences, and that every page is reachable
from the navigation.

Every example runs in CI through `scripts/run_examples.py`, which maps each one to the
tests that exercise it and fails on an example without any. A new example needs an
entry there. `wordle` and `shopkeeper` are test fixtures under `tests/fixtures/`, not
examples.

CI splits the tests into four shards and the examples into three (`--shard i/n`), which
pytest-split balances by the times in `.test_durations`. After adding or removing many
tests, or making some much slower, refresh that file and commit it. Time it on CI's
runners: run the *Test durations* workflow (it also runs weekly) and take its
`test-durations` artifact. `uv run python scripts/update_test_durations.py` does the
same locally, but a laptop's times balance CI's shards badly. A stale file still runs
every test; only the shards' balance suffers. A PR that changes only `docs/**`, root
`*.md` files or `CHANGELOG.md` skips the tests, the examples and the re-score image;
the docs job then runs the test files that read `docs/`, listed in `ci.yml`. A new test
that reads `docs/` belongs in that list.

CI's `pluralintel` job builds the hosted platform against the commit under test and
runs the backend tests that drive this Plural against the server (all of them on
`main`). The server rebuilds and hashes what the CLI pushes, so a change to a model's
serialization, a CLI prompt or a push can break the platform without failing a test
here. It needs the `PLURALINTEL_READ_TOKEN` secret and is skipped without it.

PR and `main` CI must be deterministic: a test there passes or fails the same way on
every run, however loaded the runner. A test whose outcome depends on real elapsed
time, such as a sped-up live run, real sleeps raced against a deadline, or several
processes racing, is marked `@pytest.mark.slow` and runs nightly. Better, give the
code a clock the test controls (as `AppHost._turn_clock` does for turn limits) and keep
the test fast.

## Vocabulary

The core vocabulary (Task, Verifier, score, reward, App, Environment, Harness, Agent,
Benchmark, Job, Trial) is defined in `docs/reference/glossary.md`. Two distinctions are
load-bearing everywhere: a **score** is what Plural computes from the Verifiers' checks,
the mean of the applicable pass/fail and scale checks, and what a Benchmark ranks on by
default; and a **reward** is credit on one step of a trajectory,
recorded in a training Job's reward ledger, which never reaches a score.
Nothing a Verifier computes, and no State or answer key, may reach the Agent or its
Harness.

### Evaluation vocabulary

These words belong to the evaluation foundation (`docs/specs/plural-spec.md` in
pluralintel), which is being built in milestones. Its rule: every feature is a field on
an existing primitive, a verb in that primitive's existing command group, or an agent
built on Plural. No new resource kinds and no new top-level command groups. Use these
words, and only these, for the things they name. Keep the glossary's "Evaluating and
improving an Agent" section in step.

- A **metric** is a named measurement on a Trial: each of its Verifiers' checks, and the
  built-in `cost_usd`, `latency_seconds`, `turns`, `total_tokens`, and `succeeded`. A
  check is `pass_fail`, a `scale` with described `levels`, or a `number` with a unit;
  its values come from a code Verifier's `run`, a judge, or a review. A **running
  metric** is a `number` check with `over_time`, filled by `measure` after each step and
  never scored. `None` means not applicable. Metrics are measurements, not credit: they
  never enter the reward ledger.
- A **gate** is a check with `gate: true`. A Trial **passes** when every applicable
  gate passes; with none applicable it is **not judged** (`passed` is `None`).
- **Success rate** is the share of Trials whose score reached the success threshold.
  **Pass rate** is the share of judged Trials that passed every gate. Never use one
  word for the other.
- **Score** keeps its meaning: the mean of the applicable pass/fail and scale checks on
  a Trial (`Trial.score`). `primary_metric` may name any declared metric instead.
- **Reward** keeps its meaning: credit for one action, in `rewards.jsonl`. A reward is
  never a metric, and a metric is never a reward.
- A Benchmark's **held-out** Tasks (`heldout:`) are kept back for confirmation.
  Diagnosis never looks at them, and their results stay hidden until revealed. Each run
  against them, and each reveal, is a **peek**, and is counted.
- Every Trial and Job shows **Verified** or **Not verified**, and Not verified always
  says why in plain words with the fix. Underneath are three facts computed from how
  the Trial ran: **isolation** (`sandbox`, `os_user`, `external`, `none`), **model
  calls** (`plural_gateway`, `direct`), and **record** (`attested`, `unattested`).
  Verified is `sandbox`, `os_user` or `external` + `plural_gateway` + `attested`. An
  External Agent is always `external`, and gets `plural_gateway` only when its model
  calls use the per-Trial gateway key its episode carries. Only the hosted platform
  attests a record, after registering the Trial up front, matching its calls against
  the gateway's hash-chained per-Trial log, and re-running its code Verifiers with the
  Trial's own Plural version. Published results take only `sandbox` +
  `plural_gateway` + `attested` Trials. Nothing else is blocked or ranked lower: own
  keys and local models are first-class.
- A **checkpoint** is everything needed to restart a Trial exactly as it stood after
  step *k*: each App's State and RNG state, the workspace, the host counters, the
  Environment clock, and the Agent's context.
- A **fork** is a Trial started from another Trial's checkpoint, by another Agent or, as
  a **control**, by the original Agent.
- A **change** is one thing a fork alters at the fork point other than the Agent (an
  observation, a message, the next action), registered with `@change("name")`. A fork
  with a change is **diagnostic**: it explains a cause, and is never shipped.
- The **Inspector** is Plural's investigating agent, an Agent built on Plural with
  read-only evidence tools over a Job and forks as experiments.
- A **finding** is the Inspector's conclusion about one failed Trial: the critical step,
  a cause dimension (model, context, tools, instructions, Harness, environment, grader,
  task, integrity, or one a project adds), the cause, the evidence, the forks that
  tested it, and a status (`confirmed`, `inferred`, `refuted`, `inconclusive`).

In code: `Check` (each compiles to a `MetricSpec`), `Checkpoint`, `ForkSpec`, and `Finding`. A fix is a new Agent
revision, never a resource of its own.

### Writing docs

Every page follows `docs/STYLE.md`, and `scripts/lint_docs.py` checks it in CI. In prose,
capitalize only the primitives (App, Environment, Runtime, Harness, Agent, Task,
Verifier, Benchmark, Job, Trial) and State and Inspector. Checkpoint, fork, finding,
metric, score, reward, gate, episode, and check stay lowercase; the class names
(`Checkpoint`, `Finding`) are code. An integrity problem on a Trial is an **integrity
flag**, never a finding.
