"""Schema-v2 Environment definition, runtime, and policy declarations."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable, Mapping
from datetime import datetime, timedelta
from pathlib import Path, PurePosixPath
from typing import Any, Literal

from pydantic import (
    ConfigDict,
    Field,
    SerializerFunctionWrapHandler,
    field_validator,
    model_serializer,
    model_validator,
)

from plural._renamed import refuse_renamed_keys, renamed_attribute
from plural.apps.definition import (
    AppDefinition,
    ExposedAction,
    SecretReference,
    exposed_actions,
)
from plural.blobs import MAX_INLINE_CHARACTERS, content_type_for, store_blob
from plural.common import (
    SHA256_PATTERN,
    ExecutionTarget,
    FrozenModel,
    HarnessBinding,
    HarnessCapability,
    PackageSource,
    semantic_version,
)
from plural.identity import revision_hash
from plural.sandbox.catalog import runtime_provider
from plural.sandbox.models import (
    RUNTIME_RENAMES,
    DeclarativeImage,
    NetworkMode,
    ResourceRequirements,
    SandboxCapability,
    environment_required_capabilities,
    runtime_hash_payload,
)
from plural.sandbox.network import check_host_entry


class EnvironmentIdentity(FrozenModel):
    """Exact Environment revision identity."""

    name: str = Field(min_length=1)
    revision: str = Field(min_length=1)
    digest: str

    @field_validator("digest")
    @classmethod
    def _valid_digest(cls, value: str) -> str:
        if SHA256_PATTERN.fullmatch(value) is None:
            raise ValueError("digest must be sha256:<64 lowercase hex characters>")
        return value


class Guardrail(FrozenModel):
    """A plain-language Environment rule."""

    name: str = ""
    rule: str = Field(min_length=1)


class EnvironmentResource(FrozenModel):
    """Data or application supplied by an Environment.

    The short form ``Resource("policies/refunds.md")`` stages one file from
    the Environment's source package. The mapping form keeps its explicit
    ``delivery``. ``Resource.from_file(path)`` reads a file of any type: text
    travels inline, and anything else, such as a PDF or a drawing, as a
    ``blob`` named by its digest.
    """

    kind: Literal["data", "application", "file"]
    name: str = Field(min_length=1)
    path: str | None = None
    uri: str | None = None
    digest: str | None = None
    content_type: str = ""
    config: dict[str, Any] = Field(default_factory=dict)
    description: str = ""
    delivery: Literal["descriptor", "source", "inline", "resolver", "blob"] = "descriptor"
    content: str | None = Field(default=None, max_length=1_048_576)
    resolver: str | None = None

    def __init__(self, path: str | Mapping[str, Any] | None = None, /, **data: Any) -> None:
        """Build a resource from a package path or a field mapping.

        Args:
            path: A relative file path inside the Environment's source
                package (staged with ``delivery="source"`` by default), or a
                full field mapping.
            data: Field overrides. ``content=`` switches the short form to
                ``delivery="inline"``; ``delivery=`` always wins when given.
        """
        if path is not None:
            fields: dict[str, Any] = dict(path) if isinstance(path, Mapping) else {}
            short_path = None if isinstance(path, Mapping) else str(path)
            if short_path is not None:
                fields.setdefault("path", short_path)
                fields.setdefault("name", short_path)
                fields.setdefault("kind", "file")
                if "content" in data or "content" in fields:
                    fields.setdefault("delivery", "inline")
                else:
                    fields.setdefault("delivery", "source")
            fields.update(data)
            data = fields
        super().__init__(**data)

    @classmethod
    def from_file(cls, path: str | Path, *, name: str | None = None) -> EnvironmentResource:
        """Read a file of any type into a resource.

        UTF-8 text up to 1 MiB is kept inline. Any other file is kept in the
        local blob cache and referenced by digest, up to 16 MiB.

        Args:
            path: The file to read.
            name: Where the Agent finds it, relative to the resource folder.
                Defaults to the file's name.

        Returns:
            The resource.
        """
        source = Path(path)
        relative = name or source.name
        data = source.read_bytes()
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            text = None
        if text is not None and len(text) <= MAX_INLINE_CHARACTERS:
            return cls(
                kind="file",
                name=relative,
                path=relative,
                content_type=content_type_for(relative, text=True),
                delivery="inline",
                content=text,
            )
        return cls(
            kind="file",
            name=relative,
            path=relative,
            content_type=content_type_for(relative, text=text is not None),
            delivery="blob",
            digest=store_blob(data),
        )

    @model_validator(mode="after")
    def _resource_delivery(self) -> EnvironmentResource:
        if self.delivery == "descriptor":
            if self.content is not None or self.resolver is not None:
                raise ValueError("Choose inline or resolver delivery for resource content")
            return self
        path = self.path or ""
        if (
            not path
            or "\\" in path
            or path.startswith("/")
            or any(part in {"", ".", ".."} for part in path.split("/"))
            or PurePosixPath(path).is_absolute()
        ):
            raise ValueError("Resource path must be a safe relative file path")
        if self.delivery == "inline":
            if self.content is None:
                raise ValueError("Inline resources require text content")
            digest = "sha256:" + hashlib.sha256(self.content.encode()).hexdigest()
            if self.digest is not None and self.digest != digest:
                raise ValueError("Resource content does not match its digest")
            object.__setattr__(self, "digest", digest)
        elif self.content is not None:
            raise ValueError("Only inline resources can contain text")
        if self.delivery == "blob" and self.digest is None:
            raise ValueError("Blob resources require the digest of their bytes")
        if self.delivery == "resolver":
            if not self.resolver or not self.uri or not self.digest:
                raise ValueError("Resolved resources require a resolver, URI, and expected digest")
        elif self.resolver is not None:
            raise ValueError("Only resolver resources can name a resolver")
        if self.digest is not None and SHA256_PATTERN.fullmatch(self.digest) is None:
            raise ValueError("Resource digest must be sha256:<64 lowercase hex characters>")
        return self


class RuntimeVariable(FrozenModel):
    """A launch-time variable declaration. Values are supplied to Job, never saved here."""

    name: str = Field(pattern=r"^[A-Z_][A-Z0-9_]*$")
    description: str = ""
    required: bool = True
    secret: bool = False
    format: Literal["text", "url", "integer", "json"] = "text"

    @field_validator("name")
    @classmethod
    def _application_name(cls, value: str) -> str:
        if value in {
            "PATH",
            "HOME",
            "PYTHONPATH",
            "PYTHONHOME",
            "LD_PRELOAD",
            "PLURAL_RESOURCES_DIR",
        } or value.startswith(("DYLD_", "PLURAL_")):
            raise ValueError("Runtime variables cannot replace execution or resource controls")
        return value


_REQUIREMENT = re.compile(
    r"^[A-Za-z0-9][A-Za-z0-9._-]*(\[[A-Za-z0-9._,\s-]*\])?(\s*[@<>=!~;(].*)?$"
)


class RuntimePackages(FrozenModel):
    """Packages installed in the Runtime before an episode, by package manager.

    Each list holds what you would pass to that manager, one package per entry.
    """

    python: tuple[str, ...] = ()
    """Python requirements, such as ``duckdb>=1.1`` or ``snowflake-connector-python``."""

    @field_validator("python")
    @classmethod
    def _python_requirements(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        cleaned: list[str] = []
        for item in value:
            text = item.strip()
            if not _REQUIREMENT.match(text) or "\n" in text:
                raise ValueError(
                    f"{item!r} is not a Python requirement. Give one package per entry, "
                    "such as duckdb or duckdb>=1.1, with no pip options."
                )
            if text not in cleaned:
                cleaned.append(text)
        return tuple(cleaned)

    def __bool__(self) -> bool:
        return bool(self.python)


_NETWORK_KEYS = {"mode", "allow", "deny"}


def network_fields(payload: dict[str, Any]) -> dict[str, Any]:
    """Read ``network: {mode: ..., allow: [...]}`` or ``{mode: open, deny: [...]}``.

    Both are written to the flat fields (``network``, ``allowed_hosts``,
    ``denied_hosts``), so a Runtime keeps one identity however it was written.

    Returns:
        The payload with flat network fields.

    Raises:
        ValueError: When the block has unknown keys, no mode, or a list that
            doesn't fit its mode.
    """
    block = payload.get("network")
    if not isinstance(block, dict):
        return payload
    unknown = sorted(set(block) - _NETWORK_KEYS)
    if unknown:
        raise ValueError(
            f"network has unknown keys {unknown}; use mode, and allow or deny. "
            "Example: network: {mode: open, deny: [model_providers]}"
        )
    if "mode" not in block:
        raise ValueError("network needs a mode: public, no-network, allowlist, or open")
    mode = NetworkMode(block["mode"])
    if "allow" in block and mode is not NetworkMode.ALLOWLIST:
        raise ValueError("network allow is for mode: allowlist")
    if "deny" in block and mode is not NetworkMode.OPEN:
        raise ValueError("network deny is for mode: open")
    for key, field in (("allow", "allowed_hosts"), ("deny", "denied_hosts")):
        if key in block and payload.get(field):
            raise ValueError(f"set {field} or network {key}, not both")
    result = {**payload, "network": mode.value}
    if "allow" in block:
        result["allowed_hosts"] = tuple(block["allow"] or ())
    if "deny" in block:
        result["denied_hosts"] = tuple(block["deny"] or ())
    return result


def _network(value: NetworkMode | str | None) -> NetworkMode | None:
    if value is None or isinstance(value, NetworkMode):
        return value
    return NetworkMode(value)


class EnvironmentRuntime(FrozenModel):
    """Where an Environment runs: Docker, a trusted local process, or a remote sandbox."""

    provider: str = Field(default="docker", min_length=1)
    ref: str | None = Field(
        default=None,
        pattern=r"^[a-z0-9][a-z0-9-]{0,79}$",
        description="Slug of the project Runtime this configuration was copied from. "
        "The machine fields hold that Runtime's settings as of the copy; credentials "
        "come from the project Runtime when a Job starts.",
    )
    placement: dict[str, str] = Field(default_factory=dict)
    variables: tuple[RuntimeVariable, ...] = ()
    image: str | None = None
    snapshot: str | None = None
    declarative_image: DeclarativeImage | None = None
    build_context: str | None = None
    dockerfile: str | None = None
    network: NetworkMode | None = Field(
        default=None,
        description="Egress during the episode. Unset, Plural chooses: a recorded run on a "
        "provider that enforces an allowlist gets one with the gateway's hosts, and any "
        "other run is public. Set public explicitly to keep the open internet.",
    )
    isolation: Literal["required", "best_effort"] | None = Field(
        default=None,
        description="Whether a Trial may run when the sandbox cannot keep the Agent away "
        "from the App host and Verifiers. Unset, it is required everywhere but the "
        "local Runtime. best_effort runs anyway and labels the Trial's isolation none.",
    )
    allowed_hosts: tuple[str, ...] = Field(
        default=(),
        description="Hosts the Runtime may reach when network is 'allowlist'.",
    )
    denied_hosts: tuple[str, ...] = Field(
        default=(),
        description="Hosts the Agent may not reach when network is 'open': host names "
        "(which cover their subdomains), wildcards such as *.example.com, IP addresses or "
        "CIDR ranges, and groups such as model_providers. Enforced inside the sandbox, on "
        "the Agent's OS user only; best effort on an open network. In environment.yaml, "
        "write network: {mode: open, deny: [...]}.",
    )
    compute: ResourceRequirements = Field(
        default_factory=ResourceRequirements,
        description="CPU, memory, storage, and process limits for the Runtime.",
    )
    packages: RuntimePackages = Field(
        default_factory=RuntimePackages,
        description="Packages installed in the Runtime before an episode. In "
        "environment.yaml, list Python ones under python_packages. On the local "
        "Runtime they must already be installed.",
    )
    read_only_root: bool = False
    targets: frozenset[ExecutionTarget] = Field(
        default_factory=lambda: frozenset({ExecutionTarget.DOCKER, ExecutionTarget.REMOTE})
    )
    persistent: bool = False
    compose: bool = False
    extra_capabilities: frozenset[SandboxCapability] = frozenset()
    timeout_seconds: float = Field(default=900, gt=0)
    build_timeout_seconds: float = Field(
        default=600,
        gt=0,
    )
    allow_unsafe_local: bool = False

    network_allowlist = renamed_attribute("network_allowlist", "allowed_hosts")
    build_timeout_sec = renamed_attribute("build_timeout_sec", "build_timeout_seconds")
    resources = renamed_attribute("resources", "compute")

    @model_validator(mode="before")
    @classmethod
    def _convenience_resources(cls, value: Any) -> Any:
        if not isinstance(value, dict):
            return value
        payload = network_fields(dict(refuse_renamed_keys(value, RUNTIME_RENAMES, "Runtime")))
        compute = dict(payload.get("compute") or {})
        for source, target in (
            ("cpus", "cpu"),
            ("memory_mb", "memory_mb"),
            ("storage_mb", "storage_mb"),
        ):
            if source in payload and target not in compute:
                compute[target] = payload.pop(source)
        if "python_packages" in payload and "packages" not in payload:
            payload["packages"] = {"python": payload.pop("python_packages") or ()}
        if compute:
            payload["compute"] = compute
        return payload

    @field_validator("denied_hosts")
    @classmethod
    def _deny_entries(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        return tuple(dict.fromkeys(check_host_entry(item) for item in value))

    @model_validator(mode="after")
    def _valid_runtime(self) -> EnvironmentRuntime:
        names = [item.name for item in self.variables]
        if len(names) != len(set(names)):
            raise ValueError("Runtime variable names must be unique")
        if self.allowed_hosts and self.network not in {NetworkMode.ALLOWLIST, None}:
            raise ValueError(
                "Cannot create Runtime.\n"
                f"allowed_hosts is set ({list(self.allowed_hosts)!r}) but "
                f"network={self.network_mode.value!r}.\n"
                "Set network='allowlist' (Harbor name) or network='restricted' "
                "(legacy alias), or remove allowed_hosts."
            )
        if self.denied_hosts and self.network is not NetworkMode.OPEN:
            raise ValueError(
                "Cannot create Runtime.\n"
                f"denied_hosts is set ({list(self.denied_hosts)!r}) but "
                f"network={self.network_mode.value!r}.\n"
                "Write network: {mode: open, deny: [...]}, or remove the deny list."
            )
        if self.network is NetworkMode.ALLOWLIST and not self.allowed_hosts:
            raise ValueError(
                "Cannot create Runtime.\n"
                "network='allowlist' requires at least one host in allowed_hosts.\n"
                "Example: Runtime.docker(network='allowlist', allowed_hosts=('api.openai.com',))"
            )
        if (
            sum(
                (
                    self.image is not None,
                    self.snapshot is not None,
                    self.declarative_image is not None,
                )
            )
            > 1
        ):
            raise ValueError(
                "Cannot create Runtime.\n"
                "image, snapshot, and declarative_image are mutually exclusive.\n"
                "Pick one image source, or use Runtime.docker(dockerfile=..., build_context=...)."
            )
        target = self.requested_target
        if target is ExecutionTarget.LOCAL and not self.allow_unsafe_local:
            raise ValueError(
                "Cannot create Runtime.\n"
                "provider='local' runs a trusted subprocess on this machine and is not a sandbox.\n"
                "Use Runtime.local() or pass allow_unsafe_local=True, network='public', "
                "and targets that include 'local'."
            )
        if target not in self.targets:
            declared = sorted(item.value for item in self.targets)
            raise ValueError(
                "Cannot create Runtime.\n"
                f"provider={self.provider!r} maps to target {target.value!r}, "
                f"but targets={declared}.\n"
                f"Add {target.value!r} to targets, or use Runtime.{self.provider}()."
            )
        return self

    @classmethod
    def docker(
        cls,
        *,
        image: str | None = "python:3.12-slim",
        dockerfile: str | None = None,
        build_context: str | None = None,
        network: NetworkMode | str | None = None,
        allowed_hosts: tuple[str, ...] = (),
        cpus: float | None = None,
        memory_mb: int | None = None,
        storage_mb: int | None = None,
        **fields: Any,
    ) -> EnvironmentRuntime:
        """Docker Runtime with Harbor defaults: public network and a pinned image.

        Returns:
            A Docker Runtime.
        """
        if dockerfile is not None:
            image = None
            fields.setdefault("build_context", build_context or ".")
            fields["dockerfile"] = dockerfile
        if allowed_hosts:
            fields["allowed_hosts"] = allowed_hosts
        if any(item is not None for item in (cpus, memory_mb, storage_mb)):
            fields["compute"] = ResourceRequirements(
                cpu=cpus,
                memory_mb=memory_mb,
                storage_mb=storage_mb,
            )
        return cls(
            provider="docker",
            image=image,
            network=_network(network),
            targets=frozenset({ExecutionTarget.DOCKER, ExecutionTarget.REMOTE}),
            **fields,
        )

    @classmethod
    def local(
        cls,
        *,
        network: NetworkMode | str | None = None,
        **fields: Any,
    ) -> EnvironmentRuntime:
        """Trusted local subprocess Runtime. Not a sandbox.

        Returns:
            A local Runtime.
        """
        return cls(
            provider="local",
            image=None,
            network=_network(network),
            targets=frozenset({ExecutionTarget.LOCAL}),
            allow_unsafe_local=True,
            **fields,
        )

    @classmethod
    def daytona(
        cls,
        *,
        image: str | None = None,
        network: NetworkMode | str | None = None,
        allowed_hosts: tuple[str, ...] = (),
        **fields: Any,
    ) -> EnvironmentRuntime:
        """Daytona remote sandbox Runtime. Requires ``plural[daytona]``.

        Without an image or snapshot, the sandbox starts from Daytona's default
        snapshot, which has the passwordless ``sudo`` and ``useradd`` that keep
        the Agent away from the App host.

        Returns:
            A Daytona Runtime.
        """
        if allowed_hosts:
            fields["allowed_hosts"] = allowed_hosts
        return cls(
            provider="daytona",
            image=image,
            network=_network(network),
            targets=frozenset({ExecutionTarget.REMOTE}),
            **fields,
        )

    @property
    def network_mode(self) -> NetworkMode:
        """The network this Runtime asks for, with an unset one read as public."""
        return self.network or NetworkMode.PUBLIC

    @property
    def isolation_policy(self) -> Literal["required", "best_effort"]:
        """Whether a Trial must keep the Agent away from the App host to run.

        Unset, it is ``best_effort`` on the ``local`` Runtime, which runs
        everything as you, and ``required`` on every sandbox provider.
        """
        if self.isolation is not None:
            return self.isolation
        return "best_effort" if self.provider == "local" else "required"

    @property
    def requested_target(self) -> ExecutionTarget:
        """Execution target implied by the Environment provider."""
        if self.provider == "local":
            return ExecutionTarget.LOCAL
        spec = runtime_provider(self.provider)
        if self.provider == "remote" or (spec is not None and spec.target == "remote"):
            return ExecutionTarget.REMOTE
        return ExecutionTarget.DOCKER

    def required_capabilities(self) -> frozenset[SandboxCapability]:
        """Provider capabilities needed by this runtime.

        Returns:
            Required provider capabilities.
        """
        return environment_required_capabilities(self)

    def target_exclusions(self) -> dict[ExecutionTarget, str]:
        """Derived target incompatibilities.

        Returns:
            Target-to-reason mapping.
        """
        reasons: dict[ExecutionTarget, str] = {}
        if self.network in {NetworkMode.NONE, NetworkMode.RESTRICTED}:
            reasons[ExecutionTarget.LOCAL] = f"cannot enforce network={self.network.value}"
        elif not self.allow_unsafe_local:
            reasons[ExecutionTarget.LOCAL] = "allow_unsafe_local is required for local execution"
        if self.persistent:
            reasons.setdefault(ExecutionTarget.LOCAL, "cannot enforce persistence")
        if self.compose:
            reasons.setdefault(ExecutionTarget.LOCAL, "cannot enforce compose")
        if self.compute.configured:
            reasons.setdefault(ExecutionTarget.LOCAL, "cannot enforce compute limits")
        if self.build_context or self.dockerfile:
            reasons[ExecutionTarget.REMOTE] = "remote provider cannot consume a local build context"
        return reasons

    def available_targets(self) -> frozenset[ExecutionTarget]:
        """Declared, enforceable targets.

        Returns:
            Available target classes.
        """
        excluded = self.target_exclusions()
        return frozenset(item for item in self.targets if item not in excluded)


class HarnessPolicy(FrozenModel):
    """Environment ceiling for a Trial's optional Agent harness."""

    mode: Literal["allow_all", "allowlist"] = "allow_all"
    allowed_harnesses: tuple[str, ...] = ()
    allowed_capabilities: frozenset[HarnessCapability] | None = None
    denied_capabilities: frozenset[HarnessCapability] = frozenset()

    @model_validator(mode="before")
    @classmethod
    def _public_harness_names(cls, value: Any) -> Any:
        if not isinstance(value, dict):
            return value
        payload = dict(value)
        allowed = payload.get("allowed_harnesses")
        if isinstance(allowed, (list, tuple)):
            payload["allowed_harnesses"] = tuple(
                item.name if isinstance(item, HarnessBinding) else str(item) for item in allowed
            )
        return payload


class HarnessGrant(FrozenModel):
    """Effective harness tool policy for one Trial.

    Computed when an Agent binds to a Task Environment. The Environment may
    only subtract harness tools; it does not own or wrap the model.
    """

    environment: EnvironmentIdentity
    harness: HarnessBinding
    declared: frozenset[HarnessCapability]
    granted: frozenset[HarnessCapability]
    denied: frozenset[HarnessCapability]
    denial_reasons: dict[str, str] = Field(default_factory=dict)

    @property
    def capability_denials(self) -> tuple[dict[str, str], ...]:
        """Denied harness tools with the Environment reason for each."""
        return tuple(
            {
                "capability": capability.value,
                "reason": self.denial_reasons.get(capability.value, "Environment policy"),
            }
            for capability in sorted(self.denied, key=lambda item: item.value)
        )


class ExecutionLimits(FrozenModel):
    """How long one episode may run.

    The defaults apply when ``limits`` is left out of an Environment: no turn
    cap, and 600 seconds. Set ``max_turns`` to any positive number to cap turns.
    ``max_seconds`` always stops the run. Only a Task in a live Benchmark may
    set it to null, for an episode that never ends on its own.
    """

    max_turns: int | None = Field(
        default=None,
        ge=1,
        description="Turns the Agent may take. Null, the default, means no cap. "
        "Set any positive number to stop the run after that many actions.",
    )
    max_seconds: float | None = Field(
        default=600,
        gt=0,
        description="Seconds the episode may run. The default is 600, ten minutes. Null "
        "means no cap, which only a Task in a live Benchmark may have.",
    )
    max_cost_usd: float | None = Field(
        default=None,
        gt=0,
        description="Optional spending cap, in USD. Unset means no cost cap.",
    )
    workspace_snapshot_mib: int = Field(
        default=512,
        ge=0,
        description="MiB of the workspace the App host snapshots after each step, so a "
        "Trial can be forked from any step. Files past the cap are recorded as skipped. "
        "0 turns snapshots off.",
    )


def episode_seconds(limits: ExecutionLimits) -> float:
    """An episode's ``max_seconds``, which every episode a Job runs has.

    Returns:
        The seconds.

    Raises:
        ValueError: When ``max_seconds`` is null; a Job refuses such a Task.
    """
    if limits.max_seconds is None:
        raise ValueError("this episode has no max_seconds, so a Job cannot run it")
    return limits.max_seconds


ClockUnit = Literal["second", "minute", "hour", "day", "week"]
UNIT_SECONDS: dict[str, float] = {
    "second": 1.0,
    "minute": 60.0,
    "hour": 3600.0,
    "day": 86400.0,
    "week": 604800.0,
}
WAIT_ACTION = "wait"
"""The built-in action an Environment with a clock offers: let simulated time pass."""


class Clock(FrozenModel):
    """Simulated time, for a world that changes on its own.

    Time is a number of ``unit`` s. It starts at ``start``, or at 0 when
    ``start`` is an ISO-8601 timestamp, which only labels it. With
    ``agent_paced`` time each action takes the time its App's
    ``action_duration`` says; with ``event_driven`` time, the default, actions
    take none and time moves only when the Agent waits.
    """

    start: float | str = 0.0
    unit: ClockUnit = "day"
    pacing: Literal["agent_paced", "event_driven"] = "event_driven"

    @field_validator("start")
    @classmethod
    def _start(cls, value: float | str) -> float | str:
        if isinstance(value, str):
            try:
                datetime.fromisoformat(value)
            except ValueError:
                raise ValueError(
                    f"clock start {value!r} must be a number or an ISO-8601 timestamp"
                ) from None
        return value

    @property
    def origin(self) -> float:
        """The clock's reading when the episode starts."""
        return 0.0 if isinstance(self.start, str) else float(self.start)

    def label(self, now: float) -> str:
        """The time as the Agent reads it, such as ``Day 12`` or ``2026-03-01 09:30``.

        Returns:
            The label.

        Examples:
            >>> Clock(start=1).label(12.0)
            'Day 12'
            >>> Clock(start="2026-03-01T09:00", unit="minute").label(30)
            '2026-03-01 09:30'
        """
        if isinstance(self.start, str):
            moment = datetime.fromisoformat(self.start) + timedelta(
                seconds=now * UNIT_SECONDS[self.unit]
            )
            return moment.strftime("%Y-%m-%d %H:%M")
        return f"{self.unit.capitalize()} {now:g}"


class Horizon(FrozenModel):
    """When an autonomous episode ends: after ``sim_time`` clock units, or ``max_steps`` steps."""

    sim_time: float | None = Field(default=None, gt=0)
    max_steps: int | None = Field(default=None, ge=1)

    @model_validator(mode="after")
    def _some(self) -> Horizon:
        if self.sim_time is None and self.max_steps is None:
            raise ValueError("horizon needs sim_time, max_steps, or both")
        return self


WALL_UNITS: dict[str, float] = {"s": 1.0, "m": 60.0, "h": 3600.0}
_WALL_PATTERN = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*([smh])\s*$")


def wall_duration(value: Any) -> float:
    """Seconds in a wall-clock duration such as ``30s``, ``15m``, or ``1h``.

    Returns:
        The duration in seconds.

    Raises:
        ValueError: When ``value`` is not a positive number with a unit.

    Examples:
        >>> wall_duration("15m")
        900.0
    """
    match = _WALL_PATTERN.match(value) if isinstance(value, str) else None
    if match is None or float(match.group(1)) <= 0:
        raise ValueError(
            f"wall takes a duration with a unit, such as 30s, 15m, or 1h; got {value!r}"
        )
    return float(match.group(1)) * WALL_UNITS[match.group(2)]


def _wall_schema(schema: dict[str, Any]) -> None:
    schema.setdefault("properties", {})["wall"] = {
        "type": "string",
        "pattern": _WALL_PATTERN.pattern,
        "description": "A wall-clock period such as 30s, 15m, or 1h. Read as wall_seconds.",
    }


class Every(FrozenModel):
    """A period: every ``sim_time`` clock units, ``steps`` steps, or ``wall_seconds`` of real time.

    ``wall_seconds`` is real time, kept by the App host whether or not the
    Agent acts. In YAML, ``every: {wall: 15m}`` is the same as
    ``every: {wall_seconds: 900}``.
    """

    model_config = ConfigDict(json_schema_extra=_wall_schema)

    sim_time: float | None = Field(default=None, gt=0)
    steps: int | None = Field(default=None, ge=1)
    wall_seconds: float | None = Field(default=None, gt=0)

    @model_serializer(mode="wrap")
    def _omit_wall(self, handler: SerializerFunctionWrapHandler) -> Any:
        data = handler(self)
        # A period without wall time serializes, and hashes, as it did before it.
        if isinstance(data, dict) and self.wall_seconds is None:
            data.pop("wall_seconds", None)
        return data

    @model_validator(mode="before")
    @classmethod
    def _wall(cls, value: Any) -> Any:
        if not isinstance(value, dict) or "wall" not in value:
            return value
        payload = dict(value)
        seconds = wall_duration(payload.pop("wall"))
        if payload.get("wall_seconds") not in (None, seconds):
            raise ValueError("give the wall-clock period once: wall or wall_seconds")
        payload["wall_seconds"] = seconds
        return payload

    @model_validator(mode="after")
    def _one(self) -> Every:
        given = [self.sim_time, self.steps, self.wall_seconds]
        if sum(item is not None for item in given) != 1:
            raise ValueError("give exactly one of sim_time, steps, or wall")
        return self


def wait_action(clock: Clock) -> ExposedAction:
    """The built-in ``wait`` an Environment with a clock offers.

    Returns:
        The action, owned by no App.
    """
    return ExposedAction(
        name=WAIT_ACTION,
        app="",
        action=WAIT_ACTION,
        description=(
            f"Let time pass. Give until, a time in {clock.unit}s, to wait until then; "
            "leave it out to wait until the next thing happens. Returns what happened "
            "meanwhile."
        ),
        parameters={
            "type": "object",
            "properties": {
                "until": {
                    "type": "number",
                    "description": f"The time to wait until, in {clock.unit}s.",
                }
            },
            "additionalProperties": False,
        },
        mutates_state=True,
        timeout_seconds=120,
    )


WAKE_ME_ACTION = "wake_me"
NEED_ACTION = "need"
_CLOCK_TIME = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")


class Wake(FrozenModel):
    """When an Agent in a real-time Environment is woken, besides its own reasons.

    An Environment with ``wake`` runs in real time: the built-in ``wait``
    sleeps on the wall clock until something wakes the Agent. That is an App's
    event, such as an order filling; one of these scheduled times; a
    ``wake_me`` the Agent set itself; or the end of its session.

    Examples:
        >>> Wake.model_validate(
        ...     {"every": "30m", "at": ["09:35"], "timezone": "America/New_York"}
        ... ).every_seconds
        1800.0
    """

    every: str | None = Field(
        default=None, description="Wake the Agent this often, such as 30m or 1h."
    )
    at: list[str] = Field(
        default_factory=list,
        description="Clock times to wake the Agent each day, such as 09:35, in timezone.",
    )
    timezone: str = Field(
        default="UTC", description="The time zone of at, such as America/New_York."
    )

    @field_validator("every")
    @classmethod
    def _every(cls, value: str | None) -> str | None:
        if value is not None:
            wall_duration(value)
        return value

    @field_validator("at")
    @classmethod
    def _at(cls, value: list[str]) -> list[str]:
        for item in value:
            if not _CLOCK_TIME.match(item):
                raise ValueError(f"wake.at takes clock times such as 09:35; got {item!r}")
        return value

    @field_validator("timezone")
    @classmethod
    def _zone(cls, value: str) -> str:
        from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError):
            raise ValueError(
                f"wake.timezone {value!r} is not a time zone, such as America/New_York"
            ) from None
        return value

    @property
    def every_seconds(self) -> float | None:
        """``every`` in seconds, or ``None`` when unset."""
        return None if self.every is None else wall_duration(self.every)


def real_time_actions(wake: Wake) -> tuple[ExposedAction, ...]:
    """The built-in actions of a real-time Environment: ``wait``, ``wake_me``, and ``need``.

    Returns:
        The actions, owned by no App.
    """
    zone = wake.timezone
    return (
        ExposedAction(
            name=WAIT_ACTION,
            app="",
            action=WAIT_ACTION,
            description=(
                "Sleep until something needs you: an event, such as an order filling; your "
                "schedule; a wake_me you set; or the end of the session. Give minutes, or "
                f"until, a clock time such as 14:30 ({zone}), to wake by then at the latest. "
                "Returns why you woke and what happened meanwhile. Replying without an "
                "action also waits."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "minutes": {"type": "number", "description": "Wake within this many minutes."},
                    "until": {
                        "type": "string",
                        "description": f"Wake by this clock time, such as 14:30 ({zone}).",
                    },
                },
                "additionalProperties": False,
            },
            mutates_state=False,
            # A real wait lasts as long as it must; the session's end cuts it short.
            timeout_seconds=24 * 60 * 60,
        ),
        ExposedAction(
            name=WAKE_ME_ACTION,
            app="",
            action=WAKE_ME_ACTION,
            description=(
                "Set a reminder that wakes you later, with a note to yourself, such as "
                '"recheck the SPY order". Give minutes from now, or at, a clock time '
                f"such as 15:45 ({zone}). It returns at once; wait to sleep until then."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "minutes": {"type": "number", "description": "Wake in this many minutes."},
                    "at": {"type": "string", "description": f"Wake at this clock time ({zone})."},
                    "note": {"type": "string", "description": "What to do when you wake."},
                },
                "required": ["note"],
                "additionalProperties": False,
            },
            mutates_state=False,
            timeout_seconds=30,
        ),
        ExposedAction(
            name=NEED_ACTION,
            app="",
            action=NEED_ACTION,
            description=(
                "Tell the run's owner about something you lack that would help, such as a "
                "data source, a tool, or access. Say what, and why it would change your "
                "decisions. It returns at once."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "what": {"type": "string", "description": "What you need."},
                    "why": {"type": "string", "description": "How it would change what you do."},
                },
                "required": ["what", "why"],
                "additionalProperties": False,
            },
            mutates_state=False,
            timeout_seconds=30,
        ),
    )


MAX_PARTY = 100


PartyIsolation = Literal["isolated", "shared"]


class Party(FrozenModel):
    """How many Agents may share one episode of the Environment, such as 2 to 8 at poker.

    An Environment with a party is played by several Agents at once, each in a
    seat of its own: ``seat_1`` to ``seat_N`` for a party of N. A Job names the
    Agents in the party, and its size must fall between ``min`` and ``max``.
    """

    min: int = Field(default=2, ge=2, le=MAX_PARTY)
    max: int = Field(default=2, ge=2, le=MAX_PARTY)
    isolation: PartyIsolation = Field(
        default="isolated",
        description="``isolated``: each seat's Harness runs as its own OS user, and the "
        "Apps are the only thing the seats share; needs Docker or Daytona. ``shared``: "
        "every seat runs as one user and can read and write the others' files and the "
        "Environment's, for a team that works on the same files, or to try a party on "
        "the local Runtime. A shared seat could also act for another seat.",
    )
    turn_seconds: float | None = Field(
        default=None,
        gt=0,
        description="Seconds a seat may hold its turn without acting before it forfeits. "
        "A forfeited seat leaves the turn order, its Apps' ``forfeit`` hook runs, and the "
        "Trial reports it. Unset, the default, waits until the episode's ``max_seconds``.",
    )

    @model_serializer(mode="wrap")
    def _omit_turn_limit(self, handler: SerializerFunctionWrapHandler) -> Any:
        data = handler(self)
        # A party without a turn limit serializes, and hashes, as it did before it.
        if isinstance(data, dict) and self.turn_seconds is None:
            data.pop("turn_seconds", None)
        return data

    @model_validator(mode="before")
    @classmethod
    def _from_size(cls, value: Any) -> Any:
        if isinstance(value, int) and not isinstance(value, bool):
            return {"min": value, "max": value}
        return value

    @model_validator(mode="after")
    def _ordered(self) -> Party:
        if self.min > self.max:
            raise ValueError(f"party min {self.min} is more than its max {self.max}")
        return self

    def check(self, size: int) -> str | None:
        """Why a party of ``size`` cannot play, or ``None`` when it can.

        Returns:
            The reason, for a size outside ``min`` to ``max``.
        """
        if self.min <= size <= self.max:
            return None
        allowed = str(self.min) if self.min == self.max else f"{self.min} to {self.max}"
        return f"a party of {size} Agents cannot play; this Environment takes {allowed}"


def party_seats(size: int) -> tuple[str, ...]:
    """The seats of a party of ``size``: ``seat_1`` to ``seat_<size>``.

    Returns:
        The seat names, in order.
    """
    return tuple(f"seat_{index}" for index in range(1, size + 1))


def _merged(items: Iterable[SecretReference]) -> tuple[SecretReference, ...]:
    """Each name once; required wins when two Apps disagree.

    Returns:
        The references in first-seen order.
    """
    seen: dict[str, SecretReference] = {}
    for item in items:
        current = seen.get(item.name)
        if current is None or (item.required and not current.required):
            seen[item.name] = item
    return tuple(seen.values())


class EnvironmentDefinition(FrozenModel):
    """Schema-v2 Environment: Apps composed with one Runtime and one set of limits.

    Tasks, Verifiers, and mode are intentionally absent. Every action belongs
    to exactly one App; ``python`` optionally names an Environment subclass
    whose ``on_step``, ``terminated``, or ``truncated`` span several Apps.
    """

    name: str = Field(min_length=1)
    version: str = "0.1.0"
    description: str = ""
    overview: str = ""
    readme: str = ""
    apps: tuple[AppDefinition, ...] = ()
    python: str | None = None
    guardrails: tuple[Guardrail, ...] = ()
    resources: tuple[EnvironmentResource, ...] = ()
    runtime: EnvironmentRuntime = Field(default_factory=EnvironmentRuntime)
    harness_policy: HarnessPolicy = Field(default_factory=HarnessPolicy)
    limits: ExecutionLimits = Field(default_factory=ExecutionLimits)
    party: Party | None = Field(
        default=None,
        description="How many Agents share each episode, for a game such as poker. "
        "Leave it unset for an Environment one Agent works in alone.",
    )
    clock: Clock | None = Field(
        default=None,
        description="Simulated time. With a clock the Environment offers a wait action, "
        "its Apps' scheduled events happen as time passes, and each observation starts "
        "with the time.",
    )
    horizon: Horizon | None = Field(
        default=None,
        description="When the episode ends on its own: after sim_time clock units or "
        "max_steps steps, with stop reason horizon_reached.",
    )
    autonomous: bool = Field(
        default=False,
        description="The Agent runs until the horizon: a reply with no tool call waits "
        "rather than ending the episode. Needs a clock.",
    )
    wake: Wake | None = Field(
        default=None,
        description="Run in real time: the built-in wait sleeps on the wall clock until "
        "an App's event, these scheduled times, the Agent's own wake_me, or the session's "
        "end wakes it. Adds wait, wake_me, and need.",
    )
    allow_finish: bool | None = Field(
        default=None,
        description="Whether the Agent may end the episode itself. Unset, it may unless "
        "the Environment is autonomous.",
    )
    checkpoint_every: Every | None = Field(
        default=None,
        description="How often the Job saves a run checkpoint, every sim_time clock units "
        "or steps steps, so a Trial whose runner dies can be resumed.",
    )
    metadata: dict[str, Any] = Field(default_factory=dict)
    source: PackageSource | None = Field(
        default=None,
        json_schema_extra={"x-internal": True},
    )

    @model_serializer(mode="wrap")
    def _omit_unset(self, handler: SerializerFunctionWrapHandler) -> Any:
        data = handler(self)
        # An Environment without these serializes, and hashes, as it did before them.
        if isinstance(data, dict):
            for key in ("party", "clock", "wake", "horizon", "allow_finish", "checkpoint_every"):
                if getattr(self, key) is None:
                    data.pop(key, None)
            if not self.autonomous:
                data.pop("autonomous", None)
        return data

    @model_validator(mode="before")
    @classmethod
    def _reject_v1_ownership(cls, value: Any) -> Any:
        if isinstance(value, dict):
            if str(value.get("schema_version", "2")) != "2":
                raise ValueError(
                    "schema-v1 Environment is unsupported; move tasks and verifiers into "
                    "first-class Task and Verifier packages"
                )
            stale = {"tasks", "verifier", "mode", "context"} & set(value)
            if stale:
                raise ValueError("schema-v2 Environment cannot own " + ", ".join(sorted(stale)))
            if value.get("verifiers"):
                raise ValueError(
                    "An Environment does not own Verifiers. List them on each Task under "
                    "verifiers:, so what counts as a good episode can differ per Task."
                )
            moved = {"actions", "secrets", "state_schema", "observation_schema"} & {
                key for key, item in value.items() if item
            }
            if moved:
                raise ValueError(
                    "An Environment no longer owns "
                    + ", ".join(sorted(moved))
                    + ". Declare them on an App and list it in apps."
                )
            payload = {
                key: item
                for key, item in value.items()
                if key
                not in {
                    "schema_version",
                    "actions",
                    "verifiers",
                    "secrets",
                    "state_schema",
                    "observation_schema",
                    "reset_command",
                }
            }
            if "version" not in payload and "revision" in payload:
                payload["version"] = payload.pop("revision")
            return payload
        return value

    @model_validator(mode="after")
    def _unique_names(self) -> EnvironmentDefinition:
        semantic_version(self.version)
        app_names = [item.name for item in self.apps]
        if len(app_names) != len(set(app_names)):
            raise ValueError("App names must be unique within an Environment")
        resource_names = [item.name for item in self.resources]
        if len(resource_names) != len(set(resource_names)):
            raise ValueError("resource names must be unique")
        variables = {item.name for item in self.runtime.variables}
        secret_names = {item.name for item in self.secrets}
        credential_names = {item.name for item in self.credentials}
        overlap = sorted(variables & (secret_names | credential_names))
        if overlap:
            raise ValueError(
                f"{overlap[0]} is both a Runtime variable and an App secret; declare it once"
            )
        mixed = sorted(secret_names & credential_names)
        if mixed:
            raise ValueError(
                f"{mixed[0]} is a secret of one App and a credential of another. A "
                "credential comes from the Agent and a secret from the project, so one name "
                "cannot be both; rename one of them."
            )
        exposed = [item.name for item in self.actions]
        clashes = sorted({name for name in exposed if exposed.count(name) > 1})
        if clashes:
            built_in = {WAIT_ACTION, WAKE_ME_ACTION, NEED_ACTION} & set(clashes)
            if self.wake is not None and built_in:
                raise ValueError(
                    f"Environment {self.name!r} runs in real time, which offers "
                    f"{', '.join(sorted(built_in))}, and an App offers the same. Rename the "
                    "App's action; the built-in wait already sleeps until the App's events."
                )
            if self.clock is not None and WAIT_ACTION in clashes:
                raise ValueError(
                    f"Environment {self.name!r} has a clock, which offers the wait action, "
                    "and an App offers its own wait. Rename the App's action, or let the "
                    "clock's wait move time and the App's advance() run the day."
                )
            raise ValueError(f"Environment exposes duplicate action names: {clashes}")
        if self.wake is not None and self.clock is not None:
            raise ValueError(
                f"Environment {self.name!r} sets both clock and wake. A clock is simulated "
                "time and wake is real time; give one."
            )
        if self.wake is not None and self.party is not None:
            raise ValueError(
                f"Environment {self.name!r} sets wake and a party. Real time is for one "
                "Agent for now."
            )
        if self.clock is None:
            needs = [
                name
                for name, value in (
                    ("autonomous", self.autonomous and self.wake is None),
                    ("horizon.sim_time", self.horizon is not None and self.horizon.sim_time),
                    (
                        "checkpoint_every.sim_time",
                        self.checkpoint_every is not None and self.checkpoint_every.sim_time,
                    ),
                )
                if value
            ]
            if needs:
                raise ValueError(
                    f"Environment {self.name!r} sets {', '.join(needs)}, which needs a clock, "
                    "such as clock: {unit: day}, or, for real time, wake."
                )
        if self.checkpoint_every is not None and self.checkpoint_every.wall_seconds is not None:
            raise ValueError(
                f"Environment {self.name!r} sets checkpoint_every.wall, but a run checkpoint "
                "is saved every sim_time clock units or steps steps. Use one of those."
            )
        if self.clock is not None and self.party is not None:
            raise ValueError(
                f"Environment {self.name!r} has a clock and a party. A clock is for one "
                "Agent for now; several Agents share an episode without one."
            )
        if self.party is not None:
            if not self.apps:
                raise ValueError(
                    f"Environment {self.name!r} has a party, so it needs an App its Agents share."
                )
            asking = [item.name for item in self.apps if item.credentials]
            if asking:
                # The host acts for every seat, so it could not keep one seat's credential
                # from another.
                raise ValueError(
                    f"Environment {self.name!r} has a party, but its Apps {', '.join(asking)} "
                    "ask for Agent credentials, and the party shares one App host. Use "
                    "project secrets instead."
                )
            if self.party.isolation == "isolated" and self.runtime.provider == "local":
                # Every process on the local Runtime runs as you, so one seat's
                # Harness could read another's folder, token, and memory.
                raise ValueError(
                    f"Environment {self.name!r} has a party, so each seat needs an OS user "
                    "of its own, and the local Runtime runs every seat as you. Use "
                    "Runtime.docker(), which runs on your machine too, or Runtime.daytona(), "
                    "or set party isolation to 'shared' if the seats may see each other."
                )
        return self

    @property
    def actions(self) -> tuple[ExposedAction, ...]:
        """Every App action as the Agent sees it.

        Each keeps its own name, made safe for every model provider, and is
        prefixed ``<app>__`` only when another App offers the same name. With
        several Apps, each description starts with the App's name, so the
        model knows which system a tool acts on. With a clock, the last is the
        built-in ``wait``, which belongs to no App.
        """
        actions = exposed_actions(self.apps)
        if self.wake is not None:
            return (*actions, *real_time_actions(self.wake))
        if self.clock is None:
            return actions
        return (*actions, wait_action(self.clock))

    @property
    def finish_allowed(self) -> bool:
        """Whether the Agent may end the episode itself."""
        return (not self.autonomous) if self.allow_finish is None else self.allow_finish

    @property
    def secrets(self) -> tuple[SecretReference, ...]:
        """Every setup secret the Environment's Apps need, each listed once."""
        return _merged(item for app in self.apps for item in app.secrets)

    @property
    def credentials(self) -> tuple[SecretReference, ...]:
        """Every credential the running Agent must supply, each listed once."""
        return _merged(item for app in self.apps for item in app.credentials)

    def app(self, name: str) -> AppDefinition:
        """Return one App by name.

        Raises:
            KeyError: When the Environment has no App of that name.
        """
        for item in self.apps:
            if item.name == name:
                return item
        available = ", ".join(item.name for item in self.apps) or "none"
        raise KeyError(f"Environment {self.name!r} has no App {name!r}; Apps: {available}")

    @property
    def reproducible(self) -> bool:
        """Whether every App starts each Trial from the same state."""
        return all(item.reproducible for item in self.apps)

    @property
    def forkable(self) -> bool:
        """Whether a checkpoint can put every App back, so a Trial can be forked."""
        return self.fork_problem is None

    @property
    def fork_problem(self) -> str | None:
        """Why this Environment's Trials cannot be forked, or ``None`` when they can."""
        problems = [problem for item in self.apps if (problem := item.restore_problem)]
        return "; ".join(problems) or None

    @property
    def revision(self) -> str:
        """Compatibility version name used by execution and hosted internals."""
        return self.version

    @property
    def schema_version(self) -> Literal["2"]:
        """Internal protocol compatibility without public serialization."""
        return "2"

    @property
    def content_hash(self) -> str:
        """Stable Environment revision digest."""
        payload = self.model_dump(mode="json", exclude={"source"})
        if payload["runtime"]["ref"] is None:
            del payload["runtime"]["ref"]
        if not self.runtime.packages:
            # Runtimes that install nothing keep the identity they had before packages.
            del payload["runtime"]["packages"]
        payload["runtime"] = runtime_hash_payload(payload["runtime"])
        for app in payload["apps"]:
            # Apps that need no credentials keep the identity they had before credentials.
            if not app["credentials"]:
                del app["credentials"]
            if app["unrestorable"] is None:
                del app["unrestorable"]
            if not app["external_state"]:
                del app["external_state"]
        if payload["limits"]["workspace_snapshot_mib"] == 512:
            del payload["limits"]["workspace_snapshot_mib"]

        digest = self.source.digest if self.source else None
        payload["source_digest"] = digest
        return revision_hash("environment", payload)

    @property
    def identity(self) -> EnvironmentIdentity:
        """Exact identity represented by this revision."""
        return EnvironmentIdentity(name=self.name, revision=self.version, digest=self.content_hash)


Resource = EnvironmentResource
Runtime = EnvironmentRuntime
Secret = SecretReference


__all__ = [
    "network_fields",
    "UNIT_SECONDS",
    "NEED_ACTION",
    "WAIT_ACTION",
    "WAKE_ME_ACTION",
    "WALL_UNITS",
    "Clock",
    "Every",
    "Wake",
    "Horizon",
    "EnvironmentIdentity",
    "EnvironmentDefinition",
    "EnvironmentResource",
    "EnvironmentRuntime",
    "ExecutionLimits",
    "Guardrail",
    "HarnessPolicy",
    "HarnessGrant",
    "MAX_PARTY",
    "Party",
    "Resource",
    "Runtime",
    "Secret",
    "SecretReference",
    "episode_seconds",
    "party_seats",
    "wait_action",
    "wall_duration",
]
