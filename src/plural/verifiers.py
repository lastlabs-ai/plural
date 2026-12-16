"""First-class Verifier definitions."""

from __future__ import annotations

import hashlib
import inspect
import json
import math
import re
import shlex
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Any, Literal, get_args

from pydantic import (
    BeforeValidator,
    ConfigDict,
    Field,
    PrivateAttr,
    SerializerFunctionWrapHandler,
    ValidationInfo,
    field_serializer,
    model_serializer,
    model_validator,
)

from plural._renamed import (
    module_getattr,
    refuse_renamed_keys,
    removed_attribute,
    renamed_attribute,
)
from plural.apps.definition import SecretReference
from plural.calibration import CalibrationBar
from plural.catalog import ModelCatalog
from plural.common import FrozenModel, described
from plural.environments.definition import Every
from plural.identity import revision_hash
from plural.metrics import Aggregate, Direction, MetricSpec, SeatAggregate
from plural.rewards import HindsightVerifier
from plural.sandbox.models import (
    RUNTIME_RENAMES,
    NetworkMode,
    ResourceRequirements,
    runtime_hash_payload,
)

NO_REWARD_SCORE = (
    "rewards never become a score: they are only for training Jobs. Score the finished "
    "episode with a check, such as run: verify.py"
)


class VerifierRuntime(FrozenModel):
    """Machine for a verifier that needs its own sandbox.

    The default runs in the Task Environment. Set a provider, image, network,
    resource limit, or timeout to use a different machine.
    """

    provider: str = Field(default="docker", min_length=1)
    image: str | None = None
    network: NetworkMode = NetworkMode.PUBLIC
    allowed_hosts: tuple[str, ...] = Field(default=())
    compute: ResourceRequirements = Field(
        default_factory=ResourceRequirements,
    )
    timeout_seconds: float = Field(default=60, gt=0)

    network_allowlist = renamed_attribute("network_allowlist", "allowed_hosts")
    resources = renamed_attribute("resources", "compute")

    @model_validator(mode="before")
    @classmethod
    def _renamed_fields(cls, value: Any) -> Any:
        return refuse_renamed_keys(value, RUNTIME_RENAMES, "VerifierRuntime")

    @model_validator(mode="after")
    def _network(self) -> VerifierRuntime:
        if self.allowed_hosts and self.network is not NetworkMode.ALLOWLIST:
            raise ValueError(
                "Cannot create VerifierRuntime.\n"
                f"allowed_hosts is set but network={self.network.value!r}.\n"
                "Set network='allowlist' or remove allowed_hosts."
            )
        return self


def _legacy_runtime_keys(payload: dict[str, Any]) -> dict[str, Any]:
    runtime = payload.get("runtime")
    if isinstance(runtime, dict):
        payload["runtime"] = runtime_hash_payload(runtime)
    return payload


def runtime_is_custom(runtime: VerifierRuntime) -> bool:
    """Return whether this runtime names its own machine.

    Docker, public network, and a 60 second timeout, with no image or resource
    limits, is the default and runs in the Task Environment.

    Returns:
        True when any runtime field differs from that default.
    """
    return bool(
        runtime.image
        or runtime.network is not NetworkMode.PUBLIC
        or runtime.allowed_hosts
        or runtime.compute.configured
        or runtime.provider != "docker"
        or runtime.timeout_seconds != 60
    )


class EpisodeUsage(FrozenModel):
    """Token, turn, and cost totals captured for one completed episode."""

    turns: int = 0
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    total_tokens: int | None = None
    cost_usd: float | None = None
    """What the Agent's model calls cost."""
    environment_cost_usd: float | None = None
    """What the Environment's personas' model calls cost, never part of ``cost_usd``,
    so a profit metric can subtract what the simulated world spent. ``None`` when
    no persona called a model."""


class EpisodePersona(FrozenModel):
    """One of the Environment's personas, as a Verifier sees it.

    ``instructions`` are private like State: a Verifier and the Inspector read
    them, and the Agent never does.
    """

    name: str
    model: str = ""
    instructions: str = ""
    calls: tuple[dict[str, Any], ...] = ()
    """Each call: its ``step``, ``input``, ``output``, and ``mode``."""


StopReason = Literal[
    # The Environment ended the episode.
    "environment_terminated",
    "environment_truncated",
    # The Agent ended the episode.
    "agent_finished",
    "agent_response",
    # A Harness budget cut the episode short.
    "max_turns",
    "max_seconds",
    "max_cost",
    # The episode did not finish.
    "error",
    # The Harness ran past its time and was killed.
    "harness_timeout",
    # The Environment's horizon came: its simulated time or step count ran out.
    "horizon_reached",
    # A live run's segment ended early: the Agent reloaded its own Harness, or the
    # runner asked the Harness to stop.
    "harness_reload",
    "segment_ended",
    # Every seat whose turn it was had forfeited, so the party could not go on.
    "seat_forfeited",
    # The Agent's model budget, or its live run's, was spent: an infrastructure
    # stop, never the Agent's failure.
    "budget_exhausted",
]
STOP_REASONS: tuple[str, ...] = get_args(StopReason)


class EpisodeOutcome(FrozenModel):
    """How one episode ended.

    ``stop_reason`` is one of :data:`STOP_REASONS`. ``terminated`` means the
    Environment declared the episode over; ``truncated`` means it was cut short
    by the Environment or by a Harness budget. Neither is set when the Agent
    chose to stop, so read ``stop_reason`` to tell those cases apart.
    """

    stop_reason: Literal["", StopReason] = ""
    terminated: bool = False
    truncated: bool = False
    turns: int = 0
    total_reward = removed_attribute("total_reward", NO_REWARD_SCORE)

    @property
    def completed(self) -> bool:
        """Whether the Environment itself ended the episode."""
        return self.terminated


class AppSnapshot(FrozenModel):
    """One App at the start and end of an episode, as a Verifier sees it.

    ``initial`` and ``check`` are the App's snapshots, or ``None`` when it has
    no ``snapshot()``. ``control`` says how far they can be trusted: an
    ``owned`` or ``sandboxed`` App started from the Task's state; a ``live``
    App is shared and may have changed for other reasons.
    """

    control: Literal["owned", "sandboxed", "live", "replayed"] = "owned"
    initial: Any = None
    final: Any = None

    _query: Callable[[str, dict[str, Any]], Any] | None = PrivateAttr(default=None)

    def query(self, action: str, /, **arguments: Any) -> Any:
        """Call one of this App's read-only actions, such as ``get_record``.

        Available to function Verifiers while the Trial's Runtime is still
        running. An action that can change state is refused.

        Returns:
            The action's observation.

        Raises:
            RuntimeError: When the episode's Apps are no longer running.
        """
        if self._query is None:
            raise RuntimeError(
                "App queries are only available to function Verifiers during a Trial. "
                "Read the App's final snapshot instead."
            )
        return self._query(action, arguments)


VERIFIER_INPUT = ".plural/verifier-input.json"
"""Where a command Verifier finds its Episode, relative to its working folder."""
EPISODE_WORKSPACE = "episode-workspace"
"""Beside the Episode: the Agent's final workspace, for ``episode.workspace``."""


class EpisodeWorkspace(FrozenModel):
    """The Agent's workspace as it was when the episode ended, read-only.

    The App host snapshots the workspace after the Harness stops, so the Agent
    cannot change it afterwards. Paths are relative to the workspace, with
    ``/`` separators. Files over the snapshot cap are not there; ``skipped``
    names them.
    """

    available: bool = False
    problem: str | None = None
    skipped: tuple[str, ...] = ()
    _bundle: Path | None = PrivateAttr(default=None)
    _commit: str | None = PrivateAttr(default=None)
    _folder: Path | None = PrivateAttr(default=None)
    _files: dict[str, bytes] | None = PrivateAttr(default=None)

    @classmethod
    def from_files(cls, files: Mapping[str, bytes | str]) -> EpisodeWorkspace:
        """A workspace holding exactly these files, as for a Verifier's own tests.

        Returns:
            The workspace.
        """
        workspace = cls(available=True)
        workspace._files = {
            str(path): value.encode() if isinstance(value, str) else bytes(value)
            for path, value in files.items()
        }
        return workspace

    @classmethod
    def from_bundle(
        cls, bundle: Path, commit: str, *, skipped: Sequence[str] = ()
    ) -> EpisodeWorkspace:
        """The workspace in one commit of a Trial's ``workspace.bundle``.

        Returns:
            The workspace; its files are read on first use.
        """
        workspace = cls(available=True, skipped=tuple(skipped))
        workspace._bundle = bundle
        workspace._commit = commit
        return workspace

    @classmethod
    def from_folder(
        cls,
        folder: Path,
        *,
        available: bool = True,
        problem: str | None = None,
        skipped: Sequence[str] = (),
    ) -> EpisodeWorkspace:
        """The workspace as a folder holds it, as a Verifier in its own sandbox gets it.

        Returns:
            The workspace; its files are read on first use, never through a link.
        """
        workspace = cls(available=available, problem=problem, skipped=tuple(skipped))
        workspace._folder = Path(folder)
        return workspace

    def _all(self) -> dict[str, bytes]:
        if self._files is None:
            if self._folder is not None:
                root = self._folder
                self._files = {
                    path.relative_to(root).as_posix(): path.read_bytes()
                    for path in sorted(root.rglob("*"))
                    if not path.is_symlink() and path.is_file()
                }
            elif self._bundle is None or self._commit is None:
                self._files = {}
            else:
                from plural.snapshots import GitBundle

                self._files = GitBundle(self._bundle).files(self._commit)
        return self._files

    def files(self) -> dict[str, bytes]:
        """Every file in the workspace, by path.

        Returns:
            Each path with its bytes.
        """
        self._require()
        return dict(self._all())

    def _require(self) -> None:
        if not self.available:
            raise FileNotFoundError(
                f"The workspace was not captured: {self.problem or 'no snapshot'}."
            )

    def exists(self, path: str) -> bool:
        """Whether a file is in the workspace.

        Returns:
            True when the file was there when the episode ended.
        """
        self._require()
        return _relative(path) in self._all()

    def read_bytes(self, path: str) -> bytes:
        """One file's bytes.

        Returns:
            The file's content.

        Raises:
            FileNotFoundError: When the file was not in the workspace.
        """
        self._require()
        key = _relative(path)
        files = self._all()
        if key not in files:
            raise FileNotFoundError(f"{path} was not in the workspace when the episode ended.")
        return files[key]

    def read(self, path: str, encoding: str = "utf-8") -> str:
        """One file's text.

        Returns:
            The decoded content.
        """
        return self.read_bytes(path).decode(encoding, errors="replace")

    def list(self, pattern: str = "**/*") -> list[str]:
        """The files matching a glob: ``*`` stays in one folder, ``**/`` spans folders.

        Returns:
            Matching paths, sorted.
        """
        self._require()
        matcher = _glob(pattern)
        return [name for name in sorted(self._all()) if matcher.fullmatch(name)]


def _relative(path: str) -> str:
    while path.startswith("./"):
        path = path[2:]
    return path.lstrip("/")


def _glob(pattern: str) -> re.Pattern[str]:
    parts: list[str] = []
    index = 0
    pattern = _relative(pattern)
    while index < len(pattern):
        if pattern.startswith("**/", index):
            parts.append("(?:.*/)?")
            index += 3
        elif pattern.startswith("**", index):
            parts.append(".*")
            index += 2
        elif pattern[index] == "*":
            parts.append("[^/]*")
            index += 1
        elif pattern[index] == "?":
            parts.append("[^/]")
            index += 1
        else:
            parts.append(re.escape(pattern[index]))
            index += 1
    return re.compile("".join(parts))


class Episode(FrozenModel):
    """Completed Agent episode handed to a Verifier.

    ``apps`` holds each App's initial and final snapshots and, for function
    Verifiers, read-only ``query`` access. ``state`` is a shortcut: the one
    App's final snapshot when the Environment has one App, otherwise a mapping
    of App name to final snapshot. Neither is ever shown to the Agent.
    ``observation`` is what the Agent last saw, and ``answer`` is the final
    answer it gave, which is all there is to check in an Environment with no
    Apps. ``expected`` is the Task's answer key, which the Agent never sees.
    ``workspace`` reads the Agent's workspace as it was at the end
    (``read``, ``list``, ``exists``). ``metric_series`` holds each running
    metric's points, and ``answer`` may be ``None``: an episode that runs a
    business for a simulated year has no final answer to check.

    When several Agents share the episode, ``seats`` names them, each step in
    ``trajectory`` carries the ``seat`` that took it. Return each seat's score in
    :attr:`VerifierOutput.seats`.
    """

    observation: dict[str, Any] = Field(default_factory=dict)
    answer: Any = None
    expected: Any = None
    state: dict[str, Any] = Field(default_factory=dict)
    apps: dict[str, AppSnapshot] = Field(default_factory=dict)
    trajectory: list[Any] = Field(default_factory=list)
    artifacts: dict[str, Any] = Field(default_factory=dict)
    usage: EpisodeUsage = Field(default_factory=EpisodeUsage)
    outcome: EpisodeOutcome = Field(default_factory=EpisodeOutcome)
    seats: tuple[str, ...] = ()
    metric_series: dict[str, tuple[tuple[int, float], ...]] = Field(default_factory=dict)
    """Each running metric's points so far, ``(step, value)``, from every
    Verifier's ``measure`` hook, so ``check`` can use them."""
    personas: dict[str, EpisodePersona] = Field(default_factory=dict)
    """Each persona that was asked something, by name, with its instructions and
    calls. Never shown to the Agent."""
    rewards = removed_attribute("rewards", NO_REWARD_SCORE)
    seat_rewards = removed_attribute("seat_rewards", NO_REWARD_SCORE)
    workspace: EpisodeWorkspace = Field(default_factory=EpisodeWorkspace, exclude=True)
    """The Agent's workspace as the episode left it, read-only."""

    @classmethod
    def from_input(cls, path: str | Path = VERIFIER_INPUT) -> Episode:
        """The Episode a Verifier that runs as a command is given, with its workspace.

        A command Verifier runs in its own sandbox, where Plural writes the
        Episode to ``.plural/verifier-input.json`` and the Agent's final
        workspace beside it, so ``episode.workspace`` reads the same files a
        function Verifier's does.

        Returns:
            The Episode.
        """
        source = Path(path)
        data = json.loads(source.read_text(encoding="utf-8"))
        fields = dict(data.get("episode") or {})
        given = fields.pop("workspace", None)
        episode = cls.model_validate(fields)
        if not isinstance(given, Mapping):
            return episode
        workspace = EpisodeWorkspace.from_folder(
            source.parent / str(given.get("folder") or EPISODE_WORKSPACE),
            available=bool(given.get("available")),
            problem=given.get("problem"),
            skipped=tuple(given.get("skipped") or ()),
        )
        return episode.model_copy(update={"workspace": workspace})

    @classmethod
    def from_apps(cls, report: Mapping[str, Any], **fields: Any) -> Episode:
        """Build an Episode from the App host's ``finish`` report.

        Returns:
            The Episode, with ``state`` derived from the App snapshots.
        """
        apps = {
            str(name): AppSnapshot.model_validate(entry)
            for name, entry in report.items()
            if isinstance(entry, Mapping)
        }
        if len(apps) == 1:
            final = next(iter(apps.values())).final
            state = dict(final) if isinstance(final, Mapping) else {}
        else:
            state = {name: entry.final for name, entry in apps.items()}
        return cls(apps=apps, state=state, **fields)


@dataclass(frozen=True)
class StepTask:
    """The Task an episode is working on, as a ``reward`` hook sees it.

    ``expected`` is the Task's answer key, which the Agent never sees.
    """

    name: str = ""
    info: Any = None
    metadata: Mapping[str, Any] = field(default_factory=dict)
    expected: Any = None


@dataclass(frozen=True)
class Step:
    """One action the Agent took, as a Verifier's ``reward`` hook sees it.

    ``observation`` is what the Agent saw back; ``error`` is set instead when
    the action rejected its input. ``previous_state`` and ``current_state``
    are the acting App's snapshots around the action, or ``None`` when it does
    not snapshot on each step. ``apps`` reads any App, by name: ``state`` for
    a Python App, ``snapshot()``, and ``query(action, **arguments)`` for a
    read-only action. Nothing here reaches the Agent.

    When several Agents share the episode, ``seat`` is the one that acted and
    ``seats`` lists them all. A number a ``reward`` hook returns credits the
    acting seat; a mapping of seat to number credits each seat named, as in a
    zero-sum game.
    """

    task: StepTask
    turn: int
    app: str
    action: str
    arguments: Mapping[str, Any]
    observation: Any = None
    error: str | None = None
    previous_state: Any = None
    current_state: Any = None
    apps: Mapping[str, Any] = field(default_factory=dict)
    seat: str | None = None
    seats: tuple[str, ...] = ()
    source: Literal["agent", "environment"] = "agent"
    """What changed the State: the Agent's action, or the Environment itself."""
    now: float | None = None
    """The Environment clock's time, in its units, or ``None`` without a clock. A
    ``measure`` hook with ``every: {sim_time: ...}`` is called at each period with
    an empty ``app`` and ``action``; it reads the Apps through ``apps``."""


CheckValue = float | bool | None
"""One check's value: a number, ``True``/``False`` for a pass/fail check, or
``None`` when the check does not apply to this episode."""

_CHECK_EXAMPLE = "such as {name: tone, scale: [1, 5], levels: {1: Rude., 5: Warm.}}"
_OLD_VERIFIER_KEYS = {
    "kind": "Use type: code | judge | human (deterministic is now code, agent is now judge).",
    "criteria": f"List each criterion under checks:, {_CHECK_EXAMPLE}.",
    "rubric": f"List each criterion under checks:, {_CHECK_EXAMPLE}.",
    "metrics": (
        "List each metric under checks: a binary metric is {name, pass_fail: true}, a "
        "rating is {name, scale: [low, high]}, a number is {name, number: UNIT}, and a "
        "running metric is {name, number: UNIT, over_time: final}."
    ),
    "weight": (
        "Plural computes the score as the mean of the applicable pass_fail and scale "
        "checks, so a Verifier has no weight."
    ),
    "info": "Put the answer key in the Task's expected, or guidance in a judge's instructions.",
    "provider": "A judge calls the one model in model:, with no provider or fallbacks.",
    "fallback_models": "A judge calls the one model in model:, with no provider or fallbacks.",
    "check": "Use run:, such as run: verify.py, and list what it grades under checks:.",
    "command": "Use run:, such as run: [python, grade.py], and list what it grades under checks:.",
    "evidence": "Return evidence in the Verifier's result instead.",
    "required_artifacts": "Read the workspace from episode.workspace instead.",
}
_OLD_OUTPUT_KEYS = {
    "score": "Return checks:; Plural computes the score from the pass_fail and scale checks.",
    "scores": "Return checks:, keyed by each check's name.",
    "metrics": "Return checks:, keyed by each check's name.",
}


def _refuse_old_keys(payload: Mapping[str, Any], table: Mapping[str, str], owner: str) -> None:
    for key, instead in table.items():
        if key in payload:
            raise ValueError(f"{owner} {key} was removed. {instead}")


class Check(FrozenModel):
    """One thing a Verifier grades: a pass/fail question, a scale, or a number.

    Give exactly one of ``pass_fail: true``, ``scale: [low, high]`` (with
    ``levels`` describing its anchors), or ``number: UNIT`` (``number: true``
    for a count with no unit). Any check may be a ``gate``, which a Trial must
    pass; a ``number`` or ``scale`` gate needs a ``target`` such as ``>= 150``.

    Plural computes the score as the mean of the applicable pass/fail and scale
    checks, each scale mapped to 0 to 1. Numbers are reported with their
    targets and never averaged into the score. ``None`` means a check does not
    apply to this episode.

    A ``number`` check with ``over_time`` (``final``, ``mean``, ``min``, ``max``,
    ``auc``, ``time_to``) is filled after each step by a code Verifier's
    ``measure`` hook, and reduced to one value per Trial.

    Examples:
        >>> Check(name="price_correct", pass_fail=True, gate=True).kind
        'pass_fail'
        >>> Check(name="tone", scale=(1, 5), levels={1: "Rude.", 5: "Warm."}).normalized(4)
        0.75
    """

    name: str = Field(min_length=1, max_length=64)
    description: str = ""
    pass_fail: bool = False
    scale: tuple[float, float] | None = None
    levels: dict[int, str] = Field(default_factory=dict)
    number: str | bool | None = None
    gate: bool = False
    target: str | None = None
    direction: Direction = "higher"
    """For a number: which way is better."""
    over_time: Aggregate | None = None
    threshold: float | None = None
    """For ``over_time: time_to``: the value the series must reach."""
    seat_aggregate: SeatAggregate | None = None
    """For a number measured per seat: how the seats' values make the Trial's."""
    uses_expected: bool = False
    """For a judge's check: ask it with the Task's answer key (``expected``) in view.
    A judge's other checks never see the answer key."""

    @model_serializer(mode="wrap")
    def _compact(self, handler: SerializerFunctionWrapHandler) -> Any:
        data = handler(self)
        if isinstance(data, dict):
            for key, default in _CHECK_DEFAULTS.items():
                if data.get(key) == default:
                    data.pop(key, None)
        return data

    @model_validator(mode="before")
    @classmethod
    def _shape(cls, value: Any) -> Any:
        if not isinstance(value, dict):
            return value
        payload = dict(value)
        if "kind" in payload:
            raise ValueError(
                f"check {payload.get('name')!r} kind was removed; use pass_fail: true, "
                "scale: [low, high], or number: UNIT."
            )
        target = payload.get("target")
        if isinstance(target, (int, float)) and not isinstance(target, bool):
            payload["target"] = f"== {target}"
        return payload

    @model_validator(mode="after")
    def _valid(self) -> Check:
        given = [self.pass_fail, self.scale is not None, self.number not in (None, False)]
        if sum(given) != 1:
            raise ValueError(
                f"check {self.name!r} needs exactly one of pass_fail: true, "
                "scale: [low, high], or number: UNIT (number: true for no unit)"
            )
        if self.levels and self.scale is None:
            raise ValueError(f"check {self.name!r}: only a scale has levels")
        if self.scale is not None:
            low, high = self.scale
            outside = sorted(level for level in self.levels if not low <= level <= high)
            if outside:
                raise ValueError(
                    f"check {self.name!r}: levels {outside} are outside its scale "
                    f"{low:g} to {high:g}"
                )
        if self.over_time is not None and self.number in (None, False):
            raise ValueError(f"check {self.name!r}: only a number check is measured over time")
        if self.threshold is not None and self.over_time != "time_to":
            raise ValueError(f"check {self.name!r}: threshold is only for over_time: time_to")
        if self.seat_aggregate is not None and self.over_time is None:
            raise ValueError(
                f"check {self.name!r}: seat_aggregate is only for a number measured over time"
            )
        if self.direction != "higher" and self.number in (None, False):
            raise ValueError(f"check {self.name!r}: direction is only for a number")
        if self.uses_expected and self.number not in (None, False):
            raise ValueError(
                f"check {self.name!r}: uses_expected is for a judge's pass_fail or scale check"
            )
        _ = self.metric
        return self

    @property
    def kind(self) -> Literal["pass_fail", "scale", "number"]:
        """Which of the three kinds of check this is."""
        if self.pass_fail:
            return "pass_fail"
        return "scale" if self.scale is not None else "number"

    @property
    def unit(self) -> str | None:
        """A number check's unit, or ``None``."""
        return self.number if isinstance(self.number, str) else None

    @property
    def scored(self) -> bool:
        """Whether the check counts toward the score: pass/fail and scale checks do."""
        return self.kind != "number"

    @property
    def metric(self) -> MetricSpec:
        """The metric this check reports as, in results and reports."""
        common: dict[str, Any] = {
            "name": self.name,
            "gate": self.gate,
            "target": self.target,
            "description": self.description,
        }
        if self.kind == "pass_fail":
            return MetricSpec(kind="binary", **common)
        if self.kind == "scale":
            return MetricSpec(kind="rating", range=self.scale, **common)
        if self.over_time is not None:
            return MetricSpec(
                kind="running",
                unit=self.unit,
                direction=self.direction,
                aggregate=self.over_time,
                threshold=self.threshold,
                seat_aggregate=self.seat_aggregate,
                **common,
            )
        return MetricSpec(kind="number", unit=self.unit, direction=self.direction, **common)

    def value(self, raw: Any) -> float | None:
        """Validate one value of this check.

        Returns:
            The value as a number (``True`` is 1), or ``None`` when it does not apply.

        Raises:
            ValueError: When the value doesn't fit the check.
        """
        if raw is None:
            return None
        if isinstance(raw, bool):
            raw = float(raw)
        if not isinstance(raw, (int, float)):
            raise ValueError(f"check {self.name!r} must be a number, not {raw!r}")
        return self.metric.check_value(raw)

    def normalized(self, value: float | None) -> float | None:
        """A pass/fail or scale value mapped to 0 to 1; ``None`` for a number.

        Returns:
            The value's share of the scale, or ``None`` when it doesn't count.
        """
        if value is None or not self.scored:
            return None
        if self.scale is None:
            return float(value)
        low, high = self.scale
        return (float(value) - low) / (high - low)


_CHECK_DEFAULTS: dict[str, Any] = {
    "description": "",
    "pass_fail": False,
    "scale": None,
    "levels": {},
    "number": None,
    "gate": False,
    "target": None,
    "direction": "higher",
    "over_time": None,
    "threshold": None,
    "seat_aggregate": None,
    "uses_expected": False,
}


def scored_values(checks: Iterable[Check], values: Mapping[str, Any]) -> list[float]:
    """The applicable pass/fail and scale values, each mapped to 0 to 1.

    Returns:
        One number per check that counts toward the score and applies.
    """
    shares: list[float] = []
    for check in checks:
        share = check.normalized(values.get(check.name))
        if share is not None:
            shares.append(share)
    return shares


def score_of(shares: Sequence[float]) -> float | None:
    """The score: the mean of the applicable pass/fail and scale checks.

    Returns:
        A score from 0 to 1, or ``None`` when no pass/fail or scale check
        applies. A score is never 1.0 by default.

    Examples:
        >>> score_of([1.0, 0.0, 0.75]), score_of([])
        (0.5833333333333334, None)
    """
    return math.fsum(shares) / len(shares) if shares else None


class VerifierOutput(FrozenModel):
    """What a Verifier returns for the finished episode: a value for each of its checks.

    ``checks`` maps each check the Verifier declares to its value: ``True`` or
    ``False`` (or 1 and 0) for pass/fail, a number on the scale, or a number in
    its unit; ``None`` when it does not apply. Plural computes the score.
    ``evidence`` says what the values rest on, and ``feedback`` is a note for
    whoever reads the result.

    For a Task with seats, ``seats`` gives a seat's own value of a check where
    it differs from the episode's, such as each side's share of a deal. Each
    seat's score is computed from its values the same way.
    """

    checks: Mapping[str, CheckValue] = Field(default_factory=dict)
    evidence: tuple[str, ...] = ()
    feedback: str = ""
    seats: Mapping[str, Mapping[str, CheckValue]] = Field(default_factory=dict)

    @model_validator(mode="before")
    @classmethod
    def _old_shape(cls, value: Any) -> Any:
        if isinstance(value, Mapping):
            _refuse_old_keys(value, _OLD_OUTPUT_KEYS, "VerifierOutput")
        return value

    def validated_finite(self) -> VerifierOutput:
        """Reject non-finite values.

        Returns:
            This output when every value is finite.

        Raises:
            ValueError: When one is not.
        """
        values = [
            *self.checks.values(),
            *(value for seat in self.seats.values() for value in seat.values()),
        ]
        if any(
            isinstance(item, float) and not math.isfinite(item)
            for item in values
            if item is not None
        ):
            raise ValueError("Verifier emitted a non-finite value")
        return self


@lru_cache(maxsize=1)
def _bundled_catalog() -> ModelCatalog:
    return ModelCatalog()


def resolve_checks(output: VerifierOutput, verifier: Verifier) -> VerifierOutput:
    """Check an output against the checks its Verifier declares.

    Every check graded at the end of the episode needs a value, ``None`` where
    it does not apply; a check measured over time comes from ``measure``, not
    here. Pass/fail values become 1 and 0.

    Returns:
        The output, with each value validated.

    Raises:
        ValueError: When a check is missing, unknown, or has an invalid value.
    """
    declared = {check.name: check for check in verifier.end_checks}
    name = verifier.name
    unknown = sorted(set(output.checks) - set(declared))
    if unknown:
        raise ValueError(
            f"Verifier {name!r} returned {', '.join(map(repr, unknown))}, which it does not "
            f"grade at the end. Its checks are: {', '.join(declared) or 'none'}."
        )
    missing = [key for key in declared if key not in output.checks]
    if missing:
        raise ValueError(
            f"Verifier {name!r} returned no value for {', '.join(map(repr, missing))}. "
            "Return None for a check that does not apply."
        )
    try:
        checks = {key: declared[key].value(value) for key, value in output.checks.items()}
        seats = {}
        for seat, values in output.seats.items():
            extra = sorted(set(values) - set(declared))
            if extra:
                raise ValueError(f"seat {seat!r} has values for unknown checks {extra}")
            seats[seat] = {key: declared[key].value(value) for key, value in values.items()}
    except ValueError as exc:
        raise ValueError(f"Verifier {name!r}: {exc}") from None
    return output.model_copy(update={"checks": checks, "seats": seats})


def coerce_verifier_output(value: Any, verifier: Verifier) -> VerifierOutput:
    """Accept a VerifierOutput, or a mapping of check name to value.

    Returns:
        A validated VerifierOutput.

    Raises:
        ValueError: Naming what was wrong with the value.
    """
    if isinstance(value, Mapping):
        declared = {check.name for check in verifier.checks}
        if value and all(key in declared for key in value):
            value = {"checks": dict(value)}
        try:
            value = VerifierOutput.model_validate(value)
        except Exception as exc:
            raise ValueError(
                f"Verifier {verifier.name!r} returned an invalid result.\n"
                "Return VerifierOutput(checks={...}, evidence=[...]) or a mapping of each "
                "check's name to its value.\n"
                f"Got: {value!r}\n"
                f"Cause: {exc}"
            ) from exc
    if not isinstance(value, VerifierOutput):
        raise ValueError(
            f"Verifier {verifier.name!r} must return VerifierOutput or a mapping of check "
            f"to value.\nGot {type(value).__name__}."
        )
    return resolve_checks(value, verifier)


def _file_digest(path: Path) -> str | None:
    try:
        return f"sha256:{hashlib.sha256(path.read_bytes()).hexdigest()}"
    except OSError:
        return None


def _accepts_episode(fn: Callable[..., Any]) -> bool:
    try:
        signature = inspect.signature(fn)
    except (TypeError, ValueError):
        return True
    parameters = [
        parameter for name, parameter in signature.parameters.items() if name not in {"self", "cls"}
    ]
    if not parameters:
        return False
    if any(item.kind is inspect.Parameter.VAR_KEYWORD for item in parameters):
        return True
    first = parameters[0]
    return first.kind in {
        inspect.Parameter.POSITIONAL_ONLY,
        inspect.Parameter.POSITIONAL_OR_KEYWORD,
        inspect.Parameter.KEYWORD_ONLY,
    }


class Verifier(FrozenModel):
    """What every Verifier has: a name, a version, and the checks it grades."""

    name: str = Field(min_length=1)
    version: str = "0.1.0"
    checks: tuple[Check, ...] = ()
    """What this Verifier grades. Plural computes the score from them."""
    metadata: dict[str, Any] = Field(default_factory=dict)
    secrets: tuple[SecretReference, ...] = ()
    """Names the Job supplies to this Verifier, such as a key for a system it checks."""

    @model_validator(mode="before")
    @classmethod
    def _old_shape(cls, value: Any) -> Any:
        if not isinstance(value, dict):
            return value
        payload = dict(value)
        if str(payload.pop("schema_version", "2")) != "2":
            raise ValueError("only verifier schema version 2 is supported")
        refuse_removed_keys(payload)
        return payload

    @model_validator(mode="after")
    def _valid_checks(self) -> Verifier:
        from plural.common import semantic_version

        semantic_version(self.version)
        names = [check.name for check in self.checks]
        repeated = sorted({name for name in names if names.count(name) > 1})
        if repeated:
            raise ValueError(
                f"Verifier {self.name!r} lists check {', '.join(repeated)} more than once"
            )
        keyed = [check.name for check in self.checks if check.uses_expected]
        if keyed and getattr(self, "type", "judge") != "judge":
            raise ValueError(
                f"Verifier {self.name!r}: uses_expected on {', '.join(keyed)} is for a judge's "
                "checks. Code reads the answer key as episode.expected; a person sees the Task."
            )
        return self

    @property
    def grades(self) -> bool:
        """Whether this Verifier grades the finished episode."""
        return True

    @property
    def end_checks(self) -> tuple[Check, ...]:
        """The checks graded once the episode is over, not measured over time."""
        return tuple(check for check in self.checks if check.over_time is None)

    @property
    def metric_specs(self) -> tuple[MetricSpec, ...]:
        """Every check, as the metric results and reports show it."""
        return tuple(check.metric for check in self.checks)

    def score(self, values: Mapping[str, Any]) -> float | None:
        """This Verifier's score for one set of check values.

        Returns:
            The mean of its applicable pass/fail and scale checks, from 0 to 1;
            ``None`` when none applies or it declares only numbers.
        """
        return score_of(scored_values(self.checks, values))

    def _hash_payload(self) -> dict[str, Any]:
        return _legacy_runtime_keys(self.model_dump(mode="json", exclude_none=True))

    @property
    def content_hash(self) -> str:
        """Stable Verifier version digest."""
        return revision_hash("verifier", self._hash_payload())


class CodeVerifier(Verifier):
    """A program that grades an episode: ``run`` returns a value for each check.

    ``run`` is a function of the :class:`Episode`, a ``verify.py`` file (its
    ``check`` function) or ``verify.py:function`` reference, or a command that
    writes its result to ``result_path``.

    ``measure`` fills the ``number`` checks with ``over_time`` after each step:
    a function of one :class:`Step` returning ``{check: value}``. It runs in the
    App host, beside the Apps.

    ``reward`` and ``hindsight`` are for training Jobs only: ``reward`` credits
    each action and ``hindsight`` the finished trajectory, into the Trial's
    reward ledger. A reward never reaches the score.
    """

    model_config = ConfigDict(
        frozen=True,
        extra="forbid",
        json_schema_extra={
            "anyOf": [
                {"required": ["run"]},
                {"required": ["reward"]},
                {"required": ["hindsight"]},
                {"required": ["measure"]},
            ]
        },
    )

    type: Literal["code"] = "code"
    run: Any = None
    reward: Any = None
    hindsight: Any = None
    measure: Any = None
    measure_every: Every | None = None
    """Run ``measure`` once a period instead of after every step: every
    ``sim_time`` clock units, every ``steps`` steps, or every ``wall`` of real
    time, such as ``15m``, whether or not the Agent acts. In YAML it is
    ``measure: {python: verify.py:measure, every: {sim_time: 1}}``."""
    runtime: VerifierRuntime = Field(default_factory=VerifierRuntime)
    result_path: str = "verifier-result.json"
    evidence_required: bool = False
    """Refuse a result that gives no evidence. A judge always needs evidence."""

    _source_digest: str | None = PrivateAttr(default=None)
    _source_dir: Path | None = PrivateAttr(default=None)

    @model_validator(mode="before")
    @classmethod
    def _normalize_hooks(cls, value: Any) -> Any:
        if not isinstance(value, dict):
            return value
        payload = dict(value)
        run = payload.get("run")
        if run == "total_reward" or (
            isinstance(run, dict) and ("reward" in run or run.get("builtin") == "total_reward")
        ):
            raise ValueError(
                f"Cannot create CodeVerifier {payload.get('name')!r}.\n"
                f"run: total_reward was removed; {NO_REWARD_SCORE}."
            )
        if isinstance(run, str):
            payload["run"] = _hook_reference(run, "check") or tuple(shlex.split(run))
        elif isinstance(run, list):
            payload["run"] = tuple(str(item) for item in run)
        for hook in ("reward", "hindsight", "measure"):
            if isinstance(payload.get(hook), str):
                payload[hook] = {"python": payload[hook]}
        measure = payload.get("measure")
        if isinstance(measure, dict) and "every" in measure:
            measure = dict(measure)
            every = measure.pop("every")
            if payload.get("measure_every") is not None and every != payload["measure_every"]:
                raise ValueError("give measure's period once: measure.every or measure_every")
            payload["measure"] = measure
            payload["measure_every"] = every
        return payload

    @model_validator(mode="after")
    def _valid_hooks(self) -> CodeVerifier:
        header = f"Cannot create CodeVerifier {self.name!r}.\n"
        if (self.run, self.reward, self.hindsight, self.measure) == (None, None, None, None):
            raise ValueError(
                header + "Give it run, a program that returns a value for each check:\n"
                "  run: verify.py\n"
                "  checks: [{name: solved, pass_fail: true}]"
            )
        _hook_shape(header, "run", self.run, "def check(episode: Episode) -> dict: ...")
        if isinstance(self.run, tuple) and (
            not self.run or not all(isinstance(item, str) for item in self.run)
        ):
            raise ValueError(header + "run must be a function, a reference, or a command.")
        _hook_shape(header, "reward", self.reward, "def reward(step: Step) -> float | None: ...")
        _hook_shape(header, "measure", self.measure, "def measure(step: Step) -> dict: ...")
        _hook_shape(
            header,
            "hindsight",
            self.hindsight,
            "def efficiency(trial: HindsightTrial): yield trial.credit(...)",
        )
        if self.run is not None and not self.end_checks:
            raise ValueError(
                header + "run returns a value for each check, so list them:\n"
                "  checks: [{name: solved, pass_fail: true, gate: true}]"
            )
        timed = [check.name for check in self.checks if check.over_time is not None]
        if timed and self.measure is None:
            raise ValueError(
                header + f"{', '.join(timed)} {'is' if len(timed) == 1 else 'are'} measured over "
                "time, which a measure hook does after each step. Add measure: verify.py:measure."
            )
        if self.measure is not None and not timed:
            raise ValueError(
                header + "measure fills the checks measured over time, so give at least one:\n"
                "  checks: [{name: cash_on_hand, number: USD, over_time: final}]"
            )
        if self.measure_every is not None and self.measure is None:
            raise ValueError(
                header + "measure_every sets how often measure runs, so it needs a measure hook."
            )
        return self

    @field_serializer("run", "reward", "hindsight", "measure")
    def _serialize_hook(self, hook: Any) -> Any:
        if callable(hook):
            return self._callable_reference(hook)
        if isinstance(hook, tuple):
            return list(hook)
        return hook

    def _callable_reference(self, hook: Callable[..., Any]) -> dict[str, str]:
        """Name a callable hook and fingerprint the code behind it.

        The digest makes an edit to the hook's source a new Verifier version
        rather than a silent change under an old one. A project Verifier binds
        the digest of its whole directory; otherwise it is the source file's.

        Returns:
            The ``python`` reference and, when known, its source ``digest``.
        """
        source = inspect.getsourcefile(hook)
        qualname = getattr(hook, "__qualname__", getattr(hook, "__name__", "hook"))
        reference = {"python": f"{Path(source).name}:{qualname}" if source else qualname}
        digest = self._source_digest or (_file_digest(Path(source)) if source else None)
        if digest:
            reference["digest"] = digest
        return reference

    @property
    def grades(self) -> bool:
        """Whether this Verifier grades the finished episode: it has ``run``."""
        return self.run is not None

    @property
    def command(self) -> tuple[str, ...]:
        """``run`` as a command argv, if it is one."""
        run = self.run
        if isinstance(run, tuple) and run and all(isinstance(item, str) for item in run):
            return run
        return ()

    @property
    def run_ref(self) -> str | None:
        """``run`` as a ``file.py:function`` reference, if it is one."""
        return _reference(self.run)

    @property
    def reward_ref(self) -> str | None:
        """``reward`` as a ``file.py:function`` reference, if it is one."""
        return _reference(self.reward)

    @property
    def measure_ref(self) -> str | None:
        """``measure`` as a ``file.py:function`` reference, if it is one."""
        return _reference(self.measure)

    @property
    def hindsight_ref(self) -> str | None:
        """``hindsight`` as a ``file.py:function`` reference, if it is one."""
        return _reference(self.hindsight)

    @property
    def run_fn(self) -> Callable[[Episode], Any] | None:
        """``run`` as an in-process function, if it is one."""
        return self.run if callable(self.run) else None

    @property
    def reward_fn(self) -> Callable[..., Any] | None:
        """``reward`` as an in-process function, if it is one."""
        return self.reward if callable(self.reward) else None

    @property
    def measure_fn(self) -> Callable[..., Any] | None:
        """``measure`` as an in-process function, if it is one."""
        return self.measure if callable(self.measure) else None

    @property
    def hindsight_fn(self) -> Callable[..., Any] | None:
        """``hindsight`` as an in-process function, if it is one."""
        return self.hindsight if callable(self.hindsight) else None

    @property
    def source_dir(self) -> Path | None:
        """The folder the hooks were imported from, for a project Verifier."""
        return self._source_dir

    def bind_source(self, digest: str, directory: Path | None = None) -> None:
        """Fingerprint callable hooks by the package that ships them."""
        self._source_digest = digest
        self._source_dir = directory

    def bind_source_digest(self, digest: str) -> None:
        """Fingerprint callable hooks by the package that ships them."""
        self._source_digest = digest

    def invoke(self, episode: Episode) -> VerifierOutput:
        """Run ``run`` in-process on the finished Episode.

        Returns:
            A validated VerifierOutput.

        Raises:
            EvidenceMissing: When the result gives no evidence and the Verifier
                sets ``evidence_required``.
        """
        fn = self.run_fn
        if fn is None:
            raise ValueError(
                f"Verifier {self.name!r} cannot be invoked in-process.\n"
                "Its run is a command or Python reference that has not been resolved."
            )
        try:
            output = fn(episode)
        except Exception as exc:
            raise ValueError(f"Verifier {self.name!r} run raised {described(exc)}") from exc
        result = coerce_verifier_output(output, self)
        if self.evidence_required and not result.evidence:
            raise EvidenceMissing(
                f"Verifier {self.name!r} returned no evidence, and it sets "
                "evidence_required.\n"
                "Say what the values rest on, such as:\n"
                "  return VerifierOutput(checks={'total_matches': True},"
                " evidence=['total matches: 1140.00'])\n"
                "or remove evidence_required from the Verifier."
            )
        return result


def _hook_reference(value: str, default: str) -> dict[str, str] | None:
    """Read ``run`` as a Python reference when it is one.

    Returns:
        ``{"python": "file.py:function"}``, with ``default`` as the function for a
        bare ``file.py``; ``None`` for a command.
    """
    if " " in value:
        return None
    file, separator, function = value.partition(":")
    if not file.endswith(".py"):
        return None
    if not separator:
        return {"python": f"{file}:{default}"}
    return {"python": value} if function else None


def _hook_shape(header: str, name: str, hook: Any, example: str) -> None:
    if hook is None or isinstance(hook, tuple):
        return
    if (callable(hook) and _accepts_episode(hook)) or (
        isinstance(hook, dict) and hook.get("python")
    ):
        return
    raise ValueError(
        header + f"{name} must be a function or a 'verify.py:function' reference. Define it "
        f"like:\n  {example}\nGot {type(hook).__name__}: {hook!r}."
    )


class EvidenceMissing(ValueError):
    """A Verifier result that gives no evidence, from a Verifier that requires it."""


def hindsight_hooks(verifiers: Iterable[Any]) -> list[HindsightVerifier]:
    """The ``hindsight`` hooks of these Verifiers that can run in this process.

    A hook still named only by reference, such as one pulled from a hosted
    project without its source, is left out.

    Returns:
        One runner per hook, recording under the Verifier's name and version.
    """
    return [
        HindsightVerifier(verifier.hindsight_fn, name=verifier.name, version=verifier.version)
        for verifier in verifiers
        if isinstance(verifier, CodeVerifier) and verifier.hindsight_fn is not None
    ]


def _reference(hook: Any) -> str | None:
    if isinstance(hook, dict):
        value = hook.get("python")
        return str(value) if value else None
    return None


LOOKS_AT = ("answer", "observation", "state", "trajectory", "workspace", "task")
"""What a judge may be shown. ``state.PATH`` narrows to part of the final State and
``workspace/GLOB`` to some files."""


class JudgeVerifier(Verifier):
    """A model that answers each check as one question about the episode.

    Each check is a ``pass_fail`` question or a ``scale`` with ``levels``
    describing its anchors; the judge answers all of them, with evidence.
    ``looks_at`` names what it is shown: ``answer``, ``state`` (or
    ``state.PATH``), ``workspace`` (or ``workspace/GLOB``), ``trajectory``,
    ``observation``, and ``task``. Left empty, it sees all of them. A check
    with ``uses_expected: true`` is asked with the Task's answer key
    (``expected``) in view as well, in a call of its own, so the judge's other
    checks never see it.

    A judge starts uncalibrated: grade some of its Trials yourself in
    ``plural trial review``, with its own checks, and ``plural verifier check``
    reports how often it agrees with you. It is calibrated once it agrees on
    every check on 80% of at least 20 person-graded Trials, or the bar its
    ``calibration`` sets.
    """

    type: Literal["judge"] = "judge"
    model: str = Field(min_length=1)
    instructions: str = ""
    looks_at: tuple[str, ...] = ()
    calibration: CalibrationBar | None = None
    """What it must reach to be calibrated; unset, 80% of 20 person-graded Trials."""
    runtime: VerifierRuntime = Field(default_factory=VerifierRuntime)

    @model_validator(mode="after")
    def _judge(self, info: ValidationInfo) -> JudgeVerifier:
        if not self.checks:
            raise ValueError(
                f"Judge {self.name!r} needs checks: each is one question it answers, such as\n"
                "  checks: [{name: polite, pass_fail: true, description: Is the reply polite?}]"
            )
        numbers = [check.name for check in self.checks if check.kind == "number"]
        if numbers:
            raise ValueError(
                f"Judge {self.name!r}: {', '.join(numbers)} "
                f"{'is a number' if len(numbers) == 1 else 'are numbers'}. A judge answers "
                "pass_fail and scale questions; measure numbers with a code Verifier."
            )
        if "expected" in self.looks_at:
            raise ValueError(
                f"Judge {self.name!r}: looks_at: expected was removed. Set uses_expected: true "
                "on each check that compares against the answer key; only those checks see it."
            )
        unknown = [
            item for item in self.looks_at if item.split(".")[0].split("/")[0] not in LOOKS_AT
        ]
        if unknown:
            raise ValueError(
                f"Judge {self.name!r}: looks_at {', '.join(map(repr, unknown))} is not one of "
                f"{', '.join(LOOKS_AT)}, state.PATH, or workspace/GLOB."
            )
        context = info.context if isinstance(info.context, dict) else {}
        catalog = context.get("catalog") or _bundled_catalog()
        if not isinstance(catalog, ModelCatalog):
            raise TypeError("catalog validation context must be a ModelCatalog")
        if catalog.get(self.model) is None:
            nearby = catalog.suggest(self.model) if hasattr(catalog, "suggest") else []
            hint = f" Did you mean {', '.join(nearby)}?" if nearby else ""
            raise ValueError(
                f"Verifier {self.name!r}: unknown model {self.model!r}.{hint} "
                "`plural model list` shows every model id."
            )
        return self

    @classmethod
    def from_catalog(cls, catalog: ModelCatalog, **fields: Any) -> JudgeVerifier:
        """Create a judge against an explicit effective catalog.

        Returns:
            A validated JudgeVerifier.
        """
        return cls.model_validate(fields, context={"catalog": catalog})

    def sees(self, part: str) -> bool:
        """Whether the judge is shown one part of the episode, such as ``state``.

        Returns:
            True when ``looks_at`` lists it, or for any part with no ``looks_at``.
            Never for ``expected``, which only checks with ``uses_expected`` see.
        """
        if part == "expected":
            return False
        if not self.looks_at:
            return True
        return any(item.split(".")[0].split("/")[0] == part for item in self.looks_at)

    @property
    def uses_expected(self) -> bool:
        """Whether any check asks with the Task's answer key in view."""
        return any(check.uses_expected for check in self.checks)


class HumanVerifier(Verifier):
    """A person grades the checks as a form, in ``plural trial review``."""

    type: Literal["human"] = "human"
    instructions: str = ""

    @model_validator(mode="after")
    def _human(self) -> HumanVerifier:
        if not self.checks:
            raise ValueError(
                f"Human Verifier {self.name!r} needs checks: the form a reviewer fills in."
            )
        timed = [check.name for check in self.checks if check.over_time is not None]
        if timed:
            raise ValueError(
                f"Human Verifier {self.name!r}: {', '.join(timed)} can't be measured over time "
                "by a person; use a code Verifier's measure hook."
            )
        return self


def refuse_removed_keys(payload: Mapping[str, Any]) -> None:
    """Refuse a Verifier written in the shape before checks.

    Raises:
        ValueError: Naming the first removed key and what replaces it.
    """
    name = payload.get("name")
    _refuse_old_keys(payload, _OLD_VERIFIER_KEYS, f"Verifier {name!r}:" if name else "Verifier:")


def _verifier_type(value: Any) -> Any:
    if isinstance(value, Mapping) and "type" not in value:
        refuse_removed_keys(value)
    return value


VerifierDefinition = Annotated[
    CodeVerifier | JudgeVerifier | HumanVerifier,
    Field(discriminator="type"),
    BeforeValidator(_verifier_type),
]


__getattr__ = module_getattr(
    "plural.verifiers",
    {
        "DeterministicVerifier": "plural.CodeVerifier",
        "AgentVerifier": "plural.JudgeVerifier",
        "RubricCriterion": "plural.Check",
        "WeightedVerifier": (
            "a plain Verifier: weights were removed, and Plural computes the score from checks"
        ),
        "rubric_score": "Verifier.score",
        "resolve_metrics": "plural.verifiers.resolve_checks",
        "total_reward": "a Verifier's own run; rewards never become a score",
    },
)

__all__ = [
    "EPISODE_WORKSPACE",
    "LOOKS_AT",
    "refuse_removed_keys",
    "VERIFIER_INPUT",
    "AppSnapshot",
    "Check",
    "CheckValue",
    "CodeVerifier",
    "Episode",
    "EpisodePersona",
    "EpisodeUsage",
    "EvidenceMissing",
    "HumanVerifier",
    "JudgeVerifier",
    "Step",
    "StepTask",
    "StopReason",
    "Verifier",
    "VerifierDefinition",
    "VerifierOutput",
    "VerifierRuntime",
    "coerce_verifier_output",
    "resolve_checks",
    "score_of",
    "scored_values",
]
