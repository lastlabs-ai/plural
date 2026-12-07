"""A code Verifier that requires evidence is refused locally without it."""

from __future__ import annotations

from pathlib import Path

import pytest
from fakes import FakeProvider

from plural.agents import AgentBinding, AgentDefinition
from plural.apps.definition import AppAction, AppDefinition
from plural.common import ErrorCode
from plural.environments.definition import EnvironmentDefinition, EnvironmentRuntime
from plural.execution import JobRunner, JobStore
from plural.jobs import JobSpec, TaskJobSource
from plural.tasks import TaskDefinition
from plural.verifiers import (
    Check,
    CodeVerifier,
    Episode,
    EvidenceMissing,
    VerifierOutput,
)

CHECKS = (Check(name="ok", pass_fail=True),)


def _bare(episode: Episode) -> VerifierOutput:
    return VerifierOutput(checks={"ok": True})


def _task(verifier: CodeVerifier) -> TaskDefinition:
    game = AppDefinition(
        name="game",
        kind="python",
        python="game.py:Game",
        actions=(AppAction(name="move", description="Make a move."),),
    )
    return TaskDefinition(
        task_id="desk-task",
        instructions="Do the work.",
        environment=EnvironmentDefinition(
            name="desk", apps=(game,), runtime=EnvironmentRuntime(provider="docker")
        ),
        verifiers=(verifier,),
    )


def _spec(task: TaskDefinition) -> JobSpec:
    return JobSpec(
        source=TaskJobSource(task=task),
        agents=(AgentBinding(agent=AgentDefinition(name="agent", model="test/model")),),
    )


def test_a_result_without_evidence_is_refused() -> None:
    verifier = CodeVerifier(name="bare", run=_bare, checks=CHECKS)
    with pytest.raises(EvidenceMissing, match="returned no evidence"):
        verifier.invoke(Episode())
    allowed = CodeVerifier(name="bare", run=_bare, checks=CHECKS, evidence_required=False)
    assert allowed.invoke(Episode()).checks == {"ok": 1.0}


async def test_a_trial_whose_verifier_gives_no_evidence_fails_as_evidence_missing(
    tmp_path: Path,
) -> None:
    task = _task(CodeVerifier(name="bare", run=_bare, checks=CHECKS))
    result = await JobRunner(
        _spec(task), provider=FakeProvider("docker"), store=JobStore(tmp_path / "j")
    ).run()

    (trial,) = result.trials
    assert trial.status == "failed"
    assert trial.error_code is ErrorCode.EVIDENCE_MISSING
    assert "returned no evidence" in (trial.error_message or "")
