"""Verifiers as checks: their shape, the score Plural computes, and the commands."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from project_fixtures import write_project
from pydantic import ValidationError
from typer.testing import CliRunner

from plural import Check, CodeVerifier, JudgeVerifier
from plural.cli.main import app
from plural.execution.engine.verify import judge_input
from plural.project import Project, Workspace
from plural.project.checks import verifier_warnings
from plural.project.layout import ResourceRef
from plural.verifiers import (
    Episode,
    HumanVerifier,
    VerifierOutput,
    resolve_checks,
    score_of,
    scored_values,
)

runner = CliRunner()

CHECKS = (
    Check(name="right", pass_fail=True, gate=True),
    Check(name="tone", scale=(1, 5), levels={1: "Rude.", 5: "Warm."}),
    Check(name="margin", number="usd", target=">= 10"),
)


def _code(*checks: Check) -> CodeVerifier:
    return CodeVerifier(name="books", run=("python", "verify.py"), checks=checks or CHECKS)


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, home: Path) -> Project:
    created = write_project(tmp_path / "support-desk")
    monkeypatch.chdir(created.root)
    return created


def cli(*args: str) -> tuple[int, str, Any]:
    result = runner.invoke(app, list(args))
    payload = json.loads(result.stdout) if "--json" in args and result.exit_code == 0 else None
    return result.exit_code, result.output, payload


def test_the_score_is_the_mean_of_the_applicable_pass_fail_and_scale_checks() -> None:
    verifier = _code()
    assert verifier.score({"right": True, "tone": 4, "margin": 3.0}) == pytest.approx(0.875)
    assert verifier.score({"right": False, "tone": 1, "margin": 99.0}) == 0.0
    assert verifier.score({"right": None, "tone": 5, "margin": None}) == 1.0
    # Not judged: no pass/fail or scale check applied, and a score is never 1.0 by default.
    assert verifier.score({"right": None, "tone": None, "margin": 12.0}) is None
    pooled = [
        *scored_values(CHECKS, {"right": True, "tone": 1, "margin": 0.0}),
        *scored_values((Check(name="other", pass_fail=True),), {"other": False}),
    ]
    assert score_of(pooled) == pytest.approx(1 / 3)


def test_a_verifier_must_grade_every_check_it_declares() -> None:
    verifier = _code()
    resolved = resolve_checks(
        VerifierOutput(checks={"right": True, "tone": 3, "margin": None}), verifier
    )
    assert resolved.checks == {"right": 1.0, "tone": 3.0, "margin": None}
    with pytest.raises(ValueError, match="no value for 'margin'"):
        resolve_checks(VerifierOutput(checks={"right": True, "tone": 3}), verifier)
    with pytest.raises(ValueError, match="'speed'"):
        resolve_checks(
            VerifierOutput(checks={"right": True, "tone": 3, "margin": 1, "speed": 2}), verifier
        )
    with pytest.raises(ValueError, match="tone"):
        resolve_checks(VerifierOutput(checks={"right": True, "tone": 9, "margin": 1}), verifier)


def test_a_check_is_one_of_pass_fail_scale_or_number() -> None:
    with pytest.raises(ValidationError, match="exactly one of"):
        Check(name="both", pass_fail=True, number="usd")
    with pytest.raises(ValidationError, match="exactly one of"):
        Check(name="none")
    with pytest.raises(ValidationError, match="kind was removed"):
        Check.model_validate({"name": "old", "kind": "binary"})
    assert Check(name="cash", number="usd", over_time="final").metric.kind == "running"


@pytest.mark.parametrize(
    ("payload", "message"),
    [
        ({"kind": "deterministic", "check": "verify.py"}, "kind"),
        ({"type": "code", "run": "verify.py", "weight": 2}, "weight was removed"),
        ({"type": "code", "run": "verify.py", "metrics": []}, "metrics"),
        ({"type": "code", "run": "verify.py", "score_range": [0, 1]}, "score_range"),
    ],
)
def test_the_old_verifier_shape_fails_naming_the_new_one(
    project: Project, payload: dict[str, Any], message: str
) -> None:
    import yaml

    path = project.root / "verifiers/resolved/verifier.yaml"
    path.write_text(yaml.safe_dump({"name": "resolved", "version": "0.2.0", **payload}))
    with pytest.raises(Exception, match=message):
        Workspace(project).load(ResourceRef("verifier", "resolved"))


def test_a_verifier_output_with_a_score_fails_naming_checks() -> None:
    with pytest.raises(ValidationError, match="checks"):
        VerifierOutput.model_validate({"score": 1.0})


def test_a_judge_sees_only_what_looks_at_names() -> None:
    episode = Episode(
        observation={"seen": True},
        answer="Quoted $120.",
        expected={"price": 120},
        state={"quote": {"notes": "polite", "price": 120}, "secret": "x"},
    )
    question = (Check(name="polite", pass_fail=True, description="Is the reply polite?"),)

    def shown(*looks_at: str) -> dict[str, Any]:
        judge = JudgeVerifier(
            name="tone", model="openai/gpt-5.6-luna", looks_at=looks_at, checks=question
        )
        return judge_input(judge, episode, task={"name": "t"}, artifacts=(), workspace_files=())

    narrow = shown("answer", "state.quote.notes")
    assert narrow["answer"] == "Quoted $120."
    assert narrow["state"] == {"quote.notes": "polite"}
    assert "expected" not in narrow and "task" not in narrow
    everything = shown()
    assert {"answer", "task", "state", "observation", "trajectory"} <= set(everything)
    assert "expected" not in everything


def test_a_judge_sees_the_answer_key_only_for_a_check_that_names_it() -> None:
    with pytest.raises(ValidationError, match="uses_expected: true"):
        JudgeVerifier(
            name="j",
            model="openai/gpt-5.6-luna",
            looks_at=("answer", "expected"),
            checks=(Check(name="right", pass_fail=True),),
        )
    judge = JudgeVerifier(
        name="j",
        model="openai/gpt-5.6-luna",
        checks=(
            Check(name="right", pass_fail=True, uses_expected=True),
            Check(name="polite", pass_fail=True),
        ),
    )
    assert judge.uses_expected and not judge.sees("expected")
    with pytest.raises(ValidationError, match="is for a judge's checks"):
        CodeVerifier(
            name="c",
            run=lambda episode: {"right": True},
            checks=(Check(name="right", pass_fail=True, uses_expected=True),),
        )
    # The default leaves a check's serialized form, and so every Verifier's hash, as it was.
    assert "uses_expected" not in Check(name="polite", pass_fail=True).model_dump()


def test_a_benchmarks_verifiers_grade_every_task(project: Project) -> None:
    for name in ("refund", "deny"):
        path = project.root / f"tasks/{name}/task.yaml"
        path.write_text(path.read_text().replace("verifiers:\n  - resolved\n", ""))
    path = project.root / "benchmarks/basics/benchmark.yaml"
    path.write_text(path.read_text().replace("tasks:\n", "verifiers:\n  - resolved\ntasks:\n", 1))

    code, output, job = cli("run", "--benchmark", "basics", "--agent", "baseline", "--json")
    assert code == 0, output
    assert sorted(item["score"] for item in job["trials"]) == [0.0, 1.0]

    code, output, alone = cli("run", "--task", "refund", "--agent", "baseline", "--json")
    assert code == 0, output
    assert alone["trials"][0]["score"] == 1.0


def test_verifier_init_asks_how_it_grades(project: Project) -> None:
    code, output, _ = cli("verifier", "init", "unsure")
    assert code != 0 and "--type" in output

    code, output, _ = cli("verifier", "init", "polite", "--type", "judge")
    assert code == 0, output
    assert "uncalibrated" in output
    judge = Workspace(project).load(ResourceRef("verifier", "polite")).value
    assert isinstance(judge, JudgeVerifier)

    code, output, _ = cli("verifier", "init", "by-hand", "--type", "human")
    assert code == 0, output
    assert isinstance(
        Workspace(project).load(ResourceRef("verifier", "by-hand")).value, HumanVerifier
    )


def test_verifier_check_reports_the_common_mistakes(project: Project) -> None:
    code, output, report = cli("verifier", "check", "resolved", "--no-probes", "--json")
    assert code == 0, output
    assert report["sections"][0]["lines"][0]["text"] == "no common mistakes found"

    folder = project.root / "verifiers/vague"
    folder.mkdir()
    (folder / "verifier.yaml").write_text(
        "name: vague\nversion: 0.1.0\ntype: judge\nmodel: openai/gpt-5.6-luna\n"
        "looks_at: [answer]\nchecks:\n"
        "  - name: good\n    pass_fail: true\n    description: Is it good and complete?\n"
        "  - name: tone\n    scale: [1, 5]\n"
    )
    warnings = " ".join(line.text for line in verifier_warnings(Workspace(project), "vague"))
    assert "good" in warnings
    assert "levels" in warnings
    assert "gate" in warnings


def test_review_submit_takes_one_value_per_check(project: Project) -> None:
    code, output, _ = cli("trial", "review", "submit", "trl_x", "--verifier", "v", "--score", "1")
    assert code != 0 and "--check name=value" in output
