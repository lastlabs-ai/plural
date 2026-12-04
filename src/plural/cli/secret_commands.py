"""``plural secret``: the values Apps and Verifiers need, for a project or for you.

An App names the secrets it needs, such as ``SALESFORCE_TOKEN``; it never holds
their values. ``--for project`` (the default) sets a setup value the hosted
project keeps encrypted, for Apps' reset and snapshot commands and Verifiers.
``--for agent`` saves your own value of a credential an Agent carries, such as
your CRM token, encrypted in your account. `plural run` passes each value only
to the App host, Verifier, or endpoint that declared it, never to the model.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Callable, Mapping
from typing import Any, Literal, cast

import httpx
import typer

from plural.apps.definition import SecretReference
from plural.cli.common import (
    JSON_OPTION,
    emit,
    fail,
    handled,
    muted,
    rows,
    session,
    signed_in,
    success,
)
from plural.cli.runtime_commands import _project_client
from plural.errors import PluralError
from plural.hosted import Client
from plural.project import ProjectError

secret_app = typer.Typer(
    help=(
        "Set the values Apps and Verifiers need, stored encrypted.\n\n"
        "`--for project` (the default) is a project setup value: Apps' reset and snapshot "
        "commands and Verifiers use it. `--for agent` is your own value of a credential an "
        "Agent carries, such as your CRM token; every Agent you run that carries the name "
        "acts with it, and your coworkers save their own. The model never sees either. "
        "`plural env validate` lists what each App needs."
    ),
    no_args_is_help=True,
)

Owner = Literal["project", "agent"]
FOR_OPTION = typer.Option(
    "project",
    "--for",
    help="project: a project setup value. agent: your own value of a credential Agents carry.",
)


def _owner(value: str) -> Owner:
    if value not in ("project", "agent"):
        fail(f"--for takes project or agent, not {value!r}.")
    return cast("Owner", value)


def _name(value: str) -> str:
    try:
        return SecretReference(name=value).name
    except ValueError as exc:
        fail(
            f"{value!r} is not a usable secret name. Use upper-case letters, digits, "
            "and underscores, such as SALESFORCE_TOKEN.",
            [str(exc).splitlines()[-1].strip()],
        )


def _account_client() -> Client:
    return signed_in(session()).client(project=False)


@secret_app.command("list")
@handled
def secret_list(owner: str = FOR_OPTION, as_json: bool = JSON_OPTION) -> None:
    """List the secrets set in the project, or your own, never their values."""
    if _owner(owner) == "agent":
        items = _account_client().credentials.list()
        empty = "You have not saved any secrets for your Agents."
    else:
        client, project = _project_client()
        items = client.secrets.list()
        empty = f"No secrets set in project {project}."
    emit(
        items,
        as_json=as_json,
        text=lambda: (
            rows(
                ((item["name"], item["hint"], item["updated_at"]) for item in items),
                ("NAME", "ENDS WITH", "UPDATED"),
            )
            if items
            else typer.echo(empty)
        ),
    )


@secret_app.command("set")
@handled
def secret_set(
    name: str = typer.Argument(help="The secret's name, as the App declares it."),
    owner: str = FOR_OPTION,
    from_env: bool = typer.Option(
        False, "--from-env", help="Read the value from the environment variable of that name."
    ),
    as_json: bool = JSON_OPTION,
) -> None:
    """Set a secret's value. Prompts without echoing."""
    owner = _owner(owner)
    name = _name(name)
    if from_env:
        value = os.environ.get(name, "")
        if not value:
            fail(f"{name} is not set in your environment.")
    elif sys.stdin.isatty():
        value = typer.prompt(f"Value for {name}", hide_input=True)
    else:
        value = sys.stdin.read().rstrip("\n")
    if not value:
        fail(f"{name} needs a value.")
    if owner == "agent":
        item = _account_client().credentials.set(name, value)
        done = f"Saved {name} to your account "
    else:
        client, project = _project_client()
        item = client.secrets.set(name, value)
        done = f"Set {name} in project {project} "
    emit(item, as_json=as_json, text=lambda: success(done + muted(f"(ends {item['hint']})")))


@secret_app.command("delete")
@handled
def secret_delete(
    name: str = typer.Argument(help="The secret to remove."),
    owner: str = FOR_OPTION,
    as_json: bool = JSON_OPTION,
) -> None:
    """Remove a secret's value."""
    name = _name(name)
    if _owner(owner) == "agent":
        _account_client().credentials.delete(name)
        done = f"Deleted {name} from your account."
    else:
        client, project = _project_client()
        client.secrets.delete(name)
        done = f"Deleted {name} from project {project}."
    emit({"name": name, "deleted": True}, as_json=as_json, text=lambda: success(done))


__all__ = ["secret_app"]


def project_secret_source() -> Callable[[str], str | None]:
    """Look up a secret you have not exported in the hosted project, once per name.

    ``plural env validate`` and the rest load an App by reaching its server,
    which can need a secret. Without a hosted project, or when you may not read
    its secrets, the lookup finds nothing and the App reports what is missing.
    """
    found: dict[str, str | None] = {}

    def lookup(name: str) -> str | None:
        if name not in found:
            found[name] = None
            try:
                client, _ = _project_client()
                grant = client.secrets.resolve([name])
            except (PluralError, ProjectError, OSError, httpx.HTTPError):
                return None
            value = (grant.get("environ") or {}).get(name)
            if value:
                found[name] = str(value)
                typer.echo(muted(f"Using project secret {name}."), err=True)
        return found[name]

    return lookup


def project_secret_names() -> set[str]:
    """Names set in the hosted project, or none without one you may read.

    Returns:
        The stored names; never their values.
    """
    try:
        client, _ = _project_client()
        return {str(item["name"]) for item in client.secrets.list()}
    except (PluralError, ProjectError, OSError, httpx.HTTPError):
        return set()


def secret_status(secret: Mapping[str, Any]) -> str:
    """How a run gets one App secret, for ``validate`` and the ``from-*`` commands.

    Returns:
        A short phrase naming where the value comes from, or how to supply it.
    """
    if secret.get("source") == "shell":
        return "set in your shell"
    if secret.get("source") == "project":
        return "set in the hosted project"
    return f"NOT SET: export it, or run `plural secret set {secret['name']}`"
