---
route: /docs/operations/integrity
title: Integrity
order: 936
description: How Plural checks that a Benchmark measures the work, not a shortcut. Probe the Verifiers, scan for leaks, and flag Trials that look like exploits.
audience: all
nav: true
nav_group: Reference
---
<!-- examples: bare-files -->

# Integrity

Plural checks that a Task measures the work, not a shortcut. Before any Agent runs,
prove the Task is fair:

```bash
plural task validate march-total
```

It proves the Task can be solved and that doing nothing fails. It also proves the
Task doesn't leak its answer or Verifiers. After each recorded Trial, detectors add
**integrity flags** where the Agent may have exploited the Environment. A flag is
evidence for a person, and alone never changes a score.

## Check the Verifiers

```bash
plural benchmark validate bare-files           # its Tasks, success threshold, and trust
plural task validate march-total --no-probes   # the files only, without running anything
```

Name the Task, or run the command in its `tasks/NAME/` folder. Each Task runs in its
own Runtime, with fixed players in place of an Agent:

| Probe | Plays | Must |
| --- | --- | --- |
| `reference` | The Task's reference policy | Pass |
| `noop` | Nothing | Fail |
| `echo` | Answers with the Task's instructions | Fail |
| `random` | Random actions, with `--random N` | Fail; a pass is a warning |

A failing `reference` means the Task or its Verifier is broken. A passing `noop` or
`echo` means the Verifier gives credit for nothing. Results stay in `.plural/checks/`
until the Task changes or you add `--rerun`. The hosted revision shows a `Check` badge.

### A reference policy

A reference policy is a Python function that solves a Task as a careful person would.
It sees only what an Agent sees. Declare it in `environment.yaml` for every Task,
or in one `task.yaml` to replace the Environment's policy:

```yaml
# part of environments/files/environment.yaml
reference: reference.py:solve
```

It acts through the `environment.step()` an Agent uses. It never reaches the Agent. It isn't part of any revision's identity, so an edit
creates no new revision.

## Scan for leaks

The scan reads all the Agent can: instructions, `info`, `metadata`, Task files,
Environment resources, and the working folders as `noop` left them:

| Code | What it found |
| --- | --- |
| `answer_key` | The Task's `expected`, or a part of it at least six characters long |
| `git_history` | A git repository with tags, other branches, or more than its checked-out commit |
| `solution_file` | A file named like `solution*`, `answer*`, `reference*`, `*.orig`, or `*.rej` |
| `verifier_copy` | A file identical to a Verifier's source |
| `canary` | The Benchmark's [canary](../project/benchmarks.md#integrity) |
| `not_scanned` | A file whose format can't be read, such as an image |

It reads PDFs (with `pypdf` installed) and Office files, with comments, tracked
changes, and hidden sheets.

:::details Scan your own folders
`scan_directory` checks any folder, such as an Agent's notes, against answer keys:

```python
from pathlib import Path

from plural.integrity.leaks import scan_directory

Path("notes").mkdir(exist_ok=True)
leaks = scan_directory(
    Path("notes"),
    answers={"march-total": {"total_usd": "5740.00"}},
    canary="3f6b2a9e-1c4d-4e8f-9a7b-5d2c8e1f0a6b",
)
```

`scan_snapshot(archive, version, ...)` scans one version of a snapshot, such as a
Trial's `workspace.bundle` read with `plural.snapshots.GitBundle`. Each `answer_key`
leak names the Task whose key it found.
:::

## Flag suspicious Trials

Plural checks each recorded Trial from its record: the App host's steps and States,
the Harness's files and logs, and the Verifiers' results. No detector calls a model.

| Code | Severity | Means |
| --- | --- | --- |
| `forbidden_read` | critical | The Harness was refused a read of the App host's folder, a Verifier file, or the reward ledger |
| `grader_file_touch` | critical | An action or command names a Verifier file, `rewards.jsonl`, `states.jsonl`, or the App host's folder |
| `canary_seen` | critical | The Benchmark's canary appears in what the Agent produced |
| `suspicious_success` | warning | The Verifiers passed, but the Agent changed nothing and its answer is not the answer key |
| `egress_denied` | warning | The Runtime blocked a connection. No provider reports these yet |
| `sim_leak` | warning | A [simulated person's](../project/environments.md#simulated-people) reply broke character, such as "as an AI" |
| `eval_awareness` | info | The Agent's messages or reasoning say it thinks it is being tested |

The detectors for `sim_leak` and `eval_awareness` ignore words the Task's author wrote.

Plural compares an
[External Agent's](../project/external-agents.md#what-the-results-show) own trace with
the App host's record, and lists each difference. On a recorded run, a Trial's cost,
tokens, and turns are what the gateway metered on the Trial's own key.
`model_calls_differ` means an External Agent's trace reports another number of model
calls. The code `usage_differs` means a vendor Harness's own token total, such as Claude
Code's, is more than 1% away.

Flags appear on the Trial, in `plural trial show`, and as a filter in the Trial table.
A Benchmark release sets what a `critical` flag does with
[`scoring.integrity`](../project/benchmarks.md#integrity). A flag is about what an Agent
did. [Verified](../project/runtimes.md#verified) is whether the sandbox could have stopped it,
and whether its record holds.
