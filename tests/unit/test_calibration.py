"""Calibrating a judge: a person grades its checks, and `verifier check` reports agreement."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from project_fixtures import write_project
from typer.testing import CliRunner

from plural.calibration import (
    CalibrationBar,
    GradedTrial,
    agrees,
    calibrate,
    cohen_kappa,
    wilson_interval,
)
from plural.cli.main import app
from plural.execution.store import JobStore
from plural.project import Project, ProjectError, Workspace
from plural.project.calibration import grade_judge, judge_calibration
from plural.project.layout import ResourceRef
from plural.verifiers import Check, JudgeVerifier

runner = CliRunner()

JUDGE_YAML = (
    "name: tone-judge\nversion: 0.1.0\ntype: judge\nmodel: openai/gpt-5.6-luna\n"
    "looks_at: [answer]\nchecks:\n"
    "  - name: right\n    pass_fail: true\n    gate: true\n"
    "    description: Does the answer resolve the customer's problem?\n"
    "  - name: tone\n    scale: [1, 5]\n    levels: {1: Rude., 3: Plain., 5: Warm.}\n"
)


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, home: Path) -> Project:
    created = write_project(tmp_path / "support-desk")
    folder = created.root / "verifiers/tone-judge"
    folder.mkdir(parents=True)
    (folder / "verifier.yaml").write_text(JUDGE_YAML)
    monkeypatch.chdir(created.root)
    return created


def _judge(project: Project) -> JudgeVerifier:
    judge = Workspace(project).load(ResourceRef("verifier", "tone-judge")).value
    assert isinstance(judge, JudgeVerifier)
    return judge


def _judged(project: Project, trial: str, checks: dict[str, Any], *, digest: str = "") -> None:
    judge = _judge(project)
    folder = project.jobs_dir / "job_tone" / "trials" / trial
    folder.mkdir(parents=True)
    result = {
        "verifier_name": judge.name,
        "verifier_digest": digest or judge.content_hash,
        "type": "judge",
        "status": "succeeded",
        "checks": checks,
    }
    (folder / "result.json").write_text(json.dumps({"verifier_results": [result]}))


def _graded(project: Project, count: int, *, disagree: int = 0) -> None:
    store = JobStore(project.jobs_dir)
    for index in range(count):
        trial = f"trl_{index:02d}"
        _judged(project, trial, {"right": 1.0, "tone": 4.0})
        person = {"right": 0.0 if index < disagree else 1.0, "tone": 5.0}
        grade_judge(store, "job_tone", trial, _judge(project), person)


def test_agreement_is_exact_for_pass_fail_and_within_a_level_for_a_scale() -> None:
    right = Check(name="right", pass_fail=True)
    tone = Check(name="tone", scale=(1, 5))
    assert agrees(right, 1.0, 1.0) and not agrees(right, 1.0, 0.0)
    assert agrees(tone, 4.0, 5.0) and not agrees(tone, 3.0, 5.0)
    assert agrees(tone, None, None) is None
    assert not agrees(tone, None, 3.0)
    low, high = wilson_interval(18, 20)
    assert (round(low, 2), round(high, 2)) == (0.7, 0.97)
    assert cohen_kappa([(1.0, 1.0), (0.0, 0.0)]) == 1.0


def test_a_judge_with_fewer_than_twenty_person_graded_trials_is_uncalibrated() -> None:
    judge = JudgeVerifier(
        name="j", model="openai/gpt-5.6-luna", checks=(Check(name="right", pass_fail=True),)
    )
    graded = [
        GradedTrial(
            trial_id=f"t{i}",
            judge_digest=judge.content_hash,
            judge={"right": 1.0},
            person={"right": 1.0},
        )
        for i in range(20)
    ]
    calibration = calibrate(judge, graded[:19])
    assert (calibration.trials, calibration.agreed, calibration.calibrated) == (19, 19, False)
    assert calibrate(judge, graded).calibrated

    # The bar is part of the judge, so a new bar is a new revision, calibrated afresh.
    lenient = judge.model_copy(update={"calibration": CalibrationBar(trials=5, agreement=0.5)})
    assert calibrate(lenient, graded[:5]).earlier == 5
    regraded = [item.model_copy(update={"judge_digest": lenient.content_hash}) for item in graded]
    assert calibrate(lenient, regraded[:5]).calibrated


def test_a_person_grades_a_judges_checks_once_and_never_the_score(project: Project) -> None:
    store = JobStore(project.jobs_dir)
    _judged(project, "trl_a", {"right": 1.0, "tone": 2.0})
    result = (project.jobs_dir / "job_tone/trials/trl_a/result.json").read_text()
    grade_judge(store, "job_tone", "trl_a", _judge(project), {"right": 0.0, "tone": 2.0})
    assert (project.jobs_dir / "job_tone/trials/trl_a/result.json").read_text() == result
    with pytest.raises(ProjectError, match="already graded"):
        grade_judge(store, "job_tone", "trl_a", _judge(project), {"right": 1.0, "tone": 2.0})
    with pytest.raises(ProjectError, match="tone"):
        _judged(project, "trl_b", {"right": 1.0, "tone": 2.0})
        grade_judge(store, "job_tone", "trl_b", _judge(project), {"right": 1.0, "tone": 9.0})


def test_verifier_check_shows_an_uncalibrated_judge(project: Project) -> None:
    _graded(project, 5)
    result = runner.invoke(app, ["verifier", "check", "tone-judge", "--no-probes"])
    assert "uncalibrated" in result.output
    assert "5 of 5 person-graded Trials" in result.output or "5 of 5" in result.output


def test_verifier_check_shows_agreement_per_check_and_each_disagreement(
    project: Project,
) -> None:
    _graded(project, 20, disagree=2)
    # A grade of an earlier revision of the judge counts for nothing now.
    _judged(project, "trl_old", {"right": 1.0, "tone": 4.0}, digest="sha256:" + "0" * 64)
    result = runner.invoke(app, ["verifier", "check", "tone-judge", "--no-probes", "--json"])
    report = json.loads(result.stdout)
    calibration = report["calibration"]
    assert (calibration["trials"], calibration["agreed"], calibration["calibrated"]) == (
        20,
        18,
        True,
    )
    checks = {item["check"]: item for item in calibration["checks"]}
    assert (checks["right"]["agreed"], checks["right"]["of"]) == (18, 20)
    assert checks["tone"]["agreed"] == 20
    assert checks["right"]["kappa"] is not None
    assert {item["trial_id"] for item in calibration["disagreements"]} == {"trl_00", "trl_01"}

    text = runner.invoke(app, ["verifier", "check", "tone-judge", "--no-probes"]).output
    assert "right: 18 of 20, likely 70–97%" in text
    assert "the judge said pass, the person fail" in text
    assert judge_calibration(Workspace(project), _judge(project)).calibrated


def test_a_report_names_each_judges_calibration(project: Project) -> None:
    from plural.inspector.report import _calibration_text

    _graded(project, 5, disagree=2)
    text = _calibration_text(judge_calibration(Workspace(project), _judge(project)))
    assert text == "uncalibrated: agreed on 3 of 5 person-graded Trials; needs 80% of 20"
