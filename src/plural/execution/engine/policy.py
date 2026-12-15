"""What a TrialExecution may use: its environment, secrets, credentials and limits."""

from __future__ import annotations

import asyncio
import math
import secrets as token_source
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from plural.agents import AgentBinding
from plural.auth import AuthHTTPError
from plural.budget import (
    BUDGET_LIMIT_VARIABLE,
    BUDGET_PRICES_VARIABLE,
    BUDGET_SPENT_VARIABLE,
)
from plural.common import ErrorCode, HarnessPackage
from plural.config import resolve_gateway_url
from plural.credentials import CredentialValue
from plural.credentials import resolve as resolve_credentials

# Read on the package, so that replacing it there takes effect here.
from plural.execution import engine
from plural.execution.apps import (
    app_secret_values,
    verifier_sources,
)
from plural.execution.engine.errors import ExecutionFailure
from plural.execution.engine.plan import _Attempt, sandbox_lifetime
from plural.execution.inputs import runtime_values
from plural.external.protocol import signing_key
from plural.jobs import (
    IntegrityFinding,
    TrialSpec,
)
from plural.local_models import (
    LocalModelError,
    LocalModelIdentity,
    inspect_local_model,
)
from plural.sandbox import (
    NetworkMode,
    SandboxCapability,
    SandboxProvider,
    SandboxRequirements,
)
from plural.sandbox.sweep import trial_labels
from plural.sim import GATEWAY_VARIABLE as PERSONA_GATEWAY_VARIABLE
from plural.sim import KEY_VARIABLE as PERSONA_KEY_VARIABLE
from plural.tasks import TaskDefinition

if TYPE_CHECKING:
    from plural.execution.engine.job import JobRunner
    from plural.execution.engine.trial import TrialRunner


def _harness_environment(
    agent: AgentBinding,
    package: HarnessPackage,
    environ: Mapping[str, str],
) -> tuple[dict[str, str], dict[str, str]]:
    orchestrated = {
        name
        for name in (
            "PLURAL_API_KEY",
            "PLURAL_GATEWAY_URL",
            "PLURAL_PROJECT_ID",
            "PLURAL_ALLOW_NO_AUTH",
        )
        if environ.get(name)
    }
    names = {*agent.secrets, *orchestrated}
    undeclared = sorted(set(agent.secrets) - set(package.definition.secret_names))
    if undeclared:
        raise ExecutionFailure(
            ErrorCode.CONFIGURATION,
            f"Agent {agent.name!r} grants secrets not declared by Harness "
            f"{package.definition.name!r}: {undeclared!r}.\n"
            "List extra app secrets on the Harness, or omit them from Agent.secrets.\n"
            "Model authentication is supplied by Job(client=...) or Job(api_key=...), "
            "not Agent.secrets.",
        )
    missing = [name for name in agent.secrets if not environ.get(name)]
    if missing:
        listed = ", ".join(missing)
        raise ExecutionFailure(
            ErrorCode.AUTHENTICATION,
            f"Agent {agent.name!r} is missing keys in the environment: {listed}.\n"
            "Set those names before the run. This error names the keys and does not "
            "include their values.",
        )
    secrets = {name: environ[name] for name in names if environ.get(name)}
    configured = {
        name: environ[name]
        for name in package.definition.environment_names
        if environ.get(name) is not None
    }
    # A live run's daily budget, which the native loop counts against.
    for name in (BUDGET_LIMIT_VARIABLE, BUDGET_SPENT_VARIABLE, BUDGET_PRICES_VARIABLE):
        if environ.get(name):
            configured[name] = environ[name]
    if agent.agent.endpoint is not None:
        if agent.harness is not None and agent.harness_package is None:
            raise ExecutionFailure(
                ErrorCode.CONFIGURATION,
                f"Agent {agent.name!r} calls its own endpoint, which built-in Harness "
                f"{package.definition.name!r} cannot use.",
            )
        configured["PLURAL_AGENT_ENDPOINT"] = agent.agent.endpoint
        key_name = agent.agent.endpoint_key
        if key_name is not None:
            if not environ.get(key_name):
                raise ExecutionFailure(
                    ErrorCode.AUTHENTICATION,
                    f"Agent {agent.name!r} needs {key_name} for its endpoint. Set it before "
                    "the run. This error names the key and does not include its value.",
                )
            secrets["PLURAL_AGENT_ENDPOINT_KEY"] = environ[key_name]
    return {**configured, **secrets}, secrets


def default_allowlist(environ: Mapping[str, str], declared: Sequence[str]) -> tuple[str, ...]:
    """The hosts a recorded run may reach when its Environment leaves ``network`` unset.

    The gateway's host, so the Agent can call models, the Python package
    index, so setup can install Plural in an image without it, and the hosts
    the Environment declares in ``allowed_hosts``.

    Returns:
        Host names, without duplicates.
    """
    hosts = []
    for name in ("PLURAL_GATEWAY_URL", "PLURAL_BASE_URL"):
        value = environ.get(name)
        if value:
            host = urlsplit(value).hostname
            if host:
                hosts.append(host)
    if not hosts:
        host = urlsplit(resolve_gateway_url(None, environ)).hostname
        if host:
            hosts.append(host)
    return tuple(dict.fromkeys((*hosts, *PACKAGE_INDEX_HOSTS, *declared)))


GATEWAY_KEY_MAX_SECONDS = 7 * 86_400
"""Longest a Trial's gateway key lives; the backend refuses a longer one."""
EXTERNAL_KEY_MAX_SECONDS = 48 * 3_600
"""Longest an External Agent's gateway key lives: the cap on a detached run's key."""
PACKAGE_INDEX_HOSTS = ("pypi.org", "files.pythonhosted.org")


async def _check_model_identity(self: TrialRunner, agent: AgentBinding) -> None:
    """Refuse to start when the endpoint now serves another model than the Job accepted.

    Answers are evidence, never grounds to fail: a model whose answers to
    the fixed prompts changed is recorded as an ``model_answers_changed``
    integrity finding on the Trial, and the Trial runs.

    Raises:
        ExecutionFailure: When what the server reports about the model
            changed, or the server cannot be reached.
    """
    accepted = self.model_identity
    if accepted is None or (accepted.method == "behavior" and accepted.behavior is None):
        return
    key_name = agent.agent.endpoint_key
    # Hosted answers vary by request, so only a local server's are worth re-asking.
    answers = accepted.behavior is not None and (
        accepted.method == "behavior" or engine.on_this_machine(accepted.endpoint)
    )
    try:
        current = await asyncio.to_thread(
            inspect_local_model,
            accepted.endpoint,
            accepted.requested,
            api_key=self.environ.get(key_name) if key_name else None,
            probe=accepted.method in {"reported", "behavior"} or answers,
            answers=answers,
        )
    except LocalModelError as exc:
        raise ExecutionFailure(ErrorCode.PROVIDER_UNAVAILABLE, str(exc)) from None
    if answers and current.behavior != accepted.behavior:
        self.identity_findings.append(
            IntegrityFinding(
                code="model_answers_changed",
                message=(
                    f"The model at {accepted.endpoint} answered the fixed identity prompts "
                    "differently than when the Job started. It reports the same model, so "
                    "the Trial ran; check the server if you did not expect a change."
                ),
                severity="warning",
                source="detector",
            )
        )
    if accepted.method == "behavior":
        return
    if current.fingerprint != accepted.fingerprint:
        raise ExecutionFailure(
            ErrorCode.CONFIGURATION,
            f"The model at {accepted.endpoint} changed after the Job started. It was "
            f"{accepted.weights or accepted.requested} ({accepted.fingerprint}) and is now "
            f"{current.weights or current.requested} ({current.fingerprint}), so this "
            "Trial did not run.",
        )


async def _execution_requirements(
    self: TrialRunner,
    provider: SandboxProvider,
    task: TaskDefinition,
    requirements: SandboxRequirements,
    execution_id: int,
) -> SandboxRequirements:
    """Stamp what the Runtime does not say: labels, a lifetime, isolation, and network.

    A recorded run on a provider that enforces an allowlist, in an
    Environment that leaves ``network`` unset, gets an allowlist with the
    gateway's hosts. Any other unset network stays public.

    Returns:
        The requirements this execution's sandbox is created with.
    """
    runtime = task.environment.runtime
    update: dict[str, Any] = {
        "isolation": runtime.isolation_policy,
        "labels": {
            **requirements.labels,
            **trial_labels(
                job=self.spec.job_id,
                trial=self.spec.trial_id,
                execution=str(execution_id),
                environ=self._job_environ,
            ),
        },
        "lifetime_seconds": sandbox_lifetime(task, self._segment_seconds()),
    }
    if runtime.network is None and self._gateway_key is not None:
        capabilities = await provider.capabilities()
        if SandboxCapability.NETWORK_ALLOWLIST in capabilities.capabilities:
            update["network"] = NetworkMode.ALLOWLIST
            update["network_allowlist"] = default_allowlist(
                self._job_environ, runtime.allowed_hosts
            )
    return requirements.model_copy(update=update)


async def _execution_environ(
    self: TrialRunner, task: TaskDefinition, execution_id: int
) -> Mapping[str, str]:
    """The Job's environment, with this execution's own gateway key when it has one.

    A recorded run mints a key that calls models for this execution alone, so
    the key a Harness or an External Agent holds is never the user's own. The
    key leaves Plural's side with an External Agent, so it lives at most as long
    as a detached run's key.
    """
    self._gateway_key = None
    needed = self.agent.external is not None or bool(self._job_environ.get("PLURAL_API_KEY"))
    if self.gateway_keys is None or not needed:
        return self._job_environ
    cap = GATEWAY_KEY_MAX_SECONDS if self.agent.external is None else EXTERNAL_KEY_MAX_SECONDS
    ttl = min(max(math.ceil(sandbox_lifetime(task, self._segment_seconds())), 600), cap)
    key = await asyncio.to_thread(self.gateway_keys, self.spec.trial_id, execution_id, ttl)
    if not key:
        return self._job_environ
    self._gateway_key = key
    return {**self._job_environ, "PLURAL_API_KEY": key}


def _persona_key(self: TrialRunner, provider: SandboxProvider) -> str | None:
    """The key the App host's personas call models with, if any.

    This execution's own gateway key when the Job minted one; otherwise the
    Job's key, but only in a local Runtime, so the user's own key never
    leaves this machine. Personas without a key answer from their scripts.

    Returns:
        The key, or ``None``.
    """
    if not any(item.kind == "python" for item in self.task.environment.apps):
        return None
    if self._gateway_key is not None:
        return self._gateway_key
    if provider.name == "local":
        return self._job_environ.get("PLURAL_API_KEY") or None
    return None


def _verifier_secret_values(self: TrialRunner) -> dict[str, str]:
    """Secret values the Task's Verifiers declared.

    Returns:
        Name to value.

    Raises:
        ExecutionFailure: When a required one is missing.
    """
    values: dict[str, str] = {}
    missing: list[str] = []
    for verifier in self.task.verifiers:
        for item in verifier.secrets:
            value = self.environ.get(item.name)
            if value:
                values[item.name] = value
            elif item.required:
                missing.append(f"Verifier {verifier.name!r} needs {item.name}")
    if missing:
        raise ExecutionFailure(
            ErrorCode.AUTHENTICATION,
            "Missing Verifier secrets:\n  " + "\n  ".join(missing),
        )
    return values


def _check_external(agent: AgentBinding, environ: Mapping[str, str]) -> None:
    """Refuse an External Agent whose signing key or CA bundle the Job lacks.

    Raises:
        ExecutionFailure: Naming the key, never its value.
    """
    external = agent.external
    assert external is not None
    value = environ.get(external.signing_key)
    if not value:
        raise ExecutionFailure(
            ErrorCode.AUTHENTICATION,
            f"Agent {agent.name!r} signs its episodes with {external.signing_key}. Export it, "
            f"or store it in the hosted project with `plural secret set {external.signing_key}`.",
        )
    try:
        signing_key(value)
    except ValueError as exc:
        raise ExecutionFailure(
            ErrorCode.CONFIGURATION, f"Agent {agent.name!r}: {external.signing_key}: {exc}"
        ) from None
    if external.ca_bundle is not None and not Path(external.ca_bundle).is_file():
        raise ExecutionFailure(
            ErrorCode.CONFIGURATION,
            f"Agent {agent.name!r}: the CA bundle {external.ca_bundle} does not exist.",
        )


def _refuse_shared_files(task: TaskDefinition, root: Path) -> None:
    """Refuse a file that holds both an App and a Verifier.

    The Agent can read the Environment's files, so a Verifier there is left
    out, and an App in the same file would be left out with it.

    Raises:
        ExecutionFailure: When an App's own file is also a Verifier's.
    """
    hidden = [path for path in verifier_sources(task) if path.is_relative_to(root)]
    needed = {
        (root / app.python.split(":", 1)[0]).resolve()
        for app in task.environment.apps
        if app.python
    }
    for path in hidden:
        if any(item == path or item.is_relative_to(path) for item in needed):
            raise ExecutionFailure(
                ErrorCode.CONFIGURATION,
                f"{path.relative_to(root)} holds both an App and Verifier code. The Agent "
                "can read the Environment's files, so move the Verifier into a file of "
                "its own.",
            )


def _model_identity(self: JobRunner, trial: TrialSpec) -> LocalModelIdentity | None:
    agent = next(item for item in self.spec.agents if item.agent_id == trial.agent_id)
    return self.model_identities.get(agent.name)


def _agent_credentials(self: JobRunner, trial: TrialSpec) -> Mapping[str, CredentialValue | str]:
    agent = next(item for item in self.spec.agents if item.agent_id == trial.agent_id)
    return self.credentials.get(agent.name, {})


async def _check_gateway_key(self: JobRunner) -> None:
    """Check the Plural key once, before any Trial, when the Job calls the gateway.

    Raises:
        ExecutionFailure: When the gateway rejects the key or has locked
            this address out.
    """
    key = self.environ.get("PLURAL_API_KEY")
    if not key or self.key_check is None:
        return
    judged = any(
        verifier.type == "judge" for task in self.spec.tasks for verifier in task.verifiers
    )
    native = any(
        agent.external is None and agent.agent.endpoint is None and agent.auth != "none"
        for agent in self.spec.agents
    )
    if not (judged or native):
        return
    gateway = resolve_gateway_url(None, self.environ)
    try:
        await asyncio.to_thread(self.key_check, gateway, key)
    except AuthHTTPError as exc:
        raise ExecutionFailure(ErrorCode.AUTHENTICATION, str(exc)) from None


async def _authorize(self: TrialRunner, attempt: _Attempt) -> None:
    task, agent, players, secrets = attempt.task, attempt.agent, attempt.players, attempt.secrets
    self.environ = await self._execution_environ(task, attempt.execution_id)
    await self._check_model_identity(agent)
    if self._gateway_key is not None:
        secrets["PLURAL_TRIAL_GATEWAY_KEY"] = self._gateway_key
    for player in players:
        player.env, player_secrets = _harness_environment(
            player.binding, player.package, self.environ
        )
        secrets.update(player_secrets)
    host_env, runtime_secrets = runtime_values(task.environment, self.environ)
    attempt.host_env = host_env
    # Lets the Job, and not the Harness, read the Apps' State or end the episode.
    attempt.control = token_source.token_urlsafe(32)
    try:
        app_secrets = app_secret_values(task.environment, self.environ)
        credential_values, attempt.credential_uses = resolve_credentials(
            task.environment, agent.agent, self.credentials, self.environ
        )
    except ValueError as exc:
        raise ExecutionFailure(ErrorCode.AUTHENTICATION, str(exc)) from None
    app_secrets = {**app_secrets, **credential_values}
    attempt.app_secrets = app_secrets
    secrets.update(self._verifier_secret_values())
    secrets.update(runtime_secrets)
    secrets.update(app_secrets)
    for player in players:
        player.env["PLURAL_RESOURCES_DIR"] = "/workspace/resources"
    host_env["PLURAL_RESOURCES_DIR"] = "/workspace/resources"
    persona_key = self._persona_key(attempt.provider)
    if persona_key is not None:
        secrets["PLURAL_PERSONA_KEY"] = persona_key
        host_env[PERSONA_KEY_VARIABLE] = persona_key
        host_env[PERSONA_GATEWAY_VARIABLE] = resolve_gateway_url(None, self._job_environ)
        if self.environ.get("PLURAL_PROJECT_ID"):
            host_env["PLURAL_PROJECT_ID"] = self.environ["PLURAL_PROJECT_ID"]
