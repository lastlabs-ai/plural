"""The App authoring API: a named bundle of actions with optional state hooks."""

from __future__ import annotations

import inspect
import json
import random
import re
import sys
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any, ClassVar, Generic, cast, get_args, get_origin

from pydantic import BaseModel, ValidationError, validate_call

from plural.apps.definition import (
    AppAction,
    AppControl,
    AppDefinition,
    AppKind,
    SecretReference,
    derive_control,
)
from plural.environments.action_registry import (
    action_options,
    function_schema,
    is_env_action,
    iter_env_actions,
)
from plural.environments.types import Observation, State, StateT
from plural.parts import is_parts, split

RESERVED_ACTION_NAMES = frozenset(
    {
        # Hooks the App host calls.
        "reset",
        "snapshot",
        "restore",
        "call",
        "close",
        "view",
        "terminated",
        "truncated",
        "turn",
        "forfeit",
        "observe",
        "step_info",
        "sim_time",
        "advance",
        "next_event_time",
        "action_duration",
        "refresh",
        # Methods the App base class provides.
        "actions",
        "definition",
        "due_events",
        "has_reset",
        "has_snapshot",
        "is_local",
        "now",
        "peer",
        "resolved_control",
        "restore_status",
        "schedule",
        "trial_key",
    }
)
"""Names an ``@action`` may not take, as its method name or its ``name=``.

Each is an App hook or a method of :class:`App`. An action with one of these
names would replace the hook, such as a seat's ``observe`` view, so it is
refused when the App class is defined."""


def _snake(name: str) -> str:
    words = re.sub(r"(?<!^)(?=[A-Z])", "_", name).lower()
    return re.sub(r"[^a-z0-9_]+", "_", words).strip("_") or "app"


def _json_safe(value: Any) -> Any:
    if isinstance(value, BaseModel):
        return value.model_dump(mode="json")
    return json.loads(json.dumps(value, sort_keys=True, default=str))


class App(Generic[StateT]):
    """A named bundle of actions the Agent can take, with optional state hooks.

    Subclass ``App`` and mark methods with :func:`~plural.action`. What an
    action returns is what the Agent sees next. Hidden facts belong on
    ``self.state``, a typed :class:`~plural.State` that Verifiers read and the
    Agent never sees::

        class Wordle(App[Game]):
            @action
            def guess(self, word: str) -> str: ...

    A Python App is ``owned``: a fresh Runtime is a fresh App, its default
    :meth:`reset` loads the Task's initial state, and its default
    :meth:`snapshot` returns ``self.state``. Connect an existing system with
    :meth:`App.mcp` or :meth:`App.openapi` instead.

    Keyword arguments passed to the constructor are kept, so a Job can rebuild
    the same App inside a Runtime. Pass settings as JSON-safe keywords.
    """

    name: str = ""
    description: str = ""
    kind: ClassVar[AppKind] = "python"
    state_type: ClassVar[type[State]] = State
    secrets: Sequence[str | SecretReference] = ()
    credentials: Sequence[str | SecretReference] = ()
    control: ClassVar[AppControl | None] = None
    snapshot_on_step: ClassVar[bool] = True
    restorable: ClassVar[bool] = True
    """Whether :meth:`restore` puts the App back exactly as a snapshot found it.

    The default :meth:`restore` loads ``self.state``. An App that keeps facts
    outside ``self.state`` overrides :meth:`restore` or sets this to ``False``,
    and a fork from one of its Trials is refused."""
    external_state: ClassVar[bool] = False
    """Whether the App's State lives outside the sandbox, such as a brokerage account.

    Plural never resets or restores such an App. An episode starts by loading the
    Task's initial state into ``self.state`` as data, without calling
    :meth:`reset`, then calls :meth:`refresh`; a resumed live segment loads the
    last State it saw the same way, without :meth:`restore`, then calls
    :meth:`refresh`. Only a live Benchmark accepts such an App."""

    _init_config: dict[str, Any]
    _now: float | None
    _scheduled: list[dict[str, Any]]
    _sim: Any = None
    _source_file: ClassVar[Path | None] = None
    state: StateT
    task_info: Any = None
    """The Task's ``info``, available to :meth:`reset`."""
    workspace: Path
    """The Environment workspace: the folder holding its files in a Runtime."""
    seats: tuple[str, ...] = ()
    """The Task's seats, such as ``("button", "big_blind")``, when several Agents
    play. Empty for a Task one Agent works alone. Set before :meth:`reset`."""
    seat: str | None = None
    """The seat taking the current action, while an action runs; ``None`` alone."""
    seed: int | None = None
    """The episode's seed. In a Job it is the same for every Agent on one attempt
    of a Task, so they face the same world. Set before :meth:`reset`."""
    trial_key: str = ""
    """A stable, opaque key for this Trial, such as ``tk_3f9c...``: the same in
    every segment of a live run, after a sandbox restart, and when the Trial
    starts over without a checkpoint, and different for every roster Agent and
    Task. It names no Agent, credential, or other Trial, and nothing shows it
    to the Agent unless the App does. Use it to tag what the App leaves outside
    the sandbox, such as a broker order's id. Set before :meth:`reset` and
    :meth:`refresh` in a Job; empty outside one."""
    rng: random.Random
    """Random numbers drawn from :attr:`seed`, so an episode can be repeated. Use
    it instead of the ``random`` module. Set before :meth:`reset`."""

    def __init_subclass__(cls, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)
        cls._source_file = _defining_file(cls)
        for attr, value in cls.__dict__.items():
            if callable(value) and is_env_action(value):
                _refuse_reserved(cls, attr, value)

    def __new__(cls, *args: Any, **kwargs: Any) -> App[Any]:
        """Keep the constructor keywords so the App can be rebuilt in a Runtime.

        Returns:
            The new App.
        """
        if args:
            raise TypeError(
                f"Pass {cls.__name__} settings as keyword arguments, such as "
                f"{cls.__name__}(name='crm'), so a Job can rebuild it in a Runtime"
            )
        instance = super().__new__(cls)
        instance._init_config = dict(kwargs)
        instance.workspace = Path.cwd()
        instance.rng = random.Random()
        instance._now = None
        instance._scheduled = []
        return instance

    def __init__(
        self,
        *,
        name: str | None = None,
        description: str | None = None,
        secrets: Iterable[str | SecretReference] | None = None,
        credentials: Iterable[str | SecretReference] | None = None,
    ) -> None:
        self.name = name or type(self).name or _snake(type(self).__name__)
        if description is None:
            # The built-in kinds' docstrings document Plural, not the user's App.
            builtin = type(self).__module__.startswith("plural.")
            own_doc = None if builtin else type(self).__dict__.get("__doc__")
            description = type(self).description or (inspect.cleandoc(own_doc) if own_doc else "")
        self.description = description
        declared = type(self).secrets if secrets is None else tuple(secrets)
        self.secrets = tuple(SecretReference.model_validate(item) for item in declared)
        needed = type(self).credentials if credentials is None else tuple(credentials)
        self.credentials = tuple(SecretReference.model_validate(item) for item in needed)
        self.state = cast(StateT, self._state_type()())

    # Factories for Apps that connect existing systems.

    @staticmethod
    def mcp(name: str, **settings: Any) -> App[Any]:
        """Connect an MCP server as an App. See :class:`plural.apps.MCPApp`.

        Returns:
            An MCP App.
        """
        from plural.apps.mcp import MCPApp

        return MCPApp(name=name, **settings)

    @staticmethod
    def openapi(name: str, **settings: Any) -> App[Any]:
        """Connect an HTTP API described by an OpenAPI document as an App.

        Returns:
            An OpenAPI App.
        """
        from plural.apps.openapi import OpenAPIApp

        return OpenAPIApp(name=name, **settings)

    @staticmethod
    def replay(name: str, **settings: Any) -> App[Any]:
        """Answer actions from recorded traces.

        Returns:
            A replay App.
        """
        from plural.apps.replay import ReplayApp

        return ReplayApp(name=name, **settings)

    # Lifecycle hooks. Override what the App needs.

    def reset(self, initial_state: Mapping[str, Any]) -> Any:
        """Start an episode from the Task's initial state for this App.

        The default loads ``initial_state`` into ``self.state``. Override it
        to finish setting up, and return what the Agent should see first, or
        ``None`` for nothing.

        Returns:
            The App's opening observation, or ``None``.
        """
        self.state = cast(StateT, self._state_type().model_validate(dict(initial_state)))
        return None

    def snapshot(self) -> Any:
        """Return this App's state as JSON for Verifiers and verifiers.

        Returns:
            The App's state, or ``None`` when it cannot be read.
        """
        return self.state.model_dump(mode="json")

    def restore(self, snapshot: Any) -> None:
        """Put the App back as :meth:`snapshot` found it, without a reset.

        A fork or a Task that starts from a checkpoint calls this instead of
        :meth:`reset`. The default loads ``snapshot`` into ``self.state``.

        Args:
            snapshot: What :meth:`snapshot` returned at the checkpoint.
        """
        self.state = cast(StateT, self._state_type().model_validate(snapshot or {}))

    def restore_status(self) -> tuple[bool, str | None]:
        """Whether this App can be restored from a checkpoint, and why not.

        Returns:
            ``(True, None)``, or ``(False, reason)``.
        """
        if self.resolved_control() == "live":
            return False, f"App {self.name!r} is live; its state cannot be put back"
        if type(self).external_state:
            return False, (
                f"App {self.name!r} keeps its State outside the sandbox; it is refreshed, "
                "never put back"
            )
        if not type(self).restorable:
            return False, f"App {self.name!r} sets restorable = False"
        if not self.has_snapshot():
            return False, f"App {self.name!r} reports no snapshot to restore from"
        if not self.snapshot_on_step:
            return False, f"App {self.name!r} sets snapshot_on_step = False; no step has its State"
        return True, None

    def terminated(self) -> bool:
        """Return whether this App ended the episode."""
        return False

    def truncated(self) -> bool:
        """Return whether this App cut the episode short."""
        return False

    def turn(self) -> str | Sequence[str] | None:
        """Which seats may act now, when several Agents share the episode.

        Return one seat, as in a turn-based game; several, for moves made at
        the same time; an empty sequence while nobody may; or ``None``, the
        default, when any seat may act whenever it likes. An action from a seat
        that may not act is refused before it runs. With several Apps, a seat
        may act only when every App that answers allows it.

        Returns:
            The seats that may act, or ``None`` for any.
        """
        return None

    def forfeit(self, seat: str) -> None:
        """Take ``seat`` out of play: its Agent stopped, or held its turn too long.

        Plural calls this once per seat, then refuses that seat's actions and
        leaves it out of :meth:`turn`. Override it to move the turn on, fold
        its hand, or close its firm, so the other seats keep playing. The
        default does nothing, and an episode whose every turn waits on a
        forfeited seat ends as ``seat_forfeited``.
        """
        return None

    def observe(self, seat: str) -> Any:
        """What ``seat`` sees when its turn comes, such as its own cards.

        Each seat's Agent gets this before it acts, and only its own. Return
        ``None``, the default, when a seat learns everything from its actions.

        Returns:
            The seat's observation, or ``None``.
        """
        return None

    def step_info(self) -> dict[str, Any]:
        """Bookkeeping about the last action, recorded on the step.

        It goes in the step's ``info``, which reward ledgers and the run viewer
        read and the Agent never sees.

        Returns:
            A JSON-safe mapping, empty by default.
        """
        return {}

    def sim_time(self) -> float | str | None:
        """The simulated time now, for an App that runs its own clock.

        In an Environment with a ``clock`` it is the clock's time, :attr:`now`.
        Without one, a shop that advances a day per action may return the day
        number, so running metrics can be charted against simulated time as
        well as steps. Return a number or an ISO-8601 timestamp, the same kind
        every time. It is recorded beside each metric point and never shown to
        the Agent.

        Returns:
            The simulated time, or ``None`` for an App without a clock.

        Examples:
            >>> from plural import App
            >>> App().sim_time() is None
            True
        """
        return getattr(self, "_now", None)

    def peer(self, name: str) -> App[Any]:
        """Another App of the same Environment, such as the bank an order is paid from.

        What an action changes in a peer's State is recorded with the step, as
        the acting App's own changes are.

        Returns:
            The App.

        Raises:
            RuntimeError: Outside an App host.
            KeyError: When the Environment has no such App.
        """
        host = getattr(self, "_sim", None)
        if host is None:
            raise RuntimeError(f"App {self.name!r} reached for {name!r} outside an App host")
        apps: Mapping[str, App[Any]] = host.apps
        if name not in apps:
            raise KeyError(f"the Environment has no App {name!r} (it has {', '.join(apps)})")
        return apps[name]

    # Simulated time, in an Environment with a clock.

    @property
    def now(self) -> float:
        """The Environment clock's time, in its units. Set by the App host.

        Raises:
            RuntimeError: When the Environment has no clock.
        """
        if self._now is None:
            raise RuntimeError(
                f"App {self.name!r} read now, but its Environment has no clock. "
                "Give the Environment one, such as clock: {unit: day}."
            )
        return self._now

    def schedule(self, at: float, kind: str, /, **data: Any) -> None:
        """Have something happen at simulated time ``at``, such as a delivery.

        :meth:`advance` receives it from :meth:`due_events` once the clock
        reaches ``at``. Scheduled events are part of a checkpoint, so keep
        ``data`` JSON-safe.

        Raises:
            ValueError: When ``at`` is not a finite number.
        """
        moment = float(at)
        if moment != moment or moment in (float("inf"), float("-inf")):
            raise ValueError(f"schedule needs a finite time, not {at!r}")
        self._scheduled.append({"at": moment, "kind": str(kind), "data": _json_safe(data)})
        self._scheduled.sort(key=lambda item: item["at"])

    def due_events(self) -> list[dict[str, Any]]:
        """Remove and return every scheduled event whose time has come, oldest first.

        Returns:
            Each event as ``{"at", "kind", "data"}``.
        """
        now = self.now
        due = [item for item in self._scheduled if item["at"] <= now]
        self._scheduled = [item for item in self._scheduled if item["at"] > now]
        return due

    def next_event_time(self) -> float | None:
        """When this App next has something happen on its own, or ``None``.

        The default is the earliest :meth:`schedule` d event. A ``wait`` with
        no time waits until the earliest of every App's.

        Returns:
            A clock time, or ``None``.
        """
        return self._scheduled[0]["at"] if self._scheduled else None

    def advance(self, until: float) -> Sequence[Any]:
        """Bring the world up to ``until``, the clock's new time, and say what happened.

        The App host calls it as time passes, at each scheduled event's time
        and at the end of every wait, with :attr:`now` already set to
        ``until``. Each item returned is one event, recorded as a step with
        ``source: environment`` and shown to the Agent with its time. The
        default handles :meth:`due_events`, using each event's ``text``.

        Returns:
            The events, each a string or a JSON-safe value.
        """
        del until
        return [str(item["data"].get("text") or item["kind"]) for item in self.due_events()]

    def action_duration(self, action: str, arguments: Mapping[str, Any]) -> float:
        """How long one action takes, in clock units, when the clock is ``agent_paced``.

        Returns:
            The duration; 0, the default, takes no time.
        """
        del action, arguments
        return 0.0

    def refresh(self) -> None:
        """Bring State up to date with the outside world, before a wall-clock measurement.

        The App host calls it just before each measurement a Verifier takes on a
        wall-clock period (``every: {wall: 15m}``), whether or not the Agent is
        acting, so the measurement reads current facts, such as a portfolio read
        from a broker with the Agent's credential. It runs on the App host, never
        in the Agent's process. The default does nothing.
        """

    def view(self) -> dict[str, Any]:
        """Return an optional render document for the run viewer.

        Returns:
            A JSON-safe view, or an empty mapping.
        """
        return {}

    def close(self) -> None:
        """Release connections when the episode ends."""

    # Introspection used by the Environment and the App host.

    @classmethod
    def _state_type(cls) -> type[State]:
        for owner in cls.__mro__:
            for base in getattr(owner, "__orig_bases__", ()):
                if get_origin(base) is not None and issubclass(get_origin(base), App):
                    args = get_args(base)
                    if args and inspect.isclass(args[0]) and issubclass(args[0], State):
                        return args[0]
        return cls.state_type

    def _state_schema(self) -> dict[str, Any]:
        return self._state_type().model_json_schema()

    def actions(self) -> tuple[AppAction, ...]:
        """Return every action this App offers the Agent."""
        declared: list[AppAction] = []
        for action_name, func in iter_env_actions(type(self)):
            _refuse_reserved(type(self), func.__name__, func)
            options = action_options(func)
            declared.append(
                AppAction(
                    name=action_name,
                    description=(inspect.getdoc(func) or action_name).strip(),
                    parameters=function_schema(func),
                    mutates_state=not options.get("read_only", False),
                    timeout_seconds=float(options.get("timeout_seconds", 30)),
                )
            )
        return tuple(declared)

    def call(self, action: str, arguments: Mapping[str, Any]) -> Any:
        """Run one action and return what the Agent sees.

        Invalid arguments raise ``ValueError``, which the Agent sees as an
        error while the episode continues.

        Returns:
            The action's observation.
        """
        method = None
        for action_name, func in iter_env_actions(type(self)):
            if action_name == action:
                method = getattr(self, func.__name__)
                break
        if method is None:
            available = ", ".join(item.name for item in self.actions()) or "none"
            raise ValueError(f"unknown action {action!r}; available actions: {available}")
        try:
            return validate_call(method)(**dict(arguments))
        except ValidationError as exc:
            problems = "; ".join(
                f"{'.'.join(str(part) for part in error['loc']) or 'arguments'}: {error['msg']}"
                for error in exc.errors()
            )
            raise ValueError(f"invalid arguments for {action!r}: {problems}") from None

    def has_reset(self) -> bool:
        """Whether this App sets up its own starting state.

        Returns:
            True when ``reset`` prepares each episode.
        """
        return True

    def has_snapshot(self) -> bool:
        """Whether this App can report its state.

        Returns:
            True when ``snapshot`` returns the App's state.
        """
        return True

    def is_local(self) -> bool:
        """Whether this App's state lives inside the Runtime.

        Returns:
            True when the App runs in the Runtime's workspace.
        """
        return True

    def resolved_control(self) -> AppControl:
        """How much of this App's state Plural controls.

        Returns:
            The declared control level, or the one derived from the App's hooks.
        """
        if type(self).control is not None:
            return type(self).control  # type: ignore[return-value]
        return derive_control(self.kind, local=self.is_local(), has_reset=self.has_reset())

    def _config(self) -> dict[str, Any]:
        config = {key: value for key, value in self._init_config.items() if key != "name"}
        try:
            return cast(dict[str, Any], _json_safe(config))
        except (TypeError, ValueError) as exc:
            raise ValueError(
                f"App {self.name!r} settings must be JSON-safe so a Job can rebuild it: {exc}"
            ) from exc

    def _class_file(self) -> Path | None:
        return type(self).__dict__.get("_source_file") or _defining_file(type(self))

    def _python_reference(self, root: Path | None) -> str | None:
        """Return ``file.py:Class`` relative to the Environment source, if user code."""
        if type(self).__module__.startswith("plural."):
            return None
        class_file = self._class_file()
        if class_file is None:
            raise ValueError(
                f"Cannot use App {self.name!r}: Plural could not find the file that "
                "defines it. Define the App class in a .py file."
            )
        if root is None:
            raise ValueError(
                f"Cannot use App {self.name!r}: its Environment has no source folder. "
                "Define the Environment in a .py file next to the App."
            )
        try:
            relative = class_file.relative_to(root).as_posix()
        except ValueError:
            raise ValueError(
                f"App {self.name!r} is defined in {class_file}, outside the Environment "
                f"source folder {root}. Move it into that folder so a Job can upload it."
            ) from None
        return f"{relative}:{type(self).__qualname__}"

    def definition(self, root: Path | None = None) -> AppDefinition:
        """Compile this App into its serialized declaration.

        ``root`` is the Environment's source folder; a user-defined App class
        must live inside it.

        Returns:
            The App's declaration.
        """
        return AppDefinition(
            name=self.name,
            kind=self.kind,
            description=self.description,
            python=self._python_reference(root),
            config=self._config(),
            actions=self.actions(),
            secrets=tuple(SecretReference.model_validate(item) for item in self.secrets),
            credentials=tuple(SecretReference.model_validate(item) for item in self.credentials),
            state_schema=self._state_schema(),
            has_reset=self.has_reset(),
            has_snapshot=self.has_snapshot(),
            control=self.resolved_control(),
            unrestorable=self.restore_status()[1],
            external_state=type(self).external_state,
        )


def _refuse_reserved(cls: type, attr: str, func: Any) -> None:
    """Raise when an ``@action`` would take the name of an App hook or method.

    Raises:
        TypeError: When the method name or the action name is reserved.
    """
    action_name = str(getattr(func, "__plural_action__", attr))
    for name in (attr, action_name):
        if name in RESERVED_ACTION_NAMES:
            raise TypeError(
                f"{cls.__name__}.{attr}: {name!r} is an App hook or method, so it can't "
                "be an @action; give the action another name. Reserved names: "
                f"{', '.join(sorted(RESERVED_ACTION_NAMES))}"
            )


def _defining_file(cls: type) -> Path | None:
    """The file that defines ``cls``, read while its module is still registered.

    Returns:
        The resolved path, or ``None`` for classes with no source file.
    """
    module = sys.modules.get(cls.__module__)
    filename = getattr(module, "__file__", None) if module is not None else None
    if filename:
        return Path(filename).resolve()
    try:
        source = inspect.getsourcefile(cls)
    except TypeError:
        return None
    return Path(source).resolve() if source else None


def observation_payload(value: Any) -> tuple[Any, str]:
    """Split an action result into its JSON form and the text the Agent reads.

    An image or file part, or a list of text and parts, becomes ``{"text",
    "parts"}``; see :mod:`plural.parts`.

    Returns:
        The JSON-safe observation and its rendered text.
    """
    if value is None:
        return None, ""
    from plural.environments.events import Event

    if isinstance(value, Event) or (
        isinstance(value, list | tuple) and value and all(isinstance(i, Event) for i in value)
    ):
        # What an every= action found reads as lines when the Agent calls it itself.
        events = [value] if isinstance(value, Event) else list(value)
        text = "\n".join(item.text for item in events)
        return {"text": text, "events": [item.text for item in events]}, text
    if isinstance(value, Observation):
        payload = value.model_dump(mode="json", exclude={"parts"})
        if value.parts:
            payload["parts"] = split(value.parts)[1]
        return payload, value.render()
    if is_parts(value):
        text, parts = split(value if isinstance(value, (list, tuple)) else [value])
        return {"text": text, "parts": parts}, text
    if isinstance(value, str):
        return {"text": value}, value
    if isinstance(value, BaseModel):
        payload = value.model_dump(mode="json")
        return payload, json.dumps(payload, sort_keys=True)
    payload = _json_safe(value)
    if isinstance(payload, dict) and isinstance(payload.get("text"), str) and len(payload) == 1:
        return payload, payload["text"]
    return payload, json.dumps(payload, sort_keys=True)


__all__ = ["RESERVED_ACTION_NAMES", "App", "observation_payload"]
