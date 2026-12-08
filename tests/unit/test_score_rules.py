"""The score is optional: numbers only, not judged, and scored, and pass and fail come only
from gates."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fakes import FakeProvider
from pydantic import TypeAdapter, ValidationError

from plural import Environment, Runtime, Task
from plural.agents import AgentBinding, AgentDefinition
from plural.benchmarks.results import AttemptEvidence, classify_attempt
from plural.cli.run_commands import gates_cell, score_cell
from plural.common import ExecutionTarget
from plural.environments.definition import EnvironmentDefinition, EnvironmentRuntime
from plural.execution import JobRunner, JobStore
from plural.jobs import BenchmarkJobSource, JobResult, JobSpec, TaskJobSource
from plural.project.runs import job_summaries
from plural.tasks import BenchmarkDefinition, TaskDefinition
from plural.verifiers import (
    Check,
    CodeVerifier,
    Episode,
    VerifierDefinition,
    VerifierOutput,
    score_of,
)


def _task(name: str, *verifiers: CodeVerifier) -> TaskDefinition:
    return TaskDefinition(
        task_id=name,
        instructions=f"Solve {name}",
        environment=EnvironmentDefinition(
            name=f"env-{name}",
            runtime=EnvironmentRuntime(
                provider="docker", targets=frozenset({ExecutionTarget.DOCKER})
            ),
        ),
        verifiers=verifiers,
    )


def _numbers(episode: Episode) -> VerifierOutput:
    return VerifierOutput(checks={"profit_usd": 40.0, "stockout_days": 3.0}, evidence=["books"])


def _not_applicable(episode: Episode) -> VerifierOutput:
    return VerifierOutput(checks={"resolved": None, "tone": None}, evidence=["no ticket"])


def _graded(episode: Episode) -> VerifierOutput:
    return VerifierOutput(checks={"resolved": True, "tone": 3}, evidence=["ticket"])


NUMBERS = CodeVerifier(
    name="books",
    run=_numbers,
    checks=(
        Check(name="profit_usd", number="USD"),
        Check(name="stockout_days", number="days", direction="lower", gate=True, target="<= 10"),
    ),
)
SCORED = (
    Check(name="resolved", pass_fail=True),
    Check(name="tone", scale=(1, 5), levels={1: "Rude.", 5: "Warm."}),
)


async def _run(tmp_path: Path, task: TaskDefinition) -> JobResult:
    spec = JobSpec(
        source=TaskJobSource(task=task),
        agents=(AgentBinding(agent=AgentDefinition(name="agent", model="test/model")),),
    )
    return await JobRunner(
        spec, provider=FakeProvider("docker"), store=JobStore(tmp_path / "jobs")
    ).run()


def test_a_score_is_never_one_by_default() -> None:
    assert score_of([]) is None
    assert NUMBERS.score({"profit_usd": 40.0}) is None


async def test_a_task_of_numbers_has_no_score_and_passes_by_its_gates(tmp_path: Path) -> None:
    task = _task("numbers", NUMBERS)
    assert not task.scored
    result = await _run(tmp_path, task)
    (trial,) = result.trials
    assert (trial.status, trial.score, trial.scored) == ("succeeded", None, False)
    assert trial.metrics["profit_usd"] == 40.0
    assert (trial.gates, trial.passed) == ({"stockout_days": True}, True)
    (aggregate,) = result.aggregates
    assert (aggregate.scored, aggregate.mean_score, aggregate.coverage) == (False, None, 0)
    assert aggregate.pass_rate == 1.0
    (summary,) = job_summaries(result.trials, result.job_id)
    assert summary["text"].startswith("measured")
    assert "score" not in summary["text"] and "not judged" not in summary["text"]


async def test_a_task_whose_checks_did_not_apply_is_not_judged(tmp_path: Path) -> None:
    task = _task("idle", CodeVerifier(name="desk", run=_not_applicable, checks=SCORED))
    assert task.scored
    result = await _run(tmp_path, task)
    (trial,) = result.trials
    assert (trial.status, trial.score, trial.scored) == ("succeeded", None, True)
    # No gates: the Trial is measured, not passed or failed.
    assert trial.passed is None
    (aggregate,) = result.aggregates
    assert (aggregate.scored, aggregate.mean_score) == (True, None)
    (summary,) = job_summaries(result.trials, result.job_id)
    assert summary["text"].startswith("not judged")
    row = {"score": trial.score, "status": trial.status}
    assert (score_cell(row), gates_cell(trial.passed)) == ("not judged", "-")
    evidence = AttemptEvidence(task="idle", status="succeeded", score=None)
    assert classify_attempt(evidence) == "not_judged"


async def test_a_scored_task_is_the_mean_of_its_checks(tmp_path: Path) -> None:
    task = _task("desk", CodeVerifier(name="desk", run=_graded, checks=SCORED))
    result = await _run(tmp_path, task)
    (trial,) = result.trials
    # resolved is 1, and tone 3 on a 1-to-5 scale is 0.5.
    assert (trial.score, trial.scored, trial.passed) == (0.75, True, None)
    (aggregate,) = result.aggregates
    assert (aggregate.scored, aggregate.mean_score) == (True, 0.75)
    assert score_cell({"score": trial.score, "status": trial.status}) == "0.750"


def test_a_benchmark_of_numbers_ranks_on_one_of_them() -> None:
    task = _task("numbers", NUMBERS)
    with pytest.raises(ValidationError, match="has no score to rank on.*profit_usd"):
        BenchmarkDefinition(name="vending", tasks=(task,))
    benchmark = BenchmarkDefinition(name="vending", tasks=(task,), primary_metric="profit_usd")
    assert benchmark.scoring.success_threshold == 1.0
    JobSpec(
        source=BenchmarkJobSource(benchmark=benchmark),
        agents=(AgentBinding(agent=AgentDefinition(name="agent", model="test/model")),),
    )


def _desk(name: str) -> CodeVerifier:
    return CodeVerifier(name=name, run=_graded, checks=(Check(name="resolved", pass_fail=True),))


def test_two_verifiers_grading_one_check_are_refused_on_the_task() -> None:
    environment = Environment(name="desk", version="0.1.0", runtime=Runtime.docker())
    with pytest.raises(ValidationError, match="both grade check 'resolved'"):
        Task(
            name="t", instructions="i", environment=environment, verifiers=(_desk("a"), _desk("b"))
        )


def test_two_verifiers_grading_one_check_are_refused_on_the_benchmark() -> None:
    from plural import Benchmark

    environment = Environment(name="desk", version="0.1.0", runtime=Runtime.docker())
    task = Task(name="t", instructions="i", environment=environment, verifiers=(_desk("a"),))
    with pytest.raises(ValidationError, match="both grade check 'resolved'"):
        Benchmark(name="b", version="1.0.0", tasks=(task,), verifiers=(_desk("b"),))


@pytest.mark.parametrize("run", ["total_reward", {"builtin": "total_reward"}])
def test_total_reward_names_why_rewards_never_score(run: Any) -> None:
    payload = {
        "name": "v",
        "type": "code",
        "run": run,
        "checks": [{"name": "ok", "pass_fail": True}],
    }
    with pytest.raises(ValidationError, match="rewards never become a score"):
        TypeAdapter(VerifierDefinition).validate_python(payload)
