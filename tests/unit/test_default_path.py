"""The default path is Verified: sign in, run in a bound project with Docker up, set nothing."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fakes import FakeProvider
from test_trust import _spec, _task
from typer.testing import CliRunner

import plural.auth
from plural.auth import Credential
from plural.cli import run_commands
from plural.cli.main import app
from plural.execution import JobRunner, JobStore
from plural.project import Project, ProjectBinding
from plural.project.runs import RunPlan, Tracking, without_docker
from plural.trust import attested, badge, verified

runner = CliRunner()
API = "https://plural.test"


class _Stop(Exception):
    """Stands in for the run once the CLI has decided how to run it."""


def _runs(monkeypatch: pytest.MonkeyPatch, *args: str) -> tuple[dict[str, Any], str]:
    """Invoke ``plural run``, and return the plan and tracking it would run with."""
    seen: dict[str, Any] = {}

    def run_local(space: Any, plan: RunPlan, **kwargs: Any) -> Any:
        seen.update(plan=plan, tracking=kwargs.get("tracking"))
        raise _Stop

    monkeypatch.setattr(run_commands, "run_local", run_local)
    monkeypatch.setattr(run_commands, "project_client", lambda space, current: (object(), None))
    monkeypatch.setattr(run_commands, "push_run_inputs", lambda *_: [])
    monkeypatch.setattr(run_commands, "Tracking", lambda client: Tracking(client))  # type: ignore[arg-type]
    monkeypatch.setattr(
        run_commands,
        "without_docker",
        lambda space, plan: without_docker(space, plan, docker_running=True),
    )
    result = runner.invoke(app, ["run", "-t", "queue-first", "-m", "openai/gpt-5.6-luna", *args])
    assert isinstance(result.exception, _Stop), result.output
    return seen, result.output


async def test_plural_run_in_a_bound_project_with_docker_running_is_verified(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, home: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    assert runner.invoke(app, ["init", "desk"]).exit_code == 0
    root = tmp_path / "desk"
    monkeypatch.chdir(root)
    assert runner.invoke(app, ["env", "init", "queue"]).exit_code == 0
    Project.at(root).write_binding(
        ProjectBinding(api_url=API, project_id="prj_desk", project_slug="desk")
    )
    monkeypatch.setenv("PLURAL_API_URL", API)
    plural.auth.default_credential_store().set("default", Credential(access_token="token"))

    unfinished, output = _runs(monkeypatch)
    assert unfinished["tracking"] is None
    assert "Not recording this run, so its Trials won't be Verified" in output
    for path in root.rglob("*"):
        if path.is_file() and "PLURAL-TODO" in path.read_text(errors="ignore"):
            kept = [line for line in path.read_text().splitlines() if "PLURAL-TODO" not in line]
            path.write_text("\n".join(kept) + "\n")

    seen, _ = _runs(monkeypatch)
    assert seen["tracking"] is not None, "a bound, signed-in run records without --record"
    assert _runs(monkeypatch, "--no-record")[0]["tracking"] is None
    plan: RunPlan = seen["plan"]
    runtime = plan.spec.tasks[0].environment.runtime
    assert runtime.provider == "docker"

    # The fake provider can't start the scaffold's App host, so a Task it can
    # runs in the Runtime the CLI planned.
    task = _task()
    task = task.model_copy(
        update={"environment": task.environment.model_copy(update={"runtime": runtime})}
    )
    result = await JobRunner(
        _spec(task),
        provider=FakeProvider("docker"),
        store=JobStore(tmp_path / "jobs"),
        environ={"PLURAL_API_KEY": "token", "PLURAL_API_URL": API},
        gateway_keys=lambda *_: "plural_trial-execution-key",
        key_check=lambda _gateway, _key: None,
    ).run()

    (trial,) = result.trials
    assert trial.status == "succeeded", trial.error_message
    assert trial.trust is not None
    assert (trial.trust.isolation, trial.trust.model_calls) == ("os_user", "plural_gateway")
    assert badge(trial.trust) == "Not verified: waiting for Plural's checks"
    assert verified(attested(trial.trust))
