"""Inside a detached run's sandbox, the local Runtime keeps the App host apart from the Agent."""

from __future__ import annotations

import stat
from pathlib import Path
from typing import Any

import pytest

from plural.sandbox import NetworkMode, SandboxCapability, SandboxRequirements
from plural.sandbox.daytona import AGENT_USER, APP_USER
from plural.sandbox.detached import DetachedProvider, DetachedSandbox
from plural.sandbox.local import LocalProvider
from plural.sandbox.models import (
    AppIsolation,
    CapabilityError,
    ExecRequest,
    ExecResult,
    SandboxError,
    SandboxHandle,
)

IMAGE = "ghcr.io/lastlabs-ai/plural-sandbox@sha256:" + "a" * 64
SANDBOX = DetachedSandbox(
    provider="daytona",
    provider_version="hosted-plural-daytona",
    image_identity=IMAGE,
    network=NetworkMode.ALLOWLIST,
    network_allowlist=("api.pluralintel.com", "pypi.org"),
)


class _Recorded(DetachedProvider):
    """Records what would run, and answers as a sandbox with passwordless sudo."""

    def __init__(self, base: Path, *, sudo: bool = True) -> None:
        super().__init__(SANDBOX, base_dir=base)
        self.sudo = sudo
        self.ran: list[tuple[str, ...]] = []

    async def _run(self, request: ExecRequest) -> ExecResult:
        self.ran.append(tuple(request.command))
        ok = self.sudo or request.command[0] != "sudo"
        return ExecResult(exit_code=0 if ok else 1, stdout=b"", stderr=b"", duration_seconds=0)


@pytest.fixture
def provider(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _Recorded:
    made = _Recorded(tmp_path)

    async def run(self: LocalProvider, handle: SandboxHandle, request: ExecRequest) -> ExecResult:
        return await made._run(request)

    monkeypatch.setattr(LocalProvider, "exec", run)
    return made


async def test_a_trial_reports_the_sandbox_it_ran_in(provider: _Recorded) -> None:
    assert provider.name == "local"
    assert provider.sandbox_provider == "daytona"
    assert await provider.version() == "hosted-plural-daytona"
    capabilities = await provider.capabilities()
    assert SandboxCapability.NETWORK_ALLOWLIST in capabilities.capabilities
    assert SandboxCapability.NETWORK_NONE not in capabilities.capabilities

    handle = await provider.create(
        SandboxRequirements(network=NetworkMode.ALLOWLIST, network_allowlist=("pypi.org",))
    )
    assert handle.image_identity == IMAGE and handle.image_pinned
    root = provider._root(handle)
    assert stat.S_IMODE(root.stat().st_mode) == 0o711
    assert stat.S_IMODE((root / "workspace").stat().st_mode) == 0o1777


async def test_a_trial_cannot_reach_past_the_sandboxs_allowlist(provider: _Recorded) -> None:
    with pytest.raises(CapabilityError, match="example.com"):
        await provider.create(
            SandboxRequirements(
                network=NetworkMode.ALLOWLIST, network_allowlist=("pypi.org", "example.com")
            )
        )


async def test_the_app_host_and_the_agent_get_users_of_their_own(provider: _Recorded) -> None:
    handle = await provider.create(SandboxRequirements())
    isolation = await provider.isolate_apps(handle)
    assert (isolation.app_user, isolation.agent_user) == (APP_USER, AGENT_USER)
    created = provider.ran[-1]
    assert created[:4] == (
        "sudo",
        "-n",
        "-E",
        "--preserve-env=PLURAL_SANDBOX_OWNER,PLURAL_SANDBOX_ROOT",
    )
    assert "useradd" in created[-1]


async def test_the_agents_user_is_given_the_trials_own_folders(provider: _Recorded) -> None:
    handle = await provider.create(SandboxRequirements())
    isolation = await provider.isolate_apps(handle)
    await provider.open_workspace(
        handle, isolation, ("/workspace/harness", "/workspace/environment")
    )
    opened = provider.ran[-1]
    assert opened[:2] == ("sudo", "-n")
    root = provider._root(handle)
    assert opened[-2:] == (
        str(root / "workspace/harness"),
        str(root / "workspace/environment"),
    )


async def test_without_sudo_there_is_no_isolation_to_claim(
    tmp_path: Path, monkeypatch: Any
) -> None:
    made = _Recorded(tmp_path, sudo=False)

    async def run(self: LocalProvider, handle: SandboxHandle, request: ExecRequest) -> ExecResult:
        return await made._run(request)

    monkeypatch.setattr(LocalProvider, "exec", run)
    handle = await made.create(SandboxRequirements())
    isolation = await made.isolate_apps(handle)
    assert isolation.app_user is None


async def test_a_users_command_runs_through_sudo_with_the_runtimes_path(
    provider: _Recorded, tmp_path: Path
) -> None:
    handle = await provider.create(SandboxRequirements())
    tools = tmp_path / "bin"
    tools.mkdir()
    (tools / "harness").write_text("#!/bin/sh\n")
    (tools / "harness").chmod(0o755)
    await provider.exec(
        handle,
        ExecRequest(
            command=("harness", "run"),
            env={"PATH": f"/workspace/.plural/tools:{tools}", "SECRET_NAME": "x"},
            user=AGENT_USER,
        ),
    )
    command = provider.ran[-1]
    assert command[:3] == ("sudo", "-n", "-E")
    assert "--preserve-env=PATH,PLURAL_SANDBOX_OWNER,PLURAL_SANDBOX_ROOT,SECRET_NAME" in command
    assert command[command.index("-u") + 1] == AGENT_USER
    assert command[command.index("--") + 1] == "env"
    path = command[command.index("--") + 2]
    assert (
        path.startswith("PATH=") and str(provider._root(handle) / "workspace/.plural/tools") in path
    )
    assert command[-2:] == (str(tools / "harness"), "run")
    assert "x" not in command


async def test_the_launchers_conformance_report_counts_inside_the_sandbox(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from datetime import datetime, timezone

    import plural.sandbox
    from plural.sandbox.conformance import (
        CHECKS,
        CheckResult,
        ConformanceReport,
        conformance_status,
    )
    from plural.sandbox.detached import install
    from plural.sandbox.registry import ProviderRegistry

    report = ConformanceReport(
        provider="daytona",
        provider_version="hosted-plural-daytona",
        checked_at=datetime.now(timezone.utc),
        checks=tuple(CheckResult(id=item, title=t, passed=True) for item, t in CHECKS.items()),
    )
    registry = ProviderRegistry()
    monkeypatch.setattr(plural.sandbox, "default_registry", registry)
    environ = {"PLURAL_CONFIG_HOME": str(tmp_path / "config")}

    unreported = install(SANDBOX, environ)
    assert await conformance_status(unreported, environ) == ("missing", ())
    installed = install(
        SANDBOX.model_copy(update={"conformance": report.model_dump(mode="json")}), environ
    )
    assert registry.get("local") is installed
    assert await conformance_status(installed, environ) == ("passed", ())


OPEN = SANDBOX.model_copy(
    update={
        "network": NetworkMode.PUBLIC,
        "network_allowlist": (),
        "network_denylist": ("api.openai.com", "paper-api.alpaca.markets"),
    }
)


async def test_a_public_sandbox_with_a_deny_list_enforces_it_for_its_trials(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import pwd

    from plural.sandbox import detached as detached_module
    from plural.sandbox.egress import NetworkEnforcement

    provider = DetachedProvider(OPEN, base_dir=tmp_path)
    capabilities = await provider.capabilities()
    assert SandboxCapability.NETWORK_DENYLIST in capabilities.capabilities
    for unenforced in (SANDBOX, OPEN.model_copy(update={"network_denylist": ()})):
        capabilities = await DetachedProvider(unenforced, base_dir=tmp_path).capabilities()
        assert SandboxCapability.NETWORK_DENYLIST not in capabilities.capabilities

    with pytest.raises(CapabilityError, match="example.com"):
        await provider.create(
            SandboxRequirements(network=NetworkMode.OPEN, network_denylist=("example.com",))
        )
    handle = await provider.create(
        SandboxRequirements(network=NetworkMode.OPEN, network_denylist=("api.openai.com",))
    )

    uids = {AGENT_USER: 1001, "seat-1": 1002, APP_USER: 999}
    monkeypatch.setattr(pwd, "getpwnam", lambda name: type("Entry", (), {"pw_uid": uids[name]})())
    calls: list[tuple[Any, ...]] = []

    async def install(hosts: Any, agents: Any, exempt: Any = ()) -> NetworkEnforcement:
        calls.append((tuple(hosts), tuple(agents), tuple(exempt)))
        return NetworkEnforcement(hosts=tuple(hosts), agent_uids=tuple(agents), ipv6="absent")

    monkeypatch.setattr(detached_module, "install_local", install)
    with pytest.raises(SandboxError, match="example.com"):
        await provider.enforce_deny_list(handle, users=(AGENT_USER,), hosts=("example.com",))
    done = await provider.enforce_deny_list(
        handle, users=(AGENT_USER, "seat-1"), hosts=("api.openai.com",)
    )
    assert calls == [(OPEN.network_denylist, (1001, 1002), (999,))]
    assert done.users == (AGENT_USER, "seat-1")
    assert done.hosts == OPEN.network_denylist and done.ipv6 == "absent"


async def test_the_engine_hands_a_detached_provider_its_own_enforcement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from plural.sandbox.egress import EgressEnforcement, enforce_deny_list

    provider = DetachedProvider(OPEN, base_dir=tmp_path)
    handle = await provider.create(SandboxRequirements())
    seen: list[Any] = []

    async def local(handle: SandboxHandle, *, users: Any, hosts: Any) -> EgressEnforcement:
        seen.append((tuple(users), tuple(hosts)))
        return EgressEnforcement(users=tuple(users), hosts=tuple(hosts), port=15443)

    async def remote(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("a detached run never uploads the proxy to itself")

    monkeypatch.setattr(provider, "enforce_deny_list", local)
    monkeypatch.setattr(provider, "upload_files", remote)
    done = await enforce_deny_list(provider, handle, users=(AGENT_USER,), hosts=("api.openai.com",))
    assert seen == [((AGENT_USER,), ("api.openai.com",))] and done.port == 15443


async def test_each_live_agent_gets_its_own_user_and_a_trial_folder_closed_to_the_others(
    provider: _Recorded,
) -> None:
    handle = await provider.create(SandboxRequirements())
    isolation = await provider.isolate_apps(handle)
    mine = await provider.isolate_agent(handle, "live-1", isolation)
    assert (mine.app_user, mine.agent_user) == (APP_USER, "live-1")
    script, *arguments = provider.ran[-1][provider.ran[-1].index("-c") + 1 :]
    assert arguments == ["plural", "live-1", str(provider._root(handle)), APP_USER]
    assert "useradd" in script and "sudo -n true" in script
    assert 'usermod -a -G "$name" "$app"' in script
    assert 'chgrp "$name" "$root"' in script and 'chmod 0710 "$root"' in script


async def test_a_sandbox_that_cannot_keep_agents_apart_leaves_the_user_unchanged(
    tmp_path: Path, monkeypatch: Any
) -> None:
    made = _Recorded(tmp_path, sudo=False)

    async def run(self: LocalProvider, handle: SandboxHandle, request: ExecRequest) -> ExecResult:
        return await made._run(request)

    monkeypatch.setattr(LocalProvider, "exec", run)
    handle = await made.create(SandboxRequirements())
    without_host = await made.isolate_apps(handle)
    assert await made.isolate_agent(handle, "live-1", without_host) == without_host
    shared = AppIsolation(app_user=APP_USER, agent_user=AGENT_USER)
    assert (await made.isolate_agent(handle, "live-1", shared)).agent_user == AGENT_USER


def test_an_environment_on_daytona_runs_in_the_sandbox_it_is_already_in(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from plural.sandbox import default_registry
    from plural.sandbox.detached import install

    monkeypatch.setattr(default_registry, "_providers", dict(default_registry._providers))
    provider = install(OPEN)
    # Never a second sandbox: daytona and local both name the one Plural is running in.
    assert default_registry.get("daytona") is provider
    assert default_registry.get("local") is provider
    assert provider.sandbox_provider == "daytona"
