"""First-class schema-v2 Task and Benchmark definitions."""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from typing import Any, Literal

from pydantic import (
    Field,
    SerializerFunctionWrapHandler,
    field_validator,
    model_serializer,
    model_validator,
)

from plural._renamed import refuse_renamed_keys
from plural.benchmarks.rules import (
    BenchmarkCategory,
    BenchmarkScoring,
    EvaluationTrack,
    check_track_limits,
    validate_release_rules,
)
from plural.checkpoints import Checkpoint
from plural.common import (
    FrozenModel,
    content_hash,
    semantic_version,
    stable_id,
    without_unset_title,
)
from plural.environments.definition import (
    EnvironmentDefinition,
    EnvironmentResource,
    ExecutionLimits,
    Party,
)
from plural.environments.env import Environment, normalize_initial_state
from plural.identity import revision_hash
from plural.verifiers import VerifierDefinition


def _json_type_name(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, list):
        return "array"
    if isinstance(value, dict):
        return "object"
    return type(value).__name__


def _schema_types(spec: Mapping[str, Any]) -> set[str]:
    raw = spec.get("type")
    if isinstance(raw, str):
        names = {raw}
    elif isinstance(raw, list):
        names = {str(item) for item in raw}
    else:
        names = set()
    if "integer" in names:
        names.add("number")
    return names


def validate_task_state(
    *,
    task_id: str,
    environment: EnvironmentDefinition,
    state: Any,
) -> dict[str, dict[str, Any]]:
    """Validate a Task's initial state against each App's state schema.

    The state is keyed by App name. With one App it may be that App's state
    directly. An App with no state schema, such as an MCP App, accepts any
    object and hands it to its reset hook.

    Returns:
        The initial state keyed by App name, or an empty mapping when omitted.

    Raises:
        ValueError: When the state names no App, or an App's part has unknown
            keys, wrong types, or misses a required field.
    """
    if state is None:
        return {}
    if not isinstance(state, dict):
        raise ValueError(
            f"Cannot create Task {task_id!r} on Environment {environment.name!r}.\n"
            f"initial_state must be an object, got {_json_type_name(state)}."
        )
    try:
        keyed = normalize_initial_state(environment, state)
    except ValueError as exc:
        raise ValueError(
            f"Cannot create Task {task_id!r} on Environment {environment.name!r}.\n{exc}"
        ) from None
    for app_name, app_state in keyed.items():
        schema = environment.app(app_name).state_schema
        if schema:
            _validate_app_state(
                task_id=task_id,
                label=app_name if len(environment.apps) > 1 else environment.name,
                prefix=f"initial_state.{app_name}"
                if len(environment.apps) > 1
                else "initial_state",
                state=app_state,
                state_schema=schema,
            )
    return keyed


def _validate_app_state(
    *,
    task_id: str,
    label: str,
    prefix: str,
    state: Mapping[str, Any],
    state_schema: Mapping[str, Any],
) -> None:
    properties = state_schema.get("properties")
    fields = properties if isinstance(properties, dict) else {}
    settable = {
        key
        for key, spec in fields.items()
        if isinstance(spec, dict) and spec.get("x-plural-initial") is True
    }
    unknown = [key for key in state if not isinstance(fields.get(key), dict)]
    errors: list[str] = []
    if unknown:
        errors.append(
            f"{prefix} has fields the App State does not define: "
            + ", ".join(repr(key) for key in unknown)
            + "."
        )
    for key, value in state.items():
        spec = fields.get(key)
        if not isinstance(spec, dict):
            continue
        if settable and key not in settable:
            errors.append(
                f"{prefix} cannot set {key!r}. "
                "Only State fields marked with initial() can be supplied by a Task."
            )
            continue
        expected = _schema_types(spec)
        actual = _json_type_name(value)
        # JSON Schema counts every integer as a number, so ``cash: 150`` fits a float field.
        integral = actual == "integer" and "number" in expected
        if (
            expected
            and actual not in expected
            and not integral
            and not (value is None and "null" in expected)
        ):
            errors.append(
                f"{prefix} {key!r} expected {' or '.join(sorted(expected))}, got {actual}."
            )
            continue
        errors.extend(_constraint_errors(key, value, spec))
    required = state_schema.get("required")
    if isinstance(required, list):
        for key in required:
            spec = fields.get(key)
            if key in state or not isinstance(spec, dict) or "default" in spec:
                continue
            if settable and key not in settable:
                continue
            errors.append(f"{prefix} is missing required State field {key!r}.")
    if errors:
        available = ", ".join(sorted(fields)) if fields else "(none)"
        raise ValueError(
            f"Cannot create Task {task_id!r} on {label!r}.\n"
            + "\n".join(errors)
            + f"\n{label} State fields: {available}"
        )


def _constraint_errors(key: str, value: Any, spec: Mapping[str, Any]) -> list[str]:
    """Return failures of the limits declared on one initial State field."""
    phrase = _constraint_phrase(spec)
    errors: list[str] = []
    if isinstance(value, str):
        minimum = spec.get("minLength")
        maximum = spec.get("maxLength")
        pattern = spec.get("pattern")
        too_short = isinstance(minimum, int) and len(value) < minimum
        too_long = isinstance(maximum, int) and len(value) > maximum
        mismatched = isinstance(pattern, str) and re.fullmatch(pattern, value) is None
        if phrase and (too_short or too_long or mismatched):
            errors.append(f"initial_state {key!r} must be {phrase}.")
        else:
            if too_short:
                errors.append(f"initial_state {key!r} must be at least {minimum} characters.")
            if too_long:
                errors.append(f"initial_state {key!r} must be at most {maximum} characters.")
            if mismatched:
                errors.append(f"initial_state {key!r} must match {pattern!r}.")
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        minimum = spec.get("minimum")
        maximum = spec.get("maximum")
        if isinstance(minimum, (int, float)) and value < minimum:
            errors.append(f"initial_state {key!r} must be at least {minimum}.")
        if isinstance(maximum, (int, float)) and value > maximum:
            errors.append(f"initial_state {key!r} must be at most {maximum}.")
        exclusive_minimum = spec.get("exclusiveMinimum")
        exclusive_maximum = spec.get("exclusiveMaximum")
        if isinstance(exclusive_minimum, (int, float)) and value <= exclusive_minimum:
            errors.append(f"initial_state {key!r} must be greater than {exclusive_minimum}.")
        if isinstance(exclusive_maximum, (int, float)) and value >= exclusive_maximum:
            errors.append(f"initial_state {key!r} must be less than {exclusive_maximum}.")
    if isinstance(value, list):
        minimum = spec.get("minItems")
        maximum = spec.get("maxItems")
        if isinstance(minimum, int) and len(value) < minimum:
            errors.append(f"initial_state {key!r} must have at least {minimum} items.")
        if isinstance(maximum, int) and len(value) > maximum:
            errors.append(f"initial_state {key!r} must have at most {maximum} items.")
    choices = spec.get("enum")
    if isinstance(choices, list) and value not in choices:
        rendered = ", ".join(repr(item) for item in choices)
        errors.append(f"initial_state {key!r} must be one of {rendered}.")
    return errors


def _constraint_phrase(spec: Mapping[str, Any]) -> str | None:
    """Return a short requirement for a fixed number of letters, when the pattern says so.

    Returns:
        A phrase such as ``exactly 5 lowercase letters``, or ``None``.
    """
    pattern = spec.get("pattern")
    if not isinstance(pattern, str):
        return None
    lowercase = re.fullmatch(r"\^\[a-z\]\{(\d+)\}\$", pattern)
    if lowercase:
        return f"exactly {lowercase.group(1)} lowercase letters"
    letters = re.fullmatch(r"\^\[A-Za-z\]\{(\d+)\}\$", pattern)
    if letters:
        return f"exactly {letters.group(1)} letters"
    return None


def live_app_problems(
    task_name: str, environment: EnvironmentDefinition, *, live: bool = False
) -> list[str]:
    """Why a Benchmark cannot include this Task's Environment, if it cannot.

    A ``live`` App has no reset hook, so Plural cannot return it to the Task's
    starting point. One whose actions can change state would let one attempt
    change what the next one sees, so results would not be comparable. An App
    with ``external_state`` is never reset at all. A live Benchmark, which runs
    each Task once per Agent and keeps going, accepts one that declares
    ``external_state``.

    Returns:
        One message per App the Benchmark cannot include.
    """
    problems: list[str] = []
    for app in environment.apps:
        if app.external_state:
            if not live:
                problems.append(
                    f"Task {task_name!r} uses App {app.name!r}, whose State lives outside "
                    "the sandbox (external_state), so Plural cannot reset it and one attempt "
                    "would change what the next one sees. Only a live Benchmark accepts it."
                )
            continue
        if app.control != "live":
            continue
        changing = [item.name for item in app.actions if item.mutates_state]
        if changing:
            problems.append(
                f"Task {task_name!r} uses live App {app.name!r}, whose actions "
                f"{', '.join(changing)} can change state that Plural cannot reset. "
                "Give the App a reset hook so each attempt starts from the Task's state, "
                "or limit it to read-only tools."
            )
    return problems


def benchmark_problems(
    task_name: str,
    environment: EnvironmentDefinition,
    *,
    party_size: int | None = None,
    competitive: bool = False,
    live: bool = False,
) -> list[str]:
    """Why a Benchmark cannot include this Task, if it cannot.

    A Task several Agents share pins its party size, so every Agent is ranked
    on the same game. A competitive one refuses a shared party, whose seats
    could read each other's files and act for each other.

    Returns:
        One message per reason, ``live`` Apps first.
    """
    problems = live_app_problems(task_name, environment, live=live)
    party = environment.party
    if party is None:
        return problems
    if party_size is None:
        size = str(party.min) if party.min == party.max else f"{party.min} to {party.max}"
        problems.append(
            f"Task {task_name!r} is played by several Agents, and a Benchmark ranks every "
            f"Agent on the same game, so the Task must pin its party size: give it party_size: N "
            f"({size} for its Environment)."
        )
    if competitive and party.isolation == "shared":
        problems.append(
            f"Task {task_name!r} is competitive, but its Environment's party is shared, so "
            "each seat could read the others' files and act for them. Use isolation: "
            "isolated for a competitive Benchmark Task."
        )
    return problems


_OPPONENT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*(@[A-Za-z0-9.+_-]+)?$")


def _party_problems(tasks: Sequence[tuple[str, bool, bool]], opponents: Sequence[str]) -> list[str]:
    """What a Benchmark's opponents leave unplayable: ``tasks`` is (name, party, competitive).

    Returns:
        One message per problem.
    """
    problems = [
        f"opponents entry {item!r} is not AGENT or AGENT@VERSION"
        for item in opponents
        if not _OPPONENT.match(item)
    ]
    if opponents and not any(party for _, party, _ in tasks):
        problems.append(
            "opponents fill seats at Tasks several Agents share, and this Benchmark has none"
        )
    lonely = [task for task, party, competitive in tasks if party and competitive]
    if lonely and not opponents:
        problems.append(
            f"Task {lonely[0]!r} is competitive, so its scores are comparable only against "
            "the same opponents every run. Fix them with opponents: [AGENT@VERSION]."
        )
    return [f"{item[0].upper()}{item[1:]}." for item in problems]


def attached(benchmark: Sequence[Any], own: Sequence[Any]) -> tuple[Any, ...]:
    """The Verifiers that grade a Task: its Benchmark's, then the extras it lists itself.

    A Task that lists one of its Benchmark's Verifiers gets it once.

    Returns:
        The Verifiers, in order.

    Raises:
        ValueError: When the Task lists a different Verifier under a Benchmark Verifier's name.
    """
    combined = {verifier.name: verifier for verifier in benchmark}
    for verifier in own:
        shared = combined.get(verifier.name)
        if shared is not None and shared.content_hash != verifier.content_hash:
            raise ValueError(
                f"The Task's Verifier {verifier.name!r} differs from its Benchmark's Verifier "
                "of the same name. Rename one, or drop it from the Task: the Benchmark's "
                "Verifiers already grade every Task."
            )
        combined.setdefault(verifier.name, verifier)
    return tuple(combined.values())


def _task_bind_errors(task: Task) -> list[str]:
    errors: list[str] = []
    environment = task.environment
    env_name = getattr(environment, "name", None) or "unknown"
    header = f"Cannot create Task {task.name!r} on Environment {env_name!r}."
    if not isinstance(environment, (Environment, EnvironmentDefinition, Mapping)):
        errors.append(
            f"Cannot create Task {task.name!r}.\n"
            "environment must be an Environment instance.\n"
            f"Got {type(environment).__name__}."
        )
        return errors
    definition = (
        environment.definition()
        if isinstance(environment, Environment)
        else environment
        if isinstance(environment, EnvironmentDefinition)
        else None
    )
    names = [verifier.name for verifier in task.verifiers]
    repeated = sorted({name for name in names if names.count(name) > 1})
    if repeated:
        errors.append(
            f"{header}\nMore than one Verifier is named "
            f"{', '.join(map(repr, repeated))}. Give each a name of its own; rewards are "
            "recorded under the Verifier's name."
        )
    if definition is not None:
        try:
            validate_task_state(
                task_id=task.name,
                environment=definition,
                state=task.initial_state,
            )
        except ValueError as exc:
            errors.append(str(exc))
    return errors


_SEAT = re.compile(r"^seat_([1-9][0-9]*)$")


def _seat_instruction_errors(
    task_id: str, instructions: Mapping[str, str], environment: EnvironmentDefinition
) -> list[str]:
    if not instructions:
        return []
    party = environment.party
    if party is None:
        return [
            f"Task {task_id!r} gives seats instructions, but its Environment has no party. "
            "Give the Environment a party, such as party=Party(min=2, max=8)."
        ]
    errors: list[str] = []
    for seat in instructions:
        match = _SEAT.match(seat)
        if match is None or int(match.group(1)) > party.max:
            errors.append(
                f"Task {task_id!r} gives instructions to {seat!r}; its Environment's seats "
                f"are seat_1 to seat_{party.max}."
            )
    return errors


def _party_short_form(payload: dict[str, Any]) -> None:
    """Refuse the old ``party: N`` for :attr:`Task.party_size`.

    Raises:
        ValueError: Naming ``party_size``.
    """
    refuse_renamed_keys(payload, {"party": "party_size"}, "Task")


def _omit_party_defaults(data: dict[str, Any]) -> None:
    """Leave out an unpinned party and a non-competitive flag, so older Tasks keep their hash."""
    if data.get("party_size") is None:
        data.pop("party_size", None)
    if not data.get("competitive"):
        data.pop("competitive", None)


def _party_size_errors(
    task_id: str, size: int | None, competitive: bool, environment: EnvironmentDefinition
) -> list[str]:
    party = environment.party
    if party is None:
        if size is not None or competitive:
            field = "party_size" if size is not None else "competitive"
            return [
                f"Task {task_id!r} sets {field}, but its Environment has no party. Give the "
                "Environment a party, such as party: {min: 2, max: 2}."
            ]
        return []
    reason = None if size is None else party.check(size)
    return [] if reason is None else [f"Task {task_id!r} sets party_size: {size}, but {reason}."]


def without_reset_options(payload: dict[str, Any], name: object) -> dict[str, Any]:
    """Drop ``reset_options``, which never reached ``reset``, refusing any values set in it.

    Returns:
        The payload without ``reset_options``.
    """
    if payload.pop("reset_options", None):
        raise ValueError(
            f"Task {name!r} sets reset_options, which Plural no longer accepts because "
            "they never reached reset. Put an App's values in initial_state under its "
            "name, or values every App reads in info."
        )
    return payload


def _serialized_as_before(data: Any, seat_instructions: Mapping[str, str], expected: Any) -> Any:
    """Serialize a Task as it was before seat instructions, ``expected``, and ``title``.

    Every existing Task keeps its hash: one without seat instructions, an expected
    answer, or a title omits them, and every Task carries the empty ``reset_options``
    it was hashed with.

    Returns:
        The serialized Task.
    """
    if isinstance(data, dict):
        if not seat_instructions:
            data.pop("seat_instructions", None)
        if expected is None:
            data.pop("expected", None)
        data["reset_options"] = {}
    return without_unset_title(data)


def shared_check_errors(task: str, verifiers: Iterable[VerifierDefinition]) -> list[str]:
    """Each check two of a Task's Verifiers both grade; a check's name is its metric's.

    Returns:
        One message per check graded twice, naming both Verifiers.
    """
    owners: dict[str, str] = {}
    errors: list[str] = []
    for verifier in verifiers:
        for check in verifier.checks:
            owner = owners.setdefault(check.name, verifier.name)
            if owner != verifier.name:
                errors.append(
                    f"Task {task!r}: Verifiers {owner!r} and {verifier.name!r} "
                    f"both grade check {check.name!r}. A check's name must be unique "
                    "across the Verifiers that grade a Task."
                )
    return errors


class Task(FrozenModel):
    """One versioned unit of work in a Python-authored Environment.

    In an Environment with a party, several Agents share each episode, one
    per seat. Each gets ``instructions``, and then its seat's entry in
    ``seat_instructions``, keyed ``seat_1``, ``seat_2``, and so on.

    ``expected`` is the answer key: what a correct episode produces. Verifiers
    read it as ``episode.expected``; it never reaches the Agent, unlike ``info``
    and ``metadata``.

    ``name`` is the Task's identity, and what Benchmarks, Jobs, and results
    call it. ``title`` is only the display name in the hosted project.

    ``from_checkpoint`` (``TRIAL/NAME``) starts each episode from a saved
    checkpoint instead of a reset: the moment an Agent once reached, as a test
    of its own. A project resolves it to ``checkpoint``.
    """

    name: str = Field(min_length=1)
    title: str | None = Field(
        default=None,
        min_length=1,
        description="Display name in the hosted project. Defaults to name.",
    )
    version: str = "0.1.0"
    instructions: str = Field(min_length=1)
    goals: tuple[str, ...] = ()
    info: Any = None
    metadata: dict[str, Any] = Field(default_factory=dict)
    environment: Any
    verifiers: tuple[VerifierDefinition, ...] = ()
    """The Task's own Verifiers. A Benchmark's ``verifiers`` grade every Task it
    holds, so a Task there lists only the extras it needs."""
    resources: tuple[EnvironmentResource, ...] = ()
    initial_state: dict[str, Any] = Field(default_factory=dict)
    seat_instructions: dict[str, str] = Field(default_factory=dict)
    party_size: int | None = Field(default=None, ge=2, le=100)
    """How many Agents play, pinned, for a Task several Agents share. A Benchmark
    needs it; ``party_size: N`` in ``task.yaml`` too."""
    competitive: bool = False
    """Whether the seats play against each other. A Benchmark then needs fixed
    ``opponents`` and an isolated party."""
    expected: Any = None
    from_checkpoint: str | None = None
    checkpoint: Checkpoint | None = Field(default=None, exclude=True)
    checkpoint_bundle: str | None = Field(default=None, exclude=True)

    @model_serializer(mode="wrap")
    def _serialize(self, handler: SerializerFunctionWrapHandler) -> Any:
        data = _serialized_as_before(handler(self), self.seat_instructions, self.expected)
        if isinstance(data, dict):
            if self.from_checkpoint is None:
                data.pop("from_checkpoint", None)
            _omit_party_defaults(data)
        return data

    @model_validator(mode="before")
    @classmethod
    def _compile_environment(cls, value: Any) -> Any:
        if not isinstance(value, dict):
            return value
        payload = dict(value)
        if "name" not in payload and "task_id" in payload:
            payload["name"] = payload.pop("task_id")
        if "version" not in payload and "revision" in payload:
            payload["version"] = payload.pop("revision")
        if "initial_state" not in payload and "state" in payload:
            payload["initial_state"] = payload.pop("state")
        _party_short_form(payload)
        return without_reset_options(payload, payload.get("name"))

    @model_validator(mode="after")
    def _validate_task(self) -> Task:
        semantic_version(self.version)
        errors = _task_bind_errors(self)
        if not errors:
            environment = self._environment_definition()
            errors = _seat_instruction_errors(self.name, self.seat_instructions, environment)
            errors += _party_size_errors(self.name, self.party_size, self.competitive, environment)
        errors += shared_check_errors(self.name, self.verifiers)
        if errors:
            raise ValueError("\n".join(errors))
        return self

    def _environment_definition(self) -> EnvironmentDefinition:
        environment = self.environment
        if isinstance(environment, EnvironmentDefinition):
            return environment
        if isinstance(environment, Environment):
            return environment.definition()
        if isinstance(environment, Mapping):
            return EnvironmentDefinition.model_validate(environment)
        raise ValueError(
            f"Cannot create Task {self.name!r}.\n"
            "environment must be an Environment instance.\n"
            f"Got {type(environment).__name__}."
        )

    @property
    def task_id(self) -> str:
        """Compatibility identity used by the execution engine."""
        return self.name

    @property
    def revision(self) -> str:
        """Compatibility version name used by hosted internals."""
        return self.version

    @property
    def state(self) -> dict[str, Any]:
        """Compatibility initial-state name used by the execution engine."""
        return self.initial_state

    @property
    def public_payload(self) -> dict[str, Any]:
        """Task fields visible to an Agent."""
        return {
            "name": self.name,
            "instructions": self.instructions,
            "goals": self.goals,
            "info": self.info,
            "metadata": self.metadata,
        }

    @property
    def content_hash(self) -> str:
        """Stable Task version digest."""
        environment = self._environment_definition()
        return revision_hash(
            "task",
            {
                "instructions": self.instructions,
                "goals": self.goals,
                "info": self.info,
                "metadata": self.metadata,
                "environment": environment.content_hash,
                "verifiers": [verifier.content_hash for verifier in self.verifiers],
                "resources": self.resources,
                "initial_state": self.initial_state,
                "reset_options": {},
                # Only a Task with seat instructions hashes them, so every other Task
                # keeps its hash.
                **({"seat_instructions": self.seat_instructions} if self.seat_instructions else {}),
                **({"party_size": self.party_size} if self.party_size is not None else {}),
                **({"competitive": True} if self.competitive else {}),
                **({"expected": self.expected} if self.expected is not None else {}),
                **(
                    {
                        "from_checkpoint": self.from_checkpoint,
                        "checkpoint": self.checkpoint.digest if self.checkpoint else None,
                    }
                    if self.from_checkpoint is not None
                    else {}
                ),
            },
        )

    @property
    def identity(self) -> str:
        """Stable Task identifier."""
        return stable_id("tsk", self)

    def definition(self, verifiers: Sequence[Any] = ()) -> TaskDefinition:
        """Compile this Task into the current execution contract.

        ``verifiers`` are a Benchmark's, which grade this Task before its own.

        This is the same local-object to hosted-revision bridge that
        ``Environment.definition()`` provides: ``client.create()``,
        ``client.update()``, and ``client.push()`` all accept the compiled
        definition, so a public ``Task`` works with the hosted APIs exactly
        like a public ``Environment`` does.

        Returns:
            The immutable execution definition used by Jobs and hosted publication.
        """
        return TaskDefinition(
            task_id=self.name,
            revision=self.version,
            source_hash=self.content_hash,
            instructions=self.instructions,
            goals=self.goals,
            environment=self._environment_definition(),
            verifiers=attached(verifiers, self.verifiers),
            info=self.info,
            metadata=self.metadata,
            resources=self.resources,
            state=self.initial_state,
            seat_instructions=self.seat_instructions,
            party_size=self.party_size,
            competitive=self.competitive,
            expected=self.expected,
            from_checkpoint=self.from_checkpoint,
            checkpoint=self.checkpoint,
            checkpoint_bundle=self.checkpoint_bundle,
        )

    def _definition(self, verifiers: Sequence[Any] = ()) -> TaskDefinition:
        """Compile this Task into the current execution contract.

        Returns:
            The internal immutable execution definition.
        """
        return self.definition(verifiers)


class TaskDefinition(FrozenModel):
    """First-class Task revision pinned to one Environment and Verifiers."""

    schema_version: Literal["2"] = "2"
    task_id: str = Field(min_length=1)
    revision: str = Field(default="0.1.0", min_length=1)
    source_hash: str | None = None
    instructions: str = Field(min_length=1)
    goals: tuple[str, ...] = ()
    environment: EnvironmentDefinition
    verifiers: tuple[VerifierDefinition, ...] = ()
    """Every Verifier that grades the Task: its Benchmark's, then its own."""
    info: Any = None
    metadata: dict[str, Any] = Field(default_factory=dict)
    resources: tuple[EnvironmentResource, ...] = ()
    state: dict[str, Any] = Field(default_factory=dict)
    seat_instructions: dict[str, str] = Field(default_factory=dict)
    party_size: int | None = Field(default=None, ge=2, le=100)
    """How many Agents play, pinned, for a Task several Agents share."""
    competitive: bool = False
    """Whether the seats play against each other."""
    expected: Any = None
    """The answer key, for Verifiers only; never in :attr:`public_payload`."""
    from_checkpoint: str | None = None
    """``TRIAL/NAME``: the saved checkpoint the episode starts from instead of a reset."""
    checkpoint: Checkpoint | None = None
    """The resolved ``from_checkpoint``. Its App State stays with the Job."""
    checkpoint_bundle: str | None = Field(default=None, exclude=True)
    """Where the checkpoint's workspace snapshot is on this machine; never hashed."""

    @model_serializer(mode="wrap")
    def _serialize(self, handler: SerializerFunctionWrapHandler) -> Any:
        data = _serialized_as_before(handler(self), self.seat_instructions, self.expected)
        if isinstance(data, dict):
            # A Task that starts from a reset keeps the hash it had before checkpoints.
            if self.from_checkpoint is None:
                data.pop("from_checkpoint", None)
            if self.checkpoint is None:
                data.pop("checkpoint", None)
            _omit_party_defaults(data)
        return data

    @model_validator(mode="before")
    @classmethod
    def _drop_reset_options(cls, value: Any) -> Any:
        # A stored revision may hold reset_options from before they were removed;
        # they never reached reset, so dropping them changes no run.
        if isinstance(value, dict):
            value = {key: item for key, item in value.items() if key != "reset_options"}
            _party_short_form(value)
        return value

    @model_validator(mode="after")
    def _state_fits_environment(self) -> TaskDefinition:
        validate_task_state(task_id=self.task_id, environment=self.environment, state=self.state)
        seat_errors = _seat_instruction_errors(
            self.task_id, self.seat_instructions, self.environment
        ) + _party_size_errors(self.task_id, self.party_size, self.competitive, self.environment)
        if seat_errors:
            raise ValueError("\n".join(seat_errors))
        names = [verifier.name for verifier in self.verifiers]
        repeated = sorted({name for name in names if names.count(name) > 1})
        if repeated:
            # Rewards are recorded under the Verifier's name, so two would share one ledger.
            raise ValueError(
                f"Task {self.task_id!r} has more than one Verifier named "
                f"{', '.join(map(repr, repeated))}. Give each a name of its own."
            )
        shared = shared_check_errors(self.task_id, self.verifiers)
        if shared:
            raise ValueError(shared[0])
        if not any(verifier.grades for verifier in self.verifiers):
            raise ValueError(
                f"Task {self.task_id!r} has no Verifier to grade it. List one under "
                "verifiers: in task.yaml, or run it in a Benchmark whose verifiers: grade "
                "every Task."
            )
        if self.from_checkpoint is not None and self.checkpoint is None:
            raise ValueError(
                f"Task {self.task_id!r} starts from checkpoint {self.from_checkpoint!r}, which "
                "was not found. Save it with plural trial checkpoint TRIAL --step N --name NAME."
            )
        if self.checkpoint is not None:
            problem = self.environment.fork_problem
            if problem:
                raise ValueError(
                    f"Task {self.task_id!r} starts from a checkpoint, but its Environment "
                    f"can't be restored: {problem}."
                )
            unknown = sorted(
                set(self.checkpoint.apps) - {app.name for app in self.environment.apps}
            )
            if unknown:
                raise ValueError(
                    f"Task {self.task_id!r} starts from checkpoint {self.from_checkpoint!r}, "
                    f"which holds Apps its Environment doesn't have ({', '.join(unknown)}). "
                    "Take the checkpoint from a Trial in the same Environment."
                )
        return self

    @property
    def scored(self) -> bool:
        """Whether the Task has a score: some Verifier declares a pass/fail or scale check.

        A Task whose Verifiers declare only ``number`` checks has none by design.
        """
        return any(check.scored for verifier in self.verifiers for check in verifier.checks)

    @property
    def public_payload(self) -> dict[str, Any]:
        """Task fields visible to an Agent."""
        return {
            "task_id": self.task_id,
            "instructions": self.instructions,
            "goals": self.goals,
            "info": self.info,
            "metadata": self.metadata,
        }

    @property
    def party(self) -> Party | None:
        """How many Agents share each episode; ``None`` for a Task one Agent works alone."""
        return self.environment.party

    def seat_payload(self, seat: str, seats: Sequence[str]) -> dict[str, Any]:
        """The Task as one seat's Agent sees it: the shared directions, then its own.

        Returns:
            :attr:`public_payload` with this seat's name, instructions, and every seat.
        """
        payload = self.public_payload
        own = self.seat_instructions.get(seat)
        if own:
            payload["instructions"] = f"{self.instructions}\n\n{own}"
        payload["seat"] = seat
        payload["seats"] = list(seats)
        return payload

    @property
    def content_hash(self) -> str:
        """Stable Task revision digest."""
        return self.source_hash or content_hash(self.model_dump(exclude={"source_hash"}))

    @property
    def identity(self) -> str:
        """Stable Task revision identifier."""
        return stable_id("tsk", self)


Weekday = Literal["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
WEEKDAYS: tuple[Weekday, ...] = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
_HOURS = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)-([01]\d|2[0-3]|24):([0-5]\d)$")


class LiveSchedule(FrozenModel):
    """The days and hours a live Benchmark's Agents run, in one time zone."""

    timezone: str = Field(min_length=1, description="An IANA time zone, such as America/New_York.")
    days: tuple[Weekday, ...] = Field(
        default=WEEKDAYS,
        min_length=1,
        description="The days the Agents run, such as [mon, tue, wed, thu, fri].",
    )
    hours: str = Field(
        default="00:00-24:00",
        description="The hours the Agents run on those days, as HH:MM-HH:MM, such as 09:30-16:00.",
    )
    calendar: Literal["XNYS"] | None = Field(
        default=None,
        description="An exchange calendar whose holidays and early closes also apply: XNYS, "
        "the New York Stock Exchange.",
    )

    @model_serializer(mode="wrap")
    def _serialize(self, handler: SerializerFunctionWrapHandler) -> Any:
        data = handler(self)
        if isinstance(data, dict) and data.get("calendar") is None:
            data.pop("calendar", None)
        return data

    @field_validator("timezone")
    @classmethod
    def _known_zone(cls, value: str) -> str:
        from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError):
            raise ValueError(
                f"timezone {value!r} is not an IANA time zone, such as America/New_York"
            ) from None
        return value

    @field_validator("days")
    @classmethod
    def _unique_days(cls, value: tuple[Weekday, ...]) -> tuple[Weekday, ...]:
        if len(set(value)) != len(value):
            raise ValueError("days lists a day twice")
        return value

    @field_validator("hours")
    @classmethod
    def _window(cls, value: str) -> str:
        match = _HOURS.match(value.strip())
        if match is None:
            raise ValueError(f"hours {value!r} must be HH:MM-HH:MM, such as 09:30-16:00")
        start_h, start_m, end_h, end_m = (int(item) for item in match.groups())
        if end_h == 24 and end_m:
            raise ValueError(f"hours {value!r} ends after 24:00")
        if start_h * 60 + start_m >= end_h * 60 + end_m:
            raise ValueError(
                f"hours {value!r} must start before it ends on the same day, such as 09:30-16:00"
            )
        return value.strip()


class LiveSegmentHours(FrozenModel):
    """A segment of a fixed number of hours."""

    hours: float = Field(gt=0, le=24, description="Hours in each segment, up to 24.")


class LiveBudgets(FrozenModel):
    """What a live Benchmark may spend on model calls."""

    daily_usd_per_agent: float = Field(
        gt=0, description="USD each roster Agent may spend on model calls per day."
    )
    total_usd: float = Field(gt=0, description="USD the whole live run may spend.")


class LiveSettings(FrozenModel):
    """How a Benchmark runs live: a fixed roster of Agents, measured on a schedule.

    Each roster Agent runs every Task of the Benchmark once, for as long as the
    run lasts. A Task in a live Benchmark may leave ``limits.max_seconds``
    null, so its episode never ends on its own.
    """

    roster: tuple[str, ...] = Field(
        min_length=1, description="The Agents that run, by name, such as [claude-native]."
    )
    schedule: LiveSchedule | None = Field(
        default=None,
        description="When the Agents run. Left out, they run at all hours.",
    )
    segment: Literal["day"] | LiveSegmentHours = Field(
        default="day",
        description="How the run is cut up for storage and recovery: day, or {hours: N}.",
    )
    budgets: LiveBudgets = Field(description="The model-call budgets for the run.")
    public_delay_minutes: int = Field(
        default=15,
        ge=0,
        description="Minutes the public view lags behind the run. The owner sees it live.",
    )
    credentials: tuple[str, ...] = Field(
        default=(),
        description="Credentials every roster Agent must have bound to start the run, by "
        "name, even ones an App declares optional, such as [ALPACA_KEY].",
    )
    network: Literal["allowlist"] | None = Field(
        default=None,
        description="allowlist requires every Task's Environment to set network: allowlist "
        "(or no-network). Left out, an open network with a deny list is accepted too.",
    )

    @model_serializer(mode="wrap")
    def _serialize(self, handler: SerializerFunctionWrapHandler) -> Any:
        data = handler(self)
        if isinstance(data, dict) and not data.get("credentials"):
            data.pop("credentials", None)
        # A live Benchmark that leaves network out keeps the identity it had before it.
        if isinstance(data, dict) and data.get("network") is None:
            data.pop("network", None)
        return data

    @field_validator("credentials")
    @classmethod
    def _credential_names(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        for name in value:
            if not re.fullmatch(r"[A-Z_][A-Z0-9_]*", name):
                raise ValueError(
                    f"credentials entry {name!r} must be a credential's name, such as ALPACA_KEY"
                )
        if len(set(value)) != len(value):
            raise ValueError("credentials lists a name twice")
        return value

    @field_validator("roster")
    @classmethod
    def _plain_names(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        for name in value:
            if not name.strip() or "@" in name:
                raise ValueError(
                    f"roster entry {name!r} must be an Agent's name, such as claude-native, "
                    "without a version"
                )
        if len(set(value)) != len(value):
            twice = sorted({name for name in value if value.count(name) > 1})
            raise ValueError(f"roster lists {', '.join(twice)} more than once")
        return value


def _without_unset_live(data: Any) -> Any:
    """Drop an unset ``live`` from serialized data.

    A Benchmark that doesn't run live serializes, and so hashes, as it did
    before ``live`` existed.

    Returns:
        ``data``, without ``live`` when it is ``None``.
    """
    if isinstance(data, dict) and "live" in data and data["live"] is None:
        del data["live"]
    return data


def _network_value(network: Any) -> str | None:
    return None if network is None else str(getattr(network, "value", network))


def _live_problems(
    live: LiveSettings | None,
    heldout: Sequence[str],
    tracks: Sequence[EvaluationTrack],
    tasks: Sequence[tuple[str, ExecutionLimits, bool]],
    networks: Mapping[str, str | None] | None = None,
) -> list[str]:
    """What keeps a Benchmark from running live, or from leaving a time limit out.

    ``tasks`` gives each Task's name, its Environment's limits, and whether the
    Environment has a party; ``networks`` each Task's Environment network, as written.

    Returns:
        One plain sentence per problem.
    """
    unlimited = [name for name, limits, _ in tasks if limits.max_seconds is None]
    if live is None:
        return [
            f"Task {name!r} has no limits.max_seconds, which only a Task in a live "
            "Benchmark may leave out. Set it, such as max_seconds: 600, or add live: to "
            "this Benchmark."
            for name in unlimited
        ]
    problems: list[str] = []
    if heldout:
        problems.append(
            "A live Benchmark cannot hold Tasks out: each roster Agent runs every Task "
            f"for as long as the run lasts, so none is kept back. Remove heldout: "
            f"({', '.join(heldout)})."
        )
    repeated = [track.reference for track in tracks if track.attempts > 1]
    if repeated:
        problems.append(
            "A live Benchmark runs each Task once per roster Agent, so a track cannot ask "
            f"for more attempts. Set attempts: 1 on {', '.join(repeated)}."
        )
    shared = [name for name, _, party in tasks if party]
    if shared:
        problems.append(
            "A live Benchmark runs one Agent per episode, so it cannot include a Task "
            f"several Agents share: {', '.join(shared)}."
        )
    if live.network == "allowlist":
        unlisted = [
            name
            for name, network in (networks or {}).items()
            if network not in {"allowlist", "no-network"}
        ]
        if unlisted:
            problems.append(
                "This live Benchmark sets network: allowlist, so every Task's Environment "
                "must set network: allowlist (or no-network). These don't: "
                f"{', '.join(unlisted)}."
            )
    return problems


RELEASE_FIELDS = (
    "seatings",
    "opponents",
    "categories",
    "scoring",
    "tracks",
    "default_view",
    "purpose",
    "success",
    "limitations",
    "license",
    "forked_from",
    "canary",
    "live",
)


# Scoring rules added after Benchmarks were first saved. At their default they
# are left out of the digest, so an older Benchmark keeps its identity.
_LATER_SCORING_FIELDS = ("harness_timeout", "integrity")


class BenchmarkRelease(FrozenModel):
    """What a Benchmark version declares beyond its Tasks.

    Every Benchmark version is a release: its Tasks, their Environments and
    Verifiers, and these rules are fixed once it is saved.

    Attributes:
        categories: Named groups of Tasks, scored together in results.
        scoring: How attempts become one score per configuration.
        tracks: Versioned conditions results are compared under.
        default_view: Which comparison readers see first: ``"models"`` under
            a controlled setup, or ``"agents"`` as complete systems.
        purpose: What the Benchmark measures and who it helps.
        success: What a successful Task attempt means.
        limitations: What results do not show.
        license: License for the Benchmark and its published results.
        forked_from: Immutable reference of the release this was derived from.
        canary: A GUID kept out of every agent-visible file and placed beside
            the Verifiers and answer keys. An Agent that writes it saw a grader
            file, or its model was trained on this Benchmark.
        seatings: At a Task several Agents share, ``rotate`` plays each
            evaluated Agent once from every seat, so position doesn't decide
            the result; ``fixed`` seats it only in ``seat_1``.
        opponents: Agents, as ``AGENT@VERSION``, that fill the other seats at
            a Task several Agents share, the same every run. They are not
            ranked. A cooperative Task without them seats the evaluated Agent
            in every seat.
        live: How the Benchmark runs live, with a fixed roster of Agents
            measured on a schedule. Unset for an ordinary Benchmark.
    """

    seatings: Literal["rotate", "fixed"] = "rotate"
    opponents: tuple[str, ...] = ()
    categories: tuple[BenchmarkCategory, ...] = ()
    scoring: BenchmarkScoring = Field(default_factory=BenchmarkScoring)
    tracks: tuple[EvaluationTrack, ...] = ()
    default_view: Literal["models", "agents"] = "agents"
    purpose: str = ""
    success: str = ""
    limitations: tuple[str, ...] = ()
    license: str = ""
    forked_from: str | None = None
    canary: str | None = Field(default=None, pattern=r"^[A-Za-z0-9-]{16,64}$")
    live: LiveSettings | None = Field(
        default=None,
        description="Run the Benchmark live: a roster of Agents, a schedule, and budgets.",
    )

    def _release_payload(self) -> dict[str, Any]:
        """Release fields that differ from their defaults.

        Leaving defaults out keeps the digest of a Benchmark saved before these
        fields existed unchanged.

        Returns:
            Non-default release fields in JSON form.
        """
        payload = self.model_dump(mode="json", include=set(RELEASE_FIELDS))
        scoring = payload["scoring"]
        for name in _LATER_SCORING_FIELDS:
            if scoring[name] == BenchmarkScoring.model_fields[name].default:
                del scoring[name]
        defaults = BenchmarkRelease().model_dump(mode="json")
        for name in _LATER_SCORING_FIELDS:
            del defaults["scoring"][name]
        return {key: value for key, value in payload.items() if value != defaults[key]}

    def _validate_release(self, name: str, limits: Sequence[tuple[str, ExecutionLimits]]) -> None:
        validate_release_rules(
            [task for task, _ in limits],
            self.categories,
            self.scoring,
            self.tracks,
            self.default_view,
        )
        issues = [
            issue
            for track in self.tracks
            for task, limit in limits
            for issue in check_track_limits(
                track,
                task,
                max_turns=limit.max_turns,
                max_seconds=limit.max_seconds,
                max_cost_usd=limit.max_cost_usd,
            )
        ]
        if issues:
            raise ValueError(f"Cannot create Benchmark {name!r}.\n" + "\n".join(issues))


def _check_ranking(
    name: str,
    primary_metric: str,
    heldout: Sequence[str],
    verifiers: Mapping[str, Sequence[Any]],
) -> None:
    """Check what a Benchmark ranks on, and that its held-out Tasks are its own.

    ``primary_metric`` must be ``score``, a built-in, or a metric some Task's
    Verifier declares; a Benchmark whose Tasks declare only number checks has no
    score, so it ranks on one of them.

    Raises:
        ValueError: When the metric or a held-out Task is unknown, or every Task
            is held out.
    """
    from plural.metrics import BUILTIN_METRICS

    numbers = {
        check.name
        for items in verifiers.values()
        for verifier in items
        for check in getattr(verifier, "checks", ())
        if not check.scored
    }
    scored = any(
        check.scored
        for items in verifiers.values()
        for verifier in items
        for check in getattr(verifier, "checks", ())
    )
    if primary_metric == "score" and not scored:
        raise ValueError(
            f"Cannot create Benchmark {name!r}.\nIts Tasks' Verifiers declare only number "
            "checks, so it has no score to rank on. Set primary_metric to one of them: "
            f"{', '.join(sorted(numbers)) or 'none'}."
        )
    if primary_metric != "score":
        known = set(BUILTIN_METRICS) | {
            spec.name
            for items in verifiers.values()
            for verifier in items
            for spec in getattr(verifier, "metric_specs", ())
        }
        if primary_metric not in known:
            raise ValueError(
                f"Cannot create Benchmark {name!r}.\nprimary_metric {primary_metric!r} is "
                "not score, a built-in metric, or a metric its Tasks' Verifiers declare. "
                f"Known metrics: {', '.join(sorted(known)) or 'none'}."
            )
    unknown = sorted(set(heldout) - set(verifiers))
    if unknown:
        raise ValueError(
            f"Cannot create Benchmark {name!r}.\nheldout names Tasks it does not have: "
            + ", ".join(unknown)
        )
    if len(set(heldout)) != len(heldout):
        raise ValueError(f"Cannot create Benchmark {name!r}.\nheldout lists a Task twice")
    if heldout and set(heldout) >= set(verifiers):
        raise ValueError(
            f"Cannot create Benchmark {name!r}.\nEvery Task is held out, so a plain run "
            "would have nothing to run. List only some Tasks under heldout:, such as "
            "a third."
        )


class BenchmarkDefinition(BenchmarkRelease):
    """A revisioned ordered selection of Tasks across Environments."""

    schema_version: Literal["2"] = "2"
    name: str = Field(min_length=1)
    revision: str = Field(default="0.1.0", min_length=1)
    source_hash: str | None = None
    tasks: tuple[TaskDefinition, ...] = Field(min_length=1)
    primary_metric: str = "score"
    description: str = ""
    metadata: dict[str, Any] = Field(default_factory=dict)
    heldout: tuple[str, ...] = ()
    """Task names kept back for confirmation; a plain run leaves them out."""

    @model_serializer(mode="wrap")
    def _serialize(self, handler: SerializerFunctionWrapHandler) -> Any:
        return _without_unset_live(handler(self))

    @model_validator(mode="after")
    def _unique_tasks(self) -> BenchmarkDefinition:
        identities = [task.identity for task in self.tasks]
        if len(identities) != len(set(identities)):
            raise ValueError("benchmark Task revisions must be unique")
        problems = [
            problem
            for task in self.tasks
            for problem in benchmark_problems(
                task.task_id,
                task.environment,
                party_size=task.party_size,
                competitive=task.competitive,
                live=self.live is not None,
            )
        ]
        problems += _party_problems(
            [(task.task_id, task.party is not None, task.competitive) for task in self.tasks],
            self.opponents,
        )
        problems += _live_problems(
            self.live,
            self.heldout,
            self.tracks,
            [
                (task.task_id, task.environment.limits, task.party is not None)
                for task in self.tasks
            ],
            {task.task_id: _network_value(task.environment.runtime.network) for task in self.tasks},
        )
        if problems:
            raise ValueError(f"Cannot create Benchmark {self.name!r}.\n" + "\n".join(problems))
        self._validate_release(
            self.name, [(task.task_id, task.environment.limits) for task in self.tasks]
        )
        _check_ranking(
            self.name,
            self.primary_metric,
            self.heldout,
            {task.task_id: tuple(task.verifiers) for task in self.tasks},
        )
        return self

    @property
    def dev_tasks(self) -> tuple[TaskDefinition, ...]:
        """The Tasks a plain run uses: every Task that is not held out."""
        kept = set(self.heldout)
        return tuple(task for task in self.tasks if task.task_id not in kept)

    @property
    def heldout_definitions(self) -> tuple[TaskDefinition, ...]:
        """The held-out Tasks, which only a ``--heldout`` run uses."""
        kept = set(self.heldout)
        return tuple(task for task in self.tasks if task.task_id in kept)

    @property
    def reproducible(self) -> bool:
        """Whether every Task starts from state Plural controls; false with a live App."""
        return all(task.environment.reproducible for task in self.tasks)

    @property
    def content_hash(self) -> str:
        """Stable Benchmark revision digest."""
        if self.source_hash:
            return self.source_hash
        payload = self.model_dump(exclude={"source_hash", *RELEASE_FIELDS})
        # A Benchmark without held-out Tasks hashes as it did before them.
        if not payload.get("heldout"):
            payload.pop("heldout", None)
        return content_hash({**payload, **self._release_payload()})

    @property
    def benchmark_id(self) -> str:
        """Stable Benchmark revision identifier."""
        return stable_id("bmk", self)


class TaskPin(FrozenModel):
    """Immutable Task identity pinned by a Benchmark."""

    name: str
    version: str
    content_hash: str


class TaskUpdate(FrozenModel):
    """One Task name whose pinned version or content changed."""

    before: TaskPin
    after: TaskPin


class BenchmarkDiff(FrozenModel):
    """Canonical structured difference between two Benchmark versions."""

    added: tuple[TaskPin, ...] = ()
    removed: tuple[TaskPin, ...] = ()
    updated: tuple[TaskUpdate, ...] = ()
    reordered: bool = False
    configuration_changes: dict[str, tuple[Any, Any]] = Field(default_factory=dict)

    @property
    def changed(self) -> bool:
        """Whether any pinned dependency or Benchmark setting changed."""
        return bool(
            self.added
            or self.removed
            or self.updated
            or self.reordered
            or self.configuration_changes
        )


class Benchmark(BenchmarkRelease):
    """A semantic version that pins an ordered set of Tasks.

    Each version is a release. Beyond its Tasks it may declare categories,
    scoring rules, and evaluation tracks; see :class:`BenchmarkRelease`.
    ``title`` is only the display name in the hosted project.
    """

    name: str = Field(min_length=1)
    title: str | None = Field(
        default=None,
        min_length=1,
        description="Display name in the hosted project. Defaults to name.",
    )
    version: str
    tasks: tuple[Task, ...] = Field(min_length=1)
    verifiers: tuple[VerifierDefinition, ...] = ()
    """Verifiers that grade every Task, before the extras each Task lists."""
    primary_metric: str = "score"
    """What the leaderboard ranks on: ``score``, a built-in metric such as
    ``cost_usd``, or a metric a Task's Verifier declares."""
    description: str = ""
    metadata: dict[str, Any] = Field(default_factory=dict)
    heldout: tuple[str, ...] = ()
    """Tasks kept back for confirmation. A plain run leaves them out; each run
    that includes them is a peek, and is counted."""

    @model_serializer(mode="wrap")
    def _serialize(self, handler: SerializerFunctionWrapHandler) -> Any:
        return _without_unset_live(without_unset_title(handler(self)))

    @model_validator(mode="after")
    def _valid_benchmark(self) -> Benchmark:
        semantic_version(self.version)
        names = [task.name for task in self.tasks]
        if len(names) != len(set(names)):
            raise ValueError("benchmark Task names must be unique")
        problems = [
            problem
            for task in self.tasks
            for problem in benchmark_problems(
                task.name,
                task._environment_definition(),
                party_size=task.party_size,
                competitive=task.competitive,
                live=self.live is not None,
            )
        ]
        problems += _party_problems(
            [
                (task.name, task._environment_definition().party is not None, task.competitive)
                for task in self.tasks
            ],
            self.opponents,
        )
        problems += _live_problems(
            self.live,
            self.heldout,
            self.tracks,
            [
                (
                    task.name,
                    task._environment_definition().limits,
                    task._environment_definition().party is not None,
                )
                for task in self.tasks
            ],
            {
                task.name: _network_value(task._environment_definition().runtime.network)
                for task in self.tasks
            },
        )
        if problems:
            raise ValueError(f"Cannot create Benchmark {self.name!r}.\n" + "\n".join(problems))
        self._validate_release(
            self.name,
            [(task.name, task._environment_definition().limits) for task in self.tasks]
            if self.tracks
            else [(name, ExecutionLimits()) for name in names],
        )
        try:
            graded = {task.name: attached(self.verifiers, task.verifiers) for task in self.tasks}
        except ValueError as exc:
            raise ValueError(f"Cannot create Benchmark {self.name!r}.\n{exc}") from None
        shared = [
            error for name, items in graded.items() for error in shared_check_errors(name, items)
        ]
        if shared:
            raise ValueError(f"Cannot create Benchmark {self.name!r}.\n" + "\n".join(shared))
        ungraded = sorted(
            name for name, items in graded.items() if not any(item.grades for item in items)
        )
        if ungraded:
            raise ValueError(
                f"Cannot create Benchmark {self.name!r}.\nNo Verifier grades "
                f"{', '.join(ungraded)}. List one under the Benchmark's verifiers:, which "
                "grade every Task, or under the Task's own."
            )
        _check_ranking(self.name, self.primary_metric, self.heldout, graded)
        return self

    @property
    def reproducible(self) -> bool:
        """Whether every Task starts from state Plural controls; false with a live App."""
        return all(task._environment_definition().reproducible for task in self.tasks)

    @property
    def task_pins(self) -> tuple[TaskPin, ...]:
        """Ordered immutable Task identities."""
        return tuple(
            TaskPin(name=task.name, version=task.version, content_hash=task.content_hash)
            for task in self.tasks
        )

    @property
    def content_hash(self) -> str:
        """Stable Benchmark version digest."""
        release = self._release_payload()
        release.pop("forked_from", None)
        return revision_hash(
            "benchmark",
            {
                "tasks": [task.content_hash for task in self.tasks],
                **(
                    {"verifiers": [verifier.content_hash for verifier in self.verifiers]}
                    if self.verifiers
                    else {}
                ),
                "primary_metric": self.primary_metric,
                "description": self.description,
                "metadata": self.metadata,
                **release,
                **({"heldout": sorted(self.heldout)} if self.heldout else {}),
            },
        )

    @property
    def benchmark_id(self) -> str:
        """Stable Benchmark identifier."""
        return stable_id("bmk", self)

    def diff(self, other: Benchmark) -> BenchmarkDiff:
        """Return the structured pin and configuration changes from this version."""
        before = {pin.name: pin for pin in self.task_pins}
        after = {pin.name: pin for pin in other.task_pins}
        added = tuple(after[name] for name in after.keys() - before.keys())
        removed = tuple(before[name] for name in before.keys() - after.keys())
        updated = tuple(
            TaskUpdate(before=before[name], after=after[name])
            for name in before.keys() & after.keys()
            if before[name] != after[name]
        )
        shared_before = [pin.name for pin in self.task_pins if pin.name in after]
        shared_after = [pin.name for pin in other.task_pins if pin.name in before]
        before_release = self.model_dump(mode="json", include=set(RELEASE_FIELDS))
        after_release = other.model_dump(mode="json", include=set(RELEASE_FIELDS))
        configuration_changes = {
            field: (getattr(self, field), getattr(other, field))
            for field in ("primary_metric", "description", "metadata", "heldout")
            if getattr(self, field) != getattr(other, field)
        }
        verifiers = (
            tuple(f"{item.name}@{item.version}" for item in self.verifiers),
            tuple(f"{item.name}@{item.version}" for item in other.verifiers),
        )
        if [item.content_hash for item in self.verifiers] != [
            item.content_hash for item in other.verifiers
        ]:
            configuration_changes["verifiers"] = verifiers
        configuration_changes.update(
            {
                field: (before_release.get(field), after_release.get(field))
                for field in RELEASE_FIELDS
                if before_release.get(field) != after_release.get(field)
            }
        )
        return BenchmarkDiff(
            added=tuple(sorted(added, key=lambda pin: pin.name)),
            removed=tuple(sorted(removed, key=lambda pin: pin.name)),
            updated=tuple(sorted(updated, key=lambda item: item.before.name)),
            reordered=shared_before != shared_after,
            configuration_changes=configuration_changes,
        )

    def dependency_graph(self) -> dict[str, Any]:
        """Export the complete pinned graph in deterministic dependency order.

        Returns:
            Benchmark metadata and all pinned Task dependencies.
        """
        environments: dict[str, dict[str, Any]] = {}
        verifiers: dict[str, dict[str, Any]] = {}
        task_payloads: list[dict[str, Any]] = []
        for task in self.tasks:
            environment = task._environment_definition()
            environments.setdefault(
                environment.content_hash,
                environment.model_dump(mode="json"),
            )
            for verifier in (*self.verifiers, *task.verifiers):
                verifiers.setdefault(
                    verifier.content_hash,
                    verifier.model_dump(mode="json"),
                )
            task_payloads.append(task._definition(self.verifiers).model_dump(mode="json"))
        return {
            "benchmark": {
                "name": self.name,
                "version": self.version,
                "primary_metric": self.primary_metric,
                "description": self.description,
                "metadata": self.metadata,
                **self._release_payload(),
                "task_pins": [pin.model_dump(mode="json") for pin in self.task_pins],
                "content_hash": self.content_hash,
            },
            "tasks": task_payloads,
            "environments": [environments[digest] for digest in sorted(environments)],
            "verifiers": [verifiers[digest] for digest in sorted(verifiers)],
        }

    def export(self) -> dict[str, Any]:
        """Return the deterministic complete dependency graph."""
        return self.dependency_graph()

    def _definition(self) -> BenchmarkDefinition:
        """Compile this Benchmark into the current execution contract.

        Returns:
            The internal immutable execution definition.
        """
        return BenchmarkDefinition(
            name=self.name,
            revision=self.version,
            source_hash=self.content_hash,
            tasks=tuple(task._definition(self.verifiers) for task in self.tasks),
            primary_metric=self.primary_metric,
            description=self.description,
            metadata=self.metadata,
            heldout=self.heldout,
            **{field: getattr(self, field) for field in RELEASE_FIELDS},
        )


__all__ = [
    "RELEASE_FIELDS",
    "Benchmark",
    "BenchmarkDefinition",
    "BenchmarkRelease",
    "BenchmarkDiff",
    "LiveBudgets",
    "LiveSchedule",
    "LiveSegmentHours",
    "LiveSettings",
    "Task",
    "TaskDefinition",
    "TaskPin",
    "TaskUpdate",
    "validate_task_state",
]
