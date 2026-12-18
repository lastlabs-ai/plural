"""Starting and steering a hosted live run: names only, never a credential's value."""

from __future__ import annotations

import asyncio
import io
import shutil
import tarfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner

import plural.auth
from plural.auth import Credential
from plural.cli import run_commands
from plural.cli.main import app
from plural.credentials import CredentialBinding
from plural.errors import NotFoundError
from plural.execution.report import HostedTracker, _LiveEmit
from plural.live.hosted import HostedCheckpoints, HostedControl
from plural.project import Project, ProjectBinding, Workspace
from plural.project import detach as detaching
from plural.project import runs as project_runs
from plural.project.credential_scan import credential_problems
from plural.project.layout import ProjectError
from plural.project.live import binding_payload, refuse_unbound, start_live
from plural.sandbox.detached import SANDBOX_FILE, DetachedSandbox

ROOT = Path(__file__).resolve().parents[2]
QUOTING = ROOT / "examples" / "quoting"
API = "https://plural.test"
runner = CliRunner()

LIVE: dict[str, Any] = {
    "roster": ["quote-bot"],
    "schedule": {
        "timezone": "America/New_York",
        "days": ["mon", "tue", "wed", "thu", "fri"],
        "hours": "09:30-16:00",
        "calendar": "XNYS",
    },
    "segment": "day",
    "budgets": {"daily_usd_per_agent": 5, "total_usd": 100},
    "credentials": ["BROKER_KEY"],
}


@pytest.fixture
def live_project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, home: Path) -> Path:
    project = tmp_path / "quoting"
    shutil.copytree(QUOTING, project, ignore=shutil.ignore_patterns(".plural", "__pycache__"))
    path = project / "benchmarks/quoting/benchmark.yaml"
    manifest = yaml.safe_load(path.read_text())
    manifest.update(heldout=[], categories=[], tasks=["quote-001", "quote-002"], live=LIVE)
    path.write_text(yaml.safe_dump(manifest, sort_keys=False), encoding="utf-8")
    Project.at(project).write_binding(
        ProjectBinding(api_url=API, project_id="prj_q", project_slug="quoting")
    )
    monkeypatch.setenv("PLURAL_API_URL", API)
    plural.auth.default_credential_store().set("default", Credential(access_token="token"))
    monkeypatch.chdir(project)
    return project


class _Jobs:
    def __init__(self) -> None:
        self.calls: list[tuple[str, Any]] = []

    def live_bundle(self, job_id: str, archive: bytes) -> dict[str, Any]:
        self.calls.append(("bundle", archive))
        return {}

    def live_start(self, job_id: str, **body: Any) -> dict[str, Any]:
        self.calls.append(("start", {"job_id": job_id, **body}))
        return {"id": "lr_1", "state": "scheduled", "next_open": "2026-12-15T09:30:00-05:00"}

    def live_control(self, job_id: str, action: str, *, agent: str | None = None) -> Any:
        self.calls.append((action, {"job_id": job_id, "agent": agent}))
        return {"state": action}

    def live_credentials(self, job_id: str, credentials: Any) -> Any:
        self.calls.append(("credentials", {"job_id": job_id, "credentials": credentials}))
        return {"rebound": len(credentials)}


class _Client:
    def __init__(self, saved: tuple[str, ...] = ("ARENA_01",)) -> None:
        self.jobs = _Jobs()
        self.credentials = SimpleNamespace(list=lambda: [{"name": name} for name in saved])
        self.requests: list[tuple[str, str, Any]] = []
        self.answers: dict[str, Any] = {}

    def request(self, method: str, path: str, **options: Any) -> Any:
        self.requests.append((method, path, options.get("json")))
        return self.answers.get(path.rsplit("/", 1)[-1], {})

    def request_bytes(self, method: str, path: str, **options: Any) -> bytes:
        raise NotFoundError("no checkpoint yet")


def _fake_submit(monkeypatch: pytest.MonkeyPatch) -> None:
    def submit(workspace: Any, client: Any, spec: Any, record: Any) -> Any:
        return project_runs.ClientJob(record={"id": "job_hosted"}, agents={})

    monkeypatch.setattr(project_runs, "submit_client_job", submit)
    monkeypatch.setattr(detaching, "sdk_wheel", lambda directory: None)


def test_a_live_run_names_every_unbound_credential(live_project: Path) -> None:
    result = runner.invoke(app, ["run", "-b", "quoting"])
    assert result.exit_code == 1
    assert "quote-bot: BROKER_KEY" in result.output
    assert "--credential quote-bot:BROKER_KEY=HOSTED_NAME" in result.output


def test_a_live_run_takes_its_agents_from_the_roster(live_project: Path) -> None:
    result = runner.invoke(app, ["run", "-b", "quoting", "-a", "quote-bot"])
    assert result.exit_code == 1
    assert "Drop --agent" in result.output
    result = runner.invoke(app, ["run", "-b", "quoting", "--credential", "quote-bot:BROKER_KEY"])
    assert result.exit_code == 1
    assert "must be AGENT:NAME=HOSTED_NAME" in result.output


def test_a_binding_off_the_roster_or_twice_is_refused(live_project: Path) -> None:
    benchmark = Workspace(Project.at(live_project)).get("benchmark", "quoting")
    with pytest.raises(ProjectError, match="not on Benchmark quoting's roster"):
        refuse_unbound(benchmark, [CredentialBinding("someone", "BROKER_KEY", "A")])
    twice = [CredentialBinding("quote-bot", "BROKER_KEY", name) for name in ("A", "B")]
    with pytest.raises(ProjectError, match="twice"):
        refuse_unbound(benchmark, twice)


def test_one_hosted_credential_may_serve_several_roster_agents(live_project: Path) -> None:
    benchmark = Workspace(Project.at(live_project)).get("benchmark", "quoting")
    assert benchmark.live is not None
    roster = [*benchmark.live.roster, "rival"]
    shared = benchmark.model_copy(
        update={"live": benchmark.live.model_copy(update={"roster": roster})}
    )
    bindings = [CredentialBinding(agent, "BROKER_KEY", "SHARED_ACCOUNT") for agent in roster]
    refuse_unbound(shared, bindings)
    assert {item["hosted"] for item in binding_payload(bindings)} == {"SHARED_ACCOUNT"}


def test_starting_a_live_run_sends_names_and_a_bundle_without_them(
    live_project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fake_submit(monkeypatch)
    client = _Client()
    space = Workspace(Project.at(live_project))
    started = start_live(
        space,
        client,  # type: ignore[arg-type]
        "quoting",
        [CredentialBinding("quote-bot", "BROKER_KEY", "ARENA_01")],
        environ={"PLURAL_API_URL": API},
    )
    assert started.hosted_job_id == "job_hosted"
    assert started.live_run_id == "lr_1"
    (bundle,) = [body for kind, body in client.jobs.calls if kind == "bundle"]
    (start,) = [body for kind, body in client.jobs.calls if kind == "start"]
    assert start["credentials"] == [
        {"agent": "quote-bot", "name": "BROKER_KEY", "hosted": "ARENA_01"}
    ]
    assert start["run_id"] and start["sandbox"]["image"] == detaching.IMAGE
    with tarfile.open(fileobj=io.BytesIO(bundle), mode="r:gz") as archive:
        members = {item.name: archive.extractfile(item).read() for item in archive}  # type: ignore[union-attr]
    assert set(members) == {"project.tgz", detaching.LIVE_START}
    script = members[detaching.LIVE_START].decode()
    assert 'plural run --live-run "$PLURAL_LIVE_RUN_ID"' in script
    # As root, to give each roster Agent its own OS user and its Volume to that user alone.
    assert 'sudo -n -E env PATH="$PATH" plural run' in script
    with tarfile.open(fileobj=io.BytesIO(members["project.tgz"]), mode="r:gz") as project:
        files = {item.name: project.extractfile(item).read() for item in project if item.isfile()}  # type: ignore[union-attr]
    assert detaching.RECORDING_FILE in files
    # The sandbox runs its Trials on the detached provider: App host and Agent apart.
    recorded = DetachedSandbox.model_validate_json(files[SANDBOX_FILE])
    assert recorded.provider == "daytona"
    for name, data in {**files, detaching.LIVE_START: script.encode()}.items():
        assert b"ARENA_01" not in data, name


def test_a_binding_to_an_unsaved_credential_is_refused(
    live_project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fake_submit(monkeypatch)
    client = _Client(saved=())
    with pytest.raises(ProjectError, match="no saved credential named ARENA_01"):
        start_live(
            Workspace(Project.at(live_project)),
            client,  # type: ignore[arg-type]
            "quoting",
            [CredentialBinding("quote-bot", "BROKER_KEY", "ARENA_01")],
            environ={},
        )
    assert client.jobs.calls == []


def test_the_owner_pauses_resumes_stops_and_rebinds(
    live_project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = _Client()
    monkeypatch.setattr(run_commands, "project_client", lambda space, current: (client, None))
    for args in (
        ["job", "pause", "job_hosted", "--agent", "quote-bot"],
        ["job", "resume", "job_hosted", "--agent", "quote-bot"],
        ["job", "stop", "job_hosted"],
        ["job", "credentials", "job_hosted", "--credential", "quote-bot:BROKER_KEY=ARENA_01"],
    ):
        result = runner.invoke(app, args)
        assert result.exit_code == 0, result.output
    assert [kind for kind, _ in client.jobs.calls] == ["pause", "resume", "stop", "credentials"]
    assert client.jobs.calls[0][1] == {"job_id": "job_hosted", "agent": "quote-bot"}
    assert client.jobs.calls[3][1]["credentials"] == [
        {"agent": "quote-bot", "name": "BROKER_KEY", "hosted": "ARENA_01"}
    ]
    result = runner.invoke(
        app, ["job", "credentials", "job_hosted", "--credential", "quote-bot:BROKER_KEY=GONE"]
    )
    assert result.exit_code == 1
    assert "no saved credential named GONE" in result.output


def test_validate_refuses_a_credential_value_or_binding_in_any_project_file(
    live_project: Path,
) -> None:
    space = Workspace(Project.at(live_project))
    assert credential_problems(space) == []
    (live_project / ".env").write_text("BROKER_KEY=sk-live-abcdef123456\n", encoding="utf-8")
    (live_project / "RUNBOOK.md").write_text(
        "Start it: plural run -b quoting --credential quote-bot:BROKER_KEY=ARENA_01\n",
        encoding="utf-8",
    )
    (live_project / "notes.py").write_text(
        'BROKER_KEY = os.environ["BROKER_KEY"]\nconfig = {"BROKER_KEY": {"scopes": []}}\n',
        encoding="utf-8",
    )
    problems = credential_problems(space)
    assert len(problems) == 2, problems
    assert problems[0].startswith(".env:1: a value for credential BROKER_KEY")
    assert problems[1].startswith("RUNBOOK.md:1: a binding of credential BROKER_KEY")
    assert not any("sk-live" in item or "ARENA_01" in item for item in problems)
    result = runner.invoke(app, ["validate", "--no-probes"])
    assert result.exit_code == 1
    assert "project files" in result.output and "sk-live" not in result.output


def test_the_hosted_control_reports_and_fetches_one_segment_at_a_time() -> None:
    client = _Client()
    client.answers = {
        "heartbeat": {
            "state": "running",
            "agents": {"quote-bot": {"state": "paused", "reason": "by_owner"}},
        },
        "credentials": {"values": {"BROKER_KEY": "sk-value"}},
        "agent-keys": {"key": "pk-day"},
    }
    control = HostedControl(client, "lr_1")  # type: ignore[arg-type]
    desired = asyncio.run(control.heartbeat({"agents": {}}))
    assert desired.state == "running" and desired.agents["quote-bot"].reason == "by_owner"
    values = asyncio.run(control.credentials("quote-bot"))
    assert values["BROKER_KEY"].value == "sk-value" and values["BROKER_KEY"].source == "hosted"
    from datetime import date

    assert asyncio.run(control.environ("quote-bot", date(2026, 12, 15))) == {
        "PLURAL_API_KEY": "pk-day"
    }
    assert [path for _, path, _ in client.requests] == [
        "/live-runs/lr_1/heartbeat",
        "/live-runs/lr_1/credentials",
        "/live-runs/lr_1/agent-keys",
    ]
    assert client.requests[2][2] == {"agent": "quote-bot", "day": "2026-12-15"}
    checkpoints = HostedCheckpoints(client, "lr_1")  # type: ignore[arg-type]
    assert asyncio.run(checkpoints.load("quote-bot", "quote-001")) is None


def test_a_live_event_goes_on_the_hosted_execution_with_a_key_a_restart_never_reuses() -> None:
    outbox: list[dict[str, Any]] = []
    tracker = SimpleNamespace(
        _target=lambda trial: "trial_hosted",
        _executions={("t1", 1): "exec_a"},
        _live_numbers={},
        _outbox=outbox,
    )
    for execution in (1, 1, 2):
        HostedTracker._live(
            tracker,  # type: ignore[arg-type]
            _LiveEmit("status", {"state": "paused"}, "t1", execution, None, "2026-12-15T21:00Z"),
        )
    keys = [item["ingest_key"] for item in outbox]
    assert keys[:2] == ["exec_a:status:1", "exec_a:status:2"]
    assert keys[2] == "exec_a:status:at:2026-12-15T21:00Z"
    assert {item["execution_id"] for item in outbox} == {"exec_a"}


def test_a_live_run_on_the_open_internet_records_its_deny_list_for_the_sandbox(
    live_project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from plural.sandbox import NetworkMode

    _fake_submit(monkeypatch)
    monkeypatch.setattr(
        detaching, "sandbox_network", lambda plan, environ: (NetworkMode.PUBLIC, ())
    )
    monkeypatch.setattr(detaching, "sandbox_denylist", lambda plan: ("api.openai.com",))
    client = _Client()
    start_live(
        Workspace(Project.at(live_project)),
        client,  # type: ignore[arg-type]
        "quoting",
        [CredentialBinding("quote-bot", "BROKER_KEY", "ARENA_01")],
        environ={"PLURAL_API_URL": API},
    )
    (bundle,) = [body for kind, body in client.jobs.calls if kind == "bundle"]
    with tarfile.open(fileobj=io.BytesIO(bundle), mode="r:gz") as archive:
        member = archive.extractfile("project.tgz")
        assert member is not None
        with tarfile.open(fileobj=io.BytesIO(member.read()), mode="r:gz") as project:
            sandbox = project.extractfile(SANDBOX_FILE)
            assert sandbox is not None
            recorded = DetachedSandbox.model_validate_json(sandbox.read())
    # Without it, every Trial that denies a host would be refused by the sandbox.
    assert recorded.network is NetworkMode.PUBLIC
    assert recorded.network_denylist == ("api.openai.com",)


def test_a_live_sandbox_reports_to_the_address_its_platform_gave(
    live_project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The project was started from a CLI signed in to http://localhost:3001; its
    # sandbox reaches the platform at the public address the platform gave it.
    Project.at(live_project).write_binding(
        ProjectBinding(api_url="http://localhost:3001", project_id="prj_q", project_slug="quoting")
    )
    monkeypatch.setenv("PLURAL_API_URL", "https://abc.trycloudflare.com")
    monkeypatch.setenv("PLURAL_API_KEY", "runner-key")
    ran: list[str] = []

    def run_hosted_live(space: Any, client: Any, live_run: str, *, environ: Any) -> None:
        assert client.project == "prj_q"
        ran.append(live_run)

    monkeypatch.setattr("plural.project.live.run_hosted_live", run_hosted_live)
    result = runner.invoke(app, ["run", "--live-run", "lr_1"])
    assert result.exit_code == 0, result.output
    assert ran == ["lr_1"]
    # Anywhere else, a binding to another address is still refused.
    from plural.cli.common import project_client, session

    with pytest.raises(ProjectError, match="bound to http://localhost:3001"):
        project_client(Workspace(Project.at(live_project)), session())
