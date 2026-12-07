"""mypy --strict consumer smoke test for public exports."""

from __future__ import annotations

from typing import Any

from plural import (
    Agent,
    Benchmark,
    Check,
    Client,
    CodeVerifier,
    Environment,
    Harness,
    Job,
    JobResult,
    Message,
    Runtime,
    Task,
    TrialResult,
)
from plural.catalog import ModelCatalog
from plural.common import ErrorCode
from plural.environments import TraceDataset
from plural.execution import JobStore
from plural.jobs import JobPlan, RetryPolicy, TrialReceipt
from plural.sandbox import NetworkMode, SandboxProvider
from plural.tracing import Trace
from plural.types import Usage


class CustomHarness(Harness):
    name = "custom"

    def run(self, task: Any, agent: Any, environment: Any) -> dict[str, str]:
        return {"response": task.instructions}


def main() -> None:
    catalog: ModelCatalog = ModelCatalog()
    _ = catalog.get("openai/gpt-4o-mini")
    usage: Usage = Usage.from_counts(1, 1)
    msg: Message = Message(role="user", content="hi")
    trace: Trace = Trace(trace_id="t")
    env: Environment = Environment(name="x", version="0.1.0", runtime=Runtime.docker())
    ds: TraceDataset = TraceDataset.from_traces("d", [trace])
    assert usage.total_tokens == 2
    assert msg.role == "user"
    assert env.name == "x"
    assert len(ds) == 1
    harness = CustomHarness()
    verifier = CodeVerifier(
        name="v",
        run=("python", "-c", "pass"),
        checks=(Check(name="done", pass_fail=True),),
    )
    task = Task(
        name="1",
        instructions="Say hi.",
        environment=env,
        verifiers=(verifier,),
    )
    benchmark = Benchmark(
        name="b",
        version="1.0.0",
        tasks=(task,),
    )
    agent = Agent(
        name="a",
        model="openai/gpt-5.6-luna",
        harness=harness,
    )
    plan: JobPlan = Job(
        benchmark,
        agents=(agent,),
    ).plan
    assert plan.trial_count == 1
    runtime_provider: str = plan.trials[0].runtime_provider
    retry: RetryPolicy = RetryPolicy()
    verifier_definition: CodeVerifier = verifier
    _ = (
        Job,
        JobResult,
        JobStore,
        NetworkMode,
        SandboxProvider,
        TrialReceipt,
        TrialResult,
        ErrorCode,
        runtime_provider,
        retry,
        verifier_definition,
    )
    _ = Client


if __name__ == "__main__":
    main()
