"""Shared CLI plumbing: errors, output, the current project, and hosted access.

Command handlers stay thin: they parse options, call :mod:`plural.project`
or :mod:`plural.auth`, and print the result with the helpers here.
"""

from __future__ import annotations

import functools
import json
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any, Literal, NoReturn, ParamSpec, TypeVar

import httpx
import typer
from pydantic import BaseModel, ValidationError

from plural.auth import AuthHTTPError, Session, resolve_session
from plural.errors import PluralError
from plural.hosted import Client
from plural.project import Project, ProjectBinding, ProjectError, Workspace

P = ParamSpec("P")
R = TypeVar("R")

JSON_OPTION = typer.Option(False, "--json", help="Print machine-readable JSON.")
BUMP_OPTION = typer.Option(
    None,
    "--bump",
    help="patch: when a manifest's version already names a revision, label the new "
    "revision with the next free patch version instead of none.",
)
REF_HELP = (
    "NAME\\[@REF], where REF is a revision number (@3), a release version (@1.0.0), "
    "or a content hash"
)
"""How help text describes a pinned resource. ``\\[`` keeps Rich from reading a markup tag."""


def fail(message: str, problems: Iterable[str] = (), *, code: int = 1) -> NoReturn:
    """Print an error and exit."""
    typer.echo(f"Error: {message}", err=True)
    for problem in problems:
        typer.echo(f"  - {problem}", err=True)
    raise typer.Exit(code)


def removed(old: str, instead: str) -> NoReturn:
    """Fail because ``old`` is gone, saying what to use instead.

    Raises:
        typer.Exit: Always, with status 2.
    """
    typer.echo(f"Error: `{old}` was removed; {instead}.", err=True)
    raise typer.Exit(2)


def removed_command(group: typer.Typer, name: str, old: str, instead: str) -> None:
    """Register ``name`` on ``group`` as a hidden command that fails as :func:`removed`.

    It takes any arguments and options, ``--help`` included, so every old
    spelling reaches the error.
    """

    def stub() -> None:
        removed(old, instead)

    stub.__doc__ = f"Removed: {instead}."
    group.command(
        name,
        hidden=True,
        add_help_option=False,
        context_settings={"allow_extra_args": True, "ignore_unknown_options": True},
    )(stub)


def bump_option(value: str | None) -> Literal["patch"] | None:
    """The ``--bump`` value, checked.

    Raises:
        ProjectError: For anything but ``patch``.
    """
    if value is None:
        return None
    if value != "patch":
        raise ProjectError(f"--bump takes patch, not {value!r}.")
    return "patch"


def counted(count: int, noun: str, plural: str | None = None) -> str:
    """``count`` and ``noun``, made plural when ``count`` is not one.

    Returns:
        Such as ``1 Trial`` or ``3 Trials``.
    """
    return f"{count} {noun if count == 1 else plural or noun + 's'}"


def handled(function: Callable[P, R]) -> Callable[P, R]:
    """Turn expected failures into a readable message and a nonzero exit."""

    @functools.wraps(function)
    def wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
        try:
            return function(*args, **kwargs)
        except ProjectError as exc:
            fail(exc.message, exc.problems)
        except AuthHTTPError as exc:
            fail(str(exc))
        except PluralError as exc:
            fail(str(exc))
        except ValidationError as exc:
            fail("invalid input", [error["msg"] for error in exc.errors()])
        except httpx.HTTPError as exc:
            fail(f"could not reach the hosted service: {exc}")

    return wrapper


def emit(payload: Any, *, as_json: bool, text: Callable[[], None] | None = None) -> None:
    """Print ``payload`` as JSON, or call ``text`` for human output."""
    if as_json or text is None:
        value = payload.model_dump(mode="json") if isinstance(payload, BaseModel) else payload
        typer.echo(json.dumps(value, indent=2, sort_keys=True, default=str))
        return
    text()


def rows(items: Iterable[Iterable[Any]], header: Iterable[str]) -> None:
    """Print a left-aligned table."""
    table = [[str(cell) for cell in header], *([str(cell) for cell in row] for row in items)]
    widths = [max(len(row[index]) for row in table) for index in range(len(table[0]))]
    for row in table:
        typer.echo(
            "  ".join(cell.ljust(width) for cell, width in zip(row, widths, strict=True)).rstrip()
        )


def success(message: str) -> None:
    """Print a one-line outcome, marked done."""
    typer.echo(typer.style("✓ ", fg="green", bold=True) + typer.style(message, bold=True))


def heading(message: str) -> None:
    """Print a bold section heading."""
    typer.echo(typer.style(message, bold=True))


def muted(message: str) -> str:
    """``message`` styled as secondary text."""
    return typer.style(message, dim=True)


def details(pairs: Iterable[tuple[str, str]]) -> None:
    """Print labeled values in an indented, aligned block."""
    items = list(pairs)
    width = max((len(label) for label, _ in items), default=0)
    for label, value in items:
        typer.echo(f"  {muted(label.ljust(width))}  {value}")


def note(message: str) -> None:
    """Print a caution the user should act on."""
    typer.echo(typer.style("! ", fg="yellow", bold=True) + message, err=True)


def workspace() -> Workspace:
    """The project containing the working directory.

    Raises:
        ProjectError: Outside a project.
    """
    return Workspace(Project.find())


def session() -> Session:
    """The effective hosted context."""
    return resolve_session()


def signed_in(current: Session) -> Session:
    """Require a credential.

    Raises:
        ProjectError: When no credential is available.
    """
    if current.token is None:
        raise ProjectError("You are not signed in. Run `plural auth login` or set PLURAL_API_KEY.")
    return current


def project_client(
    space: Workspace, current: Session, *, platform_url: bool = False
) -> tuple[Client, ProjectBinding]:
    """Hosted access to the project this directory is bound to.

    The active scope must agree with the binding. Account scope may reach any
    project the credential can; a project scope must name this project.

    ``platform_url`` is for a sandbox the hosted project started: the address it
    gave, ``PLURAL_API_URL``, is right even where the binding the project was
    packaged with names another, such as the ``localhost`` its CLI used.

    Raises:
        ProjectError: When the directory is unbound or the scope disagrees.
    """
    signed_in(current)
    binding = space.project.read_binding()
    name = space.project.name
    if binding is None:
        raise ProjectError(
            f"This directory is not registered with a hosted project. Run "
            f"`plural init {name} --push` in {space.project.root}."
        )
    if not platform_url and binding.api_url.rstrip("/") != current.api_url.rstrip("/"):
        raise ProjectError(
            f"This directory is bound to {binding.api_url}, but you are signed in to "
            f"{current.api_url}. Set PLURAL_API_URL={binding.api_url} or sign in there."
        )
    if current.account_id and binding.account_id and current.account_id != binding.account_id:
        raise ProjectError(
            f"Your scope selects a different account than the one project "
            f"{binding.project_slug!r} belongs to. Run "
            f"`plural auth scope --project {binding.project_slug}` to switch, then retry."
        )
    if current.project and current.project not in {binding.project_id, binding.project_slug}:
        selected = current.project_slug or current.project
        raise ProjectError(
            f"Your scope selects project {selected!r}, but this directory is bound to "
            f"{binding.project_slug!r}. Run `plural auth scope --project "
            f"{binding.project_slug}` (or `plural auth scope --account` for account scope), "
            "then retry."
        )
    client = current.client(project=binding.project_id)
    client.account = binding.account_id or client.account
    return client, binding


def relative(path: Path, root: Path) -> str:
    """``path`` relative to ``root`` when inside it."""
    try:
        return str(path.relative_to(root))
    except ValueError:
        return str(path)


__all__ = [
    "JSON_OPTION",
    "REF_HELP",
    "counted",
    "details",
    "emit",
    "fail",
    "handled",
    "heading",
    "muted",
    "note",
    "project_client",
    "relative",
    "removed",
    "removed_command",
    "rows",
    "session",
    "signed_in",
    "success",
    "workspace",
]
