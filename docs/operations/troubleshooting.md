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

Find the heading that matches what you are seeing, then follow the fix beneath it.

Retrying rarely fixes a configuration error: fix the file or setting the error names,
then run again. A low score is not an error; see
[The run finished but the score is zero](#the-run-finished-but-the-score-is-zero).

## Plural says a command does not exist

Activate the environment where Plural is installed, and compare `plural --version` and
`plural --help-all` with the
[CLI command reference](../cli/evaluation.md#command-reference). Commands removed in
0.15, such as `plural validate` and `plural job submit`, are mapped to their
replacements in [Migrate to 0.15](../migration/projects.md#commands).

## Plural says this folder is not a project

Commands look for `project.yaml` in the current directory and its parents. Run them
inside the project, or create one with `plural init NAME`. Hosted commands also need
the folder bound to a hosted project, which `plural init NAME --push` creates or
connects. If a push says your scope selects a different project, run
`plural auth scope -p NAME`, or `plural auth scope --account` for account scope.

## A push, pull, or hosted run is refused

A refused push uploads nothing, so fix the cause the error names and try again:

- **A version already pushed with different content** needs a new `version:`.
- **Content already pushed under another version** needs `version:` set back to it.
- **A dependency not pushed yet, or changed locally**, needs `--with-deps` or its own
  push first.
- **A file that looks like a credential, or a package over 100 MiB compressed**, needs
  the file removed or listed in the resource's `.pluralignore`, one exact path per line.

`plural run ... --record` stops before uploading anything if someone else changed an
input since your checkout synced it; pull their revision first. A pull refuses to
overwrite local files that differ; `--force` keeps the old copy under
`.plural/backups/`. See [Push and pull](../guides/hosted-sync.md).

## A YAML field is rejected

Manifests reject unknown fields, and validation names the field. An Environment cannot
list Tasks or Verifiers (a Task names them), and eval or train mode belongs on a Python
`Job`, not in a manifest. See the [field catalog](../reference/fields.md).

## A push or recorded run says work is unfinished

`plural <kind> init` leaves `PLURAL-TODO` markers, including in `README.md` files,
wherever a placeholder needs your own work. `validate` lists each by file and line. A
local run still works, but `push`, `release`, and `run --record` refuse until you
finish the work and delete every marker's line.

## A file or resource cannot be found

Paths in a manifest, such as `instructions: instruction.md`, resolve relative to that
resource's folder, and other resources are named, so check that the named folder
exists, for example `environments/support-queue/`. An absolute path on your laptop is
not available in a remote sandbox.

## A Verifier fails when the Task is built or when it scores

Building a `Task` fails unless the Environment class lives in a `.py` file and each
deterministic Verifier's `check` is a function, or a reference such as
`verify.py:check`, that accepts an `Episode`. If `check` returns anything other than a
`VerifierOutput`, the Trial fails with no score and a message naming the Verifier. A
separate Verifier Runtime does not get your imported modules and data automatically.

## The Runtime cannot enforce a policy

You asked for a control the chosen Runtime cannot provide; `plural runtime doctor`
shows what each provider supports. `local` cannot block networking or enforce resource
limits, Docker does not enforce a host `allowlist`, and Daytona cannot build from a
local Dockerfile. Use a provider that supports the requirement rather than weakening
the policy.

If an Environment does not allow a Harness, its `harness_policy` uses
`mode: allowlist`: add the Harness to `allowed_harnesses` (`native` for Plural's
built-in loop), or run with an allowed one. See
[Harnesses](../project/harnesses.md#how-the-environment-limits-a-harness).

## The model cannot sign in or connect

The usual cause is a missing Plural API key. Every model call goes through the Plural
gateway, so a run that calls a model needs the key `plural auth login` stores, one
stored with `plural auth login --api-key-stdin`, or an exported `PLURAL_API_KEY`. A
browser login's key lasts 30 days, and an older `plural` stored a session the gateway
does not accept; either way, run `plural auth login` again.

- In Python, a Job reads the same stored key; pass `api_key=` to use another.
- An Agent whose Harness never calls a model can set `auth: none`.
- A model missing from `plural model list` may not be permitted by your
  organization's model policy, which also applies when a run starts.

A provider key or `OPENAI_BASE_URL` in your environment is never used for Agent or
Verifier model calls; `plural run` sets `PLURAL_GATEWAY_URL` from your profile.

## Signing up sends me to a waitlist

During early access, signup may be limited to approved emails and invited people. Join
the waitlist, or ask someone in your organization to invite you.

## A run pauses, or a model call fails, with "Out of credits"

Gateway model calls and hosted sandboxes draw on your account's credits, and running
sandboxes count as they run. At zero, the gateway answers with HTTP `402` and
`insufficient_credits`, with your balance and where to add credits.

Trials on Plural's built-in Harness then wait, retrying every 30 seconds, and resume
within a minute of your adding credits; the wait does not count against their time
limits. They wait up to an hour: set `PLURAL_CREDIT_PAUSE_SECONDS` to change that, or
`0` to fail at once. A Harness of your own, or a vendor Harness such as Claude Code,
sees the `402` itself, and its Trial usually fails. Hosted sandboxes keep running below
zero, and are stopped at $5 below zero; rerun their Trials with `plural trial rerun`.

`plural run`, the web app, and an email to the account's owners warn you when credits
run low and run out. Add credits under **Credits** in the web app, or turn on automatic
reload. Your organization's own model endpoints never draw on credits.

## The Agent stops at its turn limit

It usually got stuck. Look in the trajectory for a repeated invalid action or a
missing final response, and fix action feedback or the Task's stopping instructions
before raising the limit.

## The run finished but the score is zero

A correctly executed Agent can still give the wrong answer. Read the final State and
the Verifier's feedback, or run `plural job inspect` for a Finding on each failed
Trial. Keep zero-scoring completed Trials in your comparison.

## A review is still pending

A pending human score withholds the final score; it is not a timeout. List reviews with
`plural trial review list`, or `plural trial review list --hosted` for hosted
assignments, and submit every required criterion within its range.

## Train mode reports unsupported TITO

Train mode needs exact tokens in and out, and the selected Harness cannot supply them.
Use eval mode, or implement token capture in a Harness that sets `supports_tito = True`
and returns `TITORecord` values; see [Training and RL](../running/training.md).

## A Harness digest no longer matches

The Harness files changed since its Agent was validated or pushed. Validate the
Harness again, push it with the Agent, and keep generated files out of its folder.

## Local results do not appear in Plural Intel

A local Job, or a trace ID alone, is not uploaded on its own.

- To run on your machine and record the Job as it runs, use `plural run ... --record`.
- To record a finished local Job whose revisions are already hosted, use
  `plural job record`.
- To run in a cloud sandbox instead of on your machine, recorded as it runs, use
  `plural run ... --detach`; see
  [Long runs](../running/jobs.md#long-runs-detach-interrupt-and-resume).

## A rerun gives different answers

Revisions identify the experiment; they cannot guarantee identical model outputs or
remote state. To restart from the exact State after one step, fork from a
[Checkpoint](../running/forks.md). See [Trials](../running/trials.md).
