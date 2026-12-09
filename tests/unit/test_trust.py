"""Every Trial is Verified or says why, and a sandbox that cannot isolate the App host fails."""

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
    badge,
    label_counts,
    publishable,
    reasons_against,
    trust_labels,
    verification_counts,
    verification_text,
    verified,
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
        (
            {"provider": "local", "app_isolation": "none", "docker_missing": True},
            "isolation",
            "none",
            "Docker isn't running (start Docker to verify)",
        ),
        ({"provider": "docker", "app_isolation": "none"}, "isolation", "none", "shared an OS user"),
        ({"provider": "daytona"}, "isolation", "none", "never started"),
        ({"provider": "local", "external": True}, "isolation", "external", None),
        ({"provider": "docker", "external": True}, "record", "unattested", "not recorded"),
        (
            {"provider": "docker", "external": True},
            "model_calls",
            "direct",
            "went directly to your provider (route them through Plural's gateway to verify)",
        ),
        (
            {"provider": "docker", "external": True, "gateway_log": True},
            "model_calls",
            "plural_gateway",
            None,
        ),
        (
            {"provider": "docker", "app_isolation": "os_user"},
            "isolation",
            "os_user",
            "internet was open",
        ),
        (
            {**SANDBOXED, "conformance": "failed", "conformance_failures": ("NET-2",)},
            "isolation",
            "os_user",
            "failed conformance: NET-2",
        ),
        ({**SANDBOXED, "conformance": "missing"}, "isolation", "os_user", "no conformance"),
        (SANDBOXED, "isolation", "sandbox", None),
        (SANDBOXED, "model_calls", "plural_gateway", None),
        ({**SANDBOXED, "gateway_log": False}, "model_calls", "direct", "not recorded"),
        ({**SANDBOXED, "own_endpoint": True}, "model_calls", "direct", "your own model endpoint"),
        (
            {**SANDBOXED, "own_credentials": "key", "model_vendor": "openai"},
            "model_calls",
            "direct",
            "ran with your own OpenAI key",
        ),
        (
            {**SANDBOXED, "own_credentials": "account", "model_vendor": "anthropic"},
            "model_calls",
            "direct",
            "your own Anthropic account",
        ),
        (
            {**SANDBOXED, "external": True, "gateway_log": False},
            "model_calls",
            "direct",
            "your provider",
        ),
        ({**SANDBOXED, "custom_harness": True}, "model_calls", "plural_gateway", None),
        (
            {**SANDBOXED, "custom_harness": True, "network": "public"},
            "model_calls",
            "direct",
            "call models directly",
        ),
        (SANDBOXED, "record", "unattested", "waiting for Plural's checks"),
        ({**SANDBOXED, "gateway_log": False}, "record", "unattested", "not recorded"),
        ({**SANDBOXED, "host_report_signed": False}, "record", "unattested", "wasn't signed"),
        ({**SANDBOXED, "host_report_signed": None}, "record", "unattested", "didn't finish"),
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


def test_verified_needs_isolation_the_gateway_and_attestation_and_publishing_needs_sandbox() -> (
    None
):
    sandboxed = trust_labels(TrustFacts(**SANDBOXED))
    assert not verified(sandboxed) and not publishable(sandboxed)
    assert badge(sandboxed) == "Not verified: waiting for Plural's checks"
    assert verified(attested(sandboxed)) and publishable(attested(sandboxed))
    assert badge(attested(sandboxed)) == "Verified"
    docker = attested(trust_labels(TrustFacts(**{**SANDBOXED, "network": "public"})))
    assert docker.isolation == "os_user"
    assert verified(docker) and not publishable(docker)
    local = attested(trust_labels(TrustFacts(provider="local", app_isolation="none")))
    assert not verified(local) and not publishable(local)
    assert not verified(None) and not publishable(None)


def test_not_verified_says_why_in_plain_words_and_the_fix() -> None:
    labels = trust_labels(
        TrustFacts(
            provider="local",
            app_isolation="none",
            host_report_signed=True,
            docker_missing=True,
            own_credentials="key",
            model_vendor="openai",
        )
    )
    assert badge(labels) == (
        "Not verified: Docker isn't running (start Docker to verify); ran with your own "
        "OpenAI key (sign in with plural auth login to verify); not recorded (run plural "
        "auth login in a project bound to pluralintel.com to verify)"
    )
    os_user = attested(
        trust_labels(TrustFacts(provider="docker", app_isolation="os_user", gateway_log=True))
    )
    assert os_user.reasons["isolation"] and badge(os_user) == "Verified"
    assert reasons_against("sandbox", "plural_gateway", "unreported", {}) == (
        "waiting for Plural's checks",
    )


def test_label_counts_count_each_fact_and_unknown_without_labels() -> None:
    labels = trust_labels(TrustFacts(**SANDBOXED))
    counts = label_counts([labels, labels, None])
    assert counts == {
        "isolation": {"sandbox": 2, "unknown": 1},
        "model_calls": {"plural_gateway": 2, "unknown": 1},
        "record": {"unattested": 2, "unknown": 1},
    }


def test_a_jobs_badge_counts_its_trials_and_their_reasons() -> None:
    good = attested(trust_labels(TrustFacts(**SANDBOXED)))
    waiting = trust_labels(TrustFacts(**SANDBOXED))
    assert verification_text(verification_counts([good, good])) == "Verified"
    assert verification_text(verification_counts([waiting])) == (
        "Not verified: waiting for Plural's checks"
    )
    counts = verification_counts([good, waiting, None])
    assert (counts["verified"], counts["not_verified"]) == (1, 2)
    assert verification_text(counts) == (
        "Not verified: 2 of 3 Trials, waiting for Plural's checks (1 of 2); "
        "the Trial stopped before it started, so Plural observed nothing (1 of 2)"
    )
    assert verification_text(verification_counts([])) == ""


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
    assert "shared an OS user with the Apps" in trial.trust.reasons["isolation"][0]


async def test_an_isolated_trial_says_what_keeps_it_from_the_top_labels(tmp_path: Path) -> None:
    provider = FakeProvider("docker")

    result = await JobRunner(
        _spec(_task()), provider=provider, store=JobStore(tmp_path / "j"), environ=dict(os.environ)
    ).run()

    (trial,) = result.trials
    assert trial.status == "succeeded", trial.error_message
    assert trial.trust is not None
    assert (trial.trust.isolation, trial.trust.model_calls) == ("os_user", "direct")
    assert trial.trust.facts.app_isolation == "os_user"
    assert trial.trust.facts.host_report_signed is True
    reasons = " | ".join(trial.trust.reasons["isolation"])
    assert "internet was open" in reasons
    assert "docker has no conformance report" in reasons
    assert trial.trust.reasons["model_calls"] == (
        "ran with your own test key (sign in with plural auth login to verify)",
    )


async def test_a_recorded_trial_on_a_conforming_provider_is_sandboxed_through_the_gateway(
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
    assert (trial.trust.isolation, trial.trust.model_calls) == ("sandbox", "plural_gateway")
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
