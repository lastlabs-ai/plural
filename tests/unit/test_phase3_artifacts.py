from __future__ import annotations

from plural.agents import AgentBinding, AgentDefinition
from plural.catalog import ModelCatalog
from plural.common import RoutingSpec
from plural.environments.definition import EnvironmentDefinition
from plural.jobs import BenchmarkJobSource, JobSpec
from plural.tasks import BenchmarkDefinition, TaskDefinition
from plural.trajectory import normalize_trajectory
from plural.verifiers import DeterministicVerifier, VerifierRuntime, WeightedVerifier


def test_trajectory_normalizes_native_formats_and_preserves_original() -> None:
    original = {
        "messages": [{"role": "assistant", "content": "working"}],
        "actions": [{"type": "action", "name": "search"}],
        "tool_results": [{"type": "tool_result", "content": "found"}],
        "observations": [{"observation": {"status": "done"}}],
        "rewards": [{"reward": 1}],
        "costs": [{"cost": 0.01}],
        "timings": [{"latency_seconds": 0.2}],
    }
    trajectory = normalize_trajectory(original)
    assert [event.kind for event in trajectory.events] == [
        "message",
        "action",
        "tool_result",
        "observation",
        "reward",
        "cost",
        "timing",
    ]
    assert trajectory.original == original
    assert trajectory.events[0].original == original["messages"][0]

    jsonl = '{"role":"user","content":"go"}\n{"type":"reasoning","text":"think"}\n'
    assert [event.kind for event in normalize_trajectory(jsonl).events] == [
        "message",
        "reasoning",
    ]


def test_trajectory_reads_atif_steps() -> None:
    document = {
        "schema_version": "ATIF-v1.7",
        "agent": {"name": "codex", "model_name": "openai/gpt-5.6-sol"},
        "steps": [
            {"step_id": 1, "source": "user", "message": "Create hello.txt."},
            {
                "step_id": 2,
                "source": "agent",
                "message": "I'll create it.",
                "tool_calls": [
                    {
                        "tool_call_id": "call-1",
                        "function_name": "write_file",
                        "arguments": {"path": "hello.txt"},
                    }
                ],
                "observation": {
                    "results": [{"source_call_id": "call-1", "content": "File created"}]
                },
            },
        ],
    }
    trajectory = normalize_trajectory(document)
    assert [event.kind for event in trajectory.events] == [
        "message",
        "message",
        "action",
        "observation",
    ]
    assert trajectory.events[2].payload["function_name"] == "write_file"
    assert trajectory.original == document


def test_planning_pins_benchmark_task_and_catalog_endpoint() -> None:
    catalog = ModelCatalog()
    catalog_model = catalog.models()[0]
    endpoint = catalog_model.ordered_endpoints()[0]
    task = TaskDefinition(
        task_id="case",
        revision="1.2.3",
        instructions="Solve",
        environment=EnvironmentDefinition(name="env"),
        verifiers=(
            WeightedVerifier(
                verifier=DeterministicVerifier(
                    name="check",
                    check=("python", "check.py"),
                    runtime=VerifierRuntime(),
                )
            ),
        ),
    )
    agent = AgentBinding(
        agent=AgentDefinition(
            name="agent",
            model=catalog_model.id,
            routing=RoutingSpec(provider=endpoint.provider),
        )
    )
    benchmark = BenchmarkDefinition(name="suite", revision="2.3.4", tasks=(task,))
    plan = JobSpec(
        source=BenchmarkJobSource(benchmark=benchmark),
        agents=(agent,),
    ).plan(catalog)
    trial = plan.trials[0]

    assert trial.benchmark is not None
    assert trial.benchmark.model_dump() == {
        "name": "suite",
        "version": "2.3.4",
        "content_hash": benchmark.content_hash,
    }
    assert trial.task_pin.name == "case"
    assert trial.task_pin.version == "1.2.3"
    assert trial.task_pin.content_hash == task.content_hash
    assert trial.model.catalog_model_id == catalog_model.id
    assert trial.model.provider == endpoint.provider
    assert trial.model.upstream_id == endpoint.upstream_id
    assert trial.model.catalog_updated_at == catalog.updated_at
    assert plan.lock.task_pins == (trial.task_pin,)
    assert plan.lock.model_resolutions == (trial.model,)
