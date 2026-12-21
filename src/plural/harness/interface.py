"""Standard values passed to every class-based Harness."""

from __future__ import annotations

import contextlib
import json
import os
import subprocess
import time
import urllib.error
import urllib.request
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, ConfigDict, Field

from plural._renamed import renamed_attribute
from plural.budget import (
    Budget,
    LocalBudget,
    call_cost,
    exhausted_error,
    gateway_budget,
    mint_child_key,
)
from plural.common import FrozenModel
from plural.harness.deadline import call_timeout, episode_deadline
from plural.harness.episode import EpisodeRecorder
from plural.usage import normalize_usage, price_own_hardware

if TYPE_CHECKING:
    from plural.harness.protocol import HarnessResume
    from plural.harness.segments import SegmentEnding


class HarnessTask(FrozenModel):
    """Task view supplied to ``Harness.run``."""

    id: str = ""
    name: str = ""
    instructions: str = ""
    info: Any = None
    metadata: dict[str, Any] = Field(default_factory=dict)
    raw: dict[str, Any] = Field(default_factory=dict)

    @classmethod
    def from_payload(cls, payload: dict[str, Any]) -> HarnessTask:
        """Build a convenient Task view from the execution request."""
        return cls(
            id=str(payload.get("task_id") or payload.get("id") or ""),
            name=str(payload.get("name") or ""),
            instructions=str(payload.get("instructions") or payload.get("input") or ""),
            info=payload.get("info"),
            metadata=(
                dict(payload["metadata"]) if isinstance(payload.get("metadata"), dict) else {}
            ),
            raw=payload,
        )


class HarnessCompletion(FrozenModel):
    """One model response returned by ``HarnessAgent.complete``."""

    text: str
    tool_calls: tuple[dict[str, Any], ...] = ()
    usage: dict[str, Any] = Field(default_factory=dict)
    raw: dict[str, Any] = Field(default_factory=dict)
    cost_usd: float | None = None
    """What the call cost, as the gateway billed it or at catalog price."""
    budget: Budget | None = None
    """The Agent's budget after the call, or ``None`` when no budget is known."""


class HarnessAgent:
    """Agent configuration and model client supplied to ``Harness.run``."""

    def __init__(
        self,
        payload: dict[str, Any],
        *,
        model_resolution: dict[str, Any] | None = None,
        recorder: EpisodeRecorder | None = None,
        deadline: float | None = None,
        local_budget: LocalBudget | None = None,
    ) -> None:
        """Create the Agent a Harness drives.

        Args:
            payload: The Agent as the execution request sends it.
            model_resolution: The model the Job resolved for this Agent.
            recorder: Where each model call is recorded.
            deadline: The ``time.monotonic()`` at which the episode runs out of
                time. Each model call may wait until then. Defaults to now plus
                ``PLURAL_STOP_SECONDS``, or 600 seconds without it.
            local_budget: What calls count against when the gateway reports no
                budget. Defaults to the one ``PLURAL_BUDGET_LIMIT_USD`` sets.
        """
        self._recorder = recorder
        self._local_budget = (
            LocalBudget.from_environment() if local_budget is None else local_budget
        )
        self._key: str | None = None
        self._gateway_budgets = False
        self._deadline = episode_deadline() if deadline is None else deadline
        self.raw = dict(payload)
        self.name = str(payload.get("name") or "")
        self.model = str(payload.get("model") or "")
        self.instructions = str(payload.get("instructions") or "")
        self.routing = dict(payload["routing"]) if isinstance(payload.get("routing"), dict) else {}
        config = payload.get("harness_config")
        self.harness_config = dict(config) if isinstance(config, dict) else {}
        context = payload.get("context")
        self.context: dict[str, Any] | None = dict(context) if isinstance(context, dict) else None
        """The context policy the Agent chose, such as ``{"strategy": "window"}``, or
        ``None``. It is one of the Harness's :meth:`~plural.Harness.context_strategies`."""
        self.model_resolution = dict(model_resolution or {})

    harness_kwargs = renamed_attribute("harness_kwargs", "harness_config")

    def complete(
        self,
        messages: list[dict[str, Any]],
        *,
        tools: list[dict[str, Any]] | None = None,
        **options: Any,
    ) -> HarnessCompletion:
        """Call the Job's model gateway, or the Agent's own endpoint when it has one.

        The call may wait as long as the episode has left, so a slow local model
        is cut off by the Environment's ``max_seconds``, not a fixed timeout.
        """
        model = (
            self.model_resolution.get("catalog_model_id")
            or self.model_resolution.get("model")
            or self.model
        )
        payload: dict[str, Any] = {
            "model": model,
            "messages": messages,
            **self.routing,
            **options,
        }
        if tools:
            payload["tools"] = tools
        started = self._recorder.start() if self._recorder else None
        try:
            if not self._gateway_budgets and self._local_budget is not None:
                self._local_budget.check()
            response = _gateway_request(payload, call_timeout(self._deadline), key=self._key)
        except Exception as exc:
            if self._recorder and started:
                self._recorder.model_call(
                    started,
                    model=str(model),
                    messages=messages,
                    tools=tools,
                    error=str(exc),
                )
            raise
        choices = response.get("choices")
        message: dict[str, Any] = {}
        finish_reason: str | None = None
        if isinstance(choices, list) and choices and isinstance(choices[0], dict):
            raw_message = choices[0].get("message")
            if isinstance(raw_message, dict):
                message = raw_message
            if isinstance(choices[0].get("finish_reason"), str):
                finish_reason = choices[0]["finish_reason"]
        content = message.get("content")
        text = content if isinstance(content, str) else ""
        raw_tool_calls = message.get("tool_calls")
        tool_calls = (
            tuple(item for item in raw_tool_calls if isinstance(item, dict))
            if isinstance(raw_tool_calls, list)
            else ()
        )
        usage = response.get("usage")
        raw_usage = dict(usage) if isinstance(usage, dict) else {}
        cost = call_cost(response, str(response.get("model") or model))
        budget = Budget.from_payload(raw_usage.get("plural_budget"))
        if budget is not None:
            self._gateway_budgets = True
        elif self._local_budget is not None:
            self._local_budget.charge(cost or 0.0)
            budget = self._local_budget.snapshot()
        if self._recorder and started:
            self._recorder.model_call(
                started,
                model=str(response.get("model") or model),
                messages=messages,
                tools=tools,
                text=text,
                tool_calls=tool_calls,
                finish_reason=finish_reason,
                usage=normalize_usage(raw_usage, cost=response.get("cost")),
                request_id=_request_id(response),
            )
        return HarnessCompletion(
            text=text,
            tool_calls=tool_calls,
            usage=raw_usage,
            raw=response,
            cost_usd=cost,
            budget=budget,
        )

    def budget(self) -> Budget | None:
        """The Agent's budget now: from ``GET /v1/budget`` on the gateway, else counted here.

        Returns:
            The budget, or ``None`` when no limit is known and no gateway reports one.
        """
        base, key = _gateway_base()
        if base and (self._key or key):
            try:
                reported = gateway_budget(base, self._key or key)
            except (OSError, ValueError):
                reported = None
            if reported is not None:
                return reported
        return self._local_budget.snapshot() if self._local_budget is not None else None

    def child(self, name: str, *, ttl_seconds: int | None = None) -> HarnessAgent:
        """A sub-agent that calls the same model and draws on this Agent's budget.

        On the gateway it gets its own key from ``POST /v1/budget/child-keys``,
        whose spend counts toward this Agent's key and every key above it.
        Offline, it counts against a child of this Agent's local budget.

        Args:
            name: What the sub-agent is for, recorded on its key.
            ttl_seconds: How long its key lasts; never longer than this Agent's.

        Returns:
            The sub-agent, recording its calls with this Agent's.
        """
        sub = HarnessAgent(
            self.raw,
            model_resolution=self.model_resolution,
            recorder=self._recorder,
            deadline=self._deadline,
            local_budget=self._local_budget.child() if self._local_budget is not None else None,
        )
        base, key = _gateway_base()
        if base and (self._key or key):
            sub._key, _ = mint_child_key(base, self._key or key, name, ttl_seconds=ttl_seconds)
        return sub


class HarnessStep(FrozenModel):
    """One Environment transition returned to a custom Harness.

    A Harness never sees a reward: the App host keeps every reward to itself.
    """

    observation: Any = None
    terminated: bool = False
    truncated: bool = False
    info: dict[str, Any] = Field(default_factory=dict)

    @property
    def done(self) -> bool:
        """Whether the Environment ended the episode."""
        return self.terminated or self.truncated


class SeatTurn(BaseModel):
    """One seat's turn and view, in a Task several Agents share."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    seat: str = ""
    your_turn: bool = False
    waiting_for: tuple[str, ...] = ()
    observation: Any = None
    terminated: bool = False
    truncated: bool = False

    @property
    def done(self) -> bool:
        """Whether the episode has ended."""
        return self.terminated or self.truncated


ACTION_TIMEOUT_SECONDS = 600.0
"""How long one call to the App host (an action, a turn check) may take by default."""


def _longest(default: float | None, declared: Any) -> float | None:
    """The time limit for one action: the default, or longer when the action declares it.

    A real-time ``wait`` declares a day, so it isn't cut off while it sleeps.

    Returns:
        Seconds, or ``None`` for no limit.
    """
    if default is None:
        return None
    try:
        own = float(declared) + 30.0
    except (TypeError, ValueError):
        return default
    return max(default, own)


class HarnessEnvironment:
    """Environment controls supplied to ``Harness.run``.

    Every call to the App host has a time limit, ``action_timeout_seconds``
    (ten minutes unless set), so a hung action raises :class:`TimeoutError`
    instead of holding the Harness, and every other seat, forever.
    """

    def __init__(
        self,
        payload: dict[str, Any],
        *,
        recorder: EpisodeRecorder | None = None,
        resume: dict[str, Any] | None = None,
    ) -> None:
        self._recorder = recorder
        self.raw = dict(payload)
        self._resume = resume
        self.name = str(payload.get("name") or "")
        self.overview = str(payload.get("overview") or "")
        self.workspace = str(payload.get("workspace") or "/workspace/environment")
        raw_actions = payload.get("actions")
        self.actions = (
            tuple(dict(item) for item in raw_actions if isinstance(item, dict))
            if isinstance(raw_actions, list)
            else ()
        )
        self._observation = payload.get("observation")
        self.action_timeout_seconds: float | None = ACTION_TIMEOUT_SECONDS
        self.turns = 0
        self.terminated = False
        self.truncated = False

    def _call_host(
        self, what: str, args: list[str], *, seconds: float | None = None, **options: Any
    ) -> subprocess.CompletedProcess[bytes]:
        """Run one App host command within ``seconds``, or ``action_timeout_seconds``.

        Raises:
            TimeoutError: When the host didn't answer in time.
        """
        limit = self.action_timeout_seconds if seconds is None else seconds
        try:
            return subprocess.run(args, timeout=limit, **options)
        except subprocess.TimeoutExpired as exc:
            raise TimeoutError(f"The App host didn't answer {what} within {limit:g} s") from exc

    @property
    def observation(self) -> Any:
        """Return the latest observation seen by this Harness."""
        return self._observation

    @property
    def resume(self) -> HarnessResume | None:
        """Where a fork starts this episode, or ``None`` for one that starts from reset.

        A Harness that declares ``supports_resume`` continues
        ``resume.messages`` as its own conversation when ``resume.history`` is
        ``native``. With ``transcript``, it puts ``resume.transcript`` in its
        first message. Either way the world is already restored: :meth:`reset`
        returns the observation at the fork point, and the turn count starts at
        ``resume.turn``.
        """
        if self._resume is None:
            return None
        from plural.harness.protocol import HarnessResume

        return HarnessResume.model_validate(self._resume)

    def record_tool(
        self,
        name: str,
        arguments: dict[str, Any] | None = None,
        output: Any = None,
        *,
        error: str | None = None,
        background: bool = False,
    ) -> int | None:
        """Report one call of the Harness's own tool, such as a shell, as a step.

        The App host gives it the next step number, so it sits in one timeline
        with the Environment's actions, and snapshots the workspace after it.
        Call it after the tool ran. ``background`` marks a call that left a
        process running, which a checkpoint can't restore.

        Returns:
            The step number, or ``None`` when no App host is running.
        """
        from plural.harness.native_runner import (
            _action_environment,
            _local_command,
            _workspace_path,
        )

        raw_command = self.raw.get("tool_command")
        if not isinstance(raw_command, list) or not raw_command:
            return None
        payload = {
            "arguments": arguments or {},
            "output": output,
            "error": error,
            "background": background,
        }
        started = self._recorder.start() if self._recorder else None
        completed = self._call_host(
            "the tool call",
            _local_command([*(str(item) for item in raw_command), name]),
            cwd=_workspace_path(self.workspace),
            env=_action_environment(self.raw),
            input=json.dumps(payload, default=str).encode(),
            capture_output=True,
            check=False,
        )
        number: int | None = None
        with contextlib.suppress(ValueError, TypeError):
            answer = json.loads(completed.stdout or b"null")
            if isinstance(answer, dict) and isinstance(answer.get("step"), int):
                number = int(answer["step"])
        if self._recorder and started and number is not None:
            self._recorder.step(
                started,
                action=name,
                arguments=arguments or {},
                observation=output,
                info={"step": number},
            )
        return number

    def segment_ending(self) -> SegmentEnding | None:
        """Whether a live run's runner has asked this Harness to end its segment.

        Check it between turns. When it returns a request, stop acting, save what
        you learned within ``grace_seconds``, and return; the runner stops the
        Harness after that. Outside a live run it is always ``None``.

        Returns:
            The request, or ``None``.
        """
        from plural.harness.segments import segment_ending

        return segment_ending()

    @property
    def seated(self) -> bool:
        """Whether this Harness plays one seat of a party.

        A seat never calls :meth:`reset`, since the episode is shared and already
        started; it calls :meth:`wait_for_turn` before each action instead.
        """
        command = self.raw.get("turn_command")
        return isinstance(command, list) and bool(command)

    def tools(self) -> list[dict[str, Any]]:
        """Return Environment actions as OpenAI-compatible tools."""
        tools: list[dict[str, Any]] = []
        for action in self.actions:
            name = action.get("name")
            if not name:
                continue
            parameters = action.get("parameters")
            tools.append(
                {
                    "type": "function",
                    "function": {
                        "name": str(name),
                        "description": str(action.get("description") or name),
                        "parameters": (
                            parameters
                            if isinstance(parameters, dict)
                            else {"type": "object", "additionalProperties": True}
                        ),
                    },
                }
            )
        return tools

    def reset(self) -> Any:
        """Reset the Environment and return its first observation."""
        raw_command = self.raw.get("reset_command")
        if not isinstance(raw_command, list) or not raw_command:
            return self._observation
        started = self._recorder.start() if self._recorder else None
        try:
            step, view, _ = self._exec(tuple(str(item) for item in raw_command))
        except Exception as exc:
            if self._recorder and started:
                self._recorder.reset(started, error=str(exc))
            raise
        self._observation = step.observation
        if self._recorder and started:
            self._recorder.reset(started, observation=step.observation, info=step.info, view=view)
        return self._observation

    def step(self, action: str, /, **arguments: Any) -> HarnessStep:
        """Run one named Environment action.

        Returns:
            The transition: observation, terminated, truncated, info.
        """
        declaration = next(
            (item for item in self.actions if str(item.get("name") or "") == action),
            None,
        )
        if declaration is None:
            available = ", ".join(
                str(item.get("name")) for item in self.actions if item.get("name")
            )
            raise ValueError(
                f"unknown Environment action {action!r}; available actions: {available or 'none'}"
            )
        raw_command = declaration.get("command")
        if not isinstance(raw_command, list) or not raw_command:
            raise ValueError(f"Environment action {action!r} has no executable command")
        started = self._recorder.start() if self._recorder else None
        try:
            step, view, signals = self._exec(
                tuple(str(item) for item in raw_command),
                stdin=json.dumps(arguments).encode(),
                seconds=_longest(self.action_timeout_seconds, declaration.get("timeout_seconds")),
            )
        except Exception as exc:
            if self._recorder and started:
                self._recorder.step(started, action=action, arguments=arguments, error=str(exc))
            raise
        self._observation = step.observation
        self.turns += 1
        self.terminated = step.terminated
        self.truncated = step.truncated
        if self._recorder and started:
            self._recorder.step(
                started,
                action=action,
                arguments=arguments,
                observation=step.observation,
                rewards=signals,
                terminated=step.terminated,
                truncated=step.truncated,
                info=step.info,
                view=view,
            )
        return step

    def turn(self) -> SeatTurn:
        """Whether this seat may act now, and its own view, for a Task several Agents share.

        Returns:
            The seat's turn and ``observe`` view; never another seat's.

        Raises:
            RuntimeError: When the Task has no party.
        """
        from plural.harness.native_runner import (
            _action_environment,
            _local_command,
            _workspace_path,
        )

        raw_command = self.raw.get("turn_command")
        if not isinstance(raw_command, list) or not raw_command:
            raise RuntimeError("This Task has no party, so there are no turns to wait for.")
        completed = self._call_host(
            "whose turn it is",
            _local_command([str(item) for item in raw_command]),
            cwd=_workspace_path(self.workspace),
            env=_action_environment(self.raw),
            capture_output=True,
            check=False,
        )
        if completed.returncode != 0:
            detail = (completed.stderr or completed.stdout).decode("utf-8", errors="replace")
            raise RuntimeError(f"Could not ask whose turn it is: {detail[-2000:]}")
        view = SeatTurn.model_validate_json(completed.stdout)
        self._observation = view.observation
        self.terminated = view.terminated
        self.truncated = view.truncated
        return view

    def wait_for_turn(
        self, *, poll_seconds: float = 0.2, timeout_seconds: float | None = 600
    ) -> SeatTurn:
        """Block until this seat may act or the episode ends.

        Args:
            poll_seconds: How often to ask the App host.
            timeout_seconds: How long to wait before giving up, such as when
                the seat whose turn it is has stopped playing. ``None`` waits
                until the Environment's ``max_seconds`` ends the episode.

        Returns:
            The seat's view at that moment.

        Raises:
            TimeoutError: When the turn didn't come within ``timeout_seconds``.
        """
        deadline = None if timeout_seconds is None else time.monotonic() + timeout_seconds
        while True:
            view = self.turn()
            if view.your_turn or view.done:
                return view
            if deadline is not None and time.monotonic() >= deadline:
                waiting = ", ".join(view.waiting_for) or "another seat"
                raise TimeoutError(
                    f"Seat {view.seat or '?'} waited {timeout_seconds:g} s for its turn; "
                    f"the episode is waiting for {waiting}"
                )
            time.sleep(poll_seconds)

    def _exec(
        self,
        command: tuple[str, ...],
        stdin: bytes | None = None,
        *,
        seconds: float | None = None,
    ) -> tuple[HarnessStep, dict[str, Any] | None, list[dict[str, Any]]]:
        from plural.harness.native_runner import (
            STEP_PROTOCOL,
            _action_environment,
            _local_command,
            _workspace_path,
        )

        completed = self._call_host(
            "the action",
            _local_command(list(command)),
            seconds=seconds,
            cwd=_workspace_path(self.workspace),
            env=_action_environment(self.raw),
            input=stdin,
            capture_output=True,
            check=False,
        )
        if completed.returncode != 0:
            detail = (completed.stderr or completed.stdout).decode("utf-8", errors="replace")
            raise RuntimeError(
                f"Environment command failed with code {completed.returncode}: {detail[:2000]}"
            )
        text = completed.stdout.decode("utf-8", errors="replace").strip()
        if not text:
            return HarnessStep(observation={}), None, []
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError:
            return HarnessStep(observation={"output": text}), None, []
        if isinstance(parsed, dict) and parsed.get("protocol") == STEP_PROTOCOL:
            info = parsed.get("info")
            view = parsed.get("view")
            signals = parsed.get("rewards")
            return (
                HarnessStep(
                    observation=parsed.get("observation"),
                    terminated=bool(parsed.get("terminated")),
                    truncated=bool(parsed.get("truncated")),
                    info=info if isinstance(info, dict) else {},
                ),
                view if isinstance(view, dict) and view else None,
                [item for item in signals if isinstance(item, dict)]
                if isinstance(signals, list)
                else [],
            )
        return HarnessStep(observation=parsed), None, []


class HarnessResult(FrozenModel):
    """Normalized value returned from ``Harness.run``."""

    response: Any
    trajectory: tuple[dict[str, Any], ...] = ()
    tito: tuple[dict[str, Any], ...] = ()
    logs: tuple[str, ...] = ()
    metadata: dict[str, Any] = Field(default_factory=dict)
    trace_id: str | None = None


def _request_id(response: dict[str, Any]) -> str | None:
    value = response.get("plural_request_id")
    return value if isinstance(value, str) and value else None


def _gateway_base() -> tuple[str, str]:
    """The Plural gateway's URL and key, or empty strings off the gateway."""
    if os.environ.get("PLURAL_AGENT_ENDPOINT"):
        return "", ""
    return (
        (os.environ.get("PLURAL_GATEWAY_URL") or "").rstrip("/"),
        os.environ.get("PLURAL_API_KEY") or "",
    )


def _gateway_request(
    payload: dict[str, Any], timeout: float, *, key: str | None = None
) -> dict[str, Any]:
    endpoint = (os.environ.get("PLURAL_AGENT_ENDPOINT") or "").rstrip("/")
    if endpoint:
        base = endpoint
        key = os.environ.get("PLURAL_AGENT_ENDPOINT_KEY") or ""
        project = None
    else:
        base = (os.environ.get("PLURAL_GATEWAY_URL") or "").rstrip("/")
        if not base:
            raise RuntimeError(
                "HarnessAgent.complete requires the Plural model gateway; "
                "Job(client=...) and `plural run` configure it"
            )
        key = key or os.environ.get("PLURAL_API_KEY") or ""
        project = os.environ.get("PLURAL_PROJECT_ID")
    request = urllib.request.Request(
        f"{base}/chat/completions",
        data=json.dumps(payload).encode(),
        headers={
            "Content-Type": "application/json",
            **({"Authorization": f"Bearer {key}"} if key else {}),
            **({"X-Plural-Project": project} if project else {}),
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            result = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        exhausted = exhausted_error(detail) if exc.code == 402 else None
        if exhausted is not None:
            raise exhausted from exc
        raise RuntimeError(f"model gateway rejected Harness request: {detail[:1000]}") from exc
    if not isinstance(result, dict):
        raise RuntimeError("model gateway returned a non-object response")
    return price_own_hardware(result, endpoint)


__all__ = [
    "HarnessAgent",
    "HarnessCompletion",
    "HarnessEnvironment",
    "HarnessResult",
    "HarnessStep",
    "HarnessTask",
    "SeatTurn",
]
