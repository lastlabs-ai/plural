"""The ``plural`` command: one entry point composing each command group."""

from __future__ import annotations

import typer

from plural.apps.mcp import use_secret_source
from plural.cli.app_commands import app_app
from plural.cli.auth_commands import auth_app
from plural.cli.common import removed_command
from plural.cli.external_commands import agent_check, agent_register
from plural.cli.inspector_commands import agent_revise, job_inspect, job_report, trial_ask
from plural.cli.models_commands import models_app
from plural.cli.project_commands import init, project_app
from plural.cli.project_commands import push as push_project
from plural.cli.resource_commands import resource_app, validate_project, verifier_check
from plural.cli.reward_commands import (
    job_export,
    trial_export,
    trial_reward,
    verifier_apply,
    verifier_try,
)
from plural.cli.run_commands import job_app, review_app, run, trial_app
from plural.cli.runtime_commands import runtime_app
from plural.cli.secret_commands import project_secret_source, secret_app
from plural.project import KINDS

app = typer.Typer(
    name="plural",
    help=(
        "Build, run, and inspect evaluations of Agents.\n\n"
        "Start with `plural init <name>`, add resources with "
        "`plural <env|task|verifier|harness|agent|benchmark> init <name>`, and run them "
        "with `plural run --task <name> --model <model>`.\n\n"
        "Objects:\n\n"
        "  Environment  `plural env init`: Apps, where they run, and limits.\n"
        "  App          `plural env app add ENV`: one system the Agent works with.\n"
        "  Task         `plural task init`: instructions, an Environment, Verifiers.\n"
        "  Verifier     `plural verifier init`: decides what counts as good work.\n"
        "  Harness      `plural harness init`: the loop that drives the model.\n"
        "  Agent        `plural agent init --model`: model, instructions, Harness.\n"
        "  Benchmark    `plural benchmark init`: Tasks to rank Agents on.\n\n"
        "`plural --help-all` also lists `project`, `secret`, and `runtime`."
    ),
    no_args_is_help=True,
    pretty_exceptions_enable=False,
)

MORE = ("project", "secret", "runtime")
"""Groups `plural --help` leaves out and `plural --help-all` shows."""


def _print_version(value: bool) -> None:
    if value:
        from plural import __version__

        typer.echo(f"plural {__version__}")
        raise typer.Exit


def _print_help_all(ctx: typer.Context, value: bool) -> None:
    if not value:
        return
    group = ctx.command
    for name in MORE:
        group.commands[name].hidden = False  # type: ignore[attr-defined]
    typer.echo(ctx.get_help(), nl=False)
    raise typer.Exit


@app.callback()
def _root(
    version: bool = typer.Option(
        False,
        "--version",
        callback=_print_version,
        is_eager=True,
        help="Show the installed Plural version and exit.",
    ),
    help_all: bool = typer.Option(
        False,
        "--help-all",
        callback=_print_help_all,
        is_eager=True,
        expose_value=False,
        help="Show every command group, not only the core ones, and exit.",
    ),
) -> None:
    """Build, run, and inspect evaluations of Agents."""


groups = {kind.cli: resource_app(kind) for kind in KINDS}
groups["verifier"].command("check")(verifier_check)
groups["verifier"].command("try")(verifier_try)
groups["verifier"].command("apply")(verifier_apply)
groups["agent"].command("check")(agent_check)
groups["agent"].command("register")(agent_register)
groups["agent"].command("revise")(agent_revise)
groups["env"].add_typer(app_app, name="app")
job_app.command("inspect")(job_inspect)
job_app.command("report")(job_report)
job_app.command("export")(job_export)
trial_app.command("ask")(trial_ask)
trial_app.command("reward")(trial_reward)
trial_app.command("export")(trial_export)
trial_app.add_typer(review_app, name="review")

app.command("init")(init)
app.command("run")(run)
app.command("validate")(validate_project)
app.command("push")(push_project)
app.add_typer(job_app, name="job")
app.add_typer(trial_app, name="trial")
for name in ("agent", "env", "task", "verifier", "harness", "benchmark"):
    app.add_typer(groups[name], name=name)
app.add_typer(models_app, name="model")
app.add_typer(auth_app, name="auth")
app.add_typer(project_app, name="project", hidden=True)
app.add_typer(secret_app, name="secret", hidden=True)
app.add_typer(runtime_app, name="runtime", hidden=True)

for old, instead in {
    "app": "use `plural env app add|list|remove`",
    "review": "use `plural trial review list|submit`",
    "reward": "use `plural trial reward TRIAL` or `plural job export JOB --rewards`",
    "rewards": "use `plural trial reward TRIAL` or `plural job export JOB --rewards`",
    "models": "use `plural model list`",
    "credential": "use `plural secret list|set|delete --for agent`",
    "external": "use `plural agent init NAME --config`, `plural agent register`, "
    "or `plural agent check`",
    "session": "an Agent's position is a Checkpoint now (`plural trial checkpoint`, "
    "`plural trial fork`, `plural trial resume`), and `plural trial export` writes a "
    "Trial's record",
}.items():
    removed_command(app, old, f"plural {old}", instead)


def main() -> None:
    """Run the CLI."""
    use_secret_source(project_secret_source())
    app()


__all__ = ["app", "main"]
