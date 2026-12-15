"""Built-in vendor Harness registry: names, option schemas, and package factories."""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from pydantic import ConfigDict, Field, ValidationError, model_validator

from plural.common import (
    CONTEXT_STRATEGIES,
    ContextStrategy,
    FileDeclaration,
    FrozenModel,
    HarnessCapability,
    HarnessPackage,
    HarnessProtocol,
    PackageSource,
)
from plural.harness.retrieval import source_digest

SELF_LOOP = "self"
"""The self-versioning loop: the Agent's own Harness from its Volume, or Plural's seed."""
BUILTIN_HARNESS_NAMES = ("claude-code", "codex", SELF_LOOP)
LEGACY_DECLARED_HARNESS_NAMES = frozenset({*BUILTIN_HARNESS_NAMES, "cursor"})

SELF_LOOP_VERSION = "1.1.0"
"""The seed loop's version: ``plural.harness.seed.SeedHarness.version``."""
SELF_LOOP_TOOLS = (
    "read_file",
    "write_file",
    "edit_file",
    "list_files",
    "run",
    "web_fetch",
    "reload_harness",
)
"""The seed loop's own tools: ``plural.harness.seed.SeedHarness.tools()``."""

_CODE_CAPABILITIES = frozenset(
    {
        HarnessCapability.SHELL,
        HarnessCapability.FILE_READ,
        HarnessCapability.FILE_EDIT,
        HarnessCapability.CODE_EXECUTION,
        HarnessCapability.WEB_SEARCH,
        HarnessCapability.BROWSER,
        HarnessCapability.NETWORK_FETCH,
        HarnessCapability.MCP,
        HarnessCapability.SUBAGENTS,
        HarnessCapability.PERSISTENCE,
    }
)
_ORCHESTRATED_SECRETS = ("PLURAL_API_KEY",)
_ORCHESTRATED_ENVIRONMENT = (
    "PLURAL_GATEWAY_URL",
    "PLURAL_PROJECT_ID",
    "PLURAL_ALLOW_NO_AUTH",
    "PLURAL_RUNTIME_PROVIDER",
    "PLURAL_HARNESS_NAME",
    "PLURAL_HARNESS_VERSION",
)


class FileOptions(FrozenModel):
    """How a built-in loop shows the Agent files: tool kits, and attaching the Task's files.

    The native loop takes all four; Claude Code and Codex take ``toolkits``.
    """

    toolkits: tuple[Literal["pdf_viewer"], ...] = Field(
        default=(),
        description=(
            "Tool kits the loop carries: pdf_viewer opens a workspace PDF, pages, zooms, "
            "pans, searches its text, and takes screenshots the model sees."
        ),
    )
    files: Literal["workspace", "attach"] = Field(
        default="workspace",
        description=(
            "workspace leaves the Task's files in the workspace for the Agent's tools; "
            "attach also puts them in the first message."
        ),
    )
    pdf_as: Literal["file", "images"] = Field(
        default="file",
        description=(
            "With files: attach, file sends a PDF as a PDF, which the gateway converts for "
            "models that don't read one; images sends each page as an image, for every model."
        ),
    )
    dpi: int = Field(
        default=100, ge=36, le=300, description="With pdf_as: images, the page images' resolution."
    )

    @model_validator(mode="after")
    def _attach_options(self) -> FileOptions:
        if self.files != "attach" and ({"pdf_as", "dpi"} & self.model_fields_set):
            raise ValueError("pdf_as and dpi apply only with files: attach")
        if len(set(self.toolkits)) != len(self.toolkits):
            raise ValueError("toolkits lists a tool kit twice")
        return self


FILE_OPTIONS = frozenset(FileOptions.model_fields)
"""The ``harness_config`` keys :class:`FileOptions` reads."""


def file_options(config: Mapping[str, Any] | None) -> FileOptions:
    """The file options in a ``harness_config``.

    Returns:
        The options, defaults for any not set.

    Raises:
        ValueError: An option has a value it doesn't take.
    """
    given = {key: value for key, value in dict(config or {}).items() if key in FILE_OPTIONS}
    try:
        return FileOptions.model_validate(given)
    except ValidationError as exc:
        problems = [
            f"{'.'.join(str(part) for part in error['loc']) or 'harness_config'}: "
            + str(error["msg"]).removeprefix("Value error, ")
            for error in exc.errors()
        ]
        raise ValueError("; ".join(problems)) from None


@dataclass(frozen=True)
class LoopHarness:
    """A project Harness that names a built-in loop with its options (``loop:``).

    It has no code of its own, so it is never pushed: each Agent that names it
    runs the loop with these options, which are part of the Agent's hash.
    """

    name: str
    version: str
    description: str
    loop: Literal["native", "claude-code", "codex", "self"]
    options: dict[str, Any]

    @property
    def content_hash(self) -> str:
        """The digest of the loop and its options.

        Returns:
            ``sha256:...``.
        """
        from plural.common import content_hash

        return content_hash({"loop": self.loop, "options": self.options})

    def check(self) -> None:
        """Validate the options as the loop reads them.

        Raises:
            ValueError: When the loop doesn't take an option, or one is out of range.
        """
        if self.loop == "native":
            unknown = sorted(set(self.options) - FILE_OPTIONS)
            if unknown:
                raise ValueError(
                    f"the native loop takes {', '.join(sorted(FILE_OPTIONS))}, not "
                    f"{', '.join(unknown)}"
                )
            file_options(self.options)
            return
        native_only = sorted(set(self.options) & (FILE_OPTIONS - {"toolkits"}))
        if native_only:
            raise ValueError(
                f"{', '.join(native_only)} apply to the native loop; {self.loop} reads the "
                "Task's files from the workspace"
            )
        try:
            BUILTIN_HARNESSES[self.loop].options_model.model_validate(self.options)
        except ValidationError as exc:
            raise ValueError("; ".join(str(error["msg"]) for error in exc.errors())) from None

    def agent_fields(self, config: Mapping[str, Any] | None = None) -> dict[str, Any]:
        """The ``harness`` and ``harness_config`` of an Agent that names it.

        Args:
            config: The Agent's own ``harness_config``, which wins over these options.

        Returns:
            The two fields.
        """
        return {
            "harness": None if self.loop == "native" else self.loop,
            "harness_config": {**self.options, **dict(config or {})},
        }


class BuiltinHarnessOptions(FrozenModel):
    """Shared options accepted by every built-in Harness."""

    toolkits: tuple[Literal["pdf_viewer"], ...] = Field(
        default=(),
        description="Tool kits the CLI gets over MCP, such as pdf_viewer.",
    )

    version: str | None = Field(
        default=None,
        description="Override the release-pinned CLI version, such as 1.2.3.",
        # A release number only: setup installs it as root, so an npm alias,
        # URL, or path here would install someone else's package.
        pattern=r"^[0-9]+(\.[0-9]+){0,3}([-+.][0-9A-Za-z]+([.-][0-9A-Za-z]+)*)?$",
    )
    config: dict[str, Any] | None = Field(
        default=None,
        description="Native CLI config as an inline mapping. File paths are loaded first.",
    )


class ClaudeCodeOptions(BuiltinHarnessOptions):
    """Options for the Claude Code built-in."""

    reasoning_effort: Literal["low", "medium", "high"] | None = Field(
        default=None,
        description="Claude Code reasoning effort. Omitted values use the CLI default.",
    )
    permission_mode: Literal["acceptEdits", "bypassPermissions", "default", "plan"] | None = Field(
        default=None,
        description="Claude Code permission mode.",
    )
    max_turns: int | None = Field(
        default=None,
        gt=0,
        description="Maximum Claude Code turns for one Trial.",
    )


def _without_cli_options(schema: dict[str, Any]) -> None:
    properties = schema.get("properties")
    if isinstance(properties, dict):
        for name in ("toolkits", "version", "config"):
            properties.pop(name, None)


class SelfLoopOptions(BuiltinHarnessOptions):
    """Options for ``harness: self``. The loop itself is the Agent's to change."""

    model_config = ConfigDict(json_schema_extra=_without_cli_options)

    reflection: bool = Field(
        default=True,
        description="Write a short journal entry in /memory/journal/ at the end of each segment.",
    )
    reflection_turns: int = Field(
        default=2, ge=1, le=5, description="The most model calls the journal entry may take."
    )
    reflection_max_tokens: int = Field(
        default=600, ge=64, le=4000, description="The most tokens each of those calls may write."
    )
    reflection_seconds: float = Field(
        default=60.0,
        ge=10.0,
        le=600.0,
        description="Seconds kept back from the segment's time for the journal entry.",
    )
    check_timeout_seconds: float = Field(
        default=30.0,
        ge=5.0,
        le=120.0,
        description="How long a new harness.py has to import and instantiate in its check.",
    )
    probation_turns: int = Field(
        default=3,
        ge=1,
        le=20,
        description=(
            "Model calls a new loop must make without raising before it becomes the last "
            "good version. One that raises sooner is marked bad."
        ),
    )
    tools: Literal["full", "minimal"] = Field(
        default="full",
        description=(
            "The seed's own tools. full: files, run, web_fetch and reload_harness. minimal: "
            "no web_fetch, for an Agent that should build the tools it needs."
        ),
    )

    @model_validator(mode="after")
    def _own_options(self) -> SelfLoopOptions:
        if self.toolkits:
            raise ValueError("harness: self carries no tool kits")
        if self.config is not None:
            raise ValueError("harness: self has no CLI config")
        if self.version not in (None, SELF_LOOP_VERSION):
            raise ValueError(f"harness: self is version {SELF_LOOP_VERSION}")
        return self


class CodexOptions(BuiltinHarnessOptions):
    """Options for the Codex built-in."""

    reasoning_effort: Literal["low", "medium", "high"] | None = Field(
        default=None,
        description="Codex reasoning effort. Omitted values use the CLI default.",
    )
    sandbox: Literal["read-only", "workspace-write", "danger-full-access"] | None = Field(
        default=None,
        description="Codex sandbox mode inside the Runtime.",
    )


@dataclass(frozen=True)
class BuiltinHarnessSpec:
    """One built-in vendor Harness."""

    name: str
    description: str
    options_model: type[BuiltinHarnessOptions]
    pinned_version: str
    supported_models: tuple[str, ...]
    capabilities: frozenset[HarnessCapability]
    npm_package: str | None = None
    secret_names: tuple[str, ...] = _ORCHESTRATED_SECRETS
    environment_names: tuple[str, ...] = _ORCHESTRATED_ENVIRONMENT
    requirements: tuple[str, ...] = (
        "Network access so the Runtime can install the pinned CLI",
        "Job(client=...) or Job(api_key=...) for model authentication",
    )
    tools: tuple[str, ...] = ()
    """The CLI's own tools at ``pinned_version``, by the names its hooks report."""
    supports_resume: bool = False
    """Whether Plural can hand the CLI a history as its own session."""
    context_strategies: tuple[ContextStrategy, ...] = ()
    """The context policies an Agent may choose for the CLI. A vendor CLI manages its
    own context, so only ``none``."""


BUILTIN_HARNESSES: dict[str, BuiltinHarnessSpec] = {
    "claude-code": BuiltinHarnessSpec(
        name="claude-code",
        description="Anthropic Claude Code CLI. Plural installs the pinned CLI in the Runtime.",
        options_model=ClaudeCodeOptions,
        pinned_version="2.1.236",
        supported_models=("anthropic/*",),
        capabilities=_CODE_CAPABILITIES,
        npm_package="@anthropic-ai/claude-code",
        tools=(
            "Bash",
            "BashOutput",
            "Edit",
            "Glob",
            "Grep",
            "KillShell",
            "NotebookEdit",
            "Read",
            "Task",
            "TodoWrite",
            "WebFetch",
            "WebSearch",
            "Write",
        ),
        supports_resume=True,
        context_strategies=("none",),
    ),
    "codex": BuiltinHarnessSpec(
        name="codex",
        description="OpenAI Codex CLI. Plural installs the pinned CLI in the Runtime.",
        options_model=CodexOptions,
        pinned_version="0.153.2",
        supported_models=("openai/*",),
        capabilities=_CODE_CAPABILITIES,
        npm_package="@openai/codex",
        tools=("apply_patch", "shell", "update_plan", "view_image", "web_search"),
        context_strategies=("none",),
    ),
    SELF_LOOP: BuiltinHarnessSpec(
        name=SELF_LOOP,
        description=(
            "The Agent's own loop, kept in its Volume at /memory/harness/harness.py, "
            "starting from Plural's seed loop."
        ),
        options_model=SelfLoopOptions,
        pinned_version=SELF_LOOP_VERSION,
        supported_models=("*",),
        capabilities=frozenset(
            {
                HarnessCapability.SHELL,
                HarnessCapability.FILE_READ,
                HarnessCapability.FILE_EDIT,
                HarnessCapability.CODE_EXECUTION,
                HarnessCapability.PERSISTENCE,
            }
        ),
        requirements=(
            "volume: true on the Agent",
            "Job(client=...) or Job(api_key=...) for model authentication",
        ),
        tools=SELF_LOOP_TOOLS,
        context_strategies=("window", "summarize", "none"),
    ),
}
_BUILTIN_CLASSES = {
    "claude-code": "vendor_harnesses.py:ClaudeCodeHarness",
    "codex": "vendor_harnesses.py:CodexHarness",
    SELF_LOOP: "self_loop.py:SelfLoop",
}


def list_builtin_harnesses() -> tuple[BuiltinHarnessSpec, ...]:
    """Return built-in Harnesses in stable name order."""
    return tuple(BUILTIN_HARNESSES[name] for name in BUILTIN_HARNESS_NAMES)


def get_builtin(name: str) -> BuiltinHarnessSpec:
    """Return one built-in spec.

    Raises:
        ValueError: If the name is not a built-in Harness.
    """
    spec = BUILTIN_HARNESSES.get(name)
    if spec is None:
        available = ", ".join(BUILTIN_HARNESS_NAMES)
        raise ValueError(
            f"Unknown built-in Harness {name!r}.\n"
            f"Available names: {available}.\n"
            "Omit harness to use Plural's native loop, or pass a custom Harness(...)."
        )
    return spec


def builtin_schema(name: str) -> dict[str, Any]:
    """Return the JSON Schema for one built-in's accepted kwargs."""
    spec = get_builtin(name)
    schema = spec.options_model.model_json_schema()
    schema["title"] = spec.name
    schema["description"] = spec.description
    schema["x-pinned-version"] = spec.pinned_version
    schema["x-supported-models"] = list(spec.supported_models)
    return schema


def model_supported(model: str, patterns: tuple[str, ...]) -> bool:
    """Return whether a catalog model ID matches a built-in's supported patterns."""
    for pattern in patterns:
        if pattern == "*":
            return True
        if pattern.endswith("/*") and model.startswith(pattern[:-1]):
            return True
        if model == pattern:
            return True
    return False


def normalize_config(value: Any, *, root: Path | None = None) -> dict[str, Any] | None:
    """Load a native config from a mapping, JSON text, or file path."""
    if value is None:
        return None
    if isinstance(value, dict):
        return dict(value)
    if not isinstance(value, str):
        raise ValueError("harness_config.config must be a mapping, JSON object, or file path")
    text = value.strip()
    if not text:
        return None
    if text[0] in "{[":
        loaded = json.loads(text)
        if not isinstance(loaded, dict):
            raise ValueError("harness_config.config JSON must be an object")
        return loaded
    path = Path(text).expanduser()
    if not path.is_absolute():
        path = (root or Path.cwd()) / path
    path = path.resolve()
    if not path.is_file():
        raise ValueError(f"harness_config.config file not found: {path}")
    raw = path.read_text(encoding="utf-8")
    if path.suffix.lower() in {".json"} or raw.lstrip().startswith("{"):
        loaded = json.loads(raw)
    else:
        import yaml

        loaded = yaml.safe_load(raw)
    if not isinstance(loaded, dict):
        raise ValueError(f"harness_config.config file must contain a mapping: {path}")
    return loaded


def normalize_kwargs(
    name: str,
    kwargs: dict[str, Any] | None,
    *,
    root: Path | None = None,
) -> dict[str, Any]:
    """Validate and normalize kwargs for a built-in Harness.

    Returns:
        A JSON-ready mapping that always includes the resolved CLI version.
    """
    spec = get_builtin(name)
    payload = dict(kwargs or {})
    if "config" in payload:
        payload["config"] = normalize_config(payload["config"], root=root)
    try:
        options = spec.options_model.model_validate(payload)
    except ValidationError as exc:
        raise ValueError(f"Invalid harness_config for {name!r}: {exc}") from exc
    normalized = options.model_dump(mode="json", exclude_none=True)
    normalized["version"] = options.version or spec.pinned_version
    return normalized


def resolve_builtin_package(name: str, kwargs: dict[str, Any] | None = None) -> HarnessPackage:
    """Build the runnable package for a validated built-in Harness."""
    spec = get_builtin(name)
    options = normalize_kwargs(name, kwargs)
    version = str(options["version"])
    source = Path(__file__).parent
    definition = HarnessProtocol(
        name=spec.name,
        revision=version,
        description=spec.description,
        implementation="runnable",
        command=("python", "-m", "plural.harness.class_runner", _BUILTIN_CLASSES[name]),
        setup=(("python", "install.py", spec.name, version),) if spec.npm_package else (),
        requirements=spec.requirements,
        capabilities=spec.capabilities,
        supported_models=spec.supported_models,
        auth_modes=("environment", "none"),
        secret_names=spec.secret_names,
        environment_names=spec.environment_names,
        outputs=(FileDeclaration(path="result.json"),),
        artifacts=(
            # The self loop writes no trajectory: agent.complete records its model calls
            # in the episode instead.
            FileDeclaration(path="trajectory.jsonl", required=name != SELF_LOOP),
            FileDeclaration(path="logs.txt", required=False),
            *(
                (FileDeclaration(path="episode.jsonl", required=False),)
                if name == SELF_LOOP
                else ()
            ),
        ),
        trajectory_path="trajectory.jsonl",
    )
    return HarnessPackage(
        definition=definition,
        source=PackageSource(
            kind="local",
            uri=str(source),
            digest=source_digest(source),
            trusted=True,
        ),
    )


def package_tools(package: HarnessPackage) -> tuple[tuple[str, ...], bool]:
    """The tools a Harness brings itself, and whether it continues a history natively.

    A built-in's come from its pinned list, so its package hash stays the same;
    every other Harness declares them on its protocol.

    Returns:
        ``(tool names, supports_resume)``.
    """
    definition = package.definition
    command = " ".join(definition.command)
    for name, reference in _BUILTIN_CLASSES.items():
        if reference in command:
            spec = BUILTIN_HARNESSES[name]
            return spec.tools, spec.supports_resume
    if definition.command[:2] == ("python", "native_runner.py"):
        # The native loop replays any history it is given. It brings tools of its own
        # only in an Environment with no Apps.
        return tuple(item.name for item in definition.tools), True
    return tuple(item.name for item in definition.tools), definition.supports_resume


NATIVE_CONTEXT_STRATEGIES: tuple[ContextStrategy, ...] = CONTEXT_STRATEGIES
"""The context policies the native loop carries out."""


def package_context_strategies(package: HarnessPackage) -> tuple[ContextStrategy, ...]:
    """The context policies a Harness's loop carries out, which an Agent may choose.

    The native loop's and a built-in's are fixed here, so their package hashes stay
    the same; every other Harness declares them on its protocol.

    Returns:
        The strategies, empty when the Agent may set no context policy.
    """
    definition = package.definition
    command = " ".join(definition.command)
    for name, reference in _BUILTIN_CLASSES.items():
        if reference in command:
            return BUILTIN_HARNESSES[name].context_strategies
    if definition.command[:2] == ("python", "native_runner.py"):
        return NATIVE_CONTEXT_STRATEGIES
    return definition.context_strategies


def legacy_declared_harness_error(name: str) -> ValueError:
    """Return the migration error for an old declared-only vendor Harness."""
    if name in BUILTIN_HARNESSES:
        return ValueError(
            f"Harness {name!r} is a built-in now.\n"
            f"Attach it with Agent(harness={name!r}) or YAML harness: {name}.\n"
            "Use Harness(...) only for a custom executable loop."
        )
    return ValueError(
        f"Harness {name!r} is no longer a declared-only vendor recipe and is not a built-in.\n"
        f"Available built-ins: {', '.join(BUILTIN_HARNESS_NAMES)}.\n"
        "Use Harness(...) for a custom executable loop."
    )


def summarize_builtin(spec: BuiltinHarnessSpec) -> dict[str, Any]:
    """Return a CLI-safe summary of one built-in."""
    return {
        "name": spec.name,
        "description": spec.description,
        "version": spec.pinned_version,
        "supported_models": list(spec.supported_models),
        "capabilities": sorted(item.value for item in spec.capabilities),
    }


__all__ = [
    "BUILTIN_HARNESSES",
    "BUILTIN_HARNESS_NAMES",
    "BuiltinHarnessOptions",
    "BuiltinHarnessSpec",
    "ClaudeCodeOptions",
    "CodexOptions",
    "LEGACY_DECLARED_HARNESS_NAMES",
    "SELF_LOOP",
    "SelfLoopOptions",
    "builtin_schema",
    "get_builtin",
    "legacy_declared_harness_error",
    "list_builtin_harnesses",
    "model_supported",
    "normalize_config",
    "normalize_kwargs",
    "package_tools",
    "resolve_builtin_package",
    "summarize_builtin",
]
