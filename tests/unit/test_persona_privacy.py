"""A persona's instructions are private like State: Verifiers and the Inspector read them."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from fakes import FakeProvider

from plural import App, Environment, Runtime, State, action
from plural.agents import AgentBinding, AgentDefinition
from plural.apps.definition import AppAction, AppDefinition
from plural.apps.host import AppHost
from plural.environments.definition import EnvironmentDefinition, EnvironmentRuntime
from plural.execution import JobRunner, JobStore
from plural.execution.store import _artifact_role
from plural.jobs import JobSpec, TaskJobSource
from plural.sim import Persona, environment_cost, episode_personas
from plural.tasks import TaskDefinition
from plural.verifiers import Check, CodeVerifier, Episode, VerifierOutput

SECRET = "Never sell below $1.40 a bottle; that is your hidden floor."


class Thread(State):
    replies: list[str] = []


class Distributor(App[Thread]):
    name = "distributor"
    buyer = Persona("buyer", SECRET, script=lambda messages: "We can do $1.60.")

    @action
    def offer(self, price: float) -> str:
        """Offer the distributor a price."""
        reply = self.buyer.reply(self, f"I offer ${price:.2f}")
        self.state.replies = [*self.state.replies, reply]
        return reply


def test_the_agent_never_sees_a_personas_instructions_but_the_record_keeps_them(
    tmp_path: Path,
) -> None:
    host = AppHost(Environment(apps=[Distributor()], runtime=Runtime.local()), tmp_path)
    opening = host.reset(seed=1)
    envelope = host.step("offer", {"price": 1.5})

    seen = json.dumps([host.agent_view(opening), host.agent_view(envelope), envelope])
    assert "hidden floor" not in seen
    assert not list(tmp_path.rglob("*personas*"))
    (call,) = host.report()["personas"]
    assert call["instructions"] == SECRET

    personas = episode_personas([call])
    assert personas["buyer"].instructions == SECRET
    assert personas["buyer"].calls[0]["output"] == "We can do $1.60."
    # Recorded in the hosted project as State is, never as the Agent's output.
    assert _artifact_role(Path("personas.jsonl")) == "state"


def test_environment_cost_counts_only_live_calls() -> None:
    assert environment_cost([{"mode": "scripted"}, {"mode": "replayed", "cost_usd": 0}]) is None
    assert environment_cost([{"mode": "live", "cost_usd": 0.25}, {"mode": "live"}]) == 0.25


async def test_a_verifier_reads_personas_and_the_environment_cost(tmp_path: Path) -> None:
    seen: dict[str, Any] = {}

    def check(episode: Episode) -> VerifierOutput:
        seen["instructions"] = episode.personas["buyer"].instructions
        seen["environment_cost_usd"] = episode.usage.environment_cost_usd
        return VerifierOutput(checks={"sold": True}, evidence=("sold",))

    task = TaskDefinition(
        task_id="sell",
        instructions="Sell the batch.",
        environment=EnvironmentDefinition(
            name="desk",
            apps=(
                AppDefinition(
                    name="game",
                    kind="python",
                    python="game.py:Game",
                    actions=(AppAction(name="move", description="Make a move."),),
                ),
            ),
            runtime=EnvironmentRuntime(provider="docker"),
        ),
        verifiers=(
            CodeVerifier(name="sold", run=check, checks=(Check(name="sold", pass_fail=True),)),
        ),
    )
    provider = FakeProvider("docker")
    provider.host_personas = [
        {
            "step": 1,
            "persona": "buyer",
            "model": "openai/gpt-5.6-luna",
            "instructions": SECRET,
            "mode": "live",
            "input": "I offer $1.50",
            "output": "We can do $1.60.",
            "cost_usd": 0.002,
        }
    ]
    spec = JobSpec(
        source=TaskJobSource(task=task),
        agents=(AgentBinding(agent=AgentDefinition(name="a", model="test/model")),),
    )
    result = await JobRunner(spec, provider=provider, store=JobStore(tmp_path / "j")).run()

    (trial,) = result.trials
    assert trial.status == "succeeded", trial.error_message
    assert seen == {"instructions": SECRET, "environment_cost_usd": 0.002}
    assert trial.environment_cost_usd == 0.002
    # Nothing the Harness was sent holds the instructions.
    assert all(SECRET not in (item.stdin or b"").decode() for item in provider.harness_requests)
