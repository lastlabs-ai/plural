---
route: /docs/operations/troubleshooting
title: Troubleshooting
order: 260
description: Find what you are seeing and the fix for it, from missing commands and refused pushes to key errors and surprising scores.
audience: all
nav: true
nav_group: Reference
outcome: You can diagnose a run without confusing a runtime failure with a low score.
---
# Troubleshooting

Find the heading that matches what you are seeing. Retrying rarely fixes a
configuration error: fix the file or setting the error names, then run again. A low
score is not an error; see
[The run finished but the score is zero](#the-run-finished-but-the-score-is-zero).

## Plural says a command does not exist

Activate the environment where Plural is installed, and compare `plural --version` and
`plural --help-all` with the
[CLI command reference](../cli/evaluation.md#command-reference). Commands removed in
0.15, such as `plural validate`, are mapped to their replacements in
[Migrate to 0.15](../migration/projects.md#commands).

## Plural says this folder is not a project

Commands look for `project.yaml` in the current directory and its parents; create one
with `plural init NAME`. Hosted commands also need the folder bound to a hosted
project, which `plural init NAME --push` creates or connects. If a push says your scope
selects a different project, run `plural auth scope -p NAME`, or
`plural auth scope --account`.

## A push, pull, or hosted run is refused

A refused push uploads nothing. Fix the cause the error names:

- **A version already pushed with different content** needs a new `version:`.
- **Content already pushed under another version** needs `version:` set back to it.
- **A dependency not pushed yet, or changed locally**, needs `--with-deps` or its own
  push first.
- **A file that looks like a credential, or a package over 100 MiB compressed**, needs
  the file removed or listed in the resource's `.pluralignore`, one exact path per line.

`plural run ... --record` stops before uploading if someone else changed an input since
your checkout synced it; pull their revision first. A pull refuses to overwrite local
files that differ; `--force` keeps the old copy under `.plural/backups/`. See
[Push and pull](../guides/hosted-sync.md).

## A YAML field is rejected

Manifests reject unknown fields, and validation names the field. An Environment cannot
list Tasks or Verifiers (a Task names them), and eval or train mode belongs on a Python
`Job`. See the [field catalog](../reference/fields.md).

## A push or recorded run says work is unfinished

`plural <kind> init` leaves `PLURAL-TODO` markers, including in `README.md` files,
wherever you must fill something in, and `validate` lists each by file and line. A
local run still works, but `push`, `release`, and `run --record` refuse until every
marker's line is gone.

## A file or resource cannot be found

Paths in a manifest resolve relative to that resource's folder, and a resource named
in it, such as `environment: support-queue`, must have its folder. An absolute path on
your laptop is not available in a remote sandbox.

## A Verifier fails when the Task is built or when it scores

Building a `Task` fails unless the Environment class lives in a `.py` file and each
deterministic Verifier's `check` is a function, or a reference such as
`verify.py:check`, that accepts an `Episode`. A `check` that returns anything but a
`VerifierOutput` fails the Trial with no score, naming the Verifier. A separate
Verifier Runtime does not get your imported modules and data automatically.

## The Runtime cannot enforce a policy

`plural runtime doctor` shows what each provider supports. `local` cannot block
networking or enforce resource limits, Docker does not enforce a host `allowlist`, and
Daytona cannot build from a local Dockerfile. Choose a provider that supports the
control rather than weakening the policy.

If an Environment does not allow a Harness, add it to the `harness_policy`'s
`allowed_harnesses` (`native` for Plural's loop), or run with an allowed one. See
[Harnesses](../project/harnesses.md#how-the-environment-limits-a-harness).

## The model cannot sign in or connect

Usually the Plural API key is missing. Every model call goes through the Plural
gateway, so a run needs the key `plural auth login` stores (or
`plural auth login --api-key-stdin`), or an exported `PLURAL_API_KEY`; a provider key
or `OPENAI_BASE_URL` is never used. A browser login's key lasts 30 days, and an older
`plural` stored a session the gateway rejects; either way, run `plural auth login`
again. In Python, a Job reads the same key; pass `api_key=` to use another.

An Agent whose Harness never calls a model can set `auth: none`. A model missing from
`plural model list` may not be permitted by your organization's model policy.

## Signing up sends me to a waitlist

During early access, signup may be limited to approved and invited emails. Join the
waitlist, or ask someone in your organization to invite you.

## A run pauses, or a model call fails, with "Out of credits"

Gateway model calls and hosted sandboxes draw on your account's credits. At zero, the
gateway answers HTTP `402` with `insufficient_credits`. Add credits under **Credits**
in the web app, or turn on automatic reload; you are warned in `plural run`, the web
app, and by email when credits run low. Your organization's own model endpoints never
draw on credits.

Trials on Plural's native Harness wait, uncounted against their time limits, and
resume within a minute of your adding credits. They wait up to an hour; set
`PLURAL_CREDIT_PAUSE_SECONDS` to change that, or `0` to fail at once. A custom or
vendor Harness sees the `402` itself, and its Trial usually fails. Hosted sandboxes
stop at $5 below zero; rerun their Trials with `plural trial rerun`.

## The Agent stops at its turn limit

It usually got stuck. Look in the trajectory for a repeated invalid action or a
missing final response, and fix action feedback or the Task's stopping instructions
before raising the limit.

## The run finished but the score is zero

A correctly run Agent can still be wrong. Read the final State and the Verifier's
feedback, or run `plural job inspect` for a Finding on each failed Trial. Keep
zero-scoring Trials in your comparison.

## A review is still pending

A pending human score withholds the final score; it is not a timeout. List reviews with
`plural trial review list` (add `--hosted` for hosted assignments), and submit every
required criterion within its range.

## Train mode reports unsupported TITO

Train mode needs exact tokens in and out, which the selected Harness cannot supply.
Use eval mode, or capture tokens in a Harness that sets `supports_tito = True` and
returns `TITORecord` values; see [Training and RL](../running/training.md).

## A Harness digest no longer matches

The Harness files changed since its Agent was validated or pushed. Validate the
Harness again, push it with the Agent, and keep generated files out of its folder.

## Local results do not appear in Plural Intel

A local Job, or a trace ID alone, is not uploaded on its own. Use
`plural run ... --record` to record a Job as it runs, `plural job record` to record a
finished local Job whose revisions are already hosted, or `plural run ... --detach` to
run in a cloud sandbox, recorded as it runs; see
[Long runs](../running/jobs.md#long-runs-detach-interrupt-and-resume).

## A rerun gives different answers

Revisions identify the experiment; they can't guarantee identical model outputs or
remote state. To restart from the exact State after one step, fork from a
[Checkpoint](../running/forks.md).
