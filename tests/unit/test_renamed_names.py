"""Every renamed or moved name fails, naming its replacement; nothing old still works."""

from __future__ import annotations

import importlib
import json
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

import plural
from plural import Agent, Harness, Runtime
from plural.agents import AgentDefinition
from plural.common import HarnessPackage, HarnessProtocol
from plural.harness import HarnessAgent, HarnessDefinition
from plural.identity import revision_hash
from plural.jobs import TrialReceipt, TrialSpec
from plural.tasks import Task
from plural.verifiers import VerifierRuntime

SCHEMAS = Path(plural.__file__).parent / "schemas" / "packages"

TOP_LEVEL = {
    "App",
    "State",
    "action",
    "initial",
    "Event",
    "Environment",
    "Runtime",
    "Task",
    "Benchmark",
    "Verifier",
    "CodeVerifier",
    "JudgeVerifier",
    "Check",
    "HumanVerifier",
    "Episode",
    "VerifierOutput",
    "Agent",
    "Harness",
    "HarnessAgent",
    "HarnessEnvironment",
    "HarnessTask",
    "HarnessResult",
    "Message",
    "Tool",
    "Job",
    "JobResult",
    "TrialResult",
    "Client",
    "__version__",
}


def package_schema(name: str) -> dict[str, Any]:
    return json.loads((SCHEMAS / f"{name}.schema.json").read_text(encoding="utf-8"))


def _keys(schema: dict[str, Any]) -> set[str]:
    return set(schema.get("properties", {}))


def test_the_top_level_is_exactly_what_a_project_needs() -> None:
    assert set(plural.__all__) == TOP_LEVEL
    assert all(hasattr(plural, name) for name in plural.__all__)
    with pytest.raises(AttributeError, match=r"has no attribute 'NoSuchName'"):
        plural.NoSuchName  # noqa: B018


def test_every_moved_name_fails_naming_its_home_and_lives_there() -> None:
    for home, names in plural._HOMES.items():
        module = importlib.import_module(home)
        for name in names:
            with pytest.raises(AttributeError, match=rf"^plural\.{name} is now {home}\.{name}$"):
                getattr(plural, name)
            assert hasattr(module, name), f"{home}.{name}"


@pytest.mark.parametrize(
    ("module", "old", "new"),
    [
        ("plural", "Plural", "plural.Client"),
        ("plural", "Studio", "plural.Client"),
        ("plural", "TimeoutError", "plural.errors.PluralTimeoutError"),
        ("plural", "Capability", "plural.sandbox.SandboxCapability"),
        ("plural", "Outcome", "plural.tracing.TraceOutcome"),
        ("plural", "Trial", "plural.execution.engine.TrialRunner"),
        ("plural", "DeterministicVerifier", "plural.CodeVerifier"),
        ("plural", "AgentVerifier", "plural.JudgeVerifier"),
        ("plural", "RubricCriterion", "plural.Check"),
        ("plural.verifiers", "DeterministicVerifier", "plural.CodeVerifier"),
        ("plural.verifiers", "AgentVerifier", "plural.JudgeVerifier"),
        ("plural.errors", "TimeoutError", "plural.errors.PluralTimeoutError"),
        ("plural.sandbox", "Capability", "plural.sandbox.SandboxCapability"),
        ("plural.sandbox.models", "Capability", "plural.sandbox.SandboxCapability"),
        ("plural.tracing", "Outcome", "plural.tracing.TraceOutcome"),
        ("plural.tracing.schema", "Outcome", "plural.tracing.TraceOutcome"),
        ("plural.execution", "Trial", "plural.execution.TrialRunner"),
        ("plural.execution.engine", "Trial", "plural.execution.engine.TrialRunner"),
    ],
)
def test_renamed_names_fail_naming_the_new_one(module: str, old: str, new: str) -> None:
    loaded = importlib.import_module(module)
    with pytest.raises(AttributeError, match=rf"^{module}\.{old} is now {new}$"):
        getattr(loaded, old)
    home, _, name = new.rpartition(".")
    assert hasattr(importlib.import_module(home), name)


@pytest.mark.parametrize("module", ["plural.client", "plural.studio"])
def test_renamed_modules_fail_naming_plural_hosted(module: str) -> None:
    with pytest.raises(ImportError, match=r"is now plural\.hosted; import plural\.Client"):
        importlib.import_module(module)


@pytest.mark.parametrize(
    ("model", "payload", "message"),
    [
        (Agent, {"model": "test/model", "auth_mode": "none"}, "Agent.auth_mode is now Agent.auth"),
        (
            Agent,
            {"model": "test/model", "secret_names": []},
            "Agent.secret_names is now Agent.secrets",
        ),
        (
            AgentDefinition,
            {"name": "a", "model": "test/model", "harness_kwargs": {}},
            "AgentDefinition.harness_kwargs is now AgentDefinition.harness_config",
        ),
        (
            Runtime,
            {"network_allowlist": ["a.example"]},
            "Runtime.network_allowlist is now Runtime.allowed_hosts",
        ),
        (
            Runtime,
            {"build_timeout_sec": 30},
            "Runtime.build_timeout_sec is now Runtime.build_timeout_seconds",
        ),
        (
            VerifierRuntime,
            {"resources": {"cpu": 1}},
            "VerifierRuntime.resources is now VerifierRuntime.compute",
        ),
        (
            HarnessDefinition,
            {"name": "h", "command": "python run.py", "environment": ["A"]},
            "HarnessDefinition.environment is now HarnessDefinition.env_vars",
        ),
        (
            HarnessProtocol,
            {"name": "h", "version": "1.0.0"},
            "HarnessProtocol.version is now HarnessProtocol.revision",
        ),
        (
            HarnessPackage,
            {"manifest": {}},
            "HarnessPackage.manifest is now HarnessPackage.definition",
        ),
        (
            TrialSpec,
            {"harness_stamp": None},
            "TrialSpec.harness_stamp is now TrialSpec.harness_grant",
        ),
        (
            TrialReceipt,
            {"harness_stamp": None},
            "TrialReceipt.harness_stamp is now TrialReceipt.harness_grant",
        ),
        (Task, {"name": "t", "instructions": "x", "party": 2}, "Task.party is now Task.party_size"),
    ],
)
def test_renamed_keys_fail_naming_the_new_key(
    model: Any, payload: dict[str, Any], message: str
) -> None:
    with pytest.raises(ValidationError, match=message.replace(".", r"\.")):
        model.model_validate(payload)


def test_renamed_attributes_fail_naming_the_new_one() -> None:
    agent = Agent(model="openai/gpt-5.6-luna", auth="none")
    with pytest.raises(AttributeError, match=r"Agent\.auth_mode is now Agent\.auth"):
        agent.auth_mode  # noqa: B018
    runtime = Runtime.docker(cpus=2)
    with pytest.raises(AttributeError, match=r"Runtime\.resources is now \w*Runtime\.compute"):
        runtime.resources  # noqa: B018
    harness_agent = HarnessAgent({"harness_config": {"sandbox": "read-only"}})
    with pytest.raises(AttributeError, match=r"harness_kwargs is now HarnessAgent\.harness_config"):
        harness_agent.harness_kwargs  # noqa: B018


def test_a_harness_subclass_with_environment_fails_naming_env_vars() -> None:
    with pytest.raises(TypeError, match=r"Old\.environment is now Old\.env_vars"):

        class Old(Harness):
            name = "old"
            environment = ("TOKEN",)

            def run(self, task: Any, agent: Any, environment: Any) -> str:
                return ""


def test_agent_identity_still_hashes_the_original_field_names() -> None:
    definition = AgentDefinition(name="agent", model="test/model", auth="none")
    payload = definition.model_dump(mode="json", exclude={"harness", "harness_package"})
    del payload["credentials"]
    del payload["external"]
    payload["harness_kwargs"] = payload.pop("harness_config")
    payload["auth_mode"] = payload.pop("auth")
    payload["secret_names"] = payload.pop("secrets")
    payload["harness"] = None
    assert definition.content_hash == revision_hash("agent", payload)


def test_package_schemas_show_only_new_keys() -> None:
    agent = _keys(package_schema("Agent"))
    assert {"harness_config", "auth", "secrets"} <= agent
    assert not {"harness_kwargs", "auth_mode", "secret_names"} & agent
    runtime = _keys(package_schema("Environment")["$defs"]["EnvironmentRuntime"])
    assert {"allowed_hosts", "compute", "build_timeout_seconds"} <= runtime
    assert not {"network_allowlist", "resources", "build_timeout_sec"} & runtime
