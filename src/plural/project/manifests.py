"""Schemas for the files a Plural project keeps on disk.

Each resource kind has exactly one manifest format. A manifest field that means
the same thing as an SDK field uses the SDK type, so defaults and validation are
defined once. The only manifest-specific fields are references: other resources
by name, Python behavior as ``file.py:Object``, and files by a path relative to
the manifest.

Verifiers and Agents have no manifest model of their own: their manifests are
the public :mod:`plural.verifiers` and :class:`plural.Agent` fields, with a
Verifier ``check`` written as ``verify.py:function`` and an Agent ``harness``
written as a Harness name.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from plural._renamed import refuse_renamed_keys
from plural.common import ContextStrategy, HarnessTool
from plural.environments.definition import (
    Clock,
    EnvironmentResource,
    Every,
    ExecutionLimits,
    Guardrail,
    HarnessPolicy,
    Horizon,
    Party,
    Wake,
)
from plural.tasks import BenchmarkRelease, without_reset_options

PROJECT_SCHEMA_VERSION: Literal[1] = 1
LOCK_VERSION: Literal[1] = 1


class ManifestModel(BaseModel):
    """Strict base: unknown keys are errors, never silently ignored."""

    model_config = ConfigDict(frozen=True, extra="forbid")


class ProjectManifest(ManifestModel):
    """``project.yaml``: project identity and the layout version it follows."""

    schema_version: Literal[1] = PROJECT_SCHEMA_VERSION
    name: str = Field(min_length=1)
    description: str = ""


class AppManifest(ManifestModel):
    """One entry of ``apps`` in ``environment.yaml``.

    Give exactly one of:

    - ``python``: an App class, ``apps/crm.py:CRM``, built with ``config``.
    - ``mcp``: the settings of :meth:`plural.App.mcp`, such as ``server``,
      ``command``, or ``url``, ``headers``, ``tools``, ``reset``, and ``credentials``.
    - ``openapi`` or ``replay``: the settings of the matching
      :class:`plural.App` factory.
    """

    name: str | None = None
    python: str | None = None
    config: dict[str, Any] = Field(default_factory=dict)
    mcp: dict[str, Any] | None = None
    openapi: dict[str, Any] | None = None
    replay: dict[str, Any] | None = None

    @model_validator(mode="after")
    def _one_source(self) -> AppManifest:
        given = [key for key in ("python", "mcp", "openapi", "replay") if getattr(self, key)]
        if len(given) != 1:
            raise ValueError(
                "an App needs exactly one of python, mcp, openapi, or replay"
                + (f"; got {', '.join(given)}" if given else "")
            )
        if not self.python and not self.name:
            raise ValueError(f"a {given[0]} App needs a name")
        if self.config and not self.python:
            raise ValueError("config applies to a python App; put settings under its kind")
        return self

    @property
    def kind(self) -> str:
        """Which source builds this App."""
        return next(key for key in ("python", "mcp", "openapi", "replay") if getattr(self, key))


class EnvironmentManifest(ManifestModel):
    """``environment.yaml``: identity, Apps, resources, runtime, and settings.

    ``python`` names either an App class, for an Environment of one Python App,
    or an Environment subclass whose hooks, such as ``on_step``, span the Apps
    listed in ``apps``. ``runtime`` takes the keyword arguments of the matching
    ``Runtime`` preset (``Runtime.docker()``, ``Runtime.local()``, or
    ``Runtime.daytona()``), selected by its ``provider``, or another catalog
    provider's settings. ``ref`` records the project Runtime the settings were
    copied from by `plural runtime use`.
    """

    name: str = Field(min_length=1)
    version: str = "0.1.0"
    description: str = ""
    overview: str = ""
    python: str | None = None
    apps: list[AppManifest] = Field(default_factory=list)
    readme: str | None = "README.md"
    resources: list[str | EnvironmentResource] = Field(default_factory=list)
    runtime: dict[str, Any] = Field(default_factory=lambda: {"provider": "docker"})
    harness_policy: HarnessPolicy = Field(default_factory=HarnessPolicy)
    limits: ExecutionLimits = Field(default_factory=ExecutionLimits)
    party: Party | None = Field(
        default=None,
        description=(
            "How many Agents share each episode, such as {min: 2, max: 8} for poker, or one "
            "number for an exact size. Leave it out for an Environment one Agent works alone."
        ),
    )
    clock: Clock | None = Field(
        default=None,
        description=(
            "Simulated time, such as {unit: day, start: 1}. The Environment then offers a "
            "wait action, and its Apps' scheduled events happen as time passes."
        ),
    )
    horizon: Horizon | None = Field(
        default=None,
        description="When the episode ends on its own, such as {sim_time: 365}.",
    )
    wake: Wake | None = Field(
        default=None,
        description=(
            "Run in real time, such as {every: 30m, at: ['09:35'], timezone: "
            "America/New_York}. The built-in wait sleeps until an App's event, these times, "
            "the Agent's own wake_me, or the session's end."
        ),
    )
    autonomous: bool = Field(
        default=False,
        description="Keep the Agent going: a reply with no tool call waits. Needs a clock or wake.",
    )
    allow_finish: bool | None = Field(
        default=None,
        description="Whether the Agent may end the episode. Unset: unless autonomous.",
    )
    checkpoint_every: Every | None = Field(
        default=None,
        description="Save a run checkpoint this often, such as {sim_time: 10} or {steps: 50}.",
    )
    guardrails: list[Guardrail] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)
    reference: str | None = Field(
        default=None,
        pattern=r"^[\w./-]+\.py:[A-Za-z_]\w*$",
        description=(
            "A policy that solves every Task in this Environment, such as "
            "reference.py:solve. `plural task validate` runs it as the reference probe, "
            "calling it with the Task and the episode. It never reaches the Agent and is "
            "not part of the Environment's identity."
        ),
    )

    @model_validator(mode="before")
    @classmethod
    def _moved_fields(cls, value: Any) -> Any:
        if isinstance(value, dict):
            if "secrets" in value:
                raise ValueError(
                    "secrets moved onto Apps: list each secret under the App that uses it, "
                    "such as apps: [{name: crm, mcp: {url: ..., secrets: [CRM_TOKEN]}}], "
                    "or as App.secrets on a Python App"
                )
            if "reset_command" in value:
                raise ValueError(
                    "reset_command moved onto Apps: give an MCP App a reset command, or "
                    "override App.reset() in Python"
                )
        return value


class TaskManifest(ManifestModel):
    """``task.yaml``: instructions, one Environment, and its Verifiers."""

    name: str = Field(min_length=1)
    title: str | None = Field(
        default=None,
        min_length=1,
        description="Display name in the hosted project. Defaults to name.",
    )
    version: str = "0.1.0"
    instructions: str = "instruction.md"
    environment: str = Field(min_length=1)
    verifiers: list[str] = Field(default_factory=list)
    """This Task's own Verifiers. Its Benchmark's ``verifiers`` grade it too."""
    resources: list[str] = Field(default_factory=lambda: ["resources"])
    goals: list[str] = Field(default_factory=list)
    info: Any = None
    metadata: dict[str, Any] = Field(default_factory=dict)
    initial_state: dict[str, Any] = Field(default_factory=dict)
    expected: Any = Field(
        default=None,
        description="The answer key Verifiers read as episode.expected. Never shown to the "
        "Agent, unlike info and metadata.",
    )
    from_checkpoint: str | None = Field(
        default=None,
        description="TRIAL/NAME: start each episode from a checkpoint saved with plural trial "
        "checkpoint, instead of from a reset.",
    )
    seat_instructions: dict[str, str] = Field(
        default_factory=dict,
        description=(
            "For an Environment with a party: what one seat alone is told after the Task's "
            "instructions, keyed seat_1, seat_2, and so on."
        ),
    )
    party_size: int | None = Field(
        default=None,
        ge=2,
        le=100,
        description="For an Environment with a party: how many Agents play, pinned. A "
        "Benchmark needs it, so every Agent is ranked on the same game.",
    )
    competitive: bool = Field(
        default=False,
        description="For an Environment with a party: whether the seats play against each "
        "other. A Benchmark then fixes its opponents and refuses a shared party.",
    )
    reference: str | None = Field(
        default=None,
        pattern=r"^[\w./-]+\.py:[A-Za-z_]\w*$",
        description=(
            "A policy that solves this Task, such as reference.py:solve, in place of the "
            "Environment's. `plural task validate` runs it as the reference probe, calling it "
            "with the Task and the episode. It never reaches the Agent and is not part of "
            "the Task's identity."
        ),
    )

    @model_validator(mode="before")
    @classmethod
    def _removed_fields(cls, value: Any) -> Any:
        if not isinstance(value, dict):
            return value
        refuse_renamed_keys(value, {"party": "party_size"}, "Task")
        return without_reset_options(dict(value), value.get("name"))


class HarnessManifest(ManifestModel):
    """``harness.yaml``: identity and configuration for one Harness.

    Either ``python`` names a Harness subclass, which holds the interaction loop,
    or ``loop`` names a built-in loop with its options. Identity comes from this
    file, so the class does not repeat ``name`` or ``version``.
    """

    name: str = Field(min_length=1, description="The folder name under harnesses/.")
    version: str = Field(default="0.1.0", description="A semantic version, such as 1.2.0.")
    description: str = Field(default="", description="One line on what the loop is for.")
    python: str | None = Field(
        default=None,
        min_length=1,
        description="The Harness subclass, as file.py:ClassName, relative to this folder.",
    )
    loop: Literal["native", "claude-code", "codex", "self"] | None = Field(
        default=None,
        description="A built-in loop in place of python: native, claude-code, codex, or "
        "self (the Agent's own loop from its Volume, which needs volume: true). Each Agent "
        "that names this Harness runs that loop with these options.",
    )
    config: dict[str, Any] = Field(
        default_factory=dict,
        description="Settings the class reads as self.config, or, with loop, the built-in "
        "loop's own options. Any JSON-compatible values.",
    )
    toolkits: list[Literal["pdf_viewer"]] = Field(
        default_factory=list,
        description="With loop, tool kits the loop carries, such as pdf_viewer.",
    )
    files: Literal["workspace", "attach"] | None = Field(
        default=None,
        description="With loop: native, attach puts the Task's files in the first message.",
    )
    pdf_as: Literal["file", "images"] | None = Field(
        default=None,
        description="With files: attach, images sends each PDF page as an image.",
    )
    dpi: int | None = Field(default=None, description="With pdf_as: images, the resolution.")
    readme: str | None = Field(
        default="README.md",
        description="A Markdown file in this folder shown as the Harness overview. Left "
        "at the default, a missing file is skipped.",
    )
    tools: list[HarnessTool] = Field(
        default_factory=list,
        description="The tools the loop brings itself, such as bash or edit: a name, or "
        "{name, description}. Overrides the class's tools().",
    )
    supports_resume: bool = Field(
        default=False,
        description="Whether the loop reads environment.resume and continues a history "
        "as its own conversation, when a fork starts it mid-episode.",
    )
    context_strategies: list[ContextStrategy] | None = Field(
        default=None,
        description="The context policies the loop carries out, which an Agent chooses "
        "in harness_config.context: window, summarize, none. Overrides the class's "
        "context_strategies().",
    )

    @model_validator(mode="after")
    def _python_or_loop(self) -> HarnessManifest:
        if (self.python is None) == (self.loop is None):
            raise ValueError("set python: to a Harness subclass, or loop: to a built-in loop")
        given = [
            key
            for key in ("toolkits", "files", "pdf_as", "dpi")
            if getattr(self, key) not in (None, [])
        ]
        if self.python is not None and given:
            raise ValueError(f"{', '.join(given)} apply to a Harness with loop:")
        return self

    def loop_options(self) -> dict[str, Any]:
        """The ``harness_config`` an Agent that names this ``loop:`` Harness runs with.

        Returns:
            ``config`` with the tool kits and file options this file sets.
        """
        options = dict(self.config)
        for key in ("toolkits", "files", "pdf_as", "dpi"):
            value = getattr(self, key)
            if value not in (None, []):
                options[key] = value
        return options


class BenchmarkManifest(BenchmarkRelease):
    """``benchmark.yaml``: Task references plus release and scoring rules.

    ``purpose`` is the Benchmark's motivation. It ranks on the Verifier-derived
    ``score`` unless ``primary_metric`` names a metric; step rewards never contribute.
    """

    name: str = Field(min_length=1)
    title: str | None = Field(
        default=None,
        min_length=1,
        description="Display name in the hosted project. Defaults to name.",
    )
    version: str = "0.1.0"
    description: str = ""
    tasks: list[str] = Field(default_factory=list)
    verifiers: list[str] = Field(default_factory=list)
    """Verifiers that grade every Task, by name; a Task lists only its extras."""
    primary_metric: str = "score"
    """What the leaderboard ranks on: ``score``, a built-in metric, or a check a
    Verifier grades."""
    heldout: list[str] = Field(default_factory=list)
    """Tasks kept back for confirmation. ``plural run --benchmark`` leaves them out,
    and every run that includes them is counted as a peek."""
    metadata: dict[str, Any] = Field(default_factory=dict)


class LockEntry(ManifestModel):
    """One resolved resource: its local identity and, once pushed, its revision."""

    version: str | None = None
    number: int | None = None
    content_hash: str
    package_digest: str | None = None
    dependencies: list[str] = Field(default_factory=list)
    resource_id: str | None = None
    revision_id: str | None = None


class LockFile(ManifestModel):
    """``plural.lock``: resolved dependency revisions and content hashes.

    Hosted identifiers belong to ``project_id``. Entries recorded for another
    hosted project are never used as dependency pins.
    """

    lock_version: Literal[1] = LOCK_VERSION
    project_id: str | None = None
    resources: dict[str, LockEntry] = Field(default_factory=dict)


class ProjectBinding(ManifestModel):
    """``.plural/project.json``: the hosted project this checkout pushes to."""

    api_url: str
    account_id: str | None = None
    project_id: str
    project_slug: str
    project_name: str = ""


def read_yaml_mapping(path: Path) -> dict[str, Any]:
    """Read one YAML file that must contain a mapping.

    Returns:
        The parsed mapping.

    Raises:
        ValueError: When the file is not valid YAML or not a mapping.
    """
    try:
        value = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise ValueError(f"{path} is not valid YAML: {exc}") from exc
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ValueError(f"{path} must contain a YAML mapping")
    return dict(value)


def write_yaml(path: Path, payload: Any, *, header: str = "") -> None:
    """Write deterministic, human-editable YAML."""
    if isinstance(payload, BaseModel):
        payload = payload.model_dump(mode="json", exclude_defaults=False)
    path.parent.mkdir(parents=True, exist_ok=True)
    text = yaml.safe_dump(payload, sort_keys=False, allow_unicode=True)
    path.write_text(header + text, encoding="utf-8")


def validation_problems(exc: ValidationError) -> list[str]:
    """Turn a Pydantic error into ``field: message`` lines a person can act on.

    Returns:
        One line per failed field.
    """
    problems = []
    for error in exc.errors():
        location = ".".join(str(part) for part in error.get("loc", ()) if part != "__root__")
        message = str(error.get("msg", "invalid value")).removeprefix("Value error, ")
        if error.get("type") == "missing":
            message = "is required"
        elif error.get("type") == "extra_forbidden":
            message = "is not a recognized field"
        problems.append(f"{location}: {message}" if location else message)
    return problems


__all__ = [
    "LOCK_VERSION",
    "PROJECT_SCHEMA_VERSION",
    "BenchmarkManifest",
    "EnvironmentManifest",
    "HarnessManifest",
    "LockEntry",
    "LockFile",
    "ManifestModel",
    "ProjectBinding",
    "ProjectManifest",
    "TaskManifest",
    "read_yaml_mapping",
    "validation_problems",
    "write_yaml",
]
