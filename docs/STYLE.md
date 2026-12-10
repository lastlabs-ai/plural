---
route: /docs/STYLE
title: Documentation style
order: 1960
description: The rules every Plural documentation page follows, and the lint that checks them in CI.
audience: maintainers
nav: false
---

# Documentation style

People and AI coding tools both learn Plural from these docs. Every page follows the rules on
this page. A lint checks most of them in CI:

```bash
uv run python scripts/lint_docs.py
```

The lint prints each problem with its page and line. The rules it applies are in
`scripts/docs_lint.yml`. Reviewers check the rules that the lint can't check.

## 1. Write simplified technical English

Write in the spirit of ASD-STE100, in American English.

- Keep sentences short. Aim for 20 words or fewer. The lint warns above 20 words and
  fails above 25.
- Use the active voice. Write "The Verifier scores the Trial", not "The Trial is
  scored".
- Give one instruction in each sentence.
- Write each step as a command: "Run `plural run`", not "You can now run `plural run`".
- Use American spelling: "behavior", "canceled", "labeled".
- Don't use idioms, phrasal verbs, or marketing words. Write "start", not "spin up".
  Write "by default", not "out of the box". Delete "simply", "just", "easily", and
  "powerful".
- Don't use Latin abbreviations. Write "for example", not "e.g.". Write "through",
  not "via".
- Use the present tense. Write "Plural records the Job", not "Plural will record the
  Job".
- Say "you" to the reader.

## 2. Use one word for one thing

Each word in the [glossary](reference/glossary.md) means exactly what the glossary
says, on every page. Don't use another word for it, and don't use it for anything
else.

- **Capitalize the primitive names:** App, Environment, Runtime, Harness, Agent, Task,
  Verifier, Benchmark, Job, and Trial. Also capitalize State and Inspector. A
  lowercase "task" is an error.
- **Keep these words lowercase:** score, reward, gate, episode, check, checkpoint,
  fork, finding, and metric. Class names such as `Checkpoint` are code.
- **Call a customer's own program "your agent" until it is connected.** Once it is
  connected, it is an External Agent. The lint allows "your agent" and "their agent".
- **Call an integrity problem on a Trial an "integrity flag".** A finding is always the
  Inspector's conclusion about a failed Trial.
- **Don't use synonyms.** Write "Task", not "test case". Write "Verifier", not
  "grader" or "scorer". Write "Trial", not "rollout". `docs_lint.yml` lists every
  banned synonym.
- **Find another word for a general meaning.** If you mean a web app, write "website".
  If you mean the service an External Agent runs, write "service".
- **Put literal values in code format.** Write commands, file names, fields, and
  values such as `eval` or `grader` as code. The lint ignores code.
- **Add new terms to the glossary first.** Every term the lint checks needs a
  glossary entry.

## 3. Put the short path first

A reader can stop after the first screen and succeed. Build each page in this order:

1. The H1, then one or two sentences that say what the page is for.
2. The smallest example that works: a command, a YAML file, or a Python snippet.
3. One or two sentences that say what the example did.
4. The details, under clear headings, from the most common case to the rarest.

Put details that most readers skip in a `:::details` block.

## 4. Make every example run

CI tests every command, YAML file, and Python snippet in the docs against the Plural
wheel that will be released:

```bash
uv run python scripts/check_doc_examples.py docs/project/tasks.md
```

Each page's examples run in order, in a scratch copy of one project. Name that project
at the top of the page, after the frontmatter. Use a project from `examples/`, or
`wordle` from `tests/fixtures/`:

```markdown
<!-- examples: quoting -->
```

A page without this line runs in an empty project. A page that builds its project from
nothing, such as the Quickstart, says `<!-- examples: walkthrough -->`. Then its shell
blocks run as written, in one scratch folder, and `cd` carries over between blocks.
Commands that need an account, a model, or the network print a note instead of
running. These include `plural auth login`, `plural run` without `--dry-run`, `pip`,
`uv`, and `npx`.

Follow these rules for each kind of example:

- **YAML:** Put the file's path on the first line, such as
  `# tasks/quote-001/task.yaml`. Plural loads and validates the resource. For part of a
  file, write `# part of tasks/quote-001/task.yaml`. The test merges it into the
  project's file and validates the result.
- **Python:** A block that starts with a file name, such as `# verify.py`, is written to
  that file. All other blocks on a page run in order as one script. Every name a block
  imports must exist.
- **Commands:** Every `plural` command must use real commands and options. In the
  page's project, `validate`, `show`, and `list` on a resource run, and so does
  `plural run` with `--dry-run`. Write placeholders in capitals, such as `TRIAL_ID`.
  A walkthrough block with a placeholder like `<job-id>` is only parsed.
- **Output:** Put output in a `text` block. The test doesn't run it.

A Python block that calls a model or the hosted platform can't run in CI. Put this line
before it, with the reason:

```markdown
<!-- example: not run, calls a model -->
```

The line works before a YAML or shell block too. The test still parses a block that
isn't run: it compiles Python and checks its imports, loads YAML, and checks every
`plural` command. It lists the block as not run. Keep these blocks few.

Make each example complete. Don't put `...` in code that a reader would copy. Use the
names in the page's project, such as `quote-bot` or `quote-001`. Use small, cheap
models, such as `openai/gpt-5.6-luna`.

## 5. Make every page stand on its own

Agents often read one page without the others. People arrive from search.

- Link to a term's page or glossary entry the first time a page uses it.
- Don't write "as mentioned above" or "see below". Link to the section.
- Don't assume the reader has read the previous page in the nav.

## Format

- Write headings in sentence case: "Run a Job", not "Run A Job".
- Use a numbered list for steps that happen in order. Use bullets for everything else.
- Use a table only for short facts. Put explanations in the text around it.
- Keep the docs within about 51,000 words. Before you add a section, look for one to
  shorten or remove.

## Before and after

This is the opening of "Checkpoints and forks" before the rewrite. It has sentences of
31 and 25 words. Its example comes after two paragraphs.

> A **Fork** continues a finished Trial from the moment after one of its steps. The
> world is put back exactly as it stood (every App's State and random number
> generators, the step and turn counters, and the Agent's workspace files) and an
> Agent carries on. You can ask "if the Agent had known the rounding rule at step 4,
> would it have quoted correctly?" without rerunning steps 1 to 4.
>
> A **Checkpoint** is that moment, everything needed to restart the Trial after step
> *k*. Plural builds one from the Trial's record whenever you fork.

This is the same opening after the rewrite. Its longest sentence has 15 words, and the
command comes second.

> A **fork** is a new Trial that starts after one step of a finished Trial. Use forks
> to test a cause without running the earlier steps again.
>
> ```bash
> plural trial fork trl_5adfefe943e4 --step 4 --agent quote-bot-v2 --attempts 3
> ```
>
> This command starts three Trials of `quote-bot-v2` after step 4. It also starts three
> control Trials of the original Agent from the same point.
>
> A **checkpoint** holds everything that a fork needs:
>
> - the State of each App, with its random number generators;
> - the turn counter and the elapsed time;
> - the files in the Agent's workspace;
> - the Agent's context, such as its messages so far.
>
> Plural builds the checkpoint from the Trial's record.
