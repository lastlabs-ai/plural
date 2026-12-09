"""``plural runtime``: where Environments run.

A provider (Daytona, E2B, Modal, ...) is somewhere a sandbox can start. A
Runtime template is an account's approved configuration of one provider,
credentials included, that admins manage. A project Runtime is what an
Environment uses: created from a template, or from a provider directly when
the account's policy allows. `plural runtime use` copies a project Runtime's
settings into an Environment.
"""

from __future__ import annotations

import json
import os
import sys
from typing import TYPE_CHECKING, Any

import typer

from plural.auth import Session
from plural.cli.common import (
    JSON_OPTION,
    counted,
    details,
    emit,
    fail,
    handled,
    heading,
    muted,
    note,
    project_client,
    rows,
    session,
    signed_in,
    success,
    workspace,
)
from plural.hosted import Client
from plural.project import ProjectError, Workspace
from plural.project.layout import ENVIRONMENT
from plural.project.runtimes import use_runtime
from plural.sandbox.catalog import RUNTIME_PROVIDERS

if TYPE_CHECKING:
    from plural.sandbox.conformance import ConformanceReport

runtime_app = typer.Typer(
    help=(
        "Choose where Environments run.\n\n"
        "Start with `plural runtime providers` to see what each provider needs, then "
        "`plural runtime create` to add a Runtime to your project and "
        "`plural runtime use <runtime> <environment>` to run an Environment on it."
    ),
    no_args_is_help=True,
)
template_app = typer.Typer(
    help="Runtime templates: an account's approved provider configurations. Admins only.",
    no_args_is_help=True,
)
policy_app = typer.Typer(
    help="Which Runtimes an organization's members may create and run on.",
    invoke_without_command=True,
)
runtime_app.add_typer(template_app, name="template")
runtime_app.add_typer(policy_app, name="policy")

SET_OPTION = typer.Option(
    None,
    "--set",
    help="A setting as key=value, such as --set cpus=2. Repeat for more; repeat a list "
    "setting to add items, such as --set python_packages=duckdb --set python_packages=polars. "
    "See `plural runtime provider <id>` for every key.",
)
CREDENTIAL_OPTION = typer.Option(
    None,
    "--credential",
    help="A credential name, such as DAYTONA_API_KEY, to be prompted for without "
    "echoing; KEY=VALUE also works but leaves the value in your shell history.",
)
FROM_ENV_OPTION = typer.Option(
    False,
    "--credentials-from-env",
    help="Read every credential the provider needs from environment variables of the same name.",
)
PLURAL_OPTION = typer.Option(
    None,
    "--plural-credentials/--own-credentials",
    help="Start sandboxes on Plural's account, billed to your credits as compute usage, "
    "or with your own provider credentials. Defaults to Plural's account where the "
    "provider offers it, unless you pass credentials.",
)
NO_INPUT_OPTION = typer.Option(
    False, "--no-input", help="Never prompt; fail when something required is missing."
)
CATEGORY_LABELS = {
    "sandbox": "Cloud sandbox",
    "self_managed": "Your machine",
    "cloud": "Your cloud",
}


def _interactive(no_input: bool) -> bool:
    return not no_input and sys.stdin.isatty()


def _account_client() -> Client:
    """Hosted access to the account that owns the current project, or the scoped account."""
    current = signed_in(session())
    space = _workspace_or_none()
    if space is not None and space.project.read_binding() is not None:
        return project_client(space, current)[0].with_project(None)
    return current.client(project=False)


def _project_client() -> tuple[Client, str]:
    """Hosted access to the current project: the bound directory, else the scoped project.

    Raises:
        ProjectError: When no project is selected.
    """
    current = signed_in(session())
    space = _workspace_or_none()
    if space is not None and space.project.read_binding() is not None:
        client, binding = project_client(space, current)
        return client, binding.project_slug
    selected = current.project_slug or current.project
    if space is not None and selected and selected != space.project.name:
        name = space.project.name
        raise ProjectError(
            f"This directory is project {name!r}, which is not registered, and your "
            f"scope selects project {selected!r}. Run `plural init {name} --push` "
            f"to register it, or run this outside the directory to use {selected!r}."
        )
    if selected:
        return current.client(), selected
    raise ProjectError(
        "No project selected. Run this inside a project directory bound to a hosted "
        "project, or select one with `plural auth scope --project <slug>`."
    )


def _workspace_or_none() -> Workspace | None:
    try:
        return workspace()
    except ProjectError:
        return None


def _catalog() -> list[dict[str, Any]]:
    return [item.model_dump(mode="json") for item in RUNTIME_PROVIDERS]


def _provider(providers: list[dict[str, Any]], provider_id: str) -> dict[str, Any]:
    for item in providers:
        if item["id"] == provider_id:
            return item
    known = ", ".join(item["id"] for item in providers if item["status"] == "available")
    raise ProjectError(f"Unknown provider {provider_id!r}. Choose one of: {known}.")


def _usable(providers: list[dict[str, Any]], provider_id: str) -> dict[str, Any]:
    spec = _provider(providers, provider_id)
    if spec["status"] != "available":
        known = ", ".join(item["id"] for item in providers if item["status"] == "available")
        raise ProjectError(f"{spec['name']} Runtimes are coming soon. Choose one of: {known}.")
    return spec


def _parse_settings(values: list[str] | None) -> dict[str, Any]:
    settings: dict[str, Any] = {}
    for item in values or []:
        key, separator, value = item.partition("=")
        if not separator or not key.strip():
            raise ProjectError(f"--set {item!r} must look like key=value.")
        key = key.strip()
        # Repeating a key adds to a list setting, such as python_packages.
        settings[key] = f"{settings[key]}\n{value}" if key in settings else value
    return settings


def _parse_credentials(
    spec: dict[str, Any], values: list[str] | None, *, from_env: bool
) -> dict[str, str]:
    known = {item["key"]: item for item in spec["credentials"]}
    credentials: dict[str, str] = {}
    if from_env:
        for key in known:
            if os.environ.get(key):
                credentials[key] = os.environ[key]
    for item in values or []:
        key, separator, value = item.partition("=")
        key = key.strip()
        if key not in known:
            names = ", ".join(known) or "none"
            raise ProjectError(
                f"{spec['name']} has no credential {key!r}. Its credentials are: {names}."
            )
        credentials[key] = (
            value
            if separator
            else typer.prompt(known[key]["label"], hide_input=True, default="", show_default=False)
        )
    return credentials


def _option_label(field: dict[str, Any], value: Any) -> str:
    for option in field["options"]:
        if option["value"] == value:
            return str(option["label"])
    return str(value)


def _display(field: dict[str, Any], value: Any) -> str:
    if value is None or value == "" or value == []:
        return muted(field["placeholder"] or "Provider default")
    if field["kind"] == "select":
        return _option_label(field, value)
    if field["kind"] in {"hosts", "packages"} and isinstance(value, list):
        return ", ".join(value)
    if field["kind"] == "boolean":
        return "Yes" if value else "No"
    unit = f" {field['unit']}" if field["unit"] else ""
    return f"{value}{unit}"


def _ask_field(field: dict[str, Any], current: Any) -> Any:
    """Prompt for one setting, explaining it first. Enter keeps ``current``."""
    unit = f" ({field['unit']})" if field["unit"] else ""
    typer.echo("")
    typer.echo(typer.style(field["label"] + unit, bold=True))
    typer.echo("  " + muted(field["help"]))
    if field["kind"] == "boolean":
        return typer.confirm("  Turn on?", default=bool(current))
    if field["kind"] == "select":
        options = field["options"]
        for index, option in enumerate(options, start=1):
            marker = "•" if option["value"] == current else " "
            hint = f"  {muted(option['help'])}" if option["help"] else ""
            typer.echo(f"  {marker} {index}. {option['label']}{hint}")
        default = next(
            (str(index) for index, option in enumerate(options, 1) if option["value"] == current),
            "",
        )
        while True:
            answer = typer.prompt("  Choose", default=default, show_default=bool(default)).strip()
            if not answer and not field["required"]:
                return None
            if answer.isdigit() and 1 <= int(answer) <= len(options):
                return options[int(answer) - 1]["value"]
            if any(option["value"] == answer for option in options):
                return answer
            typer.echo(f"  Enter a number from 1 to {len(options)}.")
    if field["kind"] == "packages":
        listed = " ".join(current or [])
        answer = typer.prompt(
            "  Packages, separated by spaces (e.g. duckdb>=1.1 polars)",
            default=listed,
            show_default=bool(listed),
        ).strip()
        return answer.split() or None
    shown = ", ".join(current) if isinstance(current, list) else current
    answer = typer.prompt(
        "  Value" if not field["placeholder"] else f"  Value (e.g. {field['placeholder']})",
        default="" if shown is None else str(shown),
        show_default=shown not in (None, ""),
    ).strip()
    return answer or None


def _ask_settings(
    spec: dict[str, Any],
    current: dict[str, Any],
    *,
    locked: frozenset[str] = frozenset(),
    advanced: bool = False,
) -> dict[str, Any]:
    """Prompt for every setting the person may change, in catalog order."""
    chosen = dict(current)
    for field in spec["fields"]:
        key = field["key"]
        if key in locked:
            continue
        if field["advanced"] and not advanced:
            continue
        if key == "allowed_hosts" and chosen.get("network") != "allowlist":
            continue
        value = _ask_field(field, chosen.get(key, field["default"]))
        if value is None:
            chosen.pop(key, None)
        else:
            chosen[key] = value
    return chosen


def _ask_credentials(
    spec: dict[str, Any], given: dict[str, str], *, keeping: bool
) -> dict[str, str]:
    credentials = dict(given)
    for item in spec["credentials"]:
        key = item["key"]
        if key in credentials:
            continue
        typer.echo("")
        typer.echo(typer.style(f"{item['label']} ({key})", bold=True))
        typer.echo("  " + muted(item["help"]))
        if spec.get("credentials_url"):
            typer.echo("  " + muted(f"Get one at {spec['credentials_url']}"))
        if os.environ.get(key) and typer.confirm(
            f"  Use {key} from your environment?", default=True
        ):
            credentials[key] = os.environ[key]
            continue
        hint = "  Leave empty to keep the saved value" if keeping else "  Value"
        value = typer.prompt(hint, hide_input=item["secret"], default="", show_default=False)
        if value.strip():
            credentials[key] = value.strip()
    return credentials


def _credential_mode(
    spec: dict[str, Any],
    plural: bool | None,
    credentials: dict[str, str],
    *,
    interactive: bool,
) -> str | None:
    """``plural`` or ``own`` for a provider Plural can run on its account, else None."""
    if not spec.get("plural_credentials"):
        if plural:
            fail(f"Plural cannot start {spec['name']} sandboxes on its account.")
        return None
    if plural is not None:
        if plural and credentials:
            fail("Pass credentials only with --own-credentials.")
        return "plural" if plural else "own"
    if credentials:
        return "own"
    if not interactive:
        return "plural"
    return _choose(
        "Credentials",
        [
            (
                "plural",
                f"Plural's {spec['name']} account",
                "No account needed; billed to your credits as compute usage",
            ),
            ("own", f"Your own {spec['name']} credentials", f"Billed by {spec['name']}"),
        ],
    )


def _choose(prompt: str, choices: list[tuple[str, str, str]]) -> str:
    """Pick one of ``(value, label, detail)`` by number."""
    typer.echo("")
    typer.echo(typer.style(prompt, bold=True))
    for index, (_, label, detail) in enumerate(choices, start=1):
        typer.echo(f"  {index}. {label}" + (f"  {muted(detail)}" if detail else ""))
    while True:
        answer = typer.prompt("  Choose", default="1").strip()
        if answer.isdigit() and 1 <= int(answer) <= len(choices):
            return choices[int(answer) - 1][0]
        typer.echo(f"  Enter a number from 1 to {len(choices)}.")


def _available(providers: list[dict[str, Any]], policy: dict[str, Any]) -> list[dict[str, Any]]:
    allowed = policy.get("allowed_providers")
    return [
        item
        for item in providers
        if item["status"] == "available" and (allowed is None or item["id"] in allowed)
    ]


def _needs(item: dict[str, Any]) -> str:
    if item["status"] != "available":
        return "coming soon"
    if item["credentials"]:
        return ", ".join(credential["key"] for credential in item["credentials"])
    return "Docker on the runner" if item["id"] == "docker" else "nothing"


def _print_settings(spec: dict[str, Any], settings: dict[str, Any], locked: list[str]) -> None:
    pairs = []
    for field in spec["fields"]:
        if field["key"] not in settings:
            continue
        label = field["label"] + (" (locked)" if field["key"] in locked else "")
        pairs.append((label, _display(field, settings[field["key"]])))
    if pairs:
        details(pairs)
    else:
        typer.echo("  " + muted("Provider defaults"))


def _credential_line(item: dict[str, Any]) -> str:
    if item.get("credential_mode") == "plural":
        return "Plural's account"
    hints = item.get("credential_hints") or {}
    if not hints:
        return "none saved"
    return ", ".join(f"{key} {hint}" for key, hint in sorted(hints.items()))


# Providers


@runtime_app.command("providers")
@handled
def providers_command(as_json: bool = JSON_OPTION) -> None:
    """List the providers a Runtime can use and what each needs."""
    items = _catalog()

    def text() -> None:
        rows(
            (
                (
                    item["id"],
                    item["name"],
                    CATEGORY_LABELS.get(item["category"], item["category"]),
                    _needs(item),
                )
                for item in items
            ),
            ("provider", "name", "runs on", "needs"),
        )
        typer.echo("")
        typer.echo("See every setting with `plural runtime provider <provider>`.")

    emit(items, as_json=as_json, text=text)


@runtime_app.command("provider")
@handled
def provider_command(
    provider: str = typer.Argument(help="Provider id, such as daytona or docker."),
    as_json: bool = JSON_OPTION,
) -> None:
    """Explain one provider: its credentials and every setting."""
    spec = _provider(_catalog(), provider)

    def text() -> None:
        heading(f"{spec['name']}: {spec['tagline']}")
        typer.echo(spec["description"])
        if spec["status"] != "available":
            note(f"{spec['name']} Runtimes are coming soon.")
            return
        if spec["runner"] != "built_in":
            note(
                f"This SDK does not start {spec['name']} sandboxes yet. You can configure "
                "Runtimes now; local runs need a provider plugin that registers "
                f"{spec['id']!r}."
            )
        for line in spec["notes"]:
            note(line)
        if spec["credentials"]:
            typer.echo("")
            heading("Credentials")
            for item in spec["credentials"]:
                typer.echo(f"  {item['key']}  {item['label']}")
                typer.echo(f"    {muted(item['help'])}")
        typer.echo("")
        heading("Settings (--set key=value)")
        for field in spec["fields"]:
            default = (
                f" [default: {field['default']}]" if field["default"] not in (None, "") else ""
            )
            required = " (required)" if field["required"] else ""
            typer.echo(f"  {field['key']}  {field['label']}{required}{default}")
            typer.echo(f"    {muted(field['help'])}")
            if field["options"]:
                values = ", ".join(option["value"] for option in field["options"])
                typer.echo(f"    {muted('One of: ' + values)}")
        links = [url for url in (spec.get("docs_url"), spec.get("credentials_url")) if url]
        if links:
            typer.echo("")
            details(
                (("Docs", spec.get("docs_url") or ""), ("Keys", spec.get("credentials_url") or ""))
            )

    emit(spec, as_json=as_json, text=text)


# Project Runtimes


@runtime_app.command("list")
@handled
def list_command(as_json: bool = JSON_OPTION) -> None:
    """List the current project's Runtimes."""
    client, project = _project_client()
    items = client.runtimes.list()

    def text() -> None:
        if not items:
            typer.echo(
                f"Project {project} has no Runtimes yet. Add one with `plural runtime create`."
            )
            return
        rows(
            (
                (
                    item["slug"],
                    item["name"],
                    item["provider"],
                    item["template"]["slug"] if item.get("template") else "custom",
                    (
                        "plural"
                        if item["credential_source"] == "plural"
                        else "ready"
                        if item["credentials_ready"]
                        else "missing"
                    ),
                    item["environment_count"],
                )
                for item in items
            ),
            ("runtime", "name", "provider", "template", "credentials", "environments"),
        )

    emit(items, as_json=as_json, text=text)


@runtime_app.command("show")
@handled
def show_command(
    runtime: str = typer.Argument(help="Runtime slug or id."),
    as_json: bool = JSON_OPTION,
) -> None:
    """Show one project Runtime and the settings Environments copy from it."""
    client, _ = _project_client()
    item = client.runtimes.get(runtime)

    def text() -> None:
        spec = _provider(client.runtimes.providers(), item["provider"])
        heading(f"{item['name']} ({item['slug']})")
        if item["description"]:
            typer.echo(item["description"])
        template = item.get("template")
        details(
            (
                ("Provider", spec["name"]),
                (
                    "Template",
                    f"{template['name']} ({template['slug']})" if template else "None (custom)",
                ),
                (
                    "Credentials",
                    f"Plural's {spec['name']} account, billed as compute usage"
                    if item["credential_source"] == "plural"
                    else ("ready" if item["credentials_ready"] else "missing")
                    + f" · from the {item['credential_source']}",
                ),
                ("Environments", str(item["environment_count"])),
            )
        )
        typer.echo("")
        heading("Settings")
        _print_settings(spec, item["settings"], item.get("locked_fields") or [])

    emit(item, as_json=as_json, text=text)


@runtime_app.command("create")
@handled
def create_command(
    name: str | None = typer.Argument(None, help="Runtime name, such as 'GPU sandbox'."),
    template: str | None = typer.Option(
        None, "--template", help="Start from this Runtime template (slug or id)."
    ),
    provider: str | None = typer.Option(
        None, "--provider", help="Configure a provider directly instead of a template."
    ),
    settings: list[str] | None = SET_OPTION,
    credential: list[str] | None = CREDENTIAL_OPTION,
    credentials_from_env: bool = FROM_ENV_OPTION,
    plural: bool | None = PLURAL_OPTION,
    description: str = typer.Option("", "--description", help="What this Runtime is for."),
    advanced: bool = typer.Option(False, "--advanced", help="Also prompt for advanced settings."),
    no_input: bool = NO_INPUT_OPTION,
    as_json: bool = JSON_OPTION,
) -> None:
    """Add a Runtime to the current project.

    Run it with no options for a guided setup that explains each setting. In a
    script, pass --template or --provider with --set and --credentials-from-env.
    """
    if template and provider:
        fail("Choose --template or --provider, not both.")
    client, project = _project_client()
    interactive = _interactive(no_input)
    providers = client.runtimes.providers()
    policy = client.runtimes.policy()
    templates = [item for item in client.runtimes.templates() if item["status"] == "active"]
    if interactive and not name:
        name = typer.prompt("Name this Runtime").strip()
    if not name:
        fail("Name the Runtime, for example `plural runtime create 'GPU sandbox'`.")
    chosen_template: dict[str, Any] | None = None
    if not template and not provider:
        choices = [
            (f"template:{item['slug']}", item["name"], f"{item['provider']} template")
            for item in templates
        ]
        if policy["mode"] == "open":
            choices += [
                (f"provider:{item['id']}", item["name"], item["tagline"])
                for item in _available(providers, policy)
            ]
        if not choices:
            fail(
                "Your organization only allows Runtimes from templates, and it has none yet. "
                "Ask an admin to add one."
            )
        if not interactive:
            fail("Pass --template or --provider. List them with `plural runtime template list`.")
        picked = _choose("Start from", choices)
        kind, _, value = picked.partition(":")
        template, provider = (value, None) if kind == "template" else (None, value)
    if template:
        chosen_template = next(
            (item for item in templates if template in {item["slug"], item["id"]}), None
        ) or client.runtimes.template(template)
        provider = chosen_template["provider"]
    assert provider is not None
    spec = _usable(providers, provider)
    chosen = _parse_settings(settings)
    locked = frozenset(chosen_template["locked_fields"]) if chosen_template else frozenset()
    if interactive and not settings:
        base = dict(chosen_template["settings"]) if chosen_template else {}
        if chosen_template and locked:
            typer.echo("")
            typer.echo(muted("Locked by the template: " + ", ".join(sorted(locked))))
        answered = _ask_settings(spec, base, locked=locked, advanced=advanced)
        chosen = {key: value for key, value in answered.items() if base.get(key) != value}
    credentials: dict[str, str] = {}
    mode: str | None = None
    if chosen_template is None:
        credentials = _parse_credentials(spec, credential, from_env=credentials_from_env)
        mode = _credential_mode(spec, plural, credentials, interactive=interactive)
        if interactive and spec["credentials"] and mode != "plural":
            credentials = _ask_credentials(spec, credentials, keeping=False)
    elif credential or credentials_from_env or plural is not None:
        fail("A Runtime from a template uses the template's credentials.")
    payload: dict[str, Any] = {
        "name": name,
        "description": description,
        "settings": chosen,
        "credentials": credentials,
    }
    if mode is not None:
        payload["credential_mode"] = mode
    if chosen_template is not None:
        payload["template_id"] = chosen_template["id"]
    else:
        payload["provider"] = provider
    item = client.runtimes.create(payload)

    def text() -> None:
        origin = f"from template {chosen_template['slug']}" if chosen_template else "custom"
        success(f"Created Runtime {item['slug']} in project {project} ({spec['name']}, {origin}).")
        if item["credential_source"] == "plural":
            note(
                f"Its sandboxes start on Plural's {spec['name']} account and are billed to "
                "your credits as compute usage."
            )
        elif not item["credentials_ready"]:
            note(
                "It has no credentials yet. Add them with `plural runtime edit "
                f"{item['slug']} --credential <KEY>`."
            )
        typer.echo(
            f"Run an Environment on it with `plural runtime use {item['slug']} <environment>`."
        )

    emit(item, as_json=as_json, text=text)


@runtime_app.command("edit")
@handled
def edit_command(
    runtime: str = typer.Argument(help="Runtime slug or id."),
    settings: list[str] | None = SET_OPTION,
    unset: list[str] | None = typer.Option(
        None, "--unset", help="Return a setting to its default."
    ),
    credential: list[str] | None = CREDENTIAL_OPTION,
    credentials_from_env: bool = FROM_ENV_OPTION,
    plural: bool | None = PLURAL_OPTION,
    name: str | None = typer.Option(None, "--name", help="A new name."),
    description: str | None = typer.Option(None, "--description", help="A new description."),
    advanced: bool = typer.Option(False, "--advanced", help="Also prompt for advanced settings."),
    no_input: bool = NO_INPUT_OPTION,
    as_json: bool = JSON_OPTION,
) -> None:
    """Change a project Runtime's settings or credentials.

    Environments keep the settings they copied. Run `plural runtime use` again
    to update them.
    """
    client, _ = _project_client()
    item = client.runtimes.get(runtime)
    spec = _provider(client.runtimes.providers(), item["provider"])
    overrides = dict(item["overrides"])
    for key in unset or []:
        overrides.pop(key, None)
    overrides.update(_parse_settings(settings))
    custom = item.get("template") is None
    changed_anything = any(
        (settings, unset, credential, credentials_from_env, name, description)
    ) or (plural is not None)
    credentials = (
        _parse_credentials(spec, credential, from_env=credentials_from_env) if custom else {}
    )
    if not custom and (credential or credentials_from_env or plural is not None):
        fail("This Runtime uses its template's credentials. Ask an admin to change them.")
    if _interactive(no_input) and not changed_anything:
        locked = frozenset(item.get("locked_fields") or [])
        answered = _ask_settings(spec, dict(item["settings"]), locked=locked, advanced=advanced)
        base = item["template"]["settings"] if not custom else {}
        overrides = {key: value for key, value in answered.items() if base.get(key) != value}
        if custom and spec["credentials"] and typer.confirm("\nChange credentials?", default=False):
            credentials = _ask_credentials(spec, {}, keeping=True)
    payload: dict[str, Any] = {"settings": overrides}
    if credentials:
        payload["credentials"] = credentials
    if plural is not None or credentials:
        mode = _credential_mode(spec, plural, credentials, interactive=False)
        if mode is not None:
            payload["credential_mode"] = mode
    if name is not None:
        payload["name"] = name
    if description is not None:
        payload["description"] = description
    updated = client.runtimes.update(item["slug"], payload)

    def text() -> None:
        success(f"Updated Runtime {updated['slug']}.")
        if updated["environment_count"]:
            typer.echo(
                f"{counted(updated['environment_count'], 'Environment')} "
                f"{'uses' if updated['environment_count'] == 1 else 'use'} it. Copy the change "
                f"into each with `plural runtime use {updated['slug']} <environment>`, then push."
            )

    emit(updated, as_json=as_json, text=text)


@runtime_app.command("delete")
@handled
def delete_command(
    runtime: str = typer.Argument(help="Runtime slug or id."),
    yes: bool = typer.Option(False, "--yes", "-y", help="Do not ask for confirmation."),
) -> None:
    """Delete a project Runtime and its saved credentials."""
    client, project = _project_client()
    item = client.runtimes.get(runtime)
    if not yes:
        usage = (
            f" {counted(item['environment_count'], 'Environment')} "
            f"{'uses' if item['environment_count'] == 1 else 'use'} it and will need another "
            "Runtime."
            if item["environment_count"]
            else ""
        )
        typer.confirm(f"Delete Runtime {item['slug']} from {project}?{usage}", abort=True)
    client.runtimes.delete(item["slug"])
    success(f"Deleted Runtime {item['slug']}.")


@runtime_app.command("use")
@handled
def use_command(
    runtime: str = typer.Argument(help="Runtime slug or id."),
    environments: list[str] | None = typer.Argument(
        None, help="Environments to run on it. Defaults to the only Environment, if there is one."
    ),
    every: bool = typer.Option(False, "--all", help="Every Environment in the project."),
    as_json: bool = JSON_OPTION,
) -> None:
    """Run Environments on a project Runtime by copying its settings into environment.yaml."""
    space = workspace()
    current: Session = signed_in(session())
    client, _ = project_client(space, current)
    item = client.runtimes.get(runtime)
    if item.get("environment_runtime") is None:
        fail(
            f"Runtime {item['slug']}'s settings no longer validate against its template. "
            f"Fix them with `plural runtime edit {item['slug']}`."
        )
    names = space.project.names(ENVIRONMENT)
    targets = names if every else list(environments or [])
    if not targets:
        if len(names) != 1:
            listed = ", ".join(names) or "none"
            fail(f"Name the Environments to update, or pass --all. This project has: {listed}.")
        targets = names
    changed = [
        name for name in targets if use_runtime(space.project, name, item["environment_runtime"])
    ]

    def text() -> None:
        if not changed:
            typer.echo(f"Already up to date with Runtime {item['slug']}.")
            return
        for name in changed:
            success(f"environments/{name}/environment.yaml now runs on {item['slug']}.")
        typer.echo("Push to save: " + " ".join(f"`plural env push {name}`" for name in changed))

    emit({"runtime": item["slug"], "updated": changed}, as_json=as_json, text=text)


# Templates


@template_app.command("list")
@handled
def template_list(as_json: bool = JSON_OPTION) -> None:
    """List the account's Runtime templates."""
    items = _account_client().runtimes.templates()

    def text() -> None:
        if not items:
            typer.echo(
                "No Runtime templates yet. Admins add them with `plural runtime template create`."
            )
            return
        rows(
            (
                (
                    item["slug"],
                    item["name"],
                    item["provider"],
                    item["status"],
                    ", ".join(item["locked_fields"]) or "—",
                    item["project_runtime_count"],
                )
                for item in items
            ),
            ("template", "name", "provider", "status", "locked", "runtimes"),
        )

    emit(items, as_json=as_json, text=text)


@template_app.command("show")
@handled
def template_show(
    template: str = typer.Argument(help="Template slug or id."),
    as_json: bool = JSON_OPTION,
) -> None:
    """Show one Runtime template."""
    client = _account_client()
    item = client.runtimes.template(template)

    def text() -> None:
        spec = _provider(client.runtimes.providers(), item["provider"])
        heading(f"{item['name']} ({item['slug']})")
        if item["description"]:
            typer.echo(item["description"])
        details(
            (
                ("Provider", spec["name"]),
                ("Status", item["status"]),
                ("Credentials", _credential_line(item)),
                (
                    "Local runs",
                    "may use these credentials"
                    if item["share_credentials"]
                    else "bring their own credentials",
                ),
                ("Project Runtimes", str(item["project_runtime_count"])),
            )
        )
        typer.echo("")
        heading("Settings")
        _print_settings(spec, item["settings"], item["locked_fields"])

    emit(item, as_json=as_json, text=text)


@template_app.command("create")
@handled
def template_create(
    name: str | None = typer.Argument(None, help="Template name, such as 'Daytona US'."),
    provider: str | None = typer.Option(None, "--provider", help="Provider id."),
    settings: list[str] | None = SET_OPTION,
    credential: list[str] | None = CREDENTIAL_OPTION,
    credentials_from_env: bool = FROM_ENV_OPTION,
    lock: list[str] | None = typer.Option(
        None, "--lock", help="A setting project Runtimes may not change. Repeat for more."
    ),
    share_credentials: bool = typer.Option(
        False,
        "--share-credentials/--no-share-credentials",
        help="Let members' local runs use this template's credentials.",
    ),
    plural: bool | None = PLURAL_OPTION,
    description: str = typer.Option("", "--description", help="What this template is for."),
    advanced: bool = typer.Option(False, "--advanced", help="Also prompt for advanced settings."),
    no_input: bool = NO_INPUT_OPTION,
    as_json: bool = JSON_OPTION,
) -> None:
    """Add a Runtime template to the account. Organization owners and admins only."""
    client = _account_client()
    interactive = _interactive(no_input)
    providers = client.runtimes.providers()
    policy = client.runtimes.policy()
    if not policy["can_manage"]:
        fail("Only organization owners and admins can manage Runtime templates.")
    if interactive and not name:
        name = typer.prompt("Name this template").strip()
    if not name:
        fail("Name the template, for example `plural runtime template create 'Daytona US'`.")
    if not provider:
        if not interactive:
            fail("Pass --provider. List providers with `plural runtime providers`.")
        provider = _choose(
            "Provider",
            [(item["id"], item["name"], item["tagline"]) for item in _available(providers, policy)],
        )
    spec = _usable(providers, provider)
    chosen = _parse_settings(settings)
    credentials = _parse_credentials(spec, credential, from_env=credentials_from_env)
    locked = list(lock or [])
    if interactive and not settings:
        chosen = _ask_settings(spec, {}, advanced=advanced)
    mode = _credential_mode(spec, plural, credentials, interactive=interactive)
    if interactive and spec["credentials"] and mode != "plural":
        credentials = _ask_credentials(spec, credentials, keeping=False)
    if interactive and not lock and spec["fields"]:
        typer.echo("")
        typer.echo(typer.style("Lock settings", bold=True))
        typer.echo(
            "  "
            + muted(
                "Locked settings cannot be changed by project Runtimes made from this template."
            )
        )
        answer = typer.prompt(
            "  Settings to lock, comma separated (e.g. network,allowed_hosts)",
            default="",
            show_default=False,
        )
        locked = [item.strip() for item in answer.split(",") if item.strip()]
    if interactive and spec["credentials"] and mode != "plural" and not share_credentials:
        share_credentials = typer.confirm(
            "\nLet members' local `plural run` use these credentials?", default=False
        )
    payload: dict[str, Any] = {
        "name": name,
        "description": description,
        "provider": provider,
        "settings": chosen,
        "credentials": credentials,
        "locked_fields": locked,
        "share_credentials": share_credentials,
    }
    if mode is not None:
        payload["credential_mode"] = mode
    item = client.runtimes.create_template(payload)

    def text() -> None:
        success(f"Created Runtime template {item['slug']} ({spec['name']}).")
        typer.echo(
            f"Members can now run `plural runtime create --template {item['slug']}` in a project."
        )

    emit(item, as_json=as_json, text=text)


@template_app.command("edit")
@handled
def template_edit(
    template: str = typer.Argument(help="Template slug or id."),
    settings: list[str] | None = SET_OPTION,
    unset: list[str] | None = typer.Option(
        None, "--unset", help="Return a setting to its default."
    ),
    credential: list[str] | None = CREDENTIAL_OPTION,
    credentials_from_env: bool = FROM_ENV_OPTION,
    lock: list[str] | None = typer.Option(None, "--lock", help="Replace the locked settings."),
    share_credentials: bool | None = typer.Option(
        None,
        "--share-credentials/--no-share-credentials",
        help="Whether members' local runs may use this template's credentials.",
    ),
    plural: bool | None = PLURAL_OPTION,
    name: str | None = typer.Option(None, "--name", help="A new name."),
    description: str | None = typer.Option(None, "--description", help="A new description."),
    as_json: bool = JSON_OPTION,
) -> None:
    """Change a Runtime template. Project Runtimes made from it follow the change."""
    client = _account_client()
    item = client.runtimes.template(template)
    spec = _provider(client.runtimes.providers(), item["provider"])
    values = dict(item["settings"])
    for key in unset or []:
        values.pop(key, None)
    values.update(_parse_settings(settings))
    payload: dict[str, Any] = {"settings": values}
    credentials = _parse_credentials(spec, credential, from_env=credentials_from_env)
    if credentials:
        payload["credentials"] = credentials
    if plural is not None or credentials:
        mode = _credential_mode(spec, plural, credentials, interactive=False)
        if mode is not None:
            payload["credential_mode"] = mode
    if lock is not None:
        payload["locked_fields"] = lock
    if share_credentials is not None:
        payload["share_credentials"] = share_credentials
    if name is not None:
        payload["name"] = name
    if description is not None:
        payload["description"] = description
    updated = client.runtimes.update_template(item["slug"], payload)
    emit(
        updated,
        as_json=as_json,
        text=lambda: success(f"Updated Runtime template {updated['slug']}."),
    )


def _set_template_status(template: str, status: str, as_json: bool) -> None:
    client = _account_client()
    updated = client.runtimes.update_template(template, {"status": status})
    message = (
        f"Disabled Runtime template {updated['slug']}. New project Runtimes cannot use it, "
        "and Jobs on Runtimes made from it are refused."
        if status == "disabled"
        else f"Enabled Runtime template {updated['slug']}."
    )
    emit(updated, as_json=as_json, text=lambda: success(message))


@template_app.command("disable")
@handled
def template_disable(
    template: str = typer.Argument(help="Template slug or id."), as_json: bool = JSON_OPTION
) -> None:
    """Stop a template from being used, without deleting it."""
    _set_template_status(template, "disabled", as_json)


@template_app.command("enable")
@handled
def template_enable(
    template: str = typer.Argument(help="Template slug or id."), as_json: bool = JSON_OPTION
) -> None:
    """Allow a disabled template to be used again."""
    _set_template_status(template, "active", as_json)


@template_app.command("delete")
@handled
def template_delete(
    template: str = typer.Argument(help="Template slug or id."),
    yes: bool = typer.Option(False, "--yes", "-y", help="Do not ask for confirmation."),
) -> None:
    """Delete a template and its credentials. Refused while project Runtimes use it."""
    client = _account_client()
    item = client.runtimes.template(template)
    if not yes:
        typer.confirm(f"Delete Runtime template {item['slug']} and its credentials?", abort=True)
    client.runtimes.delete_template(item["slug"])
    success(f"Deleted Runtime template {item['slug']}.")


# Policy


def _print_policy(policy: dict[str, Any]) -> None:
    allowed = policy.get("allowed_providers")
    details(
        (
            (
                "Members may create",
                "any Runtime" if policy["mode"] == "open" else "only Runtimes from templates",
            ),
            ("Allowed providers", "all" if allowed is None else ", ".join(allowed) or "none"),
        )
    )
    if policy["account_type"] == "user":
        typer.echo(muted("Personal accounts are always open; policy applies to organizations."))


@policy_app.callback()
@handled
def policy_show(ctx: typer.Context, as_json: bool = JSON_OPTION) -> None:
    """Show the account's Runtime policy."""
    if ctx.invoked_subcommand is not None:
        return
    policy = _account_client().runtimes.policy()
    emit(policy, as_json=as_json, text=lambda: _print_policy(policy))


@policy_app.command("set")
@handled
def policy_set(
    mode: str = typer.Option(
        ...,
        "--mode",
        help="open lets members configure any allowed provider; templates-only "
        "limits them to the account's templates.",
    ),
    allow: list[str] | None = typer.Option(
        None, "--allow", help="A provider members may use. Repeat for more. Omit for all."
    ),
    as_json: bool = JSON_OPTION,
) -> None:
    """Set the organization's Runtime policy. Owners and admins only."""
    normalized = mode.replace("-", "_")
    if normalized not in {"open", "templates_only"}:
        fail("--mode must be open or templates-only.")
    policy = _account_client().runtimes.set_policy(
        mode=normalized, allowed_providers=list(allow) if allow else None
    )

    def text() -> None:
        success("Updated the Runtime policy.")
        _print_policy(policy)

    emit(policy, as_json=as_json, text=text)


# Conformance and hygiene

DOCTOR_PROVIDERS = ("daytona", "docker", "local")


def _local_provider(name: str) -> Any:
    from plural.sandbox import default_registry

    try:
        return default_registry.get(name)
    except KeyError:
        fail(f"Unknown provider {name!r}.", [f"Known: {', '.join(DOCTOR_PROVIDERS)}"])


def _relayed_daytona(ref: str) -> Any:
    """Daytona through Plural's relay, for project Runtime ``ref``."""
    from plural.sandbox.daytona import DaytonaProvider
    from plural.sandbox.hosted_daytona import HostedDaytonaAdapter

    client, _ = _project_client()
    return DaytonaProvider(adapter=HostedDaytonaAdapter(client, runtime=ref))


def _expected_isolation(name: str, report: Any) -> tuple[str, str]:
    """The isolation a Trial on this provider gets with its network enforced, and why not higher."""
    from plural.trust import TrustFacts, trust_labels

    failures = tuple(item.id for item in report.checks if not item.passed) if report else ()
    labels = trust_labels(
        TrustFacts(
            provider=name,
            app_isolation="none" if name == "local" else "os_user",
            network="allowlist",
            conformance="missing" if report is None else "passed" if report.passed else "failed",
            conformance_failures=failures,
        )
    )
    return labels.isolation, "; ".join(labels.reasons["isolation"])


@runtime_app.command("doctor")
@handled
def doctor_command(
    provider: list[str] | None = typer.Option(
        None, "--provider", help="Check only this provider. Repeat for more."
    ),
    conformance: bool = typer.Option(
        False,
        "--conformance",
        help="Run the conformance suite: real probes in real sandboxes. Takes a minute or two "
        "per provider and creates a few short-lived sandboxes.",
    ),
    image: str | None = typer.Option(
        None, "--image", help="Image the conformance sandboxes start from."
    ),
    allowed_host: str = typer.Option(
        "pypi.org", "--allowed-host", help="A public host the allowlist check may reach."
    ),
    runtime: str | None = typer.Option(
        None,
        "--runtime",
        help="Check this project's Daytona Runtime on Plural's account, through Plural.",
    ),
    as_json: bool = JSON_OPTION,
) -> None:
    """Check each sandbox provider, and the isolation its Trials get.

    With --conformance, run the suite and cache the report; the engine reads it
    to label each Trial's isolation. With --runtime, check the project Runtime whose
    sandboxes Plural starts on its own Daytona account: its report is its own.
    """
    import asyncio

    from plural.sandbox.conformance import (
        load_report,
        report_json,
        run_conformance,
        save_report,
    )

    names = list(provider or DOCTOR_PROVIDERS)
    if runtime is not None:
        if provider and provider != ["daytona"]:
            fail("--runtime checks a Daytona Runtime.", ["Leave out --provider."])
        names = ["daytona"]
    items: list[dict[str, Any]] = []
    for name in names:
        selected = _relayed_daytona(runtime) if runtime is not None else _local_provider(name)
        doctor = asyncio.run(selected.doctor())
        version = asyncio.run(selected.version()) if doctor.available else None
        report = load_report(name, version) if version else None
        if conformance and doctor.healthy and name != "local":
            if not as_json:
                typer.echo(f"Running conformance {name} ({version})…")
            report = asyncio.run(
                run_conformance(
                    selected,
                    image=image,
                    allowed_host=allowed_host,
                    progress=None
                    if as_json
                    else lambda item: typer.echo(
                        f"  {'✓' if item.passed else '✗'} {item.id} {muted(item.detail)}"
                    ),
                )
            )
            save_report(report)
            _share_report(report)
        isolation, reason = _expected_isolation(name, report)
        items.append(
            {
                "provider": name,
                "runtime": runtime,
                "available": doctor.available,
                "healthy": doctor.healthy,
                "reason": doctor.reason,
                "version": version,
                "conformance": report_json(report) if report is not None else None,
                "isolation": isolation,
                "isolation_reason": reason,
            }
        )

    def text() -> None:
        for item in items:
            report = item["conformance"]
            if not item["healthy"]:
                status = muted(f"unavailable: {item['reason'] or 'not configured'}")
            elif item["provider"] == "local":
                status = "not a sandbox"
            elif report is None:
                status = "conformance not run"
            else:
                mark = "✓" if report["passed"] else "✗"
                status = f"conformance {report['conformance_version']}  {mark} {report['summary']}"
            label = item["runtime"] or item["provider"]
            typer.echo(f"Runtime  {label:<8} {status:<40} isolation: {item['isolation']}")
            if item["isolation_reason"]:
                typer.echo(f"           {muted(item['isolation_reason'])}")
        unrun = [
            item["provider"]
            for item in items
            if item["healthy"] and item["conformance"] is None and item["provider"] != "local"
        ]
        if unrun:
            typer.echo(f"Next: plural runtime doctor --conformance --provider {unrun[0]}")
        elif not any(item["isolation"] == "sandbox" for item in items):
            typer.echo(
                "Next: use Daytona for scores you'll report:  plural runtime doctor "
                "--conformance --provider daytona"
            )

    emit(items, as_json=as_json, text=text)


def _share_report(report: ConformanceReport) -> None:
    """Send a conformance report to the account, when signed in. Never fails the command.

    The backend validates the report as a ``ConformanceReport``, which forbids
    extra fields, so it gets the report's own fields and not ``report_json``'s summary.
    """
    try:
        current = session()
        if current.token is None:
            return
        payload = json.loads(report.model_dump_json())
        current.client(project=False).runtimes.record_conformance(payload)
    except Exception:  # noqa: BLE001 - sharing is a convenience; the cache is what counts
        return


@runtime_app.command("sweep")
@handled
def sweep_command(
    provider: str = typer.Option("daytona", "--provider", help="Provider to sweep."),
    yes: bool = typer.Option(False, "--yes", help="Delete without asking."),
    as_json: bool = JSON_OPTION,
) -> None:
    """Delete your sandboxes that no running Job is using.

    Every sandbox a Trial creates is labeled with your owner name. A sandbox
    whose Job is no longer running here is an orphan, left by a process that
    died before it could clean up.
    """
    import asyncio
    from pathlib import Path

    from plural.sandbox.sweep import live_jobs, owner_label, sweep

    selected = _local_provider(provider)
    owner = owner_label()
    space = _workspace_or_none()
    roots = [space.project.jobs_dir] if space is not None else []
    roots.append(Path(".plural/jobs"))
    live = live_jobs(roots)
    found = asyncio.run(sweep(selected, owner=owner, live=live))
    delete = bool(found.orphans) and (
        yes or (not as_json and sys.stdin.isatty() and _confirm_sweep(found.orphans, provider))
    )
    if delete:
        found = asyncio.run(sweep(selected, owner=owner, live=live, delete=True))

    def text() -> None:
        if not found.orphans:
            success(f"No orphaned {provider} sandboxes for {owner}.")
            return
        if not found.deleted:
            typer.echo(f"{counted(len(found.orphans), 'orphaned sandbox')} left as they are.")
            typer.echo(f"Next: plural runtime sweep --provider {provider} --yes")
            return
        success(f"Deleted {counted(len(found.deleted), 'orphaned sandbox')}.")
        for sandbox_id, reason in found.failed.items():
            note(f"Could not delete {sandbox_id}: {reason}")

    emit(found.model_dump(mode="json"), as_json=as_json, text=text)


def _confirm_sweep(orphans: Any, provider: str) -> bool:
    for item in orphans:
        job = item.labels.get("plural.job", "?")
        typer.echo(f"  {item.sandbox_id}  job {job}  {muted(item.state)}")
    return typer.confirm(f"Delete {counted(len(orphans), 'orphaned sandbox')} on {provider}?")


__all__ = ["runtime_app"]
