"""An open network with a deny list: the field, its enforcement, and Verified (open network)."""

from __future__ import annotations

import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest
from fakes import FakeProvider

from plural.agents import AgentBinding, AgentDefinition
from plural.apps.definition import AppAction, AppDefinition
from plural.catalog.edit import KNOWN_HOSTS
from plural.catalog.sync import DATA_PATH
from plural.common import (
    ErrorCode,
    ExecutionTarget,
    FileDeclaration,
    HarnessBinding,
    HarnessPackage,
    HarnessProtocol,
    PackageSource,
)
from plural.environments.definition import EnvironmentDefinition, EnvironmentRuntime
from plural.execution import JobRunner, JobStore
from plural.execution.policy import ProjectPolicy, resolve_effective_policy
from plural.external import new_signing_key
from plural.jobs import JobSpec, TaskJobSource
from plural.project.resources import runtime_from_manifest
from plural.sandbox import (
    ExecRequest,
    ExecResult,
    NetworkMode,
    SandboxCapability,
    SandboxError,
    SandboxHandle,
    SandboxRequirements,
)
from plural.sandbox.conformance import (
    CHECKS,
    OPEN_NETWORK_CHECKS,
    CheckResult,
    ConformanceReport,
    open_network_status,
    save_report,
)
from plural.sandbox.daytona import DaytonaProvider
from plural.sandbox.docker import DockerProvider
from plural.sandbox.egress import (
    CHAIN,
    PROXY_PORT,
    egress_rules,
    enforce_deny_list,
    setup_script,
)
from plural.sandbox.egress_proxy import DenyList
from plural.sandbox.models import runtime_hash_payload
from plural.sandbox.network import (
    MODEL_PROVIDERS,
    check_host_entry,
    expand_hosts,
    model_provider_hosts,
    provider_hosts,
    provider_key_names,
)
from plural.tasks import LiveSettings, TaskDefinition
from plural.trust import (
    VERIFIED_OPEN,
    TrustFacts,
    attested,
    badge,
    publishable,
    trust_labels,
    verification_counts,
    verification_text,
    verified,
    why_not_verified,
)
from plural.verifiers import Check, CodeVerifier, Episode, VerifierOutput

PINNED = "sha256:" + "b" * 64
DENY = ("model_providers", "paper-api.alpaca.markets")


# --- The Runtime field -------------------------------------------------------------------


def test_yaml_writes_an_open_network_as_mode_and_deny() -> None:
    runtime = runtime_from_manifest(
        {"provider": "daytona", "network": {"mode": "open", "deny": list(DENY)}}
    )
    assert runtime.network is NetworkMode.OPEN
    assert runtime.denied_hosts == DENY
    assert SandboxCapability.NETWORK_DENYLIST in runtime.required_capabilities()


def test_todays_allowlist_also_loads_as_mode_and_allow_with_the_same_identity() -> None:
    flat = runtime_from_manifest(
        {"provider": "daytona", "network": "allowlist", "allowed_hosts": ["pypi.org"]}
    )
    block = runtime_from_manifest(
        {"provider": "daytona", "network": {"mode": "allowlist", "allow": ["pypi.org"]}}
    )
    assert flat == block
    assert _environment(flat).content_hash == _environment(block).content_hash
    public = EnvironmentRuntime.model_validate({"network": {"mode": "public"}})
    assert public == EnvironmentRuntime.model_validate({"network": "public"})


def test_a_runtime_that_denies_nothing_keeps_the_identity_it_had() -> None:
    payload = runtime_hash_payload(EnvironmentRuntime().model_dump(mode="json"))
    assert "denied_hosts" not in payload
    denying = EnvironmentRuntime.model_validate({"network": {"mode": "open", "deny": ["a.com"]}})
    assert runtime_hash_payload(denying.model_dump(mode="json"))["denied_hosts"] == ["a.com"]
    assert _environment(EnvironmentRuntime()).content_hash != _environment(denying).content_hash


@pytest.mark.parametrize(
    ("network", "message"),
    [
        ({"mode": "public", "deny": ["a.com"]}, "deny is for mode: open"),
        ({"mode": "open", "allow": ["a.com"]}, "allow is for mode: allowlist"),
        ({"deny": ["a.com"]}, "needs a mode"),
        ({"mode": "open", "block": ["a.com"]}, "unknown keys"),
        ({"mode": "open", "deny": ["a.com:443"]}, "not a host name"),
        ({"mode": "open", "deny": ["bad host"]}, "not a host name"),
    ],
)
def test_a_network_block_that_does_not_fit_its_mode_is_refused(
    network: dict[str, Any], message: str
) -> None:
    with pytest.raises(ValueError, match=re.escape(message)):
        EnvironmentRuntime.model_validate({"network": network})
    with pytest.raises(ValueError):
        EnvironmentRuntime.model_validate({"network": "public", "denied_hosts": ["a.com"]})


def test_deny_entries_take_hosts_wildcards_addresses_ranges_and_groups() -> None:
    assert check_host_entry("API.Example.com.") == "api.example.com"
    assert check_host_entry("*.Example.com") == "*.example.com"
    assert check_host_entry("10.0.0.0/8") == "10.0.0.0/8"
    assert check_host_entry("203.0.113.7") == "203.0.113.7/32"
    assert check_host_entry(MODEL_PROVIDERS) == MODEL_PROVIDERS
    assert expand_hosts([MODEL_PROVIDERS, "a.com"])[-1] == "a.com"
    assert set(model_provider_hosts()) <= set(expand_hosts([MODEL_PROVIDERS]))


async def test_a_local_run_with_a_deny_list_is_refused_because_nothing_could_enforce_it() -> None:
    from plural.sandbox.local import LocalProvider

    runtime = EnvironmentRuntime.local(network="open", denied_hosts=("api.openai.com",))
    environment = EnvironmentDefinition(name="desk", runtime=runtime)
    agent = AgentDefinition(name="agent", model="test/model")
    local = await LocalProvider().capabilities()
    assert SandboxCapability.NETWORK_DENYLIST not in local.capabilities
    with pytest.raises(Exception, match="network_denylist .* not enforceable by provider 'local'"):
        resolve_effective_policy(
            environment=environment,
            agent=agent,
            grant=None,
            project=ProjectPolicy.permissive(allow_unsafe_local=True),
            provider=local,
            requested_target=ExecutionTarget.LOCAL,
        )
    detached = _capabilities("local", local.capabilities | {SandboxCapability.NETWORK_DENYLIST})
    policy = resolve_effective_policy(
        environment=environment,
        agent=agent,
        grant=None,
        project=ProjectPolicy.permissive(allow_unsafe_local=True),
        provider=detached,
        requested_target=ExecutionTarget.LOCAL,
    )
    assert policy.requirements.network_denylist == ("api.openai.com",)
    assert SandboxCapability.NETWORK_DENYLIST in policy.enforced


async def test_only_daytona_claims_a_deny_list_and_docker_preflight_refuses_one() -> None:
    daytona = await DaytonaProvider(environ={"DAYTONA_API_KEY": "x"}).capabilities()
    assert SandboxCapability.NETWORK_DENYLIST in daytona.capabilities
    docker = await DockerProvider().capabilities()
    assert SandboxCapability.NETWORK_DENYLIST not in docker.capabilities
    requirements = SandboxRequirements(network=NetworkMode.OPEN, network_denylist=("a.com",))
    assert SandboxCapability.NETWORK_DENYLIST in requirements.required_capabilities()
    with pytest.raises(ValueError):
        SandboxRequirements(network=NetworkMode.PUBLIC, network_denylist=("a.com",))


# --- model_providers ---------------------------------------------------------------------


def test_model_providers_covers_every_catalog_provider_host() -> None:
    catalog = json.loads(Path(DATA_PATH).read_text(encoding="utf-8"))
    used = {
        endpoint["provider"]
        for model in catalog["models"]
        for endpoint in model.get("endpoints") or ()
    }
    hosts = provider_hosts()
    missing = sorted((used | set(KNOWN_HOSTS)) - set(hosts))
    assert not missing, f"model_providers has no host for {missing}; add it to network.py"
    deny = DenyList(model_provider_hosts())
    for name, patterns in hosts.items():
        for pattern in patterns:
            sample = pattern.replace("*", "us-east-1")
            assert deny.denies_host(sample), (name, sample)


def test_model_providers_follows_the_shipped_adapters_and_spares_the_gateway() -> None:
    from plural.hosted.client import _PROVIDER_CTORS

    deny = DenyList(expand_hosts([MODEL_PROVIDERS]))
    for adapter in _PROVIDER_CTORS.values():
        base = str(adapter.default_base_url)
        assert deny.denies_host(base.split("/")[2]), base
    for host in (
        "api.anthropic.com",
        "generativelanguage.googleapis.com",
        "openrouter.ai",
        "acme.openai.azure.com",
        "bedrock-runtime.eu-central-1.amazonaws.com",
    ):
        assert deny.denies_host(host), host
    for host in ("api.pluralintel.com", "pypi.org", "github.com", "paper-api.alpaca.markets"):
        assert not deny.denies_host(host), host


def test_a_provider_key_in_the_agents_environment_is_found_by_name() -> None:
    assert provider_key_names({"OPENAI_API_KEY": "sk-x", "HOME": "/h"}) == ("OPENAI_API_KEY",)
    assert provider_key_names({"OPENAI_API_KEY": ""}) == ()
    assert provider_key_names({"OPENAI_API_KEY": "plural_k"}, plural_keys=("plural_k",)) == ()
    assert provider_key_names({"AWS_SECRET_ACCESS_KEY": "x"}) == ("AWS_SECRET_ACCESS_KEY",)


# --- Enforcement -------------------------------------------------------------------------


def rejects_at(script: str) -> int:
    return script.index(f"iptables -A {CHAIN} -p tcp -j REJECT")


def test_the_rules_redirect_and_limit_only_the_agent_users() -> None:
    script = setup_script(["agent", "seat-0"])
    assert "for name in agent seat-0; do" in script
    assert "apphost" not in script and "--uid-owner 0" not in script
    for line in egress_rules():
        assert line in script
    assert f"--dport 443 -j REDIRECT --to-ports {PROXY_PORT}" in script
    assert f"--dport 80 -j REDIRECT --to-ports {PROXY_PORT}" in script
    assert f"iptables -t nat -A {CHAIN} -d 127.0.0.0/8 -j RETURN" in script
    assert f'-m owner --uid-owner "$uid" -j {CHAIN}' in script
    assert f"iptables -A {CHAIN} -o lo -j ACCEPT" in script
    # A redirected connection still shows its first route's interface in the filter
    # table, so it is let through to the proxy by destination; a sandbox whose rules
    # lack this is rebuilt, not kept (seen on Daytona, 18 Dec 2026).
    to_proxy = f"-d 127.0.0.0/8 -p tcp --dport {PROXY_PORT} -j ACCEPT"
    assert f"iptables -A {CHAIN} {to_proxy}" in script
    assert f"iptables -C {CHAIN} {to_proxy}" in script
    assert script.index(f"iptables -A {CHAIN} {to_proxy}") < rejects_at(script)
    assert '-d "$ns" -p udp --dport 53 -j ACCEPT' in script
    rejects = script.index(f"iptables -A {CHAIN} -j REJECT")
    assert script.index("--dport 53 -j ACCEPT") < rejects
    assert script.index("--ready-file") < script.index(f"iptables -t nat -N {CHAIN}")
    assert "ip6tables -A PLURAL_EGRESS -j REJECT" in script
    assert "IPv6 is up, but ip6tables can't filter it" in script
    assert '[ "$uid" != 0 ]' in script
    with pytest.raises(ValueError):
        setup_script([])


class _Recording(FakeProvider):
    def __init__(self, name: str = "docker", *, fail_setup: bool = False, **kwargs: Any) -> None:
        super().__init__(name, **kwargs)
        self.fail_setup = fail_setup
        self.root_scripts: list[ExecRequest] = []
        self.staged: list[str] = []

    async def upload_files(self, handle: SandboxHandle, files: Any, *, root: str = "") -> None:
        if root.startswith("/tmp/plural-egress-"):
            self.staged.append(root)
        await super().upload_files(handle, files, root=root)

    async def exec(self, handle: SandboxHandle, request: ExecRequest) -> ExecResult:
        if request.user == "root" and CHAIN in " ".join(request.command[:3]):
            self.root_scripts.append(request)
            if self.fail_setup:
                return ExecResult(
                    exit_code=3,
                    stderr=b"iptables can't change this sandbox's rules (it needs NET_ADMIN)",
                    duration_seconds=0.01,
                )
            return ExecResult(exit_code=0, stdout=b"ipv6=absent\n", duration_seconds=0.01)
        return await super().exec(handle, request)

    async def create(self, requirements: SandboxRequirements) -> SandboxHandle:
        handle = await super().create(requirements)
        return handle.model_copy(update={"image_identity": PINNED})


async def test_enforcing_stages_the_proxy_and_runs_the_setup_as_root() -> None:
    provider = _Recording()
    handle = await provider.create(SandboxRequirements())
    done = await enforce_deny_list(provider, handle, users=["agent"], hosts=("api.openai.com",))
    assert done.users == ("agent",) and done.ipv6 == "absent"
    (request,) = provider.root_scripts
    assert request.command[-1] == provider.staged[0]
    assert json.loads(provider.uploads["deny.json"]) == ["api.openai.com"]
    assert b"class EgressProxy" in provider.uploads["egress_proxy.py"]


async def test_a_sandbox_that_cannot_enforce_the_list_fails_closed() -> None:
    provider = _Recording(fail_setup=True)
    handle = await provider.create(SandboxRequirements())
    with pytest.raises(SandboxError, match="NET_ADMIN"):
        await enforce_deny_list(provider, handle, users=["agent"], hosts=("a.com",))
    for users in ([None], [], ["root"], ["agent", None]):
        with pytest.raises(SandboxError, match="OS user of its own"):
            await enforce_deny_list(provider, handle, users=users, hosts=("a.com",))


# --- A Trial on an open network ----------------------------------------------------------


def _scored(episode: Episode) -> VerifierOutput:
    return VerifierOutput(checks={"ok": True}, evidence=("scored",))


def _environment(runtime: EnvironmentRuntime) -> EnvironmentDefinition:
    game = AppDefinition(
        name="game",
        kind="python",
        python="game.py:Game",
        actions=(AppAction(name="move", description="Make a move."),),
    )
    return EnvironmentDefinition(name="desk", apps=(game,), runtime=runtime)


def _task(**runtime: Any) -> TaskDefinition:
    return TaskDefinition(
        task_id="desk-task",
        instructions="Do the work.",
        environment=_environment(EnvironmentRuntime(provider="docker", **runtime)),
        verifiers=(
            CodeVerifier(name="ok", run=_scored, checks=(Check(name="ok", pass_fail=True),)),
        ),
    )


def _spec(task: TaskDefinition, agent: AgentBinding | None = None) -> JobSpec:
    return JobSpec(
        source=TaskJobSource(task=task),
        agents=(agent or AgentBinding(agent=AgentDefinition(name="agent", model="test/model")),),
    )


def _report(provider: str, *, open_network: bool | None = True) -> ConformanceReport:
    checks = [CheckResult(id=key, title=title, passed=True) for key, title in CHECKS.items()]
    if open_network is not None:
        checks += [
            CheckResult(id=key, title=title, passed=open_network)
            for key, title in OPEN_NETWORK_CHECKS.items()
        ]
    return ConformanceReport(
        provider=provider,
        provider_version=provider,
        checked_at=datetime(2026, 12, 1, tzinfo=timezone.utc),
        checks=tuple(checks),
    )


def _capabilities(name: str, capabilities: frozenset[SandboxCapability]) -> Any:
    from plural.sandbox import ProviderCapabilities

    return ProviderCapabilities(provider=name, available=True, capabilities=capabilities)


async def _run(tmp_path: Path, provider: _Recording, task: TaskDefinition, **kwargs: Any) -> Any:
    environ = {
        **os.environ,
        "PLURAL_API_KEY": "plural_the-users-own-key",
        "PLURAL_API_URL": "https://api.example.test",
    }
    result = await JobRunner(
        _spec(task, kwargs.pop("agent", None)),
        provider=provider,
        store=JobStore(tmp_path / "j"),
        environ={**environ, **kwargs.pop("environ", {})},
        gateway_keys=lambda *_: "plural_trial-execution-key",
        **kwargs,
    ).run()
    (trial,) = result.trials
    return trial


async def test_an_open_network_trial_enforces_the_list_and_is_verified_open(
    tmp_path: Path,
) -> None:
    save_report(_report("docker"))
    provider = _Recording()
    trial = await _run(tmp_path, provider, _task(network="open", denied_hosts=DENY))

    assert trial.status == "succeeded", trial.error_message
    (requirements,) = provider.created
    assert requirements.network is NetworkMode.OPEN
    assert "api.openai.com" in requirements.network_denylist
    assert "paper-api.alpaca.markets" in requirements.network_denylist
    assert MODEL_PROVIDERS not in requirements.network_denylist
    (setup,) = provider.root_scripts
    assert "for name in agent; do" in setup.command[2]
    assert provider.harness_runs == 1
    labels = trial.trust
    assert labels is not None
    assert (labels.isolation, labels.model_calls) == ("sandbox", "plural_gateway"), labels.reasons
    assert labels.facts.denied_hosts == DENY and labels.facts.egress_enforced is True
    assert labels.open_network
    assert badge(attested(labels)) == VERIFIED_OPEN
    assert publishable(attested(labels))


async def test_an_open_network_trial_whose_sandbox_cannot_enforce_the_list_does_not_run(
    tmp_path: Path,
) -> None:
    provider = _Recording(fail_setup=True)
    trial = await _run(tmp_path, provider, _task(network="open", denied_hosts=DENY))

    assert trial.status == "failed"
    assert trial.error_code is ErrorCode.ENVIRONMENT_FAILED
    assert "could not enforce the deny list" in (trial.error_message or "")
    assert provider.harness_runs == 0


async def test_an_open_network_needs_the_agent_apart_from_the_app_host(tmp_path: Path) -> None:
    provider = _Recording(isolates=False)
    trial = await _run(
        tmp_path, provider, _task(network="open", denied_hosts=DENY, isolation="best_effort")
    )

    assert trial.status == "failed"
    assert "no OS user apart from the App host" in (trial.error_message or "")
    assert provider.root_scripts == [] and provider.harness_runs == 0


async def test_a_provider_key_handed_to_the_agent_keeps_an_open_network_trial_direct(
    tmp_path: Path,
) -> None:
    save_report(_report("docker"))
    source = tmp_path / "harness"
    source.mkdir()
    (source / "run.py").write_text("pass\n", encoding="utf-8")
    package = HarnessPackage(
        definition=HarnessProtocol(
            name="keyed",
            implementation="runnable",
            command=("python", "run.py"),
            secret_names=("OPENAI_API_KEY",),
            outputs=(FileDeclaration(path="result.json"),),
            artifacts=(FileDeclaration(path="episode.jsonl"),),
        ),
        source=PackageSource(kind="local", uri=str(source), unsafe_local=True),
    )
    agent = AgentBinding(
        agent=AgentDefinition(
            name="agent",
            model="test/model",
            secrets=("OPENAI_API_KEY",),
            harness=HarnessBinding.from_package(package),
            harness_package=package,
        )
    )
    trial = await _run(
        tmp_path,
        _Recording(),
        _task(network="open", denied_hosts=DENY),
        agent=agent,
        environ={"OPENAI_API_KEY": "sk-the-users-provider-key"},
    )

    assert trial.status == "succeeded", trial.error_message
    assert trial.trust is not None and trial.trust.facts.provider_key_exposed
    assert trial.trust.model_calls == "direct"
    assert any("provider's key" in line for line in trial.trust.reasons["model_calls"])


async def test_an_external_agent_cannot_run_under_a_deny_list(tmp_path: Path) -> None:
    external = AgentBinding(
        agent=AgentDefinition(
            name="takeoff",
            model="acme/takeoff-v3",
            external={
                "url": "https://agents.acme.test/plural",
                "signing_key": "ACME_SIGNING_KEY",
                "version": "1",
            },
        )
    )
    provider = _Recording()
    trial = await _run(
        tmp_path,
        provider,
        _task(network="open", denied_hosts=DENY),
        agent=external,
        environ={"ACME_SIGNING_KEY": new_signing_key()},
    )

    assert trial.status == "failed"
    assert trial.error_code is ErrorCode.CONFIGURATION
    assert "deny list can't hold it" in (trial.error_message or "")
    assert provider.root_scripts == []


# --- The Verified (open network) rule ----------------------------------------------------

OPEN = {
    "provider": "daytona",
    "app_isolation": "os_user",
    "network": "open",
    "conformance": "passed",
    "host_report_signed": True,
    "gateway_log": True,
    "denied_hosts": DENY,
    "egress_enforced": True,
    "open_network_conformance": "passed",
}


def test_an_open_network_trial_with_every_condition_is_verified_open() -> None:
    labels = attested(trust_labels(TrustFacts(**OPEN)))
    assert (labels.isolation, labels.model_calls) == ("sandbox", "plural_gateway")
    assert verified(labels) and publishable(labels)
    assert badge(labels) == "Verified (open network)"
    counts = verification_counts([labels, labels])
    assert verification_text(counts) == "Verified (open network)"
    closed = attested(trust_labels(TrustFacts(**{**OPEN, "network": "allowlist"})))
    assert badge(closed) == "Verified"
    assert verification_text(verification_counts([closed, labels])) == "Verified (open network)"


@pytest.mark.parametrize(
    ("change", "label", "reason"),
    [
        ({"denied_hosts": ()}, "isolation", "nothing denied"),
        ({"denied_hosts": ()}, "model_calls", "didn't deny model_providers"),
        ({"denied_hosts": ("paper-api.alpaca.markets",)}, "model_calls", "model_providers"),
        ({"egress_enforced": None}, "isolation", "didn't enforce the deny list"),
        ({"egress_enforced": False}, "model_calls", "wasn't enforced"),
        ({"open_network_conformance": "missing"}, "isolation", "no open-network conformance"),
        ({"open_network_conformance": "failed"}, "isolation", "failed the open-network"),
        ({"conformance": "failed"}, "isolation", "failed conformance"),
        ({"conformance": "missing"}, "isolation", "no conformance report"),
        ({"host_report_signed": False}, "isolation", "wasn't signed"),
        ({"host_report_signed": None}, "isolation", "wasn't signed"),
        ({"provider_key_exposed": True}, "model_calls", "provider's key"),
        ({"gateway_log": False}, "model_calls", "not recorded"),
        ({"own_credentials": "key", "model_vendor": "openai"}, "model_calls", "own OpenAI key"),
        ({"own_endpoint": True}, "model_calls", "own model endpoint"),
        ({"app_isolation": "none"}, "isolation", "shared an OS user"),
    ],
)
def test_an_open_network_trial_missing_any_condition_is_not_verified_open(
    change: dict[str, Any], label: str, reason: str
) -> None:
    labels = attested(trust_labels(TrustFacts(**{**OPEN, **change})))
    assert any(reason in line for line in labels.reasons[label]), labels.reasons
    assert not publishable(labels)
    assert badge(labels) != VERIFIED_OPEN
    if label == "model_calls" or labels.isolation == "none":
        assert not verified(labels) and why_not_verified(labels)


def test_a_custom_harness_on_an_open_network_counts_only_when_providers_are_denied() -> None:
    custom = trust_labels(TrustFacts(**{**OPEN, "custom_harness": True}))
    assert custom.model_calls == "plural_gateway"
    leaky = trust_labels(TrustFacts(**{**OPEN, "custom_harness": True, "denied_hosts": ("a.b",)}))
    assert leaky.model_calls == "direct"


def test_a_closed_network_is_unchanged_by_the_open_network_facts() -> None:
    closed = {**OPEN, "network": "allowlist", "denied_hosts": (), "egress_enforced": None}
    labels = trust_labels(TrustFacts(**{**closed, "open_network_conformance": "missing"}))
    assert (labels.isolation, labels.model_calls) == ("sandbox", "plural_gateway")
    assert not labels.open_network


async def test_open_network_conformance_needs_both_checks_in_the_report() -> None:
    provider = FakeProvider("daytona")
    assert await open_network_status(provider) == "missing"
    save_report(_report("daytona", open_network=None))
    assert await open_network_status(provider) == "missing"
    save_report(_report("daytona", open_network=False))
    assert await open_network_status(provider) == "failed"
    save_report(_report("daytona"))
    assert await open_network_status(provider) == "passed"


# --- A live Benchmark that requires an allowlist -----------------------------------------


def _live(**fields: Any) -> LiveSettings:
    return LiveSettings.model_validate(
        {"roster": ["a"], "budgets": {"daily_usd_per_agent": 1, "total_usd": 5}, **fields}
    )


def test_a_live_benchmark_may_require_an_allowlist() -> None:
    from plural.tasks import _live_problems

    allowlist = _live(network="allowlist")
    limits = _task().environment.limits
    problems = _live_problems(
        allowlist, (), (), [("t", limits, False)], {"t": "open", "u": "allowlist"}
    )
    assert problems and "t" in problems[0] and "u" not in problems[0].split(":")[-1]
    assert not _live_problems(allowlist, (), (), [], {"t": "allowlist", "u": "no-network"})
    assert not _live_problems(_live(), (), (), [], {"t": "open"})
    assert "network" not in _live().model_dump()
    assert _live(network="allowlist").model_dump()["network"] == "allowlist"
