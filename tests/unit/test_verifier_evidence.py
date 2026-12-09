"""A code Verifier may return a plain mapping without evidence; a judge needs evidence."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from fakes import FakeProvider

from plural.agents import AgentBinding, AgentDefinition
from plural.apps.definition import AppAction, AppDefinition
from plural.common import ErrorCode
from plural.environments.definition import EnvironmentDefinition, EnvironmentRuntime
from plural.execution import JobRunner, JobStore
from plural.jobs import JobSpec, TaskJobSource
from plural.sandbox import ExecRequest, ExecResult, SandboxHandle
from plural.tasks import TaskDefinition
from plural.verifiers import (
    Check,
    CodeVerifier,
    Episode,
    EvidenceMissing,
    JudgeVerifier,
    VerifierDefinition,
    VerifierOutput,
)

CHECKS = (Check(name="ok", pass_fail=True),)


def _mapping(episode: Episode) -> dict[str, bool]:
    return {"ok": True}


def _bare(episode: Episode) -> VerifierOutput:
    return VerifierOutput(checks={"ok": True})


class ResultProvider(FakeProvider):
    """Writes the given result where a command Verifier or a judge leaves its own."""

    def __init__(self, result: dict[str, Any]) -> None:
        super().__init__("docker")
        self.result_payload = result

    async def exec(self, handle: SandboxHandle, request: ExecRequest) -> ExecResult:
        files = self.files[handle.sandbox_id]
        if request.stdin is not None or ".plural/verifier-input.json" not in files:
            return await super().exec(handle, request)
        judged = "judge" in json.loads(files[".plural/verifier-input.json"])
        path = "judge-result.json" if judged else "verifier-result.json"
        files[path] = json.dumps(self.result_payload).encode()
        return ExecResult(exit_code=0, duration_seconds=0.001)


def _task(verifier: VerifierDefinition) -> TaskDefinition:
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


async def _trial(tmp_path: Path, verifier: VerifierDefinition, provider: FakeProvider) -> Any:
    spec = JobSpec(
        source=TaskJobSource(task=_task(verifier)),
        agents=(AgentBinding(agent=AgentDefinition(name="agent", model="test/model")),),
    )
    result = await JobRunner(spec, provider=provider, store=JobStore(tmp_path / "j")).run()
    (trial,) = result.trials
    return trial


def test_a_code_verifier_may_return_a_plain_mapping_without_evidence() -> None:
    verifier = CodeVerifier(name="bare", run=_mapping, checks=CHECKS)
    result = verifier.invoke(Episode())
    assert result.checks == {"ok": 1.0}
    assert result.evidence == ()


def test_evidence_required_still_refuses_a_result_without_evidence() -> None:
    verifier = CodeVerifier(name="bare", run=_bare, checks=CHECKS, evidence_required=True)
    with pytest.raises(EvidenceMissing, match="returned no evidence"):
        verifier.invoke(Episode())


async def test_a_trial_scores_a_plain_mapping_without_evidence(tmp_path: Path) -> None:
    trial = await _trial(
        tmp_path, CodeVerifier(name="bare", run=_mapping, checks=CHECKS), FakeProvider("docker")
    )
    assert trial.status == "succeeded"
    assert trial.score == 1.0


async def test_a_command_verifier_may_write_a_plain_mapping(tmp_path: Path) -> None:
    verifier = CodeVerifier(name="script", run=("python", "verify.py"), checks=CHECKS)
    trial = await _trial(tmp_path, verifier, ResultProvider({"ok": True}))
    assert trial.status == "succeeded"
    assert trial.score == 1.0


async def test_a_trial_whose_verifier_requires_evidence_fails_without_it(tmp_path: Path) -> None:
    verifier = CodeVerifier(name="bare", run=_bare, checks=CHECKS, evidence_required=True)
    trial = await _trial(tmp_path, verifier, FakeProvider("docker"))
    assert trial.status == "failed"
    assert trial.error_code is ErrorCode.EVIDENCE_MISSING
    assert "returned no evidence" in (trial.error_message or "")


async def test_a_judge_without_evidence_fails(tmp_path: Path) -> None:
    judge = JudgeVerifier(
        name="judge",
        model="openai/gpt-5.6-luna",
        checks=(Check(name="ok", pass_fail=True, description="The work is done."),),
    )
    trial = await _trial(tmp_path, judge, ResultProvider({"checks": {"ok": True}}))
    assert trial.status == "failed"
    assert trial.error_code is ErrorCode.EVIDENCE_MISSING
