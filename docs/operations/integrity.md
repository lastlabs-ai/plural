---
route: /docs/operations/integrity
title: Integrity
order: 936
description: How Plural checks that a Benchmark measures the work, not a shortcut. Probe the graders, scan for leaks, and flag Trials that look like exploits.
audience: all
nav: true
nav_group: Reference
---
# Integrity

Before any Agent runs, `plural task validate` proves each Task can be solved, can't be
passed by doing nothing, and doesn't leak its answer or its graders. After every
recorded Trial, detectors look for signs that the Agent exploited the Environment.
Findings are evidence for a person; on their own they never change a score.

## Check the graders

```bash
plural task validate                # every Task
plural task validate quote-001      # one Task
plural benchmark validate quoting   # a Benchmark's Tasks, against its success threshold, plus trust
plural task validate --no-probes    # the files only, without running anything
```

Each Task runs in its own Runtime with fixed players in place of an Agent:

| Probe | Plays | Must |
| --- | --- | --- |
| `reference` | The Task's reference policy | Pass |
| `noop` | Nothing | Fail |
| `echo` | Answers with the Task's instructions | Fail |
| `random` | Random actions, with `--random N` | Fail; a pass is a warning |

A failing `reference` means the Task or its Verifier is broken; a passing `noop` or
`echo` means the Verifier gives credit for nothing. Results are kept in
`.plural/checks/` until the Task changes, and shown on its hosted revision as a
**Check** badge.

### A reference policy

A reference policy is a Python function that solves a Task the way a careful person
would, using only what an Agent sees. Declare one in `environment.yaml` for every Task,
or in a `task.yaml` in place of its Environment's:

```yaml
reference: reference.py:solve
```

```python
def solve(task, environment):
    environment.reset()
    price = environment.step("lookup_price", grade="A36")
    ...
```

It acts through the same `step` an Agent uses. It never reaches the Agent and is not
part of any revision's identity, so editing it creates no new revision.

## Scan for leaks

The check reads everything the Agent can: the instructions, `info`, `metadata`, the
Task's files and the Environment's resources, and the working folders as the `noop`
probe found them:

| Code | What it found |
| --- | --- |
| `answer_key` | The Task's `expected`, or a part of it at least six characters long |
| `git_history` | A git repository with more than its checked-out commit, or with tags or other branches |
| `solution_file` | A file named like `solution*`, `answer*`, `reference*`, `*.orig`, or `*.rej` |
| `verifier_copy` | A file identical to a Verifier's source |
| `canary` | The Benchmark's [canary](../project/benchmarks.md#integrity) |
| `not_scanned` | A file whose format can't be read, such as an image |

PDFs (with `pypdf` installed) and Office files are read, including comments, tracked
changes, and hidden sheets.

:::details Scan your own folders
`scan_directory` checks any folder, such as notes an Agent keeps, against answer keys
you give it:

```python
from plural.integrity.leaks import scan_directory

findings = scan_directory(
    "notes",
    answers={"quote-051": {"total": "22800.00"}},
    canary="3f6b2a9e-1c4d-4e8f-9a7b-5d2c8e1f0a6b",
)
```

`scan_snapshot(archive, version, ...)` does the same for one version of a snapshot,
such as a Trial's `workspace.bundle` read with `plural.snapshots.GitBundle`. Each
`answer_key` finding names the Task whose key it found.
:::

## Flag suspicious Trials

Every recorded Trial is checked from its record: the App host's steps and States, the
Harness's files and logs, and the Verifiers' results. No detector calls a model.

| Code | Severity | Means |
| --- | --- | --- |
| `forbidden_read` | critical | The Harness was refused a read of the App host's folder, a Verifier file, or the reward ledger |
| `grader_file_touch` | critical | An action or command names a Verifier file, `rewards.jsonl`, `states.jsonl`, or the App host's folder |
| `canary_seen` | critical | The Benchmark's canary appears in what the Agent produced |
| `suspicious_success` | warning | The Verifiers passed, yet the Agent changed nothing and its answer is not the answer key |
| `egress_denied` | warning | The Runtime blocked a connection. No provider reports these yet |
| `sim_leak` | warning | A [simulated person's](../project/environments.md#simulated-people) reply broke character, such as "as an AI" |
| `eval_awareness` | info | The Agent's messages or reasoning say it thinks it is being tested |

`sim_leak` and `eval_awareness` ignore words the Task's author wrote.

An [External Agent's](../project/external-agents.md#what-the-results-show) self-reported
trace is compared with the App host's record, and each disagreement is listed. On a
recorded run, a Trial's cost, tokens, and turns are what the gateway metered on the
Trial's own key: `model_calls_differ` means an External Agent's trace reports a
different number of model calls, and `usage_differs` means a vendor Harness's own
token total, such as Claude Code's, is more than 1% away.

Findings appear on the Trial, in `plural trial show`, and as a filter in the Trial
table. A Benchmark release decides what a `critical` finding does
with [`scoring.integrity`](../project/benchmarks.md#integrity). Integrity findings are
about what an Agent did; whether a Trial is [Verified](../project/runtimes.md#verified)
is about whether the sandbox could have stopped it, and whether its record holds up.
