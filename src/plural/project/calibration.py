"""A person's grades of a judge's checks, and the judge's calibration from them."""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

from plural.calibration import Calibration, GradedTrial, calibrate
from plural.jobs import VerifierResult
from plural.project.layout import ProjectError
from plural.verifiers import JudgeVerifier, VerifierOutput, resolve_checks

if TYPE_CHECKING:
    from plural.execution.store import JobStore
    from plural.project.resources import Workspace

PERSON_GRADES = "submission.json"


def grade_judge(
    store: JobStore,
    job_id: str,
    trial_id: str,
    judge: JudgeVerifier,
    values: Mapping[str, Any],
    *,
    feedback: str = "",
) -> None:
    """Keep a person's grades of a judge's checks on one Trial the judge graded.

    Raises:
        ProjectError: When the judge left no result on the Trial, or a grade
            does not fit its check.
    """
    path = store.trial_path(trial_id, job_id) / "result.json"
    if not path.is_file():
        raise ProjectError(f"Trial {trial_id} has not finished, so there is nothing to compare.")
    graded = next(
        (
            item
            for item in _verifier_results(path)
            if item.verifier_name == judge.name and item.status == "succeeded"
        ),
        None,
    )
    if graded is None:
        raise ProjectError(f"Judge {judge.name!r} left no result on Trial {trial_id} to compare.")
    try:
        output = resolve_checks(VerifierOutput(checks=dict(values)).validated_finite(), judge)
    except ValueError as exc:
        raise ProjectError(f"review {exc}") from exc
    try:
        store.write_person_grade(
            job_id,
            trial_id,
            judge.name,
            {
                "checks": dict(output.checks),
                "feedback": feedback,
                "judge_digest": graded.verifier_digest,
            },
        )
    except ValueError as exc:
        raise ProjectError(f"Trial {trial_id}: {exc}.") from exc


def graded_trials(workspace: Workspace, name: str) -> list[GradedTrial]:
    """Every local Trial a person graded for a judge, beside the judge's own answers.

    Returns:
        One entry per Trial, newest Job first.
    """
    root = workspace.project.jobs_dir
    if not root.is_dir():
        return []
    graded: list[GradedTrial] = []
    for job in sorted(root.iterdir(), key=lambda item: item.stat().st_mtime, reverse=True):
        for grades in sorted(job.glob(f"trials/*/reviews/{name}/{PERSON_GRADES}")):
            trial_dir = grades.parents[2]
            submission = json.loads(grades.read_text("utf-8"))
            digest = submission.get("judge_digest")
            result_path = trial_dir / "result.json"
            if not digest or not result_path.is_file():
                continue
            judged = next(
                (
                    item
                    for item in _verifier_results(result_path)
                    if item.verifier_name == name and item.verifier_digest == digest
                ),
                None,
            )
            if judged is None:
                continue
            graded.append(
                GradedTrial(
                    trial_id=trial_dir.name,
                    judge_digest=digest,
                    judge=dict(judged.checks),
                    person=dict(submission.get("checks") or {}),
                )
            )
    return graded


def judge_calibration(workspace: Workspace, judge: JudgeVerifier) -> Calibration:
    """The judge's calibration from every local Trial a person graded for it.

    Returns:
        Its agreement with people, per check, and each disagreement.
    """
    return calibrate(judge, graded_trials(workspace, judge.name))


def ungraded_trials(workspace: Workspace, judge: JudgeVerifier, limit: int = 3) -> list[str]:
    """A few local Trials this judge revision graded that no person has yet.

    Returns:
        Trial ids, newest Job first.
    """
    root = workspace.project.jobs_dir
    if not root.is_dir():
        return []
    digest = judge.content_hash
    found: list[str] = []
    for job in sorted(root.iterdir(), key=lambda item: item.stat().st_mtime, reverse=True):
        for path in sorted(job.glob("trials/*/result.json")):
            if (path.parent / "reviews" / judge.name).exists():
                continue
            if any(
                item.verifier_name == judge.name
                and item.verifier_digest == digest
                and item.status == "succeeded"
                for item in _verifier_results(path)
            ):
                found.append(path.parent.name)
                if len(found) >= limit:
                    return found
    return found


def _verifier_results(path: Path) -> list[VerifierResult]:
    """A stored Trial result's Verifier results, without reading the rest of it.

    Returns:
        The results, or none when the file is missing or unreadable.
    """
    try:
        data = json.loads(path.read_text("utf-8"))
        return [VerifierResult.model_validate(item) for item in data.get("verifier_results", [])]
    except (OSError, ValueError, AttributeError):
        return []


__all__ = ["grade_judge", "graded_trials", "judge_calibration", "ungraded_trials"]
