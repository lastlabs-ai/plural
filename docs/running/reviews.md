---
route: /docs/running/reviews
title: "Reviews"
order: 100
description: When a person needs to grade the work, the Trial waits for them. Grade each check and see how it joins the automatic ones.
audience: all
nav: true
nav_group: Run
outcome: You know when a Trial waits for a person and what that person is allowed to see.
---
# Reviews

Use a review when only a person can judge the work. Was the reply polite? Does the
plan follow company policy? Add a **human [Verifier](../project/verifiers.md)**: a form
of checks that a person fills in after the attempt.

```bash
plural trial review list
plural trial show TRIAL_ID
plural trial review submit TRIAL_ID \
  --verifier policy-review \
  --check follows_policy=pass \
  --check clarity=4 \
  --feedback "Compliant and actionable."
```

These commands list the local [Trials](trials.md) that wait for a review, open one,
and grade each check. Read the evidence and the checks before you grade.

The Agent and any automatic Verifiers finish first. Then the Trial waits at
`awaiting_review` until a person submits the required review. Its final score is ready
only then. On the website, reviews are under **Reviews**.

## Grade each check

Repeat `--check name=value` once for each check:

- `pass` or `fail` for a pass/fail check;
- a number for a scale or a number check;
- `n/a` when the check doesn't apply.

A scale value must be inside its scale. `--verifier` names the human Verifier, and is
required only when the Trial has more than one. `--feedback` adds optional notes.

## How the score is applied

The reviewed checks join the checks of the other Verifiers. The Trial's score is the
mean of all the applicable pass/fail and scale checks, with each scale mapped to 0 to
1. See [The score](../project/verifiers.md#the-score).

## Evidence and access

`plural trial review list` reports the pending Trial, Job, and Verifier identifiers; it
does not expose the full contracted evidence view. Open the evidence with
`plural trial show TRIAL_ID` and the artifacts directory it prints. A person who can
read that directory can read all of the Trial's evidence, including the hidden State.
Control reviewer access to it separately.

Plural accepts one submission for each Trial and human Verifier, and the submission
never changes. Plural adds the review and the new score to the Trial and Job
`result.json` summaries.

## Hosted reviews

A Job recorded in your hosted project sends its reviews as review assignments. Sign in
with `plural auth login`, select a project, and add `--hosted`:

```bash
plural trial review list --hosted
plural trial review submit ASSIGNMENT_ID --hosted --check quality=4
```
