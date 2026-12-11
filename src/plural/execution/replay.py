"""Run a Verifier again on a stored Trial, without running the Agent.

``reward`` and ``measure`` are replayed step by step from the App host's record of each step in
``steps.jsonl`` (``episode.jsonl`` for older Trials) and the App State recorded
around each step in ``states.jsonl``. ``hindsight`` and an
in-process ``check`` run on the stored artifacts as they did live. Apps are
gone by then, so ``step.apps`` and ``episode.apps`` hold recorded State, and
``query`` cannot be called.
"""

from __future__ import annotations

import json
import math
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from plural.apps.host import STATES_FILE, STEPS_FILE
from plural.metrics import METRICS_FILE, series_by_metric
from plural.rewards import (
    LEDGER_FILE,
    HindsightVerifier,
    RewardRecord,
    RewardTarget,
    event_id,
    read_ledger,
    trial_from_artifacts,
)
from plural.sim import PERSONAS_FILE, environment_cost, episode_personas
from plural.verifiers import (
    CodeVerifier,
    Episode,
    EpisodeUsage,
    EpisodeWorkspace,
    Step,
    StepTask,
    VerifierOutput,
    coerce_verifier_output,
)

__all__ = ["RecordedState", "Replay", "recorded_workspace", "replay_verifier"]


class RecordedState(dict[str, Any]):
    """An App's recorded State. Read fields as keys or attributes."""

    def __getattr__(self, name: str) -> Any:
        try:
            return self[name]
        except KeyError:
            raise AttributeError(name) from None


class _RecordedApp:
    """One App as a replayed ``reward`` sees it: its State at that step, read-only."""

    def __init__(self, name: str, state: Any) -> None:
        self.name = name
        self._state = state

    @property
    def state(self) -> Any:
        """The App's recorded State."""
        return RecordedState(self._state) if isinstance(self._state, Mapping) else self._state

    def snapshot(self) -> Any:
        """The App's recorded snapshot.

        Returns:
            The snapshot, or ``None`` when the App recorded none.
        """
        return self._state

    def query(self, action: str, /, **arguments: Any) -> Any:
        """Unavailable: a stored Trial's Apps are no longer running.

        Raises:
            RuntimeError: Always.
        """
        raise RuntimeError(
            f"{self.name}.{action} cannot be queried on a stored Trial: its Apps are no "
            "longer running. Read step.apps[...].state instead, or run the Task again."
        )


@dataclass
class Replay:
    """What one Verifier gives a stored Trial."""

    rewards: list[RewardRecord] = field(default_factory=list)
    metrics: list[dict[str, Any]] = field(default_factory=list)
    """Each running metric point ``measure`` gives, as ``metrics.jsonl`` holds them."""
    output: VerifierOutput | None = None
    problems: list[str] = field(default_factory=list)


def _jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    return [json.loads(line) for line in path.read_text("utf-8").splitlines() if line.strip()]


def _step_number(record: Mapping[str, Any]) -> int | None:
    info = record.get("info")
    value = info.get("step") if isinstance(info, Mapping) else None
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _replayed_steps(
    events: Sequence[Mapping[str, Any]],
    states: Sequence[Mapping[str, Any]],
    task: StepTask,
    steps: Sequence[Mapping[str, Any]] = (),
) -> Iterator[tuple[int, Mapping[str, Any], Step]]:
    """Each recorded step as a hook saw it live, with the App State around it.

    The steps come from the host's ``steps.jsonl`` when the Trial has one, and
    otherwise from ``episode.jsonl``.

    Yields:
        The step number, its record, and the :class:`Step`.
    """
    by_step = {int(line["step"]): line for line in states if "step" in line}
    source = (
        list(steps)
        if steps
        else [record for record in events if record.get("kind") == "environment.step"]
    )
    current: dict[str, Any] = dict((by_step.get(0) or {}).get("state") or {})
    turns = 0
    for record in source:
        number = _step_number(record)
        line = by_step.get(number) if number is not None else None
        if number is None or line is None or not line.get("app"):
            continue
        app = str(line["app"])
        previous = current.get(app)
        current.update(line.get("state") or {})
        turns += 1
        info = record.get("info") if isinstance(record.get("info"), Mapping) else {}
        error = (info or {}).get("error") or record.get("error") or line.get("error")
        yield (
            number,
            record,
            Step(
                task=task,
                turn=turns,
                app=app,
                action=str(line.get("action") or record.get("action") or ""),
                arguments=dict(record.get("arguments") or {}),
                observation=None if error else record.get("observation"),
                error=error,
                previous_state=previous,
                current_state=current.get(app),
                apps={name: _RecordedApp(name, state) for name, state in current.items()},
                source="environment" if line.get("source") == "environment" else "agent",
            ),
        )


def _step_rewards(
    verifier: CodeVerifier,
    events: Sequence[Mapping[str, Any]],
    states: Sequence[Mapping[str, Any]],
    task: StepTask,
    *,
    steps: Sequence[Mapping[str, Any]] = (),
) -> tuple[list[RewardRecord], list[str]]:
    """Replay ``reward`` on each step, as the App host ran it live.

    Each reward targets the episode record for that step. As live, a hook that
    raises or returns a value that is not a finite number gives that step no
    reward, and the rest still run.

    Returns:
        The rewards, and a problem for each step whose hook failed.
    """
    fn = verifier.reward_fn
    assert fn is not None
    identifiers: dict[int, str] = {}
    for record in events:
        number = _step_number(record)
        if record.get("kind") == "environment.step" and number is not None:
            info = record.get("info") or {}
            if not (isinstance(info, Mapping) and info.get("unverified")):
                identifiers.setdefault(
                    number,
                    str(record.get("event_id") or event_id(int(record.get("sequence") or 0))),
                )
    records: list[RewardRecord] = []
    problems: list[str] = []
    for number, record, step in _replayed_steps(events, states, task, steps):
        info = record.get("info") if isinstance(record.get("info"), Mapping) else {}
        try:
            value = fn(step)
            if value is None:
                continue
            number_value = float(value)
            if not math.isfinite(number_value):
                raise ValueError(f"reward must be a finite number, not {number_value!r}")
        except Exception as exc:  # noqa: BLE001 - as live, one step's failure is reported
            problems.append(f"reward failed on step {number}: {type(exc).__name__}: {exc}")
            continue
        identifier = identifiers.get(number) or event_id(int(record.get("sequence") or 0))
        records.append(
            RewardRecord(
                target=RewardTarget.step(identifier),
                value=number_value,
                source="step",
                verifier=verifier.name,
                version=verifier.version,
                app=step.app,
                off_recording=bool((info or {}).get("off_recording")),
            )
        )
    return records, problems


def _step_metrics(
    verifier: CodeVerifier,
    events: Sequence[Mapping[str, Any]],
    states: Sequence[Mapping[str, Any]],
    task: StepTask,
    *,
    steps: Sequence[Mapping[str, Any]] = (),
    recorded: Sequence[Mapping[str, Any]] = (),
) -> tuple[list[dict[str, Any]], list[str]]:
    """Replay ``measure`` on each step, as the App host ran it live.

    Each point keeps the elapsed time and simulated time the host recorded for
    that step, from ``recorded`` (the Trial's ``metrics.jsonl``) or the step's own
    record; a step with neither carries only its step. As live, a hook that
    fails on a step gives that step no point and the rest still run.

    Returns:
        The points, and a problem for each step whose hook failed.
    """
    fn = verifier.measure_fn
    assert fn is not None
    running = {spec.name for spec in verifier.metric_specs if spec.kind == "running"}
    clocks: dict[int, dict[str, Any]] = {}
    for line in (*recorded, *steps):
        number = line.get("step")
        if isinstance(number, int) and not isinstance(number, bool):
            for key in ("t", "sim_time"):
                if line.get(key) is not None:
                    clocks.setdefault(number, {}).setdefault(key, line[key])
    points: list[dict[str, Any]] = []
    problems: list[str] = []
    for number, _, step in _replayed_steps(events, states, task, steps):
        try:
            value = fn(step)
            if value is None:
                continue
            if not isinstance(value, Mapping):
                raise ValueError("measure must return a mapping of running metric to value")
            unknown = sorted(str(key) for key in value if key not in running)
            if unknown:
                raise ValueError(f"measure returned undeclared metrics: {', '.join(unknown)}")
            values: dict[str, float | None] = {}
            for key, item in value.items():
                number_value = None if item is None else float(item)
                if number_value is not None and not math.isfinite(number_value):
                    raise ValueError(f"{key} must be a finite number, not {number_value!r}")
                values[str(key)] = number_value
        except Exception as exc:  # noqa: BLE001 - as live, one step's failure is reported
            problems.append(f"measure failed on step {number}: {type(exc).__name__}: {exc}")
            continue
        point: dict[str, Any] = {
            "step": number,
            **clocks.get(number, {}),
            "verifier": verifier.name,
            "version": verifier.version,
            "values": values,
            "source": step.source,
        }
        if step.seat is not None:
            point["seat"] = step.seat
        points.append(point)
    return points, problems


def recorded_workspace(artifacts: Path) -> EpisodeWorkspace:
    """The final workspace a stored execution's App host snapshotted, as a check saw it.

    Returns:
        The workspace, or one marked unavailable when the Trial took no snapshot.
    """
    report_file, bundle = artifacts / "workspace.json", artifacts / "workspace.bundle"
    report = json.loads(report_file.read_text("utf-8")) if report_file.is_file() else {}
    final = report.get("final") if isinstance(report, dict) else None
    if not final or not bundle.is_file():
        problem = (report or {}).get("problem") or "the Trial took no workspace snapshot"
        return EpisodeWorkspace(available=False, problem=str(problem))
    skipped = [str(item.get("path")) for item in report.get("skipped") or ()]
    return EpisodeWorkspace.from_bundle(bundle, str(final), skipped=skipped)


def replay_verifier(
    verifier: CodeVerifier,
    artifacts: Path,
    *,
    task: StepTask | None = None,
    trial_id: str = "",
    score: float | None = None,
    rewards: bool = False,
) -> Replay:
    """Run ``verifier``'s hooks on one stored execution's artifacts.

    ``reward`` and ``hindsight`` run only with ``rewards``, for a training
    Job's Trial. A hook that cannot run on stored artifacts, or that raises,
    is reported in ``problems`` and the others still run.

    Returns:
        The rewards it gives, step and hindsight, and its check's output.
    """
    result = Replay()
    events = _jsonl(artifacts / "episode.jsonl")
    if rewards and verifier.reward is not None:
        states = _jsonl(artifacts / STATES_FILE)
        if verifier.reward_fn is None:
            result.problems.append(f"reward {verifier.reward_ref} could not be imported.")
        elif not states:
            result.problems.append(
                "This Trial has no recorded State per step, so reward cannot be replayed. "
                "It ran before Plural recorded it, or its Apps do not snapshot each step."
            )
        else:
            step, problems = _step_rewards(
                verifier,
                events,
                states,
                task or StepTask(),
                steps=_jsonl(artifacts / STEPS_FILE),
            )
            result.rewards.extend(step)
            result.problems.extend(problems)
    if verifier.measure is not None:
        states = _jsonl(artifacts / STATES_FILE)
        if verifier.measure_fn is None:
            result.problems.append(f"measure {verifier.measure_ref} could not be imported.")
        elif not states:
            result.problems.append(
                "This Trial has no recorded State per step, so measure cannot be replayed."
            )
        else:
            points, problems = _step_metrics(
                verifier,
                events,
                states,
                task or StepTask(),
                steps=_jsonl(artifacts / STEPS_FILE),
                recorded=_jsonl(artifacts / METRICS_FILE),
            )
            result.metrics.extend(points)
            result.problems.extend(problems)
    if rewards and verifier.hindsight is not None:
        fn = verifier.hindsight_fn
        if fn is None:
            result.problems.append(f"hindsight {verifier.hindsight_ref} could not be imported.")
        else:
            trial = trial_from_artifacts(artifacts, score=score)
            trial.trial_id = trial_id
            mine = {(record.target.event_id, record.verifier) for record in result.rewards}
            trial.rewards = (
                *(
                    record
                    for record in read_ledger(artifacts / LEDGER_FILE)
                    if (record.target.event_id, record.verifier) not in mine
                ),
                *result.rewards,
            )
            try:
                hook = HindsightVerifier(fn, name=verifier.name, version=verifier.version)
                result.rewards.extend(hook.apply(trial))
            except Exception as exc:  # noqa: BLE001 - report it and keep going
                result.problems.append(f"hindsight failed: {type(exc).__name__}: {exc}")
    if verifier.run is not None:
        fn = verifier.run_fn
        if fn is None:
            result.problems.append(
                "run is a command or an unimported reference, so it only runs in a Trial."
            )
        else:
            apps_file = artifacts / "apps.json"
            apps = json.loads(apps_file.read_text("utf-8")) if apps_file.is_file() else {}
            # With Apps only the host's observation.json counts, never the Harness's own file.
            sources = (
                ("observation.json",)
                if apps_file.is_file()
                else ("final-observation.json", "observation.json")
            )
            observation: Any = next(
                (
                    json.loads((artifacts / name).read_text("utf-8"))
                    for name in sources
                    if (artifacts / name).is_file()
                ),
                {},
            )
            result_file = artifacts / "result.json"
            outcome = json.loads(result_file.read_text("utf-8")) if result_file.is_file() else {}
            persona_calls = list(_jsonl(artifacts / PERSONAS_FILE))
            episode = Episode.from_apps(
                apps,
                observation=observation if isinstance(observation, dict) else {},
                answer=outcome.get("response") if isinstance(outcome, dict) else None,
                expected=task.expected if task is not None else None,
                workspace=recorded_workspace(artifacts),
                trajectory=events,
                metric_series={
                    name: tuple(points)
                    for name, points in series_by_metric(
                        result.metrics or _jsonl(artifacts / METRICS_FILE)
                    ).items()
                },
                usage=EpisodeUsage(environment_cost_usd=environment_cost(persona_calls)),
                personas=episode_personas(persona_calls),
            )
            try:
                result.output = coerce_verifier_output(fn(episode), verifier)
            except Exception as exc:  # noqa: BLE001 - report it and keep going
                result.problems.append(f"run failed: {type(exc).__name__}: {exc}")
    return result
