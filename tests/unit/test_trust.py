"""Every Trial gets trust labels, and a sandbox that can't isolate the App host fails closed."""

from __future__ import annotations

import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest
from fakes import FakeProvider

from plural.agents import AgentBinding, AgentDefinition
from plural.apps.definition import AppAction, AppDefinition
from plural.common import ErrorCode
from plural.environments.definition import EnvironmentDefinition, EnvironmentRuntime
from plural.execution import JobRunner, JobStore
from plural.execution.engine import (
    GATEWAY_KEY_MAX_SECONDS,
    ISOLATION_REQUIRED,
    PACKAGE_INDEX_HOSTS,
    default_allowlist,
    sandbox_lifetime,
)
from plural.execution.metering import GatewayUsage
from plural.jobs import JobSpec, TaskJobSource
from plural.sandbox import NetworkMode, SandboxHandle, SandboxRequirements
from plural.sandbox.conformance import CHECKS, CheckResult, ConformanceReport, save_report
from plural.tasks import TaskDefinition
from plural.trust import (
    TrustFacts,
    attested,
    counts_text,
    label_counts,
    publishable,
    trust_labels,
)
from plural.verifiers import Check, CodeVerifier, Episode, VerifierOutput

PINNED = "sha256:" + "a" * 64


def _scored(episode: Episode) -> VerifierOutput:
    return VerifierOutput(checks={"ok": True}, evidence=("scored",))


def _task(**runtime: Any) -> TaskDefinition:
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
            name="desk",
            apps=(game,),
            runtime=EnvironmentRuntime(provider="docker", **runtime),
        ),
        verifiers=(
            CodeVerifier(name="ok", run=_scored, checks=(Check(name="ok", pass_fail=True),)),
        ),
    )


def _spec(task: TaskDefinition) -> JobSpec:
    return JobSpec(
        source=TaskJobSource(task=task),
        agents=(AgentBinding(agent=AgentDefinition(name="agent", model="test/model")),),
    )


class _Pinned(FakeProvider):
    async def create(self, requirements: SandboxRequirements) -> SandboxHandle:
        handle = await super().create(requirements)
        return handle.model_copy(update={"image_identity": PINNED})


def _passed(provider: str) -> ConformanceReport:
    return ConformanceReport(
        provider=provider,
        provider_version=provider,
        checked_at=datetime(2026, 11, 1, tzinfo=timezone.utc),
        checks=tuple(
            CheckResult(id=key, title=title, passed=True) for key, title in CHECKS.items()
        ),
    )


SANDBOXED = {
    "provider": "daytona",
    "app_isolation": "os_user",
    "network": "allowlist",
    "conformance": "passed",
    "host_report_signed": True,
    "gateway_log": True,
}


@pytest.mark.parametrize(
    ("facts", "label", "value", "reason"),
    [
        ({"provider": "local", "app_isolation": "none"}, "isolation", "none", "local Runtime"),
        ({"provider": "docker", "app_isolation": "none"}, "isolation", "none", "shared an OS user"),
        ({"provider": "daytona"}, "isolation", "none", "never started"),
        (
            {"provider": "docker", "app_isolation": "os_user"},
            "isolation",
            "os_user",
            "open internet",
        ),
        (
            {**SANDBOXED, "conformance": "failed", "conformance_failures": ("NET-2",)},
            "isolation",
            "os_user",
            "failed conformance: NET-2",
        ),
        ({**SANDBOXED, "conformance": "missing"}, "isolation", "os_user", "no conformance"),
        (SANDBOXED, "isolation", "sandbox", None),
        (SANDBOXED, "model_calls", "witnessed", None),
        ({**SANDBOXED, "gateway_log": False}, "model_calls", "reported", "not recorded"),
        ({**SANDBOXED, "own_endpoint": True}, "model_calls", "reported", "its own endpoint"),
        ({**SANDBOXED, "external": True}, "model_calls", "reported", "External Agent"),
        ({**SANDBOXED, "custom_harness": True}, "model_calls", "witnessed", None),
        (
            {**SANDBOXED, "custom_harness": True, "network": "public"},
            "model_calls",
            "reported",
            "network was open",
        ),
        (SANDBOXED, "record", "unattested", "only the hosted platform"),
        ({**SANDBOXED, "host_report_signed": False}, "record", "unattested", "not signed"),
        ({**SANDBOXED, "host_report_signed": None}, "record", "unattested", "did not finish"),
    ],
)
def test_each_label_follows_from_what_the_engine_observed(
    facts: dict[str, Any], label: str, value: str, reason: str | None
) -> None:
    labels = trust_labels(TrustFacts(**facts))
    assert getattr(labels, label) == value
    if reason is None:
        assert labels.reasons[label] == ()
    else:
        assert any(reason in line for line in labels.reasons[label]), labels.reasons


def test_only_sandbox_witnessed_and_attested_is_publishable() -> None:
    labels = trust_labels(TrustFacts(**SANDBOXED))
    assert not publishable(labels)
    assert publishable(attested(labels))
    assert attested(labels).reasons["record"] == ()
    local = trust_labels(TrustFacts(provider="local", app_isolation="none", gateway_log=True))
    assert not publishable(attested(local))
    assert not publishable(None)


def test_label_counts_read_as_one_line() -> None:
    labels = trust_labels(TrustFacts(**SANDBOXED))
    counts = label_counts([labels, labels, None])
    assert counts["isolation"] == {"sandbox": 2, "unknown": 1}
    assert counts_text(counts) == (
        "isolation 2 sandbox, 1 unknown; model calls 1 unknown, 2 witnessed; "
        "record 2 unattested, 1 unknown"
    )


async def test_a_sandbox_that_cannot_isolate_the_app_host_fails_closed(tmp_path: Path) -> None:
    provider = FakeProvider("docker", isolates=False)

    result = await JobRunner(
        _spec(_task()), provider=provider, store=JobStore(tmp_path / "j"), environ=dict(os.environ)
    ).run()

    (trial,) = result.trials
    assert trial.status == "failed"
    assert trial.error_code is ErrorCode.ENVIRONMENT_FAILED
    assert trial.error_message == ISOLATION_REQUIRED
    assert "isolation: best_effort" in ISOLATION_REQUIRED
    assert provider.harness_runs == 0
    assert not any(path.startswith(".plural/apps/") for path in provider.uploads)


async def test_best_effort_runs_anyway_with_isolation_none(tmp_path: Path) -> None:
    provider = FakeProvider("docker", isolates=False)

    result = await JobRunner(
        _spec(_task(isolation="best_effort")),
        provider=provider,
        store=JobStore(tmp_path / "j"),
        environ=dict(os.environ),
    ).run()

    (trial,) = result.trials
    assert trial.status == "succeeded", trial.error_message
    assert trial.trust is not None and trial.trust.isolation == "none"
    assert "the App host shared an OS user with the Agent" in trial.trust.reasons["isolation"]


async def test_an_isolated_trial_says_what_keeps_it_from_the_top_labels(tmp_path: Path) -> None:
    provider = FakeProvider("docker")

    result = await JobRunner(
        _spec(_task()), provider=provider, store=JobStore(tmp_path / "j"), environ=dict(os.environ)
    ).run()

    (trial,) = result.trials
    assert trial.status == "succeeded", trial.error_message
    assert trial.trust is not None
    assert (trial.trust.isolation, trial.trust.model_calls) == ("os_user", "reported")
    assert trial.trust.facts.app_isolation == "os_user"
    assert trial.trust.facts.host_report_signed is True
    reasons = " | ".join(trial.trust.reasons["isolation"])
    assert "open internet" in reasons
    assert "no conformance report for docker" in reasons
    assert "not recorded" in trial.trust.reasons["model_calls"][0]


async def test_a_recorded_trial_on_a_conforming_provider_is_sandboxed_and_witnessed(
    tmp_path: Path,
) -> None:
    save_report(_passed("docker"))
    provider = _Pinned("docker")
    minted: list[int] = []

    def gateway_keys(trial_id: str, execution_id: int, ttl: int) -> str:
        minted.append(ttl)
        return "plural_trial-execution-key"

    environ = {
        **os.environ,
        "PLURAL_API_KEY": "plural_the-users-own-key",
        "PLURAL_API_URL": "https://api.example.test",
    }
    result = await JobRunner(
        _spec(_task(allowed_hosts=("data.example.test",))),
        provider=provider,
        store=JobStore(tmp_path / "j"),
        environ=environ,
        gateway_keys=gateway_keys,
    ).run()

    (trial,) = result.trials
    assert trial.status == "succeeded", trial.error_message
    assert trial.trust is not None
    assert (trial.trust.isolation, trial.trust.model_calls) == ("sandbox", "witnessed")
    assert trial.trust.record == "unattested"
    assert trial.trust.reasons["isolation"] == trial.trust.reasons["model_calls"] == ()
    (requirements,) = provider.created
    assert requirements.network is NetworkMode.ALLOWLIST
    assert "api.example.test" in requirements.network_allowlist
    assert "data.example.test" in requirements.network_allowlist
    assert set(PACKAGE_INDEX_HOSTS) <= set(requirements.network_allowlist)
    assert minted and minted[0] >= sandbox_lifetime(_task())


async def test_a_recorded_trials_usage_and_cost_come_from_the_gateway(tmp_path: Path) -> None:
    metered = GatewayUsage(calls=4, prompt_tokens=1_200, completion_tokens=300, cost_usd=0.0042)
    asked: list[tuple[str, int]] = []

    def gateway_usage(trial_id: str, execution_id: int) -> GatewayUsage:
        asked.append((trial_id, execution_id))
        return metered

    result = await JobRunner(
        _spec(_task()),
        provider=FakeProvider("docker"),
        store=JobStore(tmp_path / "j"),
        environ={**os.environ, "PLURAL_API_KEY": "plural_the-users-own-key"},
        gateway_keys=lambda *_: "plural_trial-execution-key",
        gateway_usage=gateway_usage,
    ).run()

    (trial,) = result.trials
    assert trial.status == "succeeded", trial.error_message
    assert [execution for _, execution in asked] == [0]
    assert trial.receipt.cost_usd == 0.0042
    assert trial.metrics["cost_usd"] == 0.0042
    assert trial.metrics["total_tokens"] == 1_500
    assert trial.integrity == ()


async def test_an_unrecorded_trial_keeps_the_harness_usage(tmp_path: Path) -> None:
    result = await JobRunner(
        _spec(_task()),
        provider=FakeProvider("docker"),
        store=JobStore(tmp_path / "j"),
        environ=dict(os.environ),
        gateway_usage=lambda *_: pytest.fail("an unrecorded Trial has no gateway key"),
    ).run()

    (trial,) = result.trials
    assert trial.receipt.cost_usd == 0.01
    assert trial.metrics["total_tokens"] == 12


async def test_every_sandbox_is_labeled_and_cannot_outlive_its_trial(tmp_path: Path) -> None:
    provider = FakeProvider("docker")
    spec = _spec(_task())

    await JobRunner(
        spec, provider=provider, store=JobStore(tmp_path / "j"), environ=dict(os.environ)
    ).run()

    (requirements,) = provider.created
    trial = spec.plan().trials[0]
    assert requirements.labels["plural.job"] == spec.job_id
    assert requirements.labels["plural.trial"] == trial.trial_id
    assert requirements.labels["plural.execution"] == "0"
    assert requirements.labels["plural.owner"]
    assert requirements.lifetime_seconds == sandbox_lifetime(_task())
    assert requirements.isolation == "required"
    assert requirements.network is NetworkMode.PUBLIC


def test_the_default_allowlist_names_the_gateway_and_the_package_index() -> None:
    hosts = default_allowlist({"PLURAL_API_URL": "https://api.pluralintel.com/v1"}, ("x.test",))
    assert hosts[0] == "api.pluralintel.com"
    assert "x.test" in hosts and set(PACKAGE_INDEX_HOSTS) <= set(hosts)
    assert len(hosts) == len(set(hosts))


def test_a_gateway_key_lives_as_long_as_the_sandbox_up_to_a_week() -> None:
    task = _task()
    environment = task.environment.model_copy(
        update={"limits": task.environment.limits.model_copy(update={"max_seconds": 3 * 86_400})}
    )
    long = task.model_copy(update={"environment": environment})
    assert sandbox_lifetime(long) > 86_400
    assert GATEWAY_KEY_MAX_SECONDS == 7 * 86_400
