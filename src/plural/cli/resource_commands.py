"""Resource commands: the same verbs for every kind of project resource.

``plural <kind> init|validate|push|release|pull|show|list|delete`` for ``env``,
``task``, ``verifier``, ``harness``, ``agent``, and ``benchmark``. Resources
are named by their directory; revisions by number, release version, or hash.
"""

from __future__ import annotations

import shutil
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import click
import typer

from plural.cli.common import (
    BUMP_OPTION,
    JSON_OPTION,
    REF_HELP,
    bump_option,
    counted,
    emit,
    handled,
    muted,
    project_client,
    relative,
    removed,
    rows,
    session,
    success,
    workspace,
)
from plural.cli.secret_commands import secret_status
from plural.harness.builtins import BUILTIN_HARNESS_NAMES, builtin_schema, get_builtin
from plural.hosted.api import slugify
from plural.project import (
    KINDS,
    LocalResource,
    ProjectError,
    ResourceKind,
    ResourceRef,
    Workspace,
    check_name,
)
from plural.project.cases import read_cases, write_cases
from plural.project.layout import (
    AGENT,
    BENCHMARK,
    ENVIRONMENT,
    HARNESS,
    TASK,
    VERIFIER,
    split_version,
)
from plural.project.membership import add_tasks, remove_tasks
from plural.project.runs import DEFAULT_HARNESS
from plural.project.sync import (
    REBUILT_NOTE,
    PushStep,
    dropped_versions,
    hosted_list,
    hosted_resource,
    pull,
    push,
    release,
    revision_label,
    select_revision,
)
from plural.project.templates import STARTER_MODEL, resource_scaffold, starter_scaffolds
from plural.project.versions import holds_version

NAME_HELP = "Resource name. Defaults to the resource directory you are in."
VERSIONED_NAME_HELP = f"The resource: {REF_HELP}. Defaults to the resource directory you are in."


def _app_summary(environment: Any) -> list[dict[str, Any]]:
    """Each App's kind, control level, actions, secrets, and credentials, never values.

    Returns:
        One entry per App.
    """
    import os

    from plural.cli.secret_commands import project_secret_names

    definition = environment.definition()
    names = {item.name for app in definition.apps for item in app.secrets}
    stored = project_secret_names() if names - set(os.environ) else set()
    return [
        {
            "name": app.name,
            "kind": app.kind,
            "control": app.control,
            "actions": [
                {"name": item.name, "mutates_state": item.mutates_state} for item in app.actions
            ],
            "secrets": [
                {
                    "name": item.name,
                    "required": item.required,
                    "set": bool(os.environ.get(item.name)) or item.name in stored,
                    "source": "shell"
                    if os.environ.get(item.name)
                    else "project"
                    if item.name in stored
                    else None,
                }
                for item in app.secrets
            ],
            "credentials": [
                {"name": item.name, "required": item.required, "description": item.description}
                for item in app.credentials
            ],
        }
        for app in definition.apps
    ]


def _agent_tools(environment: Any) -> list[dict[str, Any]]:
    """The tools the model is offered, exactly as it sees them.

    Returns:
        One entry per tool, with the App and action it calls.
    """
    return [
        {
            "name": item.name,
            "app": item.app,
            "action": item.action,
            "read_only": not item.mutates_state,
            "description": item.description,
        }
        for item in environment.definition().actions
    ]


def _agent_credentials(agent: Any) -> list[dict[str, Any]]:
    """The credentials an Agent declares, and whether you have a value. Never the value.

    Returns:
        One entry per credential.
    """
    import os

    import httpx

    from plural.cli.common import session, signed_in
    from plural.errors import PluralError

    declared = agent._definition().credentials
    saved: set[str] = set()
    if set(declared) - set(os.environ):
        try:
            client = signed_in(session()).client(project=False)
            saved = {str(item["name"]) for item in client.credentials.list()}
        except (PluralError, ProjectError, OSError, httpx.HTTPError):
            saved = set()
    return [
        {
            "name": key,
            "scopes": list(item.scopes),
            "source": "account" if key in saved else "shell" if os.environ.get(key) else None,
        }
        for key, item in declared.items()
    ]


def _live_apps(benchmark: Any) -> list[str]:
    """Live Apps a Benchmark's Tasks read from, each named once.

    Returns:
        App names, in the order the Tasks first use them.
    """
    live: list[str] = []
    for task in benchmark.tasks:
        for app in task.environment.definition().apps:
            if not app.reproducible and app.name not in live:
                live.append(app.name)
    return live


def resource_app(kind: ResourceKind) -> typer.Typer:
    """Build the command group for one resource kind.

    Returns:
        The Typer group.
    """
    app = typer.Typer(
        help=f"Create, validate, push, pull, and inspect {kind.plural_label}.",
        no_args_is_help=True,
    )
    _init_command(app, kind)
    if kind is ENVIRONMENT:
        from plural.cli.generate_commands import add_generators

        add_generators(app)

    def validate_files(
        name: str | None, as_json: bool, checks: Callable[[Any, ResourceRef], Any] | None = None
    ) -> None:
        space = workspace()
        ref = _ref(space, kind, name)
        resource = space.load(ref)
        if kind in (TASK, BENCHMARK):
            from plural.project.checks import refused_task_files

            refused = refused_task_files(space, ref)
            if refused:
                raise ProjectError(
                    f"{ref} has files over the model gateway's caps, which it refuses for "
                    "every model. Make each one smaller, or split it:",
                    refused,
                )
        payload = _local_payload(space, resource)
        unattached: list[str] = []
        if kind in (TASK, BENCHMARK):
            from plural.project.checks import unattached_task_files

            unattached = unattached_task_files(space, ref)
            payload = {**payload, "not_attached": unattached}
        apps = _app_summary(resource.value) if kind is ENVIRONMENT else None
        tools = _agent_tools(resource.value) if kind is ENVIRONMENT else []
        fork_problem = resource.value.definition().fork_problem if kind is ENVIRONMENT else None
        if apps is not None:
            payload = {
                **payload,
                "apps": apps,
                "tools": tools,
                "forkable": fork_problem is None,
                "fork_problem": fork_problem,
            }
        credentials = _agent_credentials(resource.value) if kind is AGENT else []
        if kind is AGENT:
            payload = {**payload, "credentials": credentials}
        live = _live_apps(resource.value) if kind is BENCHMARK else []
        if kind is BENCHMARK:
            payload = {**payload, "reproducible": not live, "live_apps": live}
        unfinished = space.unfinished([ref])
        payload = {**payload, "unfinished": unfinished}

        def text() -> None:
            typer.echo(f"{ref} is valid: {resource.content_hash}")
            for line in unattached:
                typer.echo(f"Warning: {line}.")
            if unfinished:
                typer.echo(
                    "\nIt runs locally, but these places are unfinished. Finish each one and "
                    "delete its PLURAL-TODO line before you push it or run it with --record:"
                )
                for marker in unfinished:
                    typer.echo(f"  {marker}")
            for app in apps or ():
                typer.echo(f"\nApp {app['name']} ({app['kind']}, {app['control']})")
                for action in app["actions"]:
                    marker = "" if action["mutates_state"] else "  [read-only]"
                    typer.echo(f"  {action['name']}{marker}")
                for secret in app["secrets"]:
                    status = secret_status(secret)
                    typer.echo(f"  secret {secret['name']}: {status}")
                for credential in app["credentials"]:
                    typer.echo(
                        f"  credential {credential['name']}: supplied by the Agent that runs"
                    )
            if tools:
                typer.echo(f"\nThe Agent sees {len(tools)} tool{'s' if len(tools) != 1 else ''}:")
                width = max(len(tool["name"]) for tool in tools)
                for tool in tools:
                    summary = tool["description"].splitlines()[0] if tool["description"] else ""
                    if len(summary) > 72:
                        summary = summary[:71] + "…"
                    typer.echo(f"  {tool['name']:<{width}}  {summary}".rstrip())
                if len(tools) > 40:
                    typer.echo(
                        "  That is a lot for one model to choose from; offer fewer with "
                        "`tools:` or `exclude:` on an App."
                    )
            for credential in credentials:
                scopes = ", ".join(credential["scopes"]) or "no scopes listed"
                status = (
                    "saved in your account"
                    if credential["source"] == "account"
                    else "set in your shell"
                    if credential["source"] == "shell"
                    else f"NOT SET: run `plural secret set {credential['name']} --for agent`"
                )
                typer.echo(f"  credential {credential['name']} ({scopes}): {status}")
            if kind is ENVIRONMENT:
                typer.echo(
                    f"\nNot forkable: {fork_problem}."
                    if fork_problem
                    else "\nForkable: a checkpoint puts every App back after any step."
                )
            if live:
                one = len(live) == 1
                typer.echo(
                    f"\nNot reproducible: {', '.join(live)} "
                    f"{'is a live App that only reads' if one else 'are live Apps that only read'}"
                    ", so results can change as the data behind them changes."
                )

        report = None
        if checks is not None and unfinished:
            payload = {**payload, "checks": None}
        elif checks is not None:
            report = checks(space, ref)
            payload = {**payload, "checks": report.model_dump(mode="json")}

        def full_text() -> None:
            text()
            if checks is not None and unfinished:
                typer.echo("\nThe probes run once the unfinished places are done.")
            if report is not None:
                _print_report(report)

        emit(payload, as_json=as_json, text=full_text)
        if report is not None and report.problems:
            raise typer.Exit(1)

    if kind in (TASK, BENCHMARK):

        @app.command("validate")
        @handled
        def validate_checked(
            name: str | None = typer.Argument(None, help=NAME_HELP),
            probes: bool = typer.Option(
                True,
                "--probes/--no-probes",
                help="Run the reference and the probe Agents. --no-probes checks the files only.",
            ),
            rerun: bool = typer.Option(
                False, "--rerun", help="Run the probes again, even for unchanged Tasks."
            ),
            random_steps: int = typer.Option(
                0,
                "--random",
                min=0,
                help="Also run an Agent that takes this many random actions. A pass is a warning.",
            ),
            as_json: bool = JSON_OPTION,
        ) -> None:
            """Check a resource and everything it depends on, then prove its Tasks are fair.

            Each Task runs its reference policy, which must pass, and a do-nothing
            Agent and one that repeats the instructions, which must fail, in its
            own Runtime. Everything the Agent can read is scanned for the answer
            key, git history, solution files, Verifier code, and the Benchmark's
            canary, and each default Runtime is checked for how far its results
            can be trusted. A Task with a file a model reads (PDF, Office, CSV,
            text, image, audio, video) over the model gateway's size, page, sheet
            or slide cap is refused. A Task's probes are kept until the Task
            changes. Problems exit 1.
            """

            def checks(space: Any, ref: ResourceRef) -> Any:
                from plural.project.checks import check_report

                def progress(line: str) -> None:
                    if not as_json:
                        typer.echo(muted(line), err=True)

                report, ran = check_report(
                    space,
                    (ref.name,) if kind is TASK else (),
                    benchmark=ref.name if kind is BENCHMARK else None,
                    rerun=rerun,
                    random_steps=random_steps,
                    progress=progress,
                )
                shared = _share_checks(ran)
                if shared and not as_json:
                    typer.echo(
                        muted(f"Recorded {counted(shared, 'check')} on the pushed Task revisions."),
                        err=True,
                    )
                return report

            validate_files(name, as_json, checks if probes else None)

    else:

        @app.command("validate")
        @handled
        def validate(
            name: str | None = typer.Argument(None, help=NAME_HELP),
            as_json: bool = JSON_OPTION,
        ) -> None:
            """Check a resource and everything it depends on, without uploading."""
            validate_files(name, as_json)

    @app.command("push")
    @handled
    def push_command(
        name: str | None = typer.Argument(None, help=NAME_HELP),
        with_deps: bool = typer.Option(
            False, "--with-deps", help="Also push local dependencies that are not hosted yet."
        ),
        force: bool = typer.Option(
            False,
            "--force",
            help="Add a revision even though the hosted resource moved since you last synced.",
        ),
        bump: str | None = BUMP_OPTION,
        as_json: bool = JSON_OPTION,
    ) -> None:
        """Validate and push an immutable, private revision to the bound project.

        The hosted project numbers revisions. Pushing content it already holds
        reuses that revision. Without --with-deps, every dependency must
        already be pushed with identical content. Nothing is uploaded unless
        the whole push can succeed.
        """
        space = workspace()
        ref = _ref(space, kind, name)
        client, binding = project_client(space, session())
        result = push(
            space,
            client,
            binding,
            ref,
            with_deps=with_deps,
            force=force,
            bump=bump_option(bump),
        )
        _emit_push(binding.project_slug, result.steps, as_json=as_json)

    @app.command("release")
    @handled
    def release_command(
        name: str = typer.Argument(help="Resource to release."),
        version: str = typer.Argument(help="Release version, MAJOR.MINOR.PATCH."),
        as_json: bool = JSON_OPTION,
    ) -> None:
        """Label the revision matching your files with a release version, pushing it first.

        A version names one revision forever, so collaborators and Jobs can
        refer to it as name@VERSION.
        """
        space = workspace()
        ref = _ref(space, kind, name)
        client, binding = project_client(space, session())
        result = release(space, client, binding, ref, version)
        _emit_push(binding.project_slug, result.steps, as_json=as_json)

    @app.command("pull")
    @handled
    def pull_command(
        name: str | None = typer.Argument(None, help=VERSIONED_NAME_HELP),
        revision: str | None = typer.Option(None, "--revision", "-r", hidden=True),
        version: str | None = typer.Option(None, "--version", hidden=True),
        with_deps: bool = typer.Option(
            False,
            "--with-deps",
            help=(
                "Also replace dependencies you already have with the exact revisions it pins. "
                "Missing dependencies are always restored."
            ),
        ),
        force: bool = typer.Option(
            False,
            "--force",
            help="Replace local files that differ. The old copy is kept under .plural/backups.",
        ),
        as_json: bool = JSON_OPTION,
    ) -> None:
        """Restore a hosted revision's editable files into this project.

        Name a retained revision as NAME@REF.
        """
        if revision or version:
            removed("--revision" if revision else "--version", f"use {name or 'NAME'}@REF")
        space = workspace()
        ref, selector = _versioned_ref(space, kind, name)
        client, binding = project_client(space, session())
        steps = pull(
            space,
            client,
            ref,
            selector=selector,
            force=force,
            with_deps=with_deps,
            project_id=binding.project_id,
        )
        payload = [
            {
                "resource": str(step.ref),
                "revision": step.label,
                "number": step.number,
                "version": step.version,
                "status": step.status,
                "backup": str(step.backup) if step.backup else None,
                "rebuilt": step.rebuilt,
            }
            for step in steps
        ]

        def text() -> None:
            rows(
                (
                    (
                        step.ref,
                        step.label,
                        step.status
                        + (" (rebuilt from its definition)" if step.rebuilt else "")
                        + (
                            f" (backup: {relative(step.backup, space.project.root)})"
                            if step.backup
                            else ""
                        ),
                    )
                    for step in steps
                ),
                ("resource", "revision", "result"),
            )
            if any(step.rebuilt for step in steps):
                typer.echo(REBUILT_NOTE)

        emit(payload, as_json=as_json, text=text)

    @app.command("show")
    @handled
    def show(
        name: str | None = typer.Argument(None, help=VERSIONED_NAME_HELP),
        local: bool = typer.Option(False, "--local", help="Only read local files."),
        hosted: bool = typer.Option(False, "--hosted", help="Only read the hosted project."),
        as_json: bool = JSON_OPTION,
    ) -> None:
        """Show a resource: the local copy if there is one, otherwise the hosted one.

        An invalid local copy is shown with its problems, never swapped for the
        hosted one.
        NAME@REF shows that revision: the working copy when it holds
        exactly that content, otherwise the retained hosted revision.
        """
        if local and hosted:
            raise ProjectError("Choose --local or --hosted, not both.")
        space = workspace()
        ref, version = _versioned_ref(space, kind, name)
        if version is not None and not hosted and holds_version(space, ref, version):
            held = _local_payload(space, space.load(ref))
            emit(held, as_json=as_json, text=lambda: _print_local(held))
            return
        if version is not None and local:
            raise ProjectError(
                f"The working copy of {ref} is not revision {version}. "
                f"Restore it with `plural {kind.cli} pull {name}`."
            )
        if version is not None:
            hosted = True
        if kind is HARNESS and ref.name in BUILTIN_HARNESS_NAMES and not space.project.has(ref):
            spec = get_builtin(ref.name)
            payload: dict[str, Any] = {
                "location": "built-in",
                "resource": str(ref),
                "pinned_version": spec.pinned_version,
                "harness_config": builtin_schema(ref.name),
            }
            emit(payload, as_json=as_json, text=lambda: _print_builtin(payload))
            return
        if not hosted and space.project.has(ref):
            try:
                payload = _local_payload(space, space.load(ref))
            except ProjectError as exc:
                payload = _invalid_payload(space, ref, exc)
                emit(payload, as_json=as_json, text=lambda: _print_invalid(payload))
                return
            emit(payload, as_json=as_json, text=lambda: _print_local(payload))
            return
        if local:
            raise ProjectError(f"No local {kind.label} named {ref.name!r} in this project.")
        client, binding = project_client(space, session())
        parent, revisions = hosted_resource(client, ref)
        if version is not None:
            revisions = [select_revision(ref, revisions, version)]
        current_id = parent.get("current_revision_id")
        payload = {
            "location": "hosted",
            "resource": str(ref),
            "project": binding.project_slug,
            "id": parent.get("id"),
            "description": parent.get("description"),
            "revisions": [
                {
                    "number": item.number,
                    "version": item.version,
                    "revision_id": item.revision_id,
                    "content_hash": item.content_hash,
                    "current": item.revision_id == current_id,
                    "restorable": item.package_digest is not None,
                }
                for item in revisions
            ],
        }

        def text() -> None:
            typer.echo(f"{kind.label} {ref.name} (hosted, project {binding.project_slug})")
            rows(
                (
                    (
                        f"#{item.number}" if item.number is not None else "-",
                        item.version or "-",
                        item.content_hash[:19],
                        "current" if item.revision_id == current_id else "",
                        "yes" if item.package_digest else "no",
                    )
                    for item in revisions
                ),
                ("revision", "version", "content hash", "", "pullable"),
            )

        emit(payload, as_json=as_json, text=text)

    @app.command("list")
    @handled
    def list_command(
        local: bool = typer.Option(False, "--local", help="Only list local resources."),
        hosted: bool = typer.Option(False, "--hosted", help="Only list hosted resources."),
        as_json: bool = JSON_OPTION,
    ) -> None:
        """List resources of this kind, labeled local or hosted."""
        if local and hosted:
            raise ProjectError("Choose --local or --hosted, not both.")
        space = workspace()
        items: list[dict[str, Any]] = []
        if not hosted:
            for resource_name in space.project.names(kind):
                ref = ResourceRef(kind.name, resource_name)
                try:
                    resource = space.load(ref)
                    items.append(
                        {
                            "location": "local",
                            "name": resource_name,
                            "revision": _locked_label(space, resource),
                            "status": _lock_status(space, resource),
                        }
                    )
                except ProjectError as exc:
                    items.append(
                        {
                            "location": "local",
                            "name": resource_name,
                            "revision": None,
                            "status": f"invalid ({counted(len(exc.problems) or 1, 'problem')})",
                        }
                    )
        if kind is HARNESS and not (local or hosted):
            items.extend(
                {
                    "location": "built-in",
                    "name": builtin,
                    "revision": get_builtin(builtin).pinned_version,
                    "status": "available",
                }
                for builtin in BUILTIN_HARNESS_NAMES
            )
        note = None
        if not local:
            current = session()
            if space.project.read_binding() is None or current.token is None:
                note = "Hosted resources not shown: this directory is not registered or signed in."
                if hosted:
                    project_client(space, current)
            else:
                client, _binding = project_client(space, current)
                for record in hosted_list(client, kind):
                    items.append(
                        {
                            "location": "hosted",
                            "name": record.get("slug") or record.get("name"),
                            "revision": revision_label(
                                record.get("current_revision_number"),
                                record.get("current_version"),
                            )
                            or None,
                            "status": "hosted",
                        }
                    )

        def text() -> None:
            if not items:
                typer.echo(
                    f"No {kind.plural_label} yet. Create one with `plural {kind.cli} init <name>`."
                )
            else:
                rows(
                    (
                        (item["name"], item["location"], item["revision"] or "-", item["status"])
                        for item in items
                    ),
                    ("name", "where", "revision", "status"),
                )
            if note:
                typer.echo(note)

        emit(items, as_json=as_json, text=text)

    @app.command("delete")
    @handled
    def delete_command(
        name: str = typer.Argument(help=f"The {kind.label} to delete."),
        hosted: bool = typer.Option(
            False,
            "--hosted",
            help="Also delete it from the hosted project. Jobs and Trials that pinned its "
            "revisions can still read them.",
        ),
        yes: bool = typer.Option(False, "--yes", "-y", help="Delete without asking."),
        as_json: bool = JSON_OPTION,
    ) -> None:
        """Delete a resource's local folder, refusing while other local resources use it.

        Without --hosted this is a local edit: the hosted project keeps the
        resource until you add --hosted.
        """
        space = workspace()
        ref = _ref(space, kind, name, must_exist=False)
        local = space.project.has(ref)
        if not local and not hosted:
            if kind is HARNESS and ref.name in BUILTIN_HARNESS_NAMES:
                raise ProjectError(f"{ref.name} is a built-in Harness; there is nothing to delete.")
            raise ProjectError(
                f"No local {kind.label} named {ref.name!r} in this project. Add --hosted to "
                "delete it from the hosted project."
            )
        users = _dependents(space, ref)
        if users:
            raise ProjectError(
                f"{kind.label} {ref.name} is used by other resources in this project. Change "
                "or delete them first:",
                [str(item) for item in users],
            )
        directory = space.project.resource_dir(ref)
        shown = relative(directory, space.project.root)
        where = " and ".join(
            item for item, wanted in ((shown, local), ("the hosted project", hosted)) if wanted
        )
        if not yes:
            if not sys.stdin.isatty():
                raise ProjectError(f"Deleting {kind.label} {ref.name} needs --yes here.")
            typer.confirm(f"Delete {kind.label} {ref.name} from {where}?", abort=True)
        hosted_status = None
        if hosted:
            client, binding = project_client(space, session())
            api = getattr(client, kind.collection)
            parent = api.find(slugify(ref.name))
            if parent is None:
                hosted_status = f"not in hosted project {binding.project_slug}"
            else:
                api.delete(str(parent["id"]))
                hosted_status = f"deleted from hosted project {binding.project_slug}"
        if local:
            shutil.rmtree(directory)
            lock = space.project.read_lock()
            if lock.resources.pop(str(ref), None) is not None:
                space.project.write_lock(lock)
        payload = {
            "resource": str(ref),
            "local": shown if local else None,
            "hosted": hosted_status,
        }

        def text() -> None:
            if local:
                success(f"Deleted {kind.label} {ref.name} ({shown}).")
            if hosted_status:
                typer.echo(f"{kind.label} {ref.name}: {hosted_status}.")
            if local and not hosted:
                typer.echo(
                    "The hosted project still has it, if you pushed it. Delete it there with "
                    f"`plural {kind.cli} delete {ref.name} --hosted`."
                )

        emit(payload, as_json=as_json, text=text)

    if kind is BENCHMARK:
        _benchmark_membership(app)
    if kind is TASK:
        _task_cases(app)
    if kind is AGENT:
        _external_commands(app)
    return app


def _external_commands(app: typer.Typer) -> None:
    @app.command("key")
    @handled
    def key() -> None:
        """Print a new signing key for an external Agent.

        Store it as the Agent's signing_key secret here, and as
        PLURAL_SIGNING_KEY in the agent's service. Plural never keeps it.
        """
        from plural.external.protocol import new_signing_key

        typer.echo(new_signing_key())

    @app.command("test")
    @handled
    def test(
        name: str | None = typer.Argument(None, help=NAME_HELP),
        as_json: bool = JSON_OPTION,
    ) -> None:
        """Send an external Agent a signed ping, and report how it answered."""
        import os
        import time

        import httpx

        from plural.agents import Agent
        from plural.external.client import ping

        space = workspace()
        ref = _ref(space, AGENT, name)
        agent = space.load(ref).value
        external = agent.external if isinstance(agent, Agent) else None
        if external is None:
            raise ProjectError(f"Agent {ref.name} is not external; it has no service to test.")
        value = os.environ.get(external.signing_key)
        if not value:
            raise ProjectError(
                f"Export {external.signing_key}, the key Agent {ref.name} signs with, first."
            )
        started = time.monotonic()
        try:
            status = ping(external.url, value, ca_bundle=external.ca_bundle)
        except ValueError as exc:
            raise ProjectError(f"{external.signing_key}: {exc}") from None
        except httpx.HTTPError as exc:
            raise ProjectError(
                f"Could not reach {external.url}: {type(exc).__name__}: {exc}"
            ) from None
        elapsed = time.monotonic() - started
        ok = 200 <= status < 300
        payload = {
            "agent": ref.name,
            "url": external.url,
            "status": status,
            "tls": external.url.startswith("https://"),
            "seconds": round(elapsed, 3),
            "ok": ok,
        }

        def text() -> None:
            if ok:
                success(
                    f"{ref.name} answered the signed ping with {status} in "
                    f"{elapsed:.2f}s over {'TLS' if payload['tls'] else 'plain http'}."
                )
            else:
                typer.echo(
                    f"{ref.name} answered {status}. A 401 or 403 usually means "
                    "its PLURAL_SIGNING_KEY differs from "
                    f"{external.signing_key}, or its clock is more than five minutes off."
                )

        emit(payload, as_json=as_json, text=text)
        if not ok:
            raise typer.Exit(1)


def _dependents(space: Workspace, ref: ResourceRef) -> list[ResourceRef]:
    """Local resources whose manifests name ``ref``.

    Returns:
        Each one, by kind then name.
    """
    found = []
    for other_kind in KINDS:
        for other in space.project.names(other_kind):
            candidate = ResourceRef(other_kind.name, other)
            if candidate == ref:
                continue
            try:
                if ref in space.dependencies(candidate):
                    found.append(candidate)
            except ProjectError:
                continue
    return found


def _init_command(app: typer.Typer, kind: ResourceKind) -> None:
    def create(name: str, **options: Any) -> None:
        space = workspace()
        check_name(name, kind.label)
        ref = ResourceRef(kind.name, name)
        directory = space.project.resource_dir(ref)
        if directory.exists():
            raise ProjectError(
                f"{relative(directory, space.project.root)} already exists. Choose another name."
            )
        written = resource_scaffold(kind, name, **options).write(directory)
        typer.echo(f"Created {kind.label} {name}:")
        for path in written:
            typer.echo(f"  {relative(path, space.project.root)}")
        if any("PLURAL-TODO" in path.read_text("utf-8") for path in written):
            typer.echo(
                f"Fill in the places marked PLURAL-TODO, then run "
                f"`plural {kind.cli} validate {name}`."
            )

    def create_environment(name: str, *, python: bool, bare: bool, no_apps: bool) -> None:
        if no_apps and python:
            raise ProjectError("--python makes an App; drop it with --no-apps.")
        space = workspace()
        check_name(name, kind.label)
        root = space.project.root
        directory = space.project.resource_dir(ResourceRef(kind.name, name))
        if directory.exists():
            raise ProjectError(f"{relative(directory, root)} already exists. Choose another name.")
        typer.echo(f"Created {kind.label} {name}:")
        for path in resource_scaffold(kind, name, python=python, no_apps=no_apps).write(directory):
            typer.echo(f"  {relative(path, root)}")
        if no_apps:
            typer.echo(
                f"Name it in a Task with `plural task init TASK --environment {name}`, "
                "and check the answer with a Verifier."
            )
            return
        task = None
        if not bare:
            for starter_kind, starter, scaffold in starter_scaffolds(name):
                folder = space.project.resource_dir(ResourceRef(starter_kind.name, starter))
                if folder.exists():
                    typer.echo(f"Kept the existing {starter_kind.label} {starter}.")
                    continue
                typer.echo(f"Created starter {starter_kind.label} {starter}:")
                for path in scaffold.write(folder):
                    typer.echo(f"  {relative(path, root)}")
                if starter_kind is TASK:
                    task = starter
        if task:
            typer.echo(
                f"\nIt runs as it is. Try it:\n"
                f"  plural run --task {task} --model {STARTER_MODEL}\n"
                "Then make it yours: each PLURAL-TODO marks an example to replace, and "
                f"`plural task validate {task}` lists the ones left. Nothing is pushed or "
                "recorded until they are gone."
            )
        else:
            typer.echo(
                "Fill in the places marked PLURAL-TODO, then run "
                f"`plural {kind.cli} validate {name}`."
            )

    if kind is TASK:

        @app.command("init")
        @handled
        def init_task(
            name: str = typer.Argument(help="Task name."),
            environment: str | None = typer.Option(
                None, "--environment", "-e", help="Environment the Task runs in."
            ),
            verifier: list[str] = typer.Option(
                [], "--verifier", help="Verifier that scores it. Repeat for more."
            ),
        ) -> None:
            """Create a Task with instructions, one Environment, and its Verifiers."""
            create(name, environment=environment, verifiers=tuple(verifier))

    elif kind is AGENT:

        @app.command("init")
        @handled
        def init_agent(
            name: str = typer.Argument(help="Agent name."),
            model: str | None = typer.Option(
                None,
                "--model",
                "-m",
                help="Catalog model id, from `plural model list`. Asked for when omitted "
                "in a terminal.",
            ),
            harness: str | None = typer.Option(None, "--harness", help="Harness name."),
            external: str | None = typer.Option(
                None,
                "--external",
                help="The https URL of an agent service of your own, which the Job calls "
                "for each episode instead of running a Harness.",
            ),
            config: bool = typer.Option(
                False,
                "--config",
                help="Write ./plural-agent.yaml for an agent that runs as its own service, "
                "in that agent's repository, instead of creating a saved Agent here.",
            ),
            version: str | None = typer.Option(
                None, "--version", help="With --config: your release label. Default 0.1.0."
            ),
            force: bool = typer.Option(
                False, "--force", help="With --config: replace an existing plural-agent.yaml."
            ),
        ) -> None:
            """Create a saved Agent: a model, instructions, and an optional Harness.

            With --external, the Agent is a service you run elsewhere; --model is
            then the label it reports, such as acme/takeoff-v3. With --config, write
            that service's plural-agent.yaml instead, then `plural agent register`.
            """
            if config:
                from plural.cli.external_commands import write_config
                from plural.external.config import CONFIG_FILE

                if harness:
                    raise ProjectError("An external Agent runs no Harness; drop --harness.")
                write_config(
                    name,
                    version=version or "0.1.0",
                    model=model or "",
                    url=external,
                    path=Path(CONFIG_FILE),
                    force=force,
                )
                return
            if version or force:
                raise ProjectError("--version and --force go with --config.")
            if external:
                if harness:
                    raise ProjectError("An external Agent runs no Harness; drop --harness.")
                from plural.external.protocol import check_agent_url

                try:
                    check_agent_url(external)
                except ValueError as exc:
                    raise ProjectError(str(exc)) from None
                create(name, model=model, external=external)
                typer.echo(
                    "Make its signing key with `plural agent key`, then check it with "
                    f"`plural agent test {name}`."
                )
                return
            if not model and sys.stdin.isatty():
                model = typer.prompt(
                    "Model (a catalog id; `plural model list` shows them)", default=STARTER_MODEL
                ).strip()
            if not model:
                raise ProjectError(
                    f"An Agent needs a model. Run `plural agent init {name} --model MODEL`, "
                    f"such as --model {STARTER_MODEL}; `plural model list` shows the models "
                    "you may use."
                )
            create(name, model=model, harness=harness)

    elif kind is ENVIRONMENT:

        @app.command("init")
        @handled
        def init_environment(
            name: str = typer.Argument(help="Environment name."),
            python: bool = typer.Option(
                False,
                "--python",
                help="Start from a Python App class instead of a FastMCP server.",
            ),
            bare: bool = typer.Option(
                False,
                "--bare",
                help="Create only the Environment, without the starter Task and Verifier.",
            ),
            no_apps: bool = typer.Option(
                False,
                "--no-apps",
                help="Create an Environment with no Apps, for an Agent that only answers.",
            ),
        ) -> None:
            """Create an Environment whose App is a FastMCP server you write.

            A starter Task and Verifier come with it, so the example runs and
            scores at once: `plural run --task NAME-first --model MODEL`.
            """
            create_environment(name, python=python, bare=bare, no_apps=no_apps)

    elif kind is VERIFIER:

        @app.command("init")
        @handled
        def init_verifier(
            name: str = typer.Argument(help="Verifier name."),
            verifier_type: str | None = typer.Option(
                None,
                "--type",
                help="code, judge, or human. Asked for when omitted in a terminal.",
            ),
            model: str | None = typer.Option(
                None, "--model", "-m", help=f"A judge's model. Default {STARTER_MODEL}."
            ),
        ) -> None:
            """Create a Verifier: a program, a model, or a person grades each episode.

            Without --type it asks one question: can a program check the result
            exactly? Yes makes a code Verifier; no makes a judge.
            """
            if verifier_type is None:
                if not sys.stdin.isatty():
                    raise ProjectError(
                        "Choose how it grades with --type code (a program checks the result "
                        "exactly), judge (a model grades it), or human."
                    )
                exact = typer.confirm("Can a program check the result exactly?", default=True)
                verifier_type = "code" if exact else "judge"
            if verifier_type not in {"code", "judge", "human"}:
                raise ProjectError(f"--type {verifier_type!r}: choose code, judge, or human.")
            if model and verifier_type != "judge":
                raise ProjectError("--model is for a judge; drop it or use --type judge.")
            create(name, verifier_type=verifier_type, model=model)
            if verifier_type == "judge":
                typer.echo(
                    "A judge starts uncalibrated. Grade Trials yourself with "
                    f"`plural trial review`, then `plural verifier check {name}` reports how "
                    "often it agrees with you."
                )

    else:

        @app.command("init")
        @handled
        def init(name: str = typer.Argument(help=f"{kind.label} name.")) -> None:
            """Create a new resource from the standard template."""
            create(name)

        init.__doc__ = f"Create a new {kind.label} from the standard template."


def _benchmark_membership(app: typer.Typer) -> None:
    benchmark_option = typer.Option(
        None, "--benchmark", "-b", help="Benchmark to edit. Defaults to the one you are in."
    )
    push_option = typer.Option(False, "--push", help="Push the Benchmark afterwards.")

    @app.command("add")
    @handled
    def add(
        tasks: list[str] = typer.Argument(
            help="Tasks to add, by name or a pattern such as 'refund-*'."
        ),
        benchmark: str | None = benchmark_option,
        push_after: bool = push_option,
    ) -> None:
        """Add Tasks to a Benchmark (a local edit until you push)."""
        space = workspace()
        ref = _ref(space, BENCHMARK, benchmark)
        added = add_tasks(space.project, ref.name, tasks)
        typer.echo(
            f"Added {_task_list(added)} to Benchmark {ref.name}."
            if added
            else f"Benchmark {ref.name} already includes {_task_list(tasks)}."
        )
        _maybe_push(space, ref, push_after, changed=bool(added))

    @app.command("remove")
    @handled
    def remove(
        tasks: list[str] = typer.Argument(
            help="Tasks to remove, by name or a pattern such as 'refund-*'."
        ),
        benchmark: str | None = benchmark_option,
        push_after: bool = push_option,
    ) -> None:
        """Remove Tasks from a Benchmark (a local edit until you push)."""
        space = workspace()
        ref = _ref(space, BENCHMARK, benchmark)
        removed = remove_tasks(space.project, ref.name, tasks)
        typer.echo(f"Removed {_task_list(removed)} from Benchmark {ref.name}.")
        _maybe_push(space, ref, push_after, changed=True)


_CHECK_MARKS = {
    "ok": typer.style("✓", fg="green", bold=True),
    "problem": typer.style("✗", fg="red", bold=True),
    "warning": typer.style("!", fg="yellow", bold=True),
}


def _print_report(report: Any) -> None:
    for section in report.sections:
        typer.echo(f"\n{section.title}")
        for line in section.lines:
            typer.echo(f"  {_CHECK_MARKS[line.mark]} {line.text}")
            if line.detail:
                typer.echo(f"      {muted(line.detail)}")
    if report.problems:
        typer.echo(
            f"\n{counted(report.problems, 'problem')} to fix before you baseline. "
            f"Next: {report.next_command}"
        )


def _share_calibration(calibration: Any) -> bool:
    """Record a judge's calibration on its pushed revision, when signed in. Never fails.

    Returns:
        Whether it was recorded.
    """
    from plural.hosted.api import slugify

    try:
        current = session()
        if current.token is None:
            return False
        verifiers = current.client().verifiers
        parent = verifiers.find(slugify(calibration.verifier))
        if parent is None:
            return False
        revision = next(
            (
                item
                for item in verifiers.revisions(str(parent["id"]))
                if item.get("content_hash") == calibration.content_hash
            ),
            None,
        )
        if revision is None:
            return False
        verifiers.record_calibration(
            str(parent["id"]), str(revision["id"]), calibration.model_dump(mode="json")
        )
    except Exception:  # noqa: BLE001 - recording is a convenience, never a failure
        return False
    return True


def _share_checks(checks: list[Any]) -> int:
    """Record each check on its pushed Task revision, when signed in. Never fails the command.

    Returns:
        How many checks were recorded.
    """
    from plural.hosted.api import slugify

    if not checks:
        return 0
    try:
        current = session()
        if current.token is None:
            return 0
        tasks = current.client().tasks
    except Exception:  # noqa: BLE001 - recording is a convenience, never a failure
        return 0
    recorded = 0
    for check in checks:
        try:
            parent = tasks.find(slugify(check.task))
            if parent is None:
                continue
            revision = next(
                (
                    item
                    for item in tasks.revisions(str(parent["id"]))
                    if item.get("content_hash") == check.content_hash
                ),
                None,
            )
            if revision is None:
                continue
            tasks.record_check(
                str(parent["id"]), str(revision["id"]), check.model_dump(mode="json")
            )
            recorded += 1
        except Exception:  # noqa: BLE001
            continue
    return recorded


def _task_list(names: list[str]) -> str:
    return f"Task {names[0]}" if len(names) == 1 else f"{len(names)} Tasks: {', '.join(names)}"


def _task_cases(app: typer.Typer) -> None:
    @app.command("cases")
    @handled
    def cases(
        task: str = typer.Argument(help="Task to copy for each case."),
        path: Path = typer.Argument(
            help="Cases, as a .jsonl file or a .json or .yaml list. Each names its Task and "
            "may set instructions, initial_state, expected, info, metadata, and goals."
        ),
        replace: bool = typer.Option(
            False, "--replace", help="Write over Tasks that already exist, such as on a rerun."
        ),
        benchmark: str | None = typer.Option(
            None, "--benchmark", "-b", help="Also add the Tasks to this Benchmark."
        ),
    ) -> None:
        """Write one Task per case, each a copy of TASK with the case's fields."""
        space = workspace()
        names = write_cases(space.project, task, read_cases(path), replace=replace)
        success(f"Wrote {_task_list(names)}.")
        if benchmark is not None:
            ref = _ref(space, BENCHMARK, benchmark)
            add_tasks(space.project, ref.name, names)
            typer.echo(f"Added them to Benchmark {ref.name}.")
        typer.echo("Check them with `plural task show NAME`, then push them.")


def _maybe_push(space: Workspace, ref: ResourceRef, enabled: bool, *, changed: bool) -> None:
    if not enabled:
        if changed:
            typer.echo(f"Push the change with `plural benchmark push {ref.name}`.")
        return
    client, binding = project_client(space, session())
    result = push(space, client, binding, ref)
    step = result.steps[-1]
    typer.echo(f"Pushed {ref} {step.label} to {binding.project_slug} ({step.status}).")


def _ref(
    space: Workspace, kind: ResourceKind, name: str | None, *, must_exist: bool = True
) -> ResourceRef:
    """Resolve a named resource, or the one whose directory contains the cwd.

    Raises:
        ProjectError: When no name is given outside a resource directory, or
            the named resource does not exist locally and must.
    """
    if name is None:
        here = space.project.resource_at(Path.cwd())
        if here is None or here.kind != kind.name:
            raise ProjectError(
                f"Name the {kind.label}, or run this inside {kind.directory}/<name>/."
            )
        return here
    if must_exist and _looks_like_path(name):
        return _ref_at(space, kind, name)
    if "@" in name:
        bare = name.partition("@")[0]
        raise ProjectError(
            f"This command works on the working copy of {bare!r}, which has one revision. "
            f"Drop '@...', or use `plural {kind.cli} pull {name}` or "
            f"`plural run --{kind.name} {name}` to use a retained revision."
        )
    check_name(name, kind.label)
    ref = ResourceRef(kind.name, name)
    builtin = name in BUILTIN_HARNESS_NAMES or name == DEFAULT_HARNESS
    if must_exist and kind is HARNESS and builtin and not space.project.has(ref):
        shown = (
            f"See it with `plural harness show {name}`, or start"
            if name in BUILTIN_HARNESS_NAMES
            else "Start"
        )
        raise ProjectError(
            f"Harness {name!r} is built into Plural, so it has no files to {_command_name()}. "
            f"{shown} your own with `plural harness init <new-name>`."
        )
    if must_exist and not space.project.has(ref):
        known = ", ".join(space.project.names(kind)) or "none"
        raise ProjectError(
            f"No {kind.label} named {name!r} in this project (local {kind.directory}: {known}). "
            f"Create it with `plural {kind.cli} init {name}` or restore it with "
            f"`plural {kind.cli} pull {name}`."
        )
    return ref


def _looks_like_path(name: str) -> bool:
    return "/" in name or "\\" in name or name in {".", ".."} or name.endswith((".yaml", ".yml"))


def _ref_at(space: Workspace, kind: ResourceKind, name: str) -> ResourceRef:
    """The resource whose directory or manifest ``name`` points at.

    Raises:
        ProjectError: When the path is not inside a resource directory, or is
            inside one of another kind.
    """
    command = _command_name()
    here = space.project.resource_at(Path(name))
    if here is None:
        raise ProjectError(
            f"{name!r} is not inside a {kind.label} directory of this project. "
            f"`plural {kind.cli} {command}` takes a {kind.label} name, such as "
            f"{_example_name(space, kind)!r}, or a path under {kind.directory}/."
        )
    if here.kind != kind.name:
        other = next(item for item in KINDS if item.name == here.kind)
        raise ProjectError(
            f"{name!r} is {other.label} {here.name!r}, not a {kind.label}. "
            f"Run `plural {other.cli} {command} {here.name}`."
        )
    if not space.project.has(here):
        raise ProjectError(
            f"{name!r} has no {kind.manifest}, so it is not a {kind.label} yet. "
            f"Create it with `plural {kind.cli} init {here.name}`."
        )
    return here


def _command_name() -> str:
    context = click.get_current_context(silent=True)
    return context.info_name if context is not None and context.info_name else "validate"


def _example_name(space: Workspace, kind: ResourceKind) -> str:
    names = space.project.names(kind)
    return names[0] if names else "support-refunds"


def _versioned_ref(
    space: Workspace, kind: ResourceKind, name: str | None
) -> tuple[ResourceRef, str | None]:
    """Resolve ``name`` or ``name@REF`` to the resource and the pinned revision, if any."""
    if name is None or "@" not in name:
        return _ref(space, kind, name, must_exist=False), None
    bare, pinned = split_version(name, kind.label)
    return ResourceRef(kind.name, bare), pinned


def _lock_status(space: Workspace, resource: LocalResource) -> str:
    entry = space.project.read_lock().resources.get(str(resource.ref))
    if entry is None:
        return "not pushed"
    label = revision_label(entry.number, entry.version, "pushed")
    if entry.content_hash == resource.content_hash:
        return f"pushed ({label})"
    return f"changed since push ({label})"


def _locked_label(space: Workspace, resource: LocalResource) -> str | None:
    entry = space.project.read_lock().resources.get(str(resource.ref))
    if entry is None or entry.content_hash != resource.content_hash:
        return None
    return revision_label(entry.number, entry.version) or None


def _emit_push(project_slug: str, steps: list[PushStep], *, as_json: bool) -> None:
    payload = {
        "project": project_slug,
        "steps": [
            {
                "resource": str(step.ref),
                "revision": step.label,
                "number": step.number,
                "version": step.version,
                "status": step.status,
                "revision_id": step.revision_id,
                "note": step.note,
            }
            for step in steps
        ],
    }

    def text() -> None:
        typer.echo(f"Pushed to hosted project {project_slug} (private):")
        rows(
            ((step.ref, step.label, step.status) for step in steps),
            ("resource", "revision", "result"),
        )
        summary = dropped_versions(steps)
        if summary:
            typer.echo(f"Note: {summary}")

    emit(payload, as_json=as_json, text=text)


def _local_payload(space: Workspace, resource: LocalResource) -> dict[str, Any]:
    value = resource.value
    return {
        "location": "local",
        "resource": str(resource.ref),
        "path": relative(resource.directory, space.project.root),
        "revision": _locked_label(space, resource),
        "content_hash": resource.content_hash,
        "description": getattr(value, "description", None) or None,
        "depends_on": [str(item) for item in resource.dependencies],
        "hosted": _lock_status(space, resource),
    }


def _invalid_payload(space: Workspace, ref: ResourceRef, exc: ProjectError) -> dict[str, Any]:
    try:
        depends_on = [str(item) for item in space.dependencies(ref)]
    except ProjectError:
        depends_on = []
    return {
        "location": "local",
        "resource": str(ref),
        "path": relative(space.project.resource_dir(ref), space.project.root),
        "valid": False,
        "problems": list(exc.problems) or [exc.message],
        "depends_on": depends_on,
    }


def _print_invalid(payload: dict[str, Any]) -> None:
    kind, _, name = str(payload["resource"]).partition("/")
    info = next(item for item in KINDS if item.name == kind)
    typer.echo(f"{info.label} {name} (local, {payload['path']}): not valid yet")
    typer.echo(f"  Depends on:   {', '.join(payload['depends_on']) or '-'}")
    typer.echo("  Problems:")
    for problem in payload["problems"]:
        typer.echo(f"    - {problem}")
    typer.echo(f"Fix them, then check with `plural {info.cli} validate {name}`.")


def _print_builtin(payload: dict[str, Any]) -> None:
    name = str(payload["resource"]).partition("/")[2]
    typer.echo(f"Harness {name} (built-in, version {payload['pinned_version']})")
    typer.echo(f"  Use it with `harness: {name}` in agent.yaml or `plural run --harness {name}`.")
    properties = payload["harness_config"].get("properties", {})
    if properties:
        typer.echo("  harness_config:")
        for key, value in properties.items():
            typer.echo(f"    {key}: {value.get('description') or value.get('type') or ''}")


def _print_local(payload: dict[str, Any]) -> None:
    kind, _, name = str(payload["resource"]).partition("/")
    label = next(item.label for item in KINDS if item.name == kind)
    typer.echo(f"{label} {name} (local, {payload['path']})")
    typer.echo(f"  Revision:     {payload['revision'] or 'not pushed'}")
    typer.echo(f"  Content hash: {payload['content_hash']}")
    if payload["description"]:
        typer.echo(f"  Description:  {payload['description']}")
    typer.echo(f"  Depends on:   {', '.join(payload['depends_on']) or '-'}")
    typer.echo(f"  Hosted:       {payload['hosted']}")


@handled
def validate_project(
    probes: bool = typer.Option(
        True,
        "--probes/--no-probes",
        help="Run every valid Task's reference and probe Agents. --no-probes checks the "
        "files only.",
    ),
    rerun: bool = typer.Option(
        False, "--rerun", help="Run the probes again, even for unchanged Tasks."
    ),
    as_json: bool = JSON_OPTION,
) -> None:
    """Check every Environment, Verifier, Harness, Task, Agent and Benchmark in the project.

    Each resource is loaded with everything it depends on, as `plural <kind>
    validate` loads one, and every problem is listed rather than only the first.
    Then each valid Task runs its reference policy, which must pass, and the
    do-nothing and echo probes, which must fail. A Task's probes are kept until
    the Task changes. Problems exit 1.
    """
    from plural.project.checks import check_report, refused_task_files
    from plural.project.credential_scan import credential_problems

    space = workspace()
    results: list[dict[str, Any]] = []
    for kind in KINDS:
        for name in space.project.names(kind):
            ref = ResourceRef(kind.name, name)
            try:
                resource = space.load(ref)
                problems = (
                    [
                        "files over the model gateway's caps, which it refuses for every "
                        f"model: {line}"
                        for line in refused_task_files(space, ref)
                    ]
                    if kind is TASK
                    else []
                )
                results.append(
                    {
                        "resource": str(ref),
                        "valid": not problems,
                        "content_hash": resource.content_hash,
                        "problems": problems,
                        "unfinished": space.unfinished([ref]),
                    }
                )
            except ProjectError as exc:
                results.append(_invalid_payload(space, ref, exc))
    if not results:
        raise ProjectError(
            "This project has no resources yet. Add one with `plural <kind> init NAME`."
        )
    leaks = credential_problems(space)
    if leaks:
        results.append(
            {
                "resource": "project files",
                "valid": False,
                "content_hash": None,
                "problems": leaks,
                "unfinished": [],
            }
        )
    ready = [
        item["resource"].partition("/")[2]
        for item in results
        if item["resource"].startswith(f"{TASK.name}/")
        and item["valid"]
        and not item.get("unfinished")
    ]

    def progress(line: str) -> None:
        if not as_json:
            typer.echo(muted(line), err=True)

    report = None
    if probes and ready:
        report, ran = check_report(space, ready, rerun=rerun, progress=progress)
        _share_checks(ran)
    invalid = [item for item in results if not item["valid"]]
    payload = {
        "valid": not invalid and not (report is not None and report.problems),
        "resources": results,
        "checks": report.model_dump(mode="json") if report is not None else None,
    }

    def text() -> None:
        for item in results:
            mark = _CHECK_MARKS["ok" if item["valid"] else "problem"]
            typer.echo(f"{mark} {item['resource']}")
            for problem in item["problems"]:
                typer.echo(f"    {problem}")
            for marker in item.get("unfinished") or ():
                typer.echo(f"    unfinished: {marker}")
        if report is not None:
            _print_report(report)
        if invalid:
            typer.echo(f"\n{counted(len(invalid), 'resource')} with problems.")
        elif report is None or not report.problems:
            typer.echo(f"\n{counted(len(results), 'resource')}, all valid.")

    emit(payload, as_json=as_json, text=text)
    if not payload["valid"]:
        raise typer.Exit(1)


@handled
def verifier_check(
    name: str = typer.Argument(help="The Verifier, by name."),
    probes: bool = typer.Option(
        True,
        "--probes/--no-probes",
        help="Run the reference and probe Agents on the Tasks it grades. --no-probes "
        "only looks for mistakes.",
    ),
    rerun: bool = typer.Option(
        False, "--rerun", help="Run the probes again, even for unchanged Tasks."
    ),
    as_json: bool = JSON_OPTION,
) -> None:
    """Check a Verifier for the common mistakes, and prove the Tasks it grades are fair.

    It warns on a vague judge check or one that asks two things, a scale without
    levels, a check that reads only the answer when the Task changes the world,
    free text compared by exact match, a judge from the same model family as an
    Agent, no gate, and a last run where every Trial passed or every one failed.
    For a judge, it reports how often it agreed with the people who graded its
    Trials in `plural trial review`, per check, and lists each disagreement.
    Then each Task it grades runs its reference policy, which must pass, and the
    do-nothing and echo probes, which must fail. Problems exit 1.
    """
    from plural.project.checks import verifier_report

    space = workspace()
    space.load(ResourceRef(VERIFIER.name, name))

    def progress(line: str) -> None:
        if not as_json:
            typer.echo(muted(line), err=True)

    report, ran = verifier_report(space, name, probes=probes, rerun=rerun, progress=progress)
    _share_checks(ran)
    if report.calibration is not None:
        _share_calibration(report.calibration)
    emit(
        report.model_dump(mode="json"),
        as_json=as_json,
        text=lambda: _print_report(report),
    )
    if report.problems:
        raise typer.Exit(1)
