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

Some work can only be judged by a person. Was the reply to the customer polite? Does
the plan follow company policy? For those, you add a **human Verifier**: a form of
checks a person fills in after the attempt.

After the Agent and any automatic Verifiers finish, the Trial waits at
`awaiting_review` until the required review is submitted, and its final score is ready
only then. In the web app, reviews live under **Reviews**.

## Submit a review

Read the Trial's evidence and the Verifier's checks before grading. List the local
Trials waiting for review, open one, then grade each check:

```bash
plural trial review list
plural trial show TRIAL_ID
plural trial review submit TRIAL_ID \
  --verifier policy-review \
  --check follows_policy=pass \
  --check clarity=4 \
  --feedback "Compliant and actionable."
```

Repeat `--check name=value` once for each check: `pass` or `fail` for a pass/fail
check, a number for a scale or number, and `n/a` when it does not apply. `--verifier`
names the human Verifier and is required only when the Trial has more than one. `--feedback` is optional notes
for the record.

## How the score is applied

A scale value must fall within its scale. The reviewed checks join the other
Verifiers' checks, and Plural computes the Trial's score from all of them: the mean of
the applicable pass/fail and scale checks, each scale mapped to 0 to 1. See
[The score](../project/verifiers.md#the-score).

## Evidence and access

`plural trial review list` reports the pending Trial, Job, and Verifier identifiers; it
does not expose the full contracted evidence view. Open the evidence with
`plural trial show TRIAL_ID` and the artifacts directory it prints. Whoever can read
that directory can read all of the Trial's evidence, including the hidden State, so
control reviewer access to it separately.

Only one submission is accepted for a given Trial and human Verifier, and it never
changes. Plural updates the Trial and Job `result.json` summaries with the review and
the new score.

## Hosted reviews

Reviews for Jobs recorded in your hosted project come as review assignments. Use the
same commands with `--hosted`, after `plural auth login` with a project selected:

```bash
plural trial review list --hosted
plural trial review submit ASSIGNMENT_ID --hosted --check quality=4
```

