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

Find the heading that matches what you see. A retry rarely fixes a configuration error,
so fix the file or setting the error names, then run again. A low score is not an
error. Read
[The run finished but the score is zero](#the-run-finished-but-the-score-is-zero).

## Plural says a command does not exist

Activate the virtualenv that has Plural. Compare `plural --version` and
`plural --help-all` with the
[CLI command reference](../cli/evaluation.md#command-reference).
[Migrate to 0.15](../migration/projects.md#commands) names the replacements for removed
commands, such as `plural validate`.

## Plural says this folder is not a project

Commands look for `project.yaml` in the current directory and its parents. To create
one, run `plural init NAME`. Hosted commands also need the folder bound to a hosted
project, which `plural init NAME --push` creates or connects. If a push says
your scope selects another project, run `plural auth scope -p NAME` or
`plural auth scope --account`.

## A push, pull, or hosted run is refused

A refused push uploads nothing. Fix the cause that the error names:

- **A version already pushed with different content** needs a new `version:`.
- **Content already pushed under another version** needs `version:` set back to it.
- **A dependency not pushed yet, or changed locally**, needs `--with-deps`, or its own
  push first.
- **A file that looks like a credential, or a package over 100 MiB compressed**,
  needs the file removed or listed in `.pluralignore`. Write one exact path per line.

`plural run ... --record` stops before it uploads if someone changed an input after
your checkout synced it. Pull their revision first. A pull refuses to overwrite
local files that differ, unless you add `--force`. It then keeps the old copy in
`.plural/backups/`. Read [Push and pull](../guides/hosted-sync.md).

## A YAML field is rejected

Manifests reject unknown fields, and validation names the field. An Environment can't
list Tasks or Verifiers, because a Task names them. The `eval` and `train` modes belong
on a Python `Job`. Read the [field catalog](../reference/fields.md).

## A push or recorded run says work is unfinished

`plural <kind> init` leaves `PLURAL-TODO` markers wherever you must fill something in,
including in `README.md` files. `validate` lists each by file and line. A local run
still works, but `push`, `release`, and `run --record` refuse until every marker's line
is gone.

## A file or resource cannot be found

Paths in a manifest resolve relative to that resource's folder. A resource it names, such as `environment: support-queue`, must have its folder. An absolute
path on your laptop isn't available in a remote sandbox.

## A Verifier fails when the Task is built or when it scores

Building a `Task` fails unless the Environment class is in a `.py` file. It also
fails unless each deterministic Verifier's `check` accepts an `Episode`, as a function
or a reference such as `verify.py:check`.

A `check` that returns anything other than a `VerifierOutput` fails the Trial with no
score, and names the Verifier. A separate Verifier Runtime doesn't get your imported
modules and data automatically.

## The Runtime cannot enforce a policy

`plural runtime doctor` shows what each provider supports:

- `local` can't block the network or enforce resource limits.
- Docker doesn't enforce a host `allowlist`.
- Daytona can't build from a local Dockerfile.

Choose a provider that supports the control. Don't weaken the policy.

If an Environment doesn't allow a Harness, add it to the `harness_policy`'s
`allowed_harnesses` (`native` for Plural's loop). Or run with an allowed Harness. Read
[Harnesses](../project/harnesses.md#how-the-environment-limits-a-harness).

## The model cannot sign in or connect

The usual cause is a missing Plural API key. Every model call goes through the Plural
gateway. So a run needs the key that `plural auth login` (or `--api-key-stdin`) stores, or an exported
`PLURAL_API_KEY`. Plural never uses a provider key or `OPENAI_BASE_URL`. A browser login's key lasts 30
days. An older `plural` stored a session that the gateway rejects. In both cases, run
`plural auth login` again. In Python, a Job reads the same key, or pass `api_key=`.

An Agent whose Harness never calls a model can set `auth: none`. A model missing from
`plural model list` may not be permitted by your organization's policy.

## Signing up sends me to a waitlist

During early access, signup may be limited to approved and invited emails. Join the
waitlist, or ask someone in your organization to invite you.

## A run pauses, or a model call fails, with "Out of credits"

Gateway model calls and hosted sandboxes use credits. At zero, the
gateway answers HTTP `402` with `insufficient_credits`. Add credits under **Credits**
on pluralintel.com, or turn on automatic reload. Plural warns you of low credits in
`plural run`, on pluralintel.com, and by email. Your organization's own model
endpoints never use credits.

Trials on Plural's native Harness wait up to an hour, outside their time limits. They
continue within a minute after you add credits.
Set `PLURAL_CREDIT_PAUSE_SECONDS` to change that, or to `0` to fail at once. A custom or vendor Harness gets the `402` itself, and its Trial usually fails.
Hosted sandboxes stop at $5 below zero. Run their Trials again with
`plural trial rerun`.

## The Agent stops at its turn limit

The Agent usually got stuck. Look in the trajectory for a repeated
invalid action or a missing final response. Fix the action feedback or the Task's
stopping instructions before you raise the limit.

## The run finished but the score is zero

An Agent that ran correctly can still be wrong. Read the final State and the
Verifier's feedback, or run `plural job inspect` for a finding on each failed Trial. Keep zero-score Trials in comparisons.

## A review is still pending

A pending human score holds back the final score, and is not a timeout. List reviews
with `plural trial review list`, and add `--hosted` for hosted assignments. Submit
every required criterion within its range.

## Train mode reports unsupported TITO

Train mode needs exact tokens in and out, which the selected Harness can't supply. Use `eval` mode. Or capture tokens in a Harness that sets `supports_tito = True`
and returns `TITORecord` values. Read [Training and RL](../running/training.md).

## A Harness digest no longer matches

The Harness files changed after you validated or pushed its Agent. Validate the
Harness again and push it with the Agent. Keep generated files out of its folder.

## Local results do not appear in Plural Intel

Plural doesn't upload a local Job, or a trace ID alone, by itself:

- `plural run` records a Job as it runs, in a bound project you're signed in to.
- `plural job record` records a finished local Job whose revisions are already hosted.
- `plural run ... --detach` runs in a cloud sandbox, and records the Job as it runs.
  Read [Long runs](../running/jobs.md#long-runs-detach-interrupt-and-resume).

## A rerun gives different answers

Revisions identify the experiment, but can't guarantee identical model outputs or
the same remote data. To restart from the exact State after one step, fork from a
[checkpoint](../running/forks.md).
