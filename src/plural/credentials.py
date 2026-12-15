"""Agent credentials: what an Environment's Apps need, supplied by the running Agent.

An App lists the credentials it needs, such as ``SALESFORCE_TOKEN``. An Agent
lists the credentials it carries and the scopes each one grants. When a Trial
starts, every credential the Apps need must be one the Agent declares and has a
value for. The value goes to the App host only, never to the Harness or the
model, and the Trial records which Agent supplied which credential, from where,
and a fingerprint of the value, so a run can be audited without storing it.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from plural.agents.models import AgentDefinition
from plural.common import FrozenModel
from plural.environments.definition import EnvironmentDefinition

CredentialSource = Literal["hosted", "provided", "environment"]


@dataclass(frozen=True)
class CredentialValue:
    """One credential value and where it came from. Never serialized."""

    value: str
    source: CredentialSource = "provided"
    set_at: datetime | None = None

    def __repr__(self) -> str:
        return f"CredentialValue(source={self.source!r}, value=***)"


class CredentialUse(FrozenModel):
    """The audit record of one credential one Trial used. Never the value.

    ``fingerprint`` is a short hash of the value, enough to tell two tokens
    apart and to match a token you hold, not to recover it.
    """

    app: str
    name: str
    agent: str
    agent_revision: str
    scopes: tuple[str, ...] = ()
    source: CredentialSource
    fingerprint: str
    set_at: datetime | None = None


class CredentialError(ValueError):
    """A credential the Apps need is not declared by the Agent or has no value."""


def fingerprint(value: str) -> str:
    """A short, non-reversible identifier of a credential value.

    Returns:
        ``sha256:`` and the first 12 hex characters of the value's digest.
    """
    return "sha256:" + hashlib.sha256(value.encode()).hexdigest()[:12]


def needed(environment: EnvironmentDefinition) -> dict[str, list[str]]:
    """Each credential the Environment's Apps need, and the Apps that need it.

    Returns:
        Credential name to App names, for required credentials.
    """
    out: dict[str, list[str]] = {}
    for app in environment.apps:
        for item in app.credentials:
            if item.required:
                out.setdefault(item.name, []).append(app.name)
    return out


def resolve(
    environment: EnvironmentDefinition,
    agent: AgentDefinition,
    supplied: Mapping[str, CredentialValue | str],
    environ: Mapping[str, str],
) -> tuple[dict[str, str], tuple[CredentialUse, ...]]:
    """The credential values for one Trial, and what to record about them.

    A value comes from ``supplied`` (the running user's saved credentials, or
    ones passed to the Job) first, then from an exported variable of the same name.

    Returns:
        Name to value for the App host, and one audit record per App and name.

    Raises:
        CredentialError: The Agent does not declare a credential the Apps
            need, or has no value for one.
    """
    wanted = needed(environment)
    optional = {
        item.name
        for app in environment.apps
        for item in app.credentials
        if not item.required and item.name in agent.credentials
    }
    undeclared = sorted(name for name in wanted if name not in agent.credentials)
    if undeclared:
        lines = [f"  {name}, for App {', '.join(wanted[name])}" for name in undeclared]
        raise CredentialError(
            f"Environment {environment.name!r} needs credentials that Agent "
            f"{agent.name!r} does not carry:\n"
            + "\n".join(lines)
            + "\nA credential belongs to the Agent that acts with it. List it under "
            "credentials: in that Agent's agent.yaml, with the scopes it grants, and run "
            "with --agent."
        )
    unscoped = [
        f"  {item.name} for App {app.name!r}: {', '.join(lacking)}"
        for app in environment.apps
        for item in app.credentials
        if item.name in agent.credentials
        and (lacking := sorted(set(item.scopes) - set(agent.credentials[item.name].scopes)))
    ]
    if unscoped:
        raise CredentialError(
            f"Agent {agent.name!r} does not grant the scopes Environment "
            f"{environment.name!r} needs:\n"
            + "\n".join(unscoped)
            + "\nAdd them to the credential's scopes in that Agent's agent.yaml, if the "
            "credential really grants them."
        )
    values: dict[str, CredentialValue] = {}
    missing: list[str] = []
    for name in sorted({*wanted, *optional}):
        found = supplied.get(name)
        if isinstance(found, str):
            found = CredentialValue(found) if found else None
        if found is None and environ.get(name):
            found = CredentialValue(environ[name], source="environment")
        if found is not None:
            values[name] = found
        elif name in wanted:
            missing.append(name)
    if missing:
        raise CredentialError(
            f"Agent {agent.name!r} declares {', '.join(missing)} but has no value for "
            + ("it" if len(missing) == 1 else "them")
            + ". Save your value of each with `plural secret set NAME --for agent`, or "
            "export it for a local run."
        )
    uses = tuple(
        CredentialUse(
            app=app.name,
            name=item.name,
            agent=agent.name,
            agent_revision=agent.revision,
            scopes=agent.credentials[item.name].scopes,
            source=values[item.name].source,
            fingerprint=fingerprint(values[item.name].value),
            set_at=values[item.name].set_at,
        )
        for app in environment.apps
        for item in app.credentials
        if item.name in values
    )
    return {name: item.value for name, item in values.items()}, uses


_BINDING = re.compile(
    r"^(?P<agent>[^:=\s]+):(?P<name>[A-Z_][A-Z0-9_]*)=(?P<hosted>[A-Z_][A-Z0-9_]*)$"
)


@dataclass(frozen=True)
class CredentialBinding:
    """One roster Agent's credential, bound to a hosted credential by name. Never a value."""

    agent: str
    name: str
    hosted: str

    @classmethod
    def parse(cls, text: str) -> CredentialBinding:
        """Read ``AGENT:NAME=HOSTED_NAME``, such as ``claude-native:ALPACA_KEY=ALPACA_ARENA_01``.

        Returns:
            The binding.

        Raises:
            CredentialError: When ``text`` is not that shape.
        """
        match = _BINDING.match(text.strip())
        if match is None:
            raise CredentialError(
                f"--credential {text!r} must be AGENT:NAME=HOSTED_NAME, such as "
                "claude-native:ALPACA_KEY=ALPACA_ARENA_01. It names a credential saved with "
                "`plural secret set NAME --for agent`; never pass its value."
            )
        return cls(match["agent"], match["name"], match["hosted"])


def live_required(
    environments: Iterable[EnvironmentDefinition], also: Iterable[str] = ()
) -> list[str]:
    """Every credential a live run needs bound for each roster Agent.

    That is each credential an App needs, and each name in the Benchmark's
    ``live.credentials``, which may make an optional one required.

    Returns:
        The names, sorted.
    """
    names = set(also)
    for environment in environments:
        names.update(needed(environment))
    return sorted(names)


def unbound(
    roster: Iterable[str], required: Iterable[str], bindings: Iterable[CredentialBinding]
) -> dict[str, list[str]]:
    """Each roster Agent's required credentials that no binding covers.

    Returns:
        Agent name to missing names; empty when every one is bound.
    """
    bound = {(item.agent, item.name) for item in bindings}
    wanted = sorted(set(required))
    missing: dict[str, list[str]] = {}
    for agent in roster:
        lacking = [name for name in wanted if (agent, name) not in bound]
        if lacking:
            missing[agent] = lacking
    return missing


def describe_unbound(missing: Mapping[str, Sequence[str]]) -> str:
    """A plain message naming every credential still to bind.

    Returns:
        One line per Agent and a hint, or ``""`` when nothing is missing.
    """
    if not missing:
        return ""
    lines = [f"  {agent}: {', '.join(names)}" for agent, names in missing.items()]
    example = next(iter(missing.items()))
    return (
        "The live run cannot start until every credential is bound for every roster Agent. "
        "Unbound:\n"
        + "\n".join(lines)
        + f"\nBind each with --credential {example[0]}:{example[1][0]}=HOSTED_NAME, naming a "
        "credential saved with `plural secret set NAME --for agent`."
    )


__all__ = [
    "CredentialBinding",
    "CredentialError",
    "CredentialSource",
    "CredentialUse",
    "CredentialValue",
    "describe_unbound",
    "fingerprint",
    "live_required",
    "needed",
    "resolve",
    "unbound",
]
