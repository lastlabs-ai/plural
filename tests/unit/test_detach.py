"""Detached runs: what may be detached, what is uploaded, and syncing a Job back."""

from __future__ import annotations

import asyncio
import io
import json
import os
import tarfile
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from plural.inspector.run import INSPECTING_FILE, one_inspection
from plural.project import detach
from plural.project.layout import ProjectError


@pytest.mark.parametrize(
    "url",
    [
        "http://localhost:8005",
        "http://127.0.0.1:8005",
        "http://10.0.0.4",
        "http://192.168.1.20:8000",
        "http://host.docker.internal:8005",
        "http://laptop.local",
        "",
    ],
)
def test_refuses_a_url_on_this_machine(url: str) -> None:
    with pytest.raises(ProjectError, match="never tunnels"):
        detach.refuse_unreachable(url)


def test_accepts_a_hosted_url() -> None:
    detach.refuse_unreachable("https://api.pluralintel.com")


def test_archive_leaves_out_jobs_history_and_caches(tmp_path: Path) -> None:
    for name in [
        "plural.yaml",
        "agents/a/agent.yaml",
        ".plural/jobs/job_1/result.json",
        ".git/HEAD",
        ".venv/bin/python",
        "apps/x/__pycache__/m.pyc",
    ]:
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("x")
    with tarfile.open(fileobj=io.BytesIO(detach.project_archive(tmp_path))) as archive:
        names = sorted(archive.getnames())
    assert names == ["agents/a/agent.yaml", "plural.yaml"]


class _Provider:
    """A sandbox that holds one Job folder and a runner that is alive or done."""

    def __init__(self, job_id: str, *, alive: bool) -> None:
        self.job_id = job_id
        self.alive = alive
        self.commands: list[str] = []
        self.destroyed = False

    async def attach(self, sandbox_id: str) -> Any:
        return SimpleNamespace(sandbox_id=sandbox_id)

    async def exec(self, handle: Any, request: Any) -> Any:
        command = request.command[-1]
        self.commands.append(command)
        out = ""
        if "kill -0" in command:
            out = "alive" if self.alive else "done"
        return SimpleNamespace(exit_code=0, stdout=out.encode(), stderr=b"", timed_out=False)

    async def download_files(self, handle: Any, paths: list[str], *, root: str) -> list[Any]:
        buffer = io.BytesIO()
        with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
            data = json.dumps({"day": 140}).encode()
            info = tarfile.TarInfo(f"{self.job_id}/trials/trl_1/run/journal.json")
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
        return [SimpleNamespace(data=buffer.getvalue())]

    async def destroy(self, handle: Any) -> None:
        self.destroyed = True


def _workspace(tmp_path: Path, job_id: str) -> Any:
    jobs = tmp_path / "jobs"
    (jobs / job_id).mkdir(parents=True)
    record = detach.Detached(
        job_id=job_id,
        provider="daytona",
        sandbox_id="sbx",
        pid=290,
        project="/p",
        started_at="2026-11-20T00:00:00+00:00",
        key_expires_at="2026-11-21T00:00:00+00:00",
        synced_at=None,
        finished=False,
    )
    (jobs / job_id / detach.DETACHED_FILE).write_text(json.dumps(record.to_json()))
    return SimpleNamespace(project=SimpleNamespace(jobs_dir=jobs, root=tmp_path))


@pytest.mark.parametrize("alive", [True, False])
def test_sync_copies_the_job_back_and_ends_it_once_finished(tmp_path: Path, alive: bool) -> None:
    job_id = "job_" + "a" * 24
    workspace = _workspace(tmp_path, job_id)
    provider = _Provider(job_id, alive=alive)
    ended: list[str] = []

    record = asyncio.run(
        detach.sync(
            workspace, job_id, provider=provider, on_finish=lambda r: ended.append(r.job_id)
        )
    )

    journal = workspace.project.jobs_dir / job_id / "trials/trl_1/run/journal.json"
    assert json.loads(journal.read_text()) == {"day": 140}
    assert record is not None and record.synced_at
    assert record.finished is (not alive)
    assert provider.destroyed is (not alive)
    assert ended == ([] if alive else [job_id])
    again = asyncio.run(detach.sync(workspace, job_id, provider=provider))
    assert again is not None and len(provider.commands) == (4 if alive else 2)


def test_a_second_inspection_of_a_job_is_refused_while_one_runs(tmp_path: Path) -> None:
    job = tmp_path / "job_x"
    job.mkdir()
    (job / INSPECTING_FILE).write_text(json.dumps({"pid": os.getppid()}))
    with pytest.raises(ProjectError, match="already being inspected"), one_inspection(job):
        pass

    (job / INSPECTING_FILE).write_text(json.dumps({"pid": 2**22 + 12345}))
    with one_inspection(job):
        assert json.loads((job / INSPECTING_FILE).read_text())["pid"] == os.getpid()
    assert not (job / INSPECTING_FILE).exists()


ROOT = Path(__file__).resolve().parents[2]


def _quoting(folder: Path) -> Any:
    import shutil

    from plural.project import Project, Workspace

    shutil.copytree(ROOT / "examples" / "quoting", folder, ignore=shutil.ignore_patterns(".plural"))
    return Workspace(Project.at(folder))


def _plan(workspace: Any) -> Any:
    from plural.project.runs import RunRequest, plan_run

    request = RunRequest(task="quote-001", agent="quote-bot", run_id="fixed")
    return plan_run(workspace, request, environ={})


def test_a_project_plans_the_same_job_in_any_folder(tmp_path: Path) -> None:
    from plural.project.runs import _snapshot_sources

    here = _quoting(tmp_path / "laptop" / "quoting")
    there = _quoting(tmp_path / "home" / "plural-project")
    ids = []
    for workspace in (here, there):
        spec = _snapshot_sources(workspace, _plan(workspace).spec)
        assert str(workspace.project.root) in spec.source.task.environment.source.uri
        ids.append(
            (
                spec.job_id,
                spec.content_hash,
                [trial.trial_id for trial in spec.plan(workspace.catalog).trials],
            )
        )
    assert ids[0] == ids[1]


def test_identical_runs_share_a_content_hash_and_never_an_id(tmp_path: Path) -> None:
    from plural.project.runs import RunRequest, plan_run

    workspace = _quoting(tmp_path / "quoting")
    request = RunRequest(task="quote-001", agent="quote-bot")
    first, second = (plan_run(workspace, request, environ={}).spec for _ in range(2))
    assert first.run_id != second.run_id
    assert first.job_id != second.job_id
    assert first.content_hash == second.content_hash
    catalog = workspace.catalog
    assert first.plan(catalog).spec_hash == second.plan(catalog).spec_hash


def test_a_pre_1_0_job_folder_fails_with_an_error_naming_why(tmp_path: Path) -> None:
    from plural.errors import ConfigurationError
    from plural.execution.store import read_job_spec

    workspace = _quoting(tmp_path / "quoting")
    old = json.loads(_plan(workspace).spec.model_dump_json()) | {"portable": True}
    config = tmp_path / "job_old" / "config.json"
    config.parent.mkdir()
    config.write_text(json.dumps(old))
    with pytest.raises(
        ConfigurationError, match="Local Job job_old was written by a Plural before 1.0"
    ):
        read_job_spec(config)


def test_a_job_built_without_the_project_is_named_by_content_too(tmp_path: Path) -> None:
    from plural.jobs import JobSpec

    specs = [
        JobSpec.model_validate(_plan(_quoting(tmp_path / folder / "quoting")).spec.model_dump())
        for folder in ("one", "two")
    ]
    assert specs[0].source.task.environment.source.uri != (
        specs[1].source.task.environment.source.uri
    )
    assert specs[0].job_id == specs[1].job_id
    assert specs[0].content_hash == specs[1].content_hash


def test_a_job_copied_back_from_another_folder_finds_its_sources_here(tmp_path: Path) -> None:
    from plural.project.runs import _load_local, _snapshot_sources, planned_job_id

    here = _quoting(tmp_path / "laptop" / "quoting")
    there = _quoting(tmp_path / "home" / "plural-project")
    job_id = planned_job_id(here, _plan(here))
    ran = _snapshot_sources(there, _plan(there).spec)
    folder = here.project.jobs_dir / job_id
    folder.mkdir(parents=True)
    (folder / "config.json").write_text(ran.model_dump_json(), encoding="utf-8")
    (folder / "run.json").write_text(
        json.dumps(
            {
                "job_id": job_id,
                "source": "quote-001",
                "agent": "quote-bot",
                "created_at": "2026-11-20T00:00:00+00:00",
                "model": None,
                "harness": None,
            }
        ),
        encoding="utf-8",
    )
    import shutil

    shutil.rmtree(there.project.root)
    spec, _ = _load_local(here, job_id)
    uri = Path(spec.source.task.environment.source.uri)
    assert uri.is_dir() and uri.is_relative_to(here.project.root)
    assert spec.job_id == job_id


class _Launch:
    """A sandbox whose runner starts the Job at once."""

    name = "daytona"
    sandbox_provider = "daytona"

    def __init__(self) -> None:
        self.commands: list[str] = []
        self.uploads: list[str] = []
        self.created: list[Any] = []
        self.files: dict[str, bytes] = {}

    async def create(self, requirements: Any) -> Any:
        self.created.append(requirements)
        return SimpleNamespace(sandbox_id="sbx", image_identity=requirements.image)

    async def version(self) -> str:
        return "hosted-plural-daytona"

    async def upload_files(self, handle: Any, files: Any, *, root: str) -> None:
        self.uploads.extend(item.path for item in files)
        self.files.update({item.path: item.data for item in files})

    async def exec(self, handle: Any, request: Any) -> Any:
        command = request.command[-1]
        self.commands.append(command)
        out = ""
        if command.startswith("printf %s"):
            out = "/home/daytona"
        elif "setsid nohup" in command:
            out = "4242"
        elif "test -d" in command:
            out = "yes"
        return SimpleNamespace(exit_code=0, stdout=out.encode(), stderr=b"", timed_out=False)

    async def destroy(self, handle: Any) -> None:
        raise AssertionError("the launch succeeded")


def test_a_detached_project_never_names_this_machines_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = _quoting(tmp_path / "Users" / "someone" / "quoting")
    monkeypatch.setattr(detach, "sdk_wheel", lambda _directory: None)
    provider = _Launch()
    record = asyncio.run(
        detach.launch(workspace, _plan(workspace), provider=provider, args=["-t", "x"], env={})
    )
    assert record.project == "/home/daytona/plural-project"
    assert provider.uploads == ["detached/project.tgz"]
    assert not any(str(tmp_path) in command for command in provider.commands)
    assert any(
        "tar xzf project.tgz -C /home/daytona/plural-project" in c for c in provider.commands
    )


def test_a_detached_sandbox_is_pinned_and_allowlisted_and_says_so(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from plural.sandbox import NetworkMode
    from plural.sandbox.conformance import CHECKS, CheckResult, ConformanceReport, save_report
    from plural.sandbox.detached import SANDBOX_FILE, DetachedSandbox

    monkeypatch.setenv("PLURAL_CONFIG_HOME", str(tmp_path / "config"))
    save_report(
        ConformanceReport(
            provider="daytona",
            provider_version="hosted-plural-daytona",
            checked_at=datetime.now(timezone.utc),
            checks=tuple(CheckResult(id=item, title=t, passed=True) for item, t in CHECKS.items()),
        )
    )
    workspace = _quoting(tmp_path / "quoting")
    monkeypatch.setattr(detach, "sdk_wheel", lambda _directory: None)
    provider = _Launch()
    env = {
        "PLURAL_API_URL": "https://api.pluralintel.com",
        "PLURAL_GATEWAY_URL": "https://gateway.pluralintel.com/v1",
    }
    asyncio.run(
        detach.launch(workspace, _plan(workspace), provider=provider, args=["-t", "x"], env=env)
    )

    (requirements,) = provider.created
    assert requirements.image == detach.IMAGE and "@sha256:" in detach.IMAGE
    assert requirements.network is NetworkMode.ALLOWLIST
    assert {"api.pluralintel.com", "gateway.pluralintel.com", "pypi.org"} <= set(
        requirements.network_allowlist
    )
    with tarfile.open(fileobj=io.BytesIO(provider.files["detached/project.tgz"])) as archive:
        member = archive.extractfile(SANDBOX_FILE)
        assert member is not None
        sandbox = DetachedSandbox.model_validate_json(member.read())
    assert sandbox.provider == "daytona"
    assert sandbox.image_identity == detach.IMAGE
    assert sandbox.network_allowlist == requirements.network_allowlist
    assert sandbox.conformance is not None
    assert ConformanceReport.model_validate(sandbox.conformance).passed
    setup = next(command for command in provider.commands if "tar xzf" in command)
    assert 'chmod 700 "$HOME"' in setup and "/opt/plural-detached" in setup


class _Relay:
    """The hosted compute API, as the hosted Daytona adapter calls it."""

    def __init__(self, status: str = "running") -> None:
        self.calls: list[tuple[str, str, Any]] = []
        self.status = status

    def request(self, method: str, path: str, **kwargs: Any) -> dict[str, Any]:
        self.calls.append((method, path, kwargs.get("json")))
        return {"id": "session-1", "status": self.status, "end_reason": "idle"}


async def test_a_detached_sandbox_starts_and_ends_through_the_hosted_project() -> None:
    from plural.errors import PluralError
    from plural.sandbox.daytona import DaytonaProvider
    from plural.sandbox.hosted_daytona import HostedDaytonaAdapter
    from plural.sandbox.models import SandboxRequirements

    relay = _Relay()
    adapter = HostedDaytonaAdapter(relay, runtime="box", detached_job_id="hosted-job")  # type: ignore[arg-type]
    await adapter.create(SandboxRequirements(lifetime_seconds=7200))
    method, path, body = relay.calls[0]
    assert (method, path) == ("POST", "/compute/sandboxes")
    assert body["runtime"] == "box"
    assert body["detached_job_id"] == "hosted-job"
    assert body["requirements"]["lifetime_seconds"] == 7200

    provider = DaytonaProvider(adapter=adapter)
    handle = await provider.attach("session-1")
    assert handle.sandbox_id == "session-1"
    await provider.destroy(handle)
    assert relay.calls[-1][:2] == ("DELETE", "/compute/sandboxes/session-1")
    await provider.delete_sandbox("session-2")
    assert relay.calls[-1][:2] == ("DELETE", "/compute/sandboxes/session-2")
    await provider.close()

    with pytest.raises(PluralError, match="has ended"):
        await HostedDaytonaAdapter(_Relay("ended"), runtime="box").get("session-1")  # type: ignore[arg-type]


def test_a_detached_run_starts_its_sandbox_for_the_projects_daytona_runtime() -> None:
    from plural.cli.run_commands import _detach_runtime
    from plural.project.layout import ProjectError

    def client(*runtimes: tuple[str, str]) -> Any:
        class Runtimes:
            def list(self) -> list[dict[str, str]]:
                return [
                    {"id": f"id-{slug}", "slug": slug, "provider": kind} for slug, kind in runtimes
                ]

        class Client:
            pass

        value = Client()
        value.runtimes = Runtimes()  # type: ignore[attr-defined]
        return value

    assert _detach_runtime(client(("box", "daytona"), ("dock", "docker")), None) == "box"
    assert _detach_runtime(client(("a", "daytona"), ("b", "daytona")), "id-b") == "b"
    with pytest.raises(ProjectError, match="pick one with --runtime"):
        _detach_runtime(client(("a", "daytona"), ("b", "daytona")), None)
    with pytest.raises(ProjectError, match="it has none"):
        _detach_runtime(client(("dock", "docker")), None)
    with pytest.raises(ProjectError, match="starts docker sandboxes"):
        _detach_runtime(client(("dock", "docker")), "dock")


def test_a_detached_sandbox_denies_every_open_environments_hosts() -> None:
    from types import SimpleNamespace

    from plural.environments.definition import EnvironmentRuntime
    from plural.sandbox.network import model_provider_hosts

    def task(runtime: EnvironmentRuntime) -> Any:
        return SimpleNamespace(environment=SimpleNamespace(runtime=runtime))

    plan: Any = SimpleNamespace(
        spec=SimpleNamespace(
            tasks=[
                task(EnvironmentRuntime.local(network="open", denied_hosts=("model_providers",))),
                task(EnvironmentRuntime.local(network="open", denied_hosts=("b.example.com",))),
                task(EnvironmentRuntime.local(network="open")),
                task(EnvironmentRuntime.local(network="none")),
            ]
        )
    )
    hosts = detach.sandbox_denylist(plan)
    assert set(hosts) == {*model_provider_hosts(), "b.example.com"}
    assert len(hosts) == len(set(hosts))
    plan.spec.tasks = plan.spec.tasks[2:]
    assert detach.sandbox_denylist(plan) == ()


def test_a_detached_or_live_run_takes_environments_on_daytona_or_local() -> None:
    def plan(*runtimes: tuple[str, str]) -> Any:
        return SimpleNamespace(
            spec=SimpleNamespace(
                tasks=[
                    SimpleNamespace(
                        environment=SimpleNamespace(
                            name=name, runtime=SimpleNamespace(provider=provider)
                        )
                    )
                    for name, provider in runtimes
                ]
            )
        )

    # runtime says where the Agent runs: in Daytona, which is where this run already is.
    detach.refuse_runtimes(plan(("trading", "daytona"), ("sim", "local")))
    with pytest.raises(
        ProjectError, match=r"one Daytona sandbox.*box \(docker\).*runtime: daytona"
    ):
        detach.refuse_runtimes(plan(("trading", "daytona"), ("box", "docker")))


def test_a_sandbox_finds_each_hosted_agent_although_its_folder_changes_their_hashes(
    tmp_path: Path,
) -> None:
    # A seed-harness Agent's binding hash includes the project's folder, so the
    # sandbox, which unpacks the project elsewhere, finds each hosted Agent by
    # its Agent id. Without it, the run's record never reached the platform.
    import shutil

    from plural.project import Project, Workspace
    from plural.project.live import plan_live
    from plural.project.runs import planned_record

    def agents(folder: Path) -> Any:
        shutil.copytree(
            ROOT / "examples" / "live-trading", folder, ignore=shutil.ignore_patterns(".plural")
        )
        workspace = Workspace(Project.at(folder))
        spec, _ = planned_record(workspace, plan_live(workspace, "arena", run_id="fixed"))
        return spec.agents

    laptop = agents(tmp_path / "laptop" / "live-trading")
    sandbox_folder = tmp_path / "home" / "plural-project"
    sandbox = agents(sandbox_folder)
    assert {item.content_hash for item in laptop} != {item.content_hash for item in sandbox}
    pins = {item.content_hash: (item.name, f"sha256:hosted-{item.name}") for item in laptop}
    files = detach.recording_files(b"binding", "job-1", pins, laptop)
    for path, data in files.items():
        (sandbox_folder / path).parent.mkdir(parents=True, exist_ok=True)
        (sandbox_folder / path).write_bytes(data)

    job, found = detach.read_recording(sandbox_folder, sandbox)

    assert job == "job-1"
    for item in sandbox:
        assert found[item.content_hash] == (item.name, f"sha256:hosted-{item.name}")
