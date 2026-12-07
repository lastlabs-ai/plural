from __future__ import annotations

import pytest
from pydantic import ValidationError

import plural
from plural import Agent, Benchmark, Environment, Harness, Job, Runtime, Task
from plural.tasks import TaskDefinition
from plural.verifiers import Check, CodeVerifier, HumanVerifier, JudgeVerifier


class CustomHarness(Harness):
    name = "custom"

    def run(self, task, agent, environment):
        return {"task": task.id}


def solved() -> CodeVerifier:
    return CodeVerifier(
        name="solved",
        run="python verifier.py",
        checks=(Check(name="correct", pass_fail=True, description="The answer is correct."),),
    )


def task(name: str, *, version: str = "0.1.0") -> Task:
    return Task(
        name=name,
        version=version,
        instructions=f"Solve {name}.",
        goals=("Return the correct answer.",),
        environment=Environment(name="world", version="1.0.0", runtime=Runtime.docker()),
        verifiers=(solved(),),
        initial_state={},
    )


def test_public_exports_use_plain_domain_names() -> None:
    for name in ("Agent", "Benchmark", "Environment", "Job", "Runtime", "Task"):
        assert name in plural.__all__
    assert not {
        "AgentDefinition",
        "AgentBinding",
        "BenchmarkDefinition",
        "EnvironmentDefinition",
        "JobSpec",
        "TaskDefinition",
        "VerifierDefinition",
        "WeightedVerifier",
        "native_actions_v1",
        "native_chat_v1",
    } & set(plural.__all__)


def test_agent_catalog_provider_fallback_and_single_harness(tmp_path) -> None:
    agent = Agent(
        model="openai/gpt-5.6-luna",
        provider="openai",
        fallback_models=("anthropic/claude-haiku-4-5",),
    )
    assert agent.name == "gpt-5.6-luna"
    assert agent.routing.provider == "openai"

    with pytest.raises(ValidationError, match="(?i)unknown model"):
        Agent(model="not-registered/model")
    with pytest.raises(ValidationError, match="not a catalog endpoint"):
        Agent(model="openai/gpt-5.6-luna", provider="not-a-provider")
    with pytest.raises(ValidationError, match="fallback models"):
        Agent(
            model="openai/gpt-5.6-luna",
            fallback_models=("not-registered/fallback",),
        )

    harness = CustomHarness()
    harness_agent = Agent(model="openai/gpt-5.6-luna", harness=harness)
    planned = Job(task("harness"), agents=(harness_agent,)).spec.agents[0]
    assert planned.harness_package is not None
    assert planned.harness_package.definition.name == type(harness).name
    assert planned.harness is not None
    with pytest.raises(ValidationError, match="harness_package"):
        Agent(
            model="openai/gpt-5.6-luna",
            harness=harness,
            harness_package=harness,  # type: ignore[call-arg]
        )


def test_verifier_contract_uses_checks_and_catalog_models() -> None:
    code = solved()
    assert code.run == ("python", "verifier.py")
    assert code.command == code.run
    assert code.grades
    assert [check.name for check in code.end_checks] == ["correct"]

    check = Check(name="quality", scale=(1, 5), description="Response quality.")
    judge = JudgeVerifier(
        name="judge",
        model="openai/gpt-5.6-luna",
        instructions="Judge the response.",
        checks=(check,),
    )
    human = HumanVerifier(name="human", checks=(check,))
    assert judge.checks == human.checks == (check,)
    assert judge.score({"quality": 4}) == 0.75
    with pytest.raises(ValidationError, match="(?i)unknown model"):
        JudgeVerifier(
            name="judge",
            model="not-registered/model",
            instructions="Judge.",
            checks=(check,),
        )


def test_task_compiles_python_environment_and_attaches_verifiers_directly() -> None:
    environment = Environment(name="world", version="1.2.3", runtime=Runtime.docker())
    verifier = solved()
    value = Task(
        name="case-1",
        instructions="Solve it.",
        environment=environment,
        verifiers=(verifier,),
    )
    assert value.environment.version == "1.2.3"
    assert value.verifiers == (verifier,)
    planned = Job(value, agents=(Agent(model="openai/gpt-5.6-luna"),)).spec.tasks[0]
    assert planned.verifiers == (verifier,)


def test_benchmark_requires_semver_and_exports_structured_diff() -> None:
    first = task("first")
    second = task("second")
    original = Benchmark(
        name="suite",
        version="1.0.0",
        tasks=(first, second),
        description="Two Tasks.",
    )
    changed = Benchmark(
        name="suite",
        version="1.1.0",
        tasks=(second, task("first", version="0.2.0")),
        description="Two Tasks, reordered.",
    )
    diff = original.diff(changed)
    assert [item.before.name for item in diff.updated] == ["first"]
    assert diff.reordered is True
    assert diff.configuration_changes["description"] == ("Two Tasks.", "Two Tasks, reordered.")
    with pytest.raises(ValidationError, match="primary_metric"):
        Benchmark(name="suite", version="1.0.0", tasks=(first,), primary_metric="reward")
    assert original.export() == original.dependency_graph()
    assert original.export()["benchmark"]["task_pins"][0]["name"] == "first"
    planned = Job(original, agents=(Agent(model="openai/gpt-5.6-luna"),)).plan
    assert planned.lock.benchmark is not None
    assert planned.lock.benchmark.content_hash == original.content_hash
    assert planned.trials[0].task_pin.content_hash == first.content_hash
    with pytest.raises(ValidationError, match="semantic version"):
        Benchmark(name="suite", version="latest", tasks=(first,))


def test_public_job_plans_and_sync_run_rejects_running_loop() -> None:
    source = task("case")
    job = Job(source, agents=(Agent(model="openai/gpt-5.6-luna"),), attempts=2)
    assert job.plan.trial_count == 2
    assert job.plan().trial_count == 2
    assert job.plan.trials[0].task_pin.content_hash == source.content_hash

    async def call_sync_run() -> None:
        with pytest.raises(RuntimeError, match="run_async"):
            job.run()

    import asyncio

    asyncio.run(call_sync_run())


def test_reset_options_are_gone_without_changing_a_tasks_hash():
    with pytest.raises(ValidationError, match="initial_state"):
        Task(
            name="case",
            instructions="Do it.",
            environment=Environment(name="world", version="1.0.0", runtime=Runtime.docker()),
            verifiers=(solved(),),
            reset_options={"level": 2},
        )
    definition = task("case").definition()
    # Tasks still serialize with the empty reset_options they were hashed with.
    assert definition.model_dump()["reset_options"] == {}
    stored = definition.model_dump(exclude={"source_hash"}) | {"reset_options": {"level": 2}}
    assert TaskDefinition.model_validate(stored).content_hash == (
        TaskDefinition.model_validate(definition.model_dump(exclude={"source_hash"})).content_hash
    )
