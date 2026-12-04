"""Your saved values for the credentials Agents carry, supplied to a run.

An App names the credentials it needs, such as ``SALESFORCE_TOKEN``. An Agent
lists the ones it carries, with their scopes, in its ``agent.yaml``. The values
are yours: you save each one once, encrypted in your Plural account, and every
Agent you run that carries that name acts with it. A coworker running the same
Agent supplies their own. `plural secret set NAME --for agent` saves one, and
`plural run` passes each value only to the App host, never to the Harness or the
model.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime

import httpx
import typer

from plural.cli.common import session, signed_in
from plural.credentials import CredentialValue
from plural.errors import PluralError
from plural.hosted import Client
from plural.jobs import JobSpec
from plural.project import ProjectError


def _client() -> Client:
    return signed_in(session()).client(project=False)


def stored_credentials(
    spec: JobSpec, hosted_agent: str | None, *, err: bool
) -> dict[str, dict[str, CredentialValue]]:
    """Your saved values for the credentials the run's Agents carry.

    When you are not signed in, or with a key that may not read your
    credentials (such as one made for CI), the run uses what you exported, and
    its preflight names anything still missing.

    Returns:
        Agent name to credential name to value.
    """
    del hosted_agent
    wanted = {
        binding.name: sorted(binding.agent.credentials)
        for binding in spec.agents
        if binding.agent.credentials
    }
    if not wanted:
        return {}
    names = sorted({name for group in wanted.values() for name in group})
    try:
        grant = _resolve(_client(), names)
    except (PluralError, ProjectError, OSError, httpx.HTTPError) as exc:
        typer.echo(f"! Credentials: {exc} Using credentials from your environment.", err=True)
        return {}
    if grant:
        typer.echo(f"Using your saved credentials: {', '.join(sorted(grant))}.", err=err)
    return {
        agent: {name: grant[name] for name in group if name in grant}
        for agent, group in wanted.items()
    }


def account_credential_source() -> Callable[[str], str | None]:
    """Look up one of your saved credentials, once per name.

    Planning a run loads its Apps, and a server that needs your token to list
    its tools gets it here. When you are not signed in, or the key may not
    read your credentials, the lookup finds nothing and the App names what is
    missing.
    """
    found: dict[str, str | None] = {}

    def lookup(name: str) -> str | None:
        if name not in found:
            found[name] = None
            try:
                grant = _resolve(_client(), [name])
            except (PluralError, ProjectError, OSError, httpx.HTTPError):
                return None
            if name in grant:
                found[name] = grant[name].value
        return found[name]

    return lookup


def _resolve(client: Client, names: list[str]) -> dict[str, CredentialValue]:
    found = client.credentials.resolve(names).get("credentials") or {}
    out: dict[str, CredentialValue] = {}
    for name, item in found.items():
        if not isinstance(item, dict) or not item.get("value"):
            continue
        updated = item.get("updated_at")
        out[str(name)] = CredentialValue(
            str(item["value"]),
            source="hosted",
            set_at=datetime.fromisoformat(updated) if isinstance(updated, str) else None,
        )
    return out


__all__ = ["account_credential_source", "stored_credentials"]
