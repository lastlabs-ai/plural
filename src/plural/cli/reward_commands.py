"""Rewards on stored Trials: ``plural verifier try|apply`` and ``plural trial reward|export``.

Rewards live in each Trial's ``rewards.jsonl`` ledger, beside the trajectory.
``plural verifier try`` runs a Verifier's hooks on stored Trials and prints what
it would give; ``plural verifier apply`` appends those rewards to the ledgers and
stores the running metric points its ``measure`` gives.
Neither runs the Agent. ``export`` joins a ledger with the trajectory and any
TITO records.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import typer

from plural.atif import episode_to_atif
from plural.cli.common import (
    JSON_OPTION,
    counted,
    emit,
    handled,
    note,
    project_client,
    session,
    signed_in,
    workspace,
)
from plural.errors import PluralError
from plural.execution.replay import Replay, replay_verifier
from plural.execution.store import JobStore
from plural.jobs import JobMode, TrialResult
from plural.metrics import METRICS_FILE, store_metric_points
from plural.project import ProjectError, Workspace
from plural.project.runs import RUN_RECORD, find_local_trial, finished_local_job
from plural.rewards import (
    LEDGER_FILE,
    RewardRecord,
    append_ledger,
    read_ledger,
    training_export,
)
from plural.transcript import episode_to_messages
from plural.verifiers import CodeVerifier, StepTask

NOT_TRAINING = (
    "{what} is from an evaluation Job, which has no rewards. Rewards exist only in "
    "training Jobs (JobSpec mode: train)."
)


def _latest_artifacts(trial_dir: Path) -> Path:
    executions = sorted(
        (item for item in (trial_dir / "executions").glob("*") if item.is_dir()),
        key=lambda item: int(item.name) if item.name.isdigit() else -1,
    )
    if not executions:
        raise ProjectError(f"Trial {trial_dir.name} has no recorded execution.")
    return executions[-1] / "artifacts"


def _score(trial_dir: Path) -> float | None:
    path = trial_dir / "result.json"
    if not path.is_file():
        return None
    return TrialResult.model_validate_json(path.read_text("utf-8")).score


def _training(space: Workspace, trial_dir: Path) -> bool:
    """Whether a stored Trial belongs to a training Job."""
    try:
        spec = JobStore(space.project.jobs_dir).load_spec(trial_dir.parent.parent.name)
    except (OSError, ValueError):
        return False
    return spec.mode is JobMode.TRAIN


def _trial_dirs(space: Workspace, trials: list[str], job: str | None) -> list[Path]:
    if trials and job:
        raise ProjectError("Pass --trial or --job, not both.")
    if not trials and not job:
        jobs = sorted(
            (item for item in space.project.jobs_dir.glob("*") if item.is_dir()),
            key=lambda item: item.stat().st_mtime,
        )
        latest = f" Your latest local Job is {jobs[-1].name}." if jobs else ""
        raise ProjectError(
            f"Choose the Trials to score: --trial ID (repeatable) or --job ID.{latest}"
        )
    if job:
        root = space.project.jobs_dir / job / "trials"
        if not root.is_dir():
            raise ProjectError(f"No local Job {job!r} in {space.project.jobs_dir}.")
        return sorted(item for item in root.iterdir() if item.is_dir())
    return [find_local_trial(space, trial_id)[1] for trial_id in trials]


def _publish(
    space: Workspace, trial_dirs: list[Path], verifier: CodeVerifier
) -> tuple[int, int, str | None]:
    """Add new ledger records and metric points to the hosted Trials of pushed Jobs.

    Returns:
        How many records were new to the hosted ledgers, how many metric points
        the hosted Trials stored, and why some could not be recorded, if any.
    """
    from plural.execution.report import publish_metric_points, publish_rewards
    from plural.execution.store import JobStore

    by_job: dict[str, set[str]] = {}
    for trial_dir in trial_dirs:
        by_job.setdefault(trial_dir.parent.parent.name, set()).add(trial_dir.name)
    try:
        pushed = {
            job_id: record.hosted_job_id
            for job_id in by_job
            if (space.project.jobs_dir / job_id / RUN_RECORD).is_file()
            and (record := finished_local_job(space, job_id)).hosted_job_id
        }
        if not pushed:
            return 0, 0, None
        client, _ = project_client(space, signed_in(session()))
        store = JobStore(space.project.jobs_dir)
        records = points = 0
        for job_id, hosted_id in pushed.items():
            records += publish_rewards(client, store, job_id, hosted_id, trial_ids=by_job[job_id])
            points += publish_metric_points(
                client,
                store,
                job_id,
                hosted_id,
                verifier=verifier.name,
                version=verifier.version,
                trial_ids=by_job[job_id],
            )
        return records, points, None
    except (PluralError, ProjectError) as exc:
        return 0, 0, f"The hosted project was not updated: {exc} Run this again to retry."


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    return [json.loads(line) for line in path.read_text("utf-8").splitlines() if line.strip()]


def _step_task(space: Workspace, trial_dir: Path) -> StepTask:
    """The Task a stored Trial worked on, as a replayed ``reward`` sees it."""
    name = ""
    try:
        name = TrialResult.model_validate_json(
            (trial_dir / "result.json").read_text("utf-8")
        ).receipt.task_pin.name
        spec = JobStore(space.project.jobs_dir).load_spec(trial_dir.parent.parent.name)
    except (OSError, ValueError):
        return StepTask(name=name)
    task = next((item for item in spec.tasks if item.task_id == name), None)
    if task is None:
        return StepTask(name=name)
    return StepTask(
        name=task.task_id, info=task.info, metadata=dict(task.metadata), expected=task.expected
    )


def _replays(
    name: str, trial: list[str], job: str | None
) -> tuple[Workspace, CodeVerifier, list[tuple[Path, Path, Replay]]]:
    space = workspace()
    verifier = space.get("verifier", name)
    if not isinstance(verifier, CodeVerifier):
        raise ProjectError(
            f"Verifier {name!r} is a {verifier.type} Verifier. Only code Verifiers "
            "(type: code) run on stored Trials."
        )
    replays = []
    for trial_dir in _trial_dirs(space, trial, job):
        artifacts = _latest_artifacts(trial_dir)
        replay = replay_verifier(
            verifier,
            artifacts,
            task=_step_task(space, trial_dir),
            trial_id=trial_dir.name,
            score=_score(trial_dir),
            rewards=_training(space, trial_dir),
        )
        replays.append((trial_dir, artifacts, replay))
    return space, verifier, replays


def _summary(replay: Replay, verifier: CodeVerifier) -> dict[str, Any]:
    step = [item.value for item in replay.rewards if item.source == "step"]
    hindsight = [item.value for item in replay.rewards if item.source == "hindsight"]
    final: dict[str, float] = {}
    for point in replay.metrics:
        final.update({k: v for k, v in point["values"].items() if v is not None})
    return {
        "score": verifier.score(replay.output.checks) if replay.output else None,
        "checks": dict(replay.output.checks) if replay.output else {},
        "running_final": final,
        "metric_points": len(replay.metrics),
        "step_rewards": len(step),
        "step_total": sum(step),
        "hindsight_rewards": len(hindsight),
        "hindsight_total": sum(hindsight),
        "problems": replay.problems,
    }


@handled
def verifier_try(
    name: str = typer.Argument(help="The Verifier, by name."),
    trial: list[str] = typer.Option([], "--trial", help="A local Trial id. Repeatable."),
    job: str | None = typer.Option(None, "--job", help="Every Trial of this local Job."),
    as_json: bool = JSON_OPTION,
) -> None:
    """Run a Verifier on stored Trials and print what it gives, without saving anything.

    Its measure runs again on each recorded step and a Python check on the
    stored episode. On a training Job's Trials its reward runs on each step
    too, and its hindsight on the finished trajectory. Edit the Verifier and
    run this again to see the difference; the Agent is not run.
    """
    _, verifier, replays = _replays(name, trial, job)
    payload = {
        "verifier": verifier.name,
        "version": verifier.version,
        "trials": [
            {
                "trial_id": trial_dir.name,
                **_summary(replay, verifier),
                "rewards": [item.model_dump(mode="json") for item in replay.rewards],
                "metric_series": replay.metrics,
            }
            for trial_dir, _, replay in replays
        ],
    }

    def text() -> None:
        for trial_dir, _, replay in replays:
            summary = _summary(replay, verifier)
            parts = [] if summary["score"] is None else [f"score {summary['score']:g}"]
            if replay.rewards:
                parts.append(
                    f"{counted(summary['step_rewards'], 'step reward')} totalling "
                    f"{summary['step_total']:+g}"
                )
            if summary["hindsight_rewards"]:
                parts.append(
                    f"{summary['hindsight_rewards']} hindsight totalling "
                    f"{summary['hindsight_total']:+g}"
                )
            typer.echo(f"{trial_dir.name}: {', '.join(parts) or 'no score'}")
            for item in replay.rewards:
                typer.echo(
                    f"  {item.target.kind:<5} {item.target.event_id:<6} {item.value:+.3f}  "
                    f"{item.source}"
                )
            values = {
                **{
                    f"{key} (last of {summary['metric_points']} points)": value
                    for key, value in summary["running_final"].items()
                },
                **summary["checks"],
            }
            for key, value in values.items():
                typer.echo(f"  check {key}: {'n/a' if value is None else f'{value:g}'}")
            for problem in replay.problems:
                note(problem)

    emit(payload, as_json=as_json, text=text)


@handled
def verifier_apply(
    name: str = typer.Argument(help="The Verifier, by name."),
    trial: list[str] = typer.Option([], "--trial", help="A local Trial id. Repeatable."),
    job: str | None = typer.Option(None, "--job", help="Every Trial of this local Job."),
    as_json: bool = JSON_OPTION,
) -> None:
    """Run a Verifier on stored Trials, store its metric points, and add its rewards.

    Rewards are added only to a training Job's Trials. Records are kept under
    the Verifier's name and version. A Trial that already has rewards from
    this version is left as it is: bump the Verifier's version
    when its logic changes, so an export can choose which labels to use. Running
    metric points from ``measure`` replace the Verifier's earlier points in the
    Trial's metric series, unless this version's are already there. The Trial's
    score and metric values stay as the run recorded them. Pushed Jobs get the
    new records and points in the hosted project too.
    """
    space, verifier, replays = _replays(name, trial, job)
    applied: list[dict[str, Any]] = []
    for trial_dir, artifacts, replay in replays:
        existing = {
            item.source
            for item in read_ledger(artifacts / LEDGER_FILE)
            if item.verifier == verifier.name and item.version == verifier.version
        }
        records = [item for item in replay.rewards if item.source not in existing]
        added = append_ledger(artifacts / LEDGER_FILE, records) if records else 0
        points = (
            store_metric_points(
                artifacts / METRICS_FILE, verifier.name, verifier.version, replay.metrics
            )
            if replay.metrics
            else 0
        )
        applied.append(
            {
                "trial_id": trial_dir.name,
                "training": _training(space, trial_dir),
                "records": len(records),
                "new_records": added,
                "metric_points": points,
                "skipped": sorted(existing & {item.source for item in replay.rewards}),
                "problems": replay.problems,
            }
        )
    hosted, hosted_points, problem = _publish(
        space, [trial_dir for trial_dir, _, _ in replays], verifier
    )
    payload = {
        "verifier": verifier.name,
        "version": verifier.version,
        "trials": applied,
        "hosted_records": hosted,
        "hosted_metric_points": hosted_points,
    }

    def text() -> None:
        for item in applied:
            skipped = (
                f"; {', '.join(item['skipped'])} rewards from version "
                f"{verifier.version!r} were already there"
                if item["skipped"]
                else ""
            )
            points = (
                f", stored {counted(item['metric_points'], 'metric point')}"
                if item["metric_points"]
                else ""
            )
            added = (
                f"added {counted(item['new_records'], 'reward')}"
                if item["training"]
                else "evaluation Trial, no rewards"
            )
            typer.echo(f"{item['trial_id']}: {added}{points}{skipped}")
            for message in item["problems"]:
                note(message)
        if any(item["skipped"] for item in applied):
            note("Bump the Verifier's version to record new labels beside the old ones.")
        if hosted:
            typer.echo(f"Recorded {counted(hosted, 'new reward')} in the hosted project.")
        if hosted_points:
            typer.echo(f"Stored {counted(hosted_points, 'metric point')} in the hosted project.")
        if problem:
            note(problem)

    emit(payload, as_json=as_json, text=text)


@handled
def trial_reward(
    trial_id: str = typer.Argument(help="A local Trial id, from a training Job."),
    as_json: bool = JSON_OPTION,
) -> None:
    """List a training Job Trial's reward ledger."""
    space = workspace()
    _, trial_dir = find_local_trial(space, trial_id)
    if not _training(space, trial_dir):
        raise ProjectError(NOT_TRAINING.format(what=f"Trial {trial_id}"))
    records = read_ledger(_latest_artifacts(trial_dir) / LEDGER_FILE)
    payload = [item.model_dump(mode="json") for item in records]

    def text() -> None:
        if not records:
            typer.echo("No rewards recorded.")
        for item in records:
            version = f"@{item.version}" if item.version else ""
            typer.echo(
                f"{item.target.kind:<5} {item.target.event_id:<6} {item.value:+.3f}  "
                f"{item.source}:{item.verifier}{version}"
            )

    emit(payload, as_json=as_json, text=text)


def _verifier_choice(values: list[str]) -> dict[str, str | None] | None:
    if not values:
        return None
    chosen: dict[str, str | None] = {}
    for value in values:
        name, _, version = value.partition("@")
        chosen[name] = version or None
    return chosen


@handled
def job_export(
    job: str = typer.Argument(help="A local training Job's id."),
    rewards: bool = typer.Option(
        False, "--rewards", help="Export its rewards as training records. Required."
    ),
    trial: list[str] = typer.Option([], "--trial", help="Only this Trial of the Job. Repeatable."),
    verifier: list[str] = typer.Option(
        [], "--verifier", help="Use only this verifier, as name or name@version. Repeatable."
    ),
    aggregate: str = typer.Option("sum", help="Combine rewards on one target: sum, mean, last."),
    include_off_recording: bool = typer.Option(
        False, help="Keep rewards on steps a replayed App answered off its recording."
    ),
    out: Path = typer.Option(Path("training.jsonl"), "--out", help="Where to write JSONL."),
) -> None:
    """Write one training record per Trial of a training Job: model turns, TITO tokens, rewards."""
    if not rewards:
        raise ProjectError("Say what to export: --rewards, the only export a Job has.")
    if aggregate not in {"sum", "mean", "last"}:
        raise ProjectError("--aggregate must be sum, mean, or last.")
    space = workspace()
    trial_dirs = _trial_dirs(space, [], job)
    if trial_dirs and not _training(space, trial_dirs[0]):
        raise ProjectError(NOT_TRAINING.format(what=f"Job {job}"))
    if trial:
        missing = sorted(set(trial) - {item.name for item in trial_dirs})
        if missing:
            raise ProjectError(f"Job {job} has no Trial {', '.join(missing)}.")
        trial_dirs = [item for item in trial_dirs if item.name in trial]
    lines = []
    for trial_dir in trial_dirs:
        artifacts = _latest_artifacts(trial_dir)
        ledger: list[RewardRecord] = read_ledger(artifacts / LEDGER_FILE)
        exported = training_export(
            _read_jsonl(artifacts / "episode.jsonl"),
            ledger,
            tito=_read_jsonl(artifacts / "tito.jsonl"),
            verifiers=_verifier_choice(verifier),
            aggregate=aggregate,  # type: ignore[arg-type]
            include_off_recording=include_off_recording,
        )
        lines.append(
            json.dumps(
                {"trial_id": trial_dir.name, "score": _score(trial_dir), **exported},
                sort_keys=True,
                default=str,
            )
        )
    out.write_text("".join(line + "\n" for line in lines), encoding="utf-8")
    typer.echo(f"Wrote {counted(len(lines), 'Trial')} to {out}.")


@handled
def trial_export(
    trial_id: str = typer.Argument(help="A local Trial id."),
    format_: str = typer.Option(
        ..., "--format", help="atif: an ATIF trajectory. chat: an OpenAI chat transcript."
    ),
    out: Path | None = typer.Option(None, "--out", help="Where to write it. Default: stdout."),
) -> None:
    """Export a Trial's record as an ATIF trajectory or a chat transcript.

    Both are built from the Trial's episode record, the one the run kept.
    """
    if format_ not in {"atif", "chat"}:
        raise ProjectError(f"--format takes atif or chat, not {format_!r}.")
    space = workspace()
    job_id, trial_dir = find_local_trial(space, trial_id)
    artifacts = _latest_artifacts(trial_dir)
    records = _read_jsonl(artifacts / "episode.jsonl")
    if not records:
        raise ProjectError(f"Trial {trial_id} recorded no episode to export.")
    if format_ == "chat":
        document = episode_to_messages(records)
    else:
        result = TrialResult.model_validate_json((trial_dir / "result.json").read_text("utf-8"))
        receipt = result.receipt
        spec = JobStore(space.project.jobs_dir).load_spec(job_id)
        agent = next(
            (item for item in spec.agents if item.content_hash == receipt.agent_digest),
            spec.agents[0] if spec.agents else None,
        )
        document = episode_to_atif(
            records,
            agent_name=agent.name if agent else "agent",
            agent_version=agent.agent.revision if agent else "unknown",
            model_name=receipt.model.catalog_model_id,
            session_id=trial_id,
            trajectory_id=f"{job_id}:{trial_id}:{receipt.execution_id}",
            extra={
                "plural": {"job_id": job_id, "trial_id": trial_id, "task": receipt.task_pin.name}
            },
        )
    text = json.dumps(document, indent=2, sort_keys=True, default=str) + "\n"
    if out is None:
        typer.echo(text, nl=False)
        return
    out.write_text(text, encoding="utf-8")
    typer.echo(f"Wrote Trial {trial_id} as {format_} to {out}.", err=True)


__all__ = ["job_export", "trial_export", "trial_reward", "verifier_apply", "verifier_try"]
