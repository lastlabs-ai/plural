"""A custom Harness runs a Job end to end, offline, from the Python SDK and the CLI."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from typer.testing import CliRunner

from plural import Agent, Benchmark, Environment, Job, Runtime, Task
from plural.catalog import CatalogContext, ModelCatalog, ModelSpec
from plural.cli.main import app
from plural.execution import JobStore
from plural.harness.retrieval import archive_bytes, validate_archive
from plural.project import Project, ResourceRef, Workspace
from plural.project.resources import load_harness_directory
from plural.sandbox import NetworkMode
from plural.verifiers import Check, CodeVerifier, VerifierRuntime

ROOT = Path(__file__).resolve().parents[2]
HARNESS = ROOT / "tests" / "fixtures" / "minimal_harness"
VERIFY = (
    "import json,pathlib; "
    "lines=pathlib.Path('artifacts/trajectory.jsonl').read_text().splitlines(); "
    "rows=[json.loads(l) for l in lines if l.strip()]; "
    "assert rows, 'missing harness trajectory'; "
    "pathlib.Path('verifier-result.json').write_text("
    "json.dumps({'checks':{'present':True},"
    "'evidence':[f'{len(rows)} trajectory rows']})+'\\n')"
)


def _job(*, provider: str = "local", attempts: int = 1, store: JobStore | None = None) -> Job:
    isolated = provider != "local"
    runtime = {
        "local": Runtime.local,
        "docker": lambda: Runtime.docker(network=NetworkMode.NO_NETWORK),
        "daytona": lambda: Runtime.daytona(network=NetworkMode.NO_NETWORK),
    }[provider]()
    environment = Environment(name="offline", version="1.0.0", runtime=runtime)
    verifier = CodeVerifier(
        name="evidence-present",
        run=("python", "-c", VERIFY),
        checks=(Check(name="present", pass_fail=True),),
        runtime=VerifierRuntime(
            provider=provider,
            image="python:3.12-slim" if isolated else None,
            network=NetworkMode.NO_NETWORK if isolated else NetworkMode.PUBLIC,
        ),
    )
    tasks = tuple(
        Task(
            name=name,
            instructions=f"Return a deterministic response for {name}.",
            environment=environment,
            verifiers=(verifier,),
        )
        for name in ("one", "two")
    )
    context = CatalogContext(ModelCatalog(entries=[ModelSpec(id="offline/deterministic")]))
    agent = context.agent(
        name="offline-agent",
        model="offline/deterministic",
        harness=load_harness_directory(HARNESS),
        auth="none",
    )
    return Job(
        Benchmark(name="offline-smoke", version="1.0.0", tasks=tasks),
        agents=(agent,),
        attempts=attempts,
        catalog=context.catalog,
        store=store,
    )


def test_a_custom_harness_runs_offline_and_resumes_without_rerunning(tmp_path: Path) -> None:
    job = _job(store=JobStore(tmp_path))
    first = asyncio.run(job.run_async())
    assert [trial.status for trial in first.trials] == ["succeeded", "succeeded"]
    assert all(trial.score == 1.0 for trial in first.trials)
    assert asyncio.run(job.run_async(resume=True)) == first


@pytest.mark.parametrize("provider", ["docker", "daytona"])
def test_a_remote_runtime_plans_without_credentials(provider: str) -> None:
    plan = _job(provider=provider).plan
    assert {trial.runtime_provider for trial in plan.trials} == {provider}


def test_attempts_are_independent_trials() -> None:
    plan = _job(attempts=3).plan
    assert plan.trial_count == 6
    assert len({trial.trial_id for trial in plan.trials}) == 6
    assert {trial.attempt for trial in plan.trials} == {1, 2, 3}


def test_a_benchmark_spans_environments_and_agents() -> None:
    verifier = CodeVerifier(
        name="correct", run=("python", "verify.py"), checks=(Check(name="correct", pass_fail=True),)
    )
    tasks = tuple(
        Task(
            name=name,
            instructions=f"Answer the {name} question.",
            environment=Environment(name=f"{name}-environment", runtime=Runtime.docker()),
            verifiers=(verifier,),
        )
        for name in ("refund", "shipping")
    )
    agents = (
        Agent(name="primary", model="openai/gpt-5.6-luna"),
        Agent(
            name="fallback",
            model="openai/gpt-5.6-luna",
            fallback_models=("anthropic/claude-haiku-4-5",),
        ),
    )
    benchmark = Benchmark(name="support", version="1.0.0", tasks=tasks)
    plan = Job(benchmark, agents=agents, attempts=2).plan
    assert plan.trial_count == 8
    assert len({trial.environment.name for trial in plan.trials}) == 2


def test_scaffolds_are_incomplete_and_validation_says_what_to_fill_in(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PLURAL_CONFIG_HOME", str(tmp_path / "config"))
    runner = CliRunner()
    assert runner.invoke(app, ["init", "demo"]).exit_code == 0
    monkeypatch.chdir(tmp_path / "demo")
    for command in (
        ["env", "init", "queue"],
        ["verifier", "init", "resolved", "--type", "code"],
        ["task", "init", "refund"],
    ):
        assert runner.invoke(app, command).exit_code == 0
    assert "refund" in runner.invoke(app, ["task", "list", "--local"]).output
    assert runner.invoke(app, ["task", "validate", "refund"]).exit_code != 0


def test_a_push_uploads_dependencies_first_within_the_archive_limits() -> None:
    workspace = Workspace(Project.find(ROOT / "examples" / "first-project"))
    order = workspace.dependency_order([ResourceRef("benchmark", "support-triage")])
    for ref in order:
        assert validate_archive(archive_bytes(workspace.load(ref).directory))
    assert str(order[-1]) == "benchmark/support-triage"
