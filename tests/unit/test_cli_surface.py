"""The command surface: nouns, verbs, and what was removed."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from project_fixtures import write_project
from typer.core import TyperGroup
from typer.main import get_command
from typer.testing import CliRunner

from plural.cli.main import app

RESOURCE_GROUPS = ("env", "task", "verifier", "harness", "agent", "benchmark")
RESOURCE_VERBS = {"init", "validate", "push", "release", "pull", "show", "list", "delete"}


def _root() -> TyperGroup:
    root = get_command(app)
    assert isinstance(root, TyperGroup)
    return root


def _visible(group: TyperGroup) -> set[str]:
    return {name for name, command in group.commands.items() if not command.hidden}


def _hidden(group: TyperGroup) -> set[str]:
    return {name for name, command in group.commands.items() if command.hidden}


def test_top_level_commands_are_the_documented_set() -> None:
    root = _root()
    assert _visible(root) == {
        "init",
        "run",
        "validate",
        "push",
        "job",
        "trial",
        *RESOURCE_GROUPS,
        "model",
        "auth",
    }
    assert _hidden(root) == {
        "project",
        "secret",
        "runtime",
        "app",
        "review",
        "reward",
        "rewards",
        "models",
        "credential",
        "external",
        "session",
    }


def test_help_all_also_lists_project_secret_and_runtime() -> None:
    runner = CliRunner(env={"NO_COLOR": "1", "TERM": "dumb", "COLUMNS": "120"})

    def listed(args: list[str]) -> set[str]:
        text = re.sub(r"\x1b\[[0-9;]*m", "", runner.invoke(app, args).stdout)
        return {line.strip("│ ").split(" ")[0] for line in text.splitlines()}

    core = {"init", "run", "validate", "job", "trial", *RESOURCE_GROUPS, "model", "auth"}
    more = {"project", "secret", "runtime"}
    assert core <= listed(["--help"])
    assert not more & listed(["--help"])
    assert core | more <= listed(["--help-all"])
    assert not {"app", "review", "credential", "external", "session"} & listed(["--help-all"])


def test_resource_groups_share_one_verb_set_and_nothing_publishes() -> None:
    root = _root()
    extras = {
        "agent": {"key", "test", "revise", "check", "register"},
        "benchmark": {"add", "remove"},
        "env": {"serve", "app"},
        "task": {"cases"},
        "verifier": {"try", "apply", "check"},
    }
    for name in RESOURCE_GROUPS:
        group = root.commands[name]
        assert isinstance(group, TyperGroup)
        assert _visible(group) == RESOURCE_VERBS | extras.get(name, set()), name
        assert _hidden(group) == ({"add", "eject-files"} if name == "env" else set()), name
        assert not group.hidden


@pytest.mark.parametrize(
    ("path", "verbs"),
    [
        (("auth",), {"login", "logout", "status", "scope"}),
        (("project",), {"push", "show"}),
        (("env", "app"), {"add", "list", "remove"}),
        (
            ("job",),
            {
                "show",
                "list",
                "rerun",
                "record",
                "inspect",
                "report",
                "export",
                "pause",
                "resume",
                "stop",
                "credentials",
            },
        ),
        (
            ("trial",),
            {"show", "rerun", "resume", "checkpoint", "fork", "ask", "review", "reward", "export"},
        ),
        (("trial", "review"), {"list", "submit"}),
        (("model",), {"list"}),
        (("secret",), {"list", "set", "delete"}),
        (
            ("runtime",),
            {
                "providers",
                "provider",
                "doctor",
                "sweep",
                "list",
                "show",
                "create",
                "edit",
                "delete",
                "use",
                "template",
                "policy",
            },
        ),
    ],
)
def test_each_group_has_its_verbs(path: tuple[str, ...], verbs: set[str]) -> None:
    command: object = _root()
    for name in path:
        assert isinstance(command, TyperGroup)
        command = command.commands[name]
    assert isinstance(command, TyperGroup)
    assert _visible(command) == verbs


@pytest.mark.parametrize(
    ("args", "old", "new"),
    [
        (["project", "init", "desk"], "plural project init", "plural init"),
        (["app", "add", "desk", "--mcp", "x"], "plural app", "plural env app add"),
        (["review", "list"], "plural review", "plural trial review list"),
        (["reward", "show", "t1"], "plural reward", "plural trial reward TRIAL"),
        (["rewards", "show", "--help"], "plural rewards", "plural job export JOB --rewards"),
        (["models", "list", "--help"], "plural models", "plural model list"),
        (["credential", "set", "TOKEN"], "plural credential", "--for agent"),
        (["credential", "unset", "TOKEN"], "plural credential", "--for agent"),
        (["external", "init", "acme"], "plural external", "plural agent init NAME --config"),
        (["job", "push", "j1"], "plural job push", "plural job record"),
        (["env", "add", "desk", "--mcp", "x"], "plural env add", "plural env app add"),
        (["env", "eject-files", "desk"], "plural env eject-files", "--files-server --copy"),
        (["auth", "scope", "."], "plural auth scope .", "plural auth scope --account"),
    ],
)
def test_removed_names_fail_and_name_the_replacement(
    args: list[str],
    old: str,
    new: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    home: Path,
) -> None:
    monkeypatch.chdir(tmp_path)
    result = CliRunner().invoke(app, args)
    assert result.exit_code == 2
    assert f"`{old}` was removed; " in result.stderr
    assert new in result.stderr


def test_removed_names_stay_out_of_help() -> None:
    runner = CliRunner(env={"NO_COLOR": "1", "TERM": "dumb", "COLUMNS": "120"})
    root = re.sub(r"\x1b\[[0-9;]*m", "", runner.invoke(app, ["--help"]).stdout)
    assert "Objects:" in root
    env = runner.invoke(app, ["env", "--help"]).stdout
    assert "eject-files" not in env
    add = runner.invoke(app, ["env", "app", "add", "--help"]).stdout
    assert "--server-env" in add
    assert "--env " not in add
    pull = runner.invoke(app, ["task", "pull", "--help"]).stdout
    assert "--revision" not in pull
    assert "--track" not in runner.invoke(app, ["run", "--help"]).stdout
    assert "-t" not in runner.invoke(app, ["runtime", "create", "--help"]).stdout.split()
    assert "-v" not in runner.invoke(app, ["task", "init", "--help"]).stdout.split()


def test_one_short_flag_means_one_option() -> None:
    meanings: dict[str, set[str]] = {}

    def walk(command: object) -> None:
        for param in getattr(command, "params", []):
            for flag in [*param.opts, *param.secondary_opts]:
                if len(flag) == 2 and flag.startswith("-"):
                    meanings.setdefault(flag, set()).add(param.opts[-1] if param.opts else "")
        for child in (getattr(command, "commands", None) or {}).values():
            walk(child)

    walk(_root())
    for flag, names in meanings.items():
        assert len({name for name in names if name.startswith("--")}) <= 1, (flag, names)


def test_benchmark_dry_run_applies_attempts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, home: Path
) -> None:
    project = write_project(tmp_path / "support-desk")
    monkeypatch.chdir(project.root / "benchmarks/basics")
    result = CliRunner().invoke(
        app,
        ["run", "-b", "basics", "-a", "baseline", "--attempts", "3", "--dry-run", "--json"],
    )
    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    assert len(payload["trials"]) == 6
    assert {item["task"] for item in payload["trials"]} == {"refund", "deny"}


def test_old_environment_manifests_fail_with_the_unknown_fields(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, home: Path
) -> None:
    project = write_project(tmp_path / "support-desk")
    manifest = project.root / "environments/queue/environment.yaml"
    manifest.write_text(manifest.read_text() + "tasks: []\nverifier: null\n")
    monkeypatch.chdir(project.root)
    result = CliRunner().invoke(app, ["env", "validate", "queue"])
    assert result.exit_code == 1
    assert "tasks" in result.output
    assert "verifier" in result.output


@pytest.mark.parametrize(
    ("args", "old", "new"),
    [
        (["run", "--track", "-t", "refund"], "--track", "use --record"),
        (
            ["env", "app", "add", "desk", "--mcp", "x", "--env", "A=1"],
            "--env",
            "--server-env",
        ),
        (["task", "pull", "refund", "--revision", "3"], "--revision", "refund@REF"),
        (["task", "pull", "refund", "--version", "1.0.0"], "--version", "refund@REF"),
    ],
)
def test_removed_options_fail_and_name_the_replacement(
    args: list[str],
    old: str,
    new: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    home: Path,
) -> None:
    project = write_project(tmp_path / "support-desk")
    monkeypatch.chdir(project.root)
    result = CliRunner().invoke(app, args)
    assert result.exit_code == 2
    assert f"`{old}` was removed; " in result.stderr
    assert new in result.stderr


def test_version_prints_the_installed_release() -> None:
    from plural import __version__

    result = CliRunner().invoke(app, ["--version"])
    assert result.exit_code == 0
    assert result.stdout.strip() == f"plural {__version__}"


def test_a_second_model_makes_a_grid_rather_than_being_dropped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, home: Path
) -> None:
    project = write_project(tmp_path / "support-desk")
    monkeypatch.chdir(project.root)
    models = ["-m", "openai/gpt-5.6-luna", "-m", "openai/gpt-5.6-terra"]
    result = CliRunner().invoke(app, ["run", "-b", "basics", *models, "--dry-run"])
    assert result.exit_code == 0, result.output
    assert "gpt-5.6-luna-native, gpt-5.6-terra-native" in result.output
    result = CliRunner().invoke(app, ["run", "-b", "basics", "-a", "a", "-a", "b", "--dry-run"])
    assert result.exit_code == 1
    assert "Pass --agent once" in result.output


def test_a_second_task_is_refused_rather_than_dropped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, home: Path
) -> None:
    project = write_project(tmp_path / "support-desk")
    monkeypatch.chdir(project.root)
    result = CliRunner().invoke(app, ["run", "-t", "a", "-t", "b", "--dry-run"])
    assert result.exit_code == 1
    assert "Pass --task once" in result.output


def test_a_caution_goes_to_stderr_so_json_output_stays_parseable() -> None:
    import typer

    from plural.cli.common import note

    probe = typer.Typer()

    @probe.command()
    def emit() -> None:
        note("Forks are off.")
        typer.echo(json.dumps({"ok": True}))

    result = CliRunner().invoke(probe, [])
    assert json.loads(result.stdout) == {"ok": True}
    assert "Forks are off." in result.stderr


@pytest.mark.parametrize(("status", "code"), [("succeeded", 0), ("failed", 1), ("cancelled", 1)])
def test_a_run_exits_nonzero_when_its_job_did_not_succeed(
    monkeypatch: pytest.MonkeyPatch, status: str, code: int
) -> None:
    import typer

    from plural.cli import run_commands

    monkeypatch.setattr(run_commands, "local_job", lambda space, job_id: {"job_id": job_id})
    monkeypatch.setattr(run_commands, "peeks", lambda state_dir: [])
    space = type("Space", (), {"project": type("Project", (), {"state_dir": None})()})()
    result = type("Result", (), {"status": status, "aggregates": ()})()
    try:
        run_commands._finish_local(space, "job_1", result, None, as_json=True)  # type: ignore[arg-type]
        exit_code = 0
    except typer.Exit as exc:
        exit_code = exc.exit_code
    assert exit_code == code


def test_plural_session_is_gone_and_points_to_checkpoints() -> None:
    result = CliRunner().invoke(app, ["session", "export", "trial-1", "--out", "x"])
    assert result.exit_code == 2
    assert "`plural session` was removed" in result.output
    assert "plural trial checkpoint" in result.output
    assert "plural trial export" in result.output
