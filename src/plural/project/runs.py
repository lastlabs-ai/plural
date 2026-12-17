"""Plan and record runs of a project's Tasks and Benchmarks.

Every run creates a new Job. A run names exactly one Task or Benchmark and
either a model (with an optional Harness) or a saved Agent. It records the
exact version and content hash of every resource it used.

Local runs snapshot the Environment, Verifier, and Harness sources they
execute into the Job directory, so a rerun uses the original files even after
the project has changed.

A run can also be recorded in the hosted project, from pushed revisions. With
tracking, the hosted Job is created before the run starts and each execution
is reported as it happens; ``push_local_job`` records a finished local Job
afterwards. Either way the hosted Job has executor ``client``: this machine
ran it, in whatever Runtime each Environment declares. Plural never runs a
Job itself.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import importlib.util
import json
import shutil
import sys
import tempfile
import uuid
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal, TypeVar

from pydantic import BaseModel, ValidationError

from plural.agents import Agent
from plural.agents.models import AgentDefinition, with_context
from plural.common import HarnessPackage, PackageSource
from plural.credentials import CredentialValue
from plural.environments.definition import EnvironmentDefinition
from plural.errors import PluralError
from plural.execution.capacity import recommend_concurrency
from plural.execution.episode_server import EpisodeServerOptions
from plural.harness.retrieval import install_tree, source_digest
from plural.hosted import Client
from plural.hosted.api import slugify
from plural.jobs import (
    AgentAggregate,
    BenchmarkJobSource,
    Job,
    JobResult,
    JobSpec,
    TaskJobSource,
    TrialResult,
)
from plural.local_models import LocalModelIdentity
from plural.project.layout import (
    AGENT,
    BENCHMARK,
    ENVIRONMENT,
    HARNESS,
    TASK,
    VERIFIER,
    Project,
    ProjectError,
    ResourceRef,
)
from plural.project.manifests import ProjectBinding
from plural.project.membership import benchmark_graders
from plural.project.resources import LocalResource, Workspace
from plural.project.sync import (
    HostedRevision,
    PushStep,
    apply_project_push,
    plan_project_push,
    push,
    resolve_pinned,
    revision_label,
    unpushed_pins,
)
from plural.tasks import Benchmark, Task, TaskDefinition, attached
from plural.trust import (
    FALLBACK_PLACEMENT,
    LABELS,
    TrustLabels,
    badge,
    label_counts,
    verification_counts,
    verification_text,
    verified,
)
from plural.verifiers import CodeVerifier, VerifierDefinition

TaskT = TypeVar("TaskT", Task, TaskDefinition)

DEFAULT_HARNESS = "native"
"""The Harness a run uses when none is named: Plural's built-in action loop.

It calls the model through the Plural gateway and exposes the Environment's
actions as tools. An Environment whose ``harness_policy`` is an allowlist must
list ``native`` for runs that omit ``--harness``.
"""

RUN_RECORD = "run.json"


@dataclass(frozen=True)
class RunRequest:
    """What ``plural run`` was asked to do."""

    task: str | None = None
    benchmark: str | None = None
    models: tuple[str, ...] = ()
    harnesses: tuple[str, ...] = ()
    """With ``models``: one Agent per model and Harness pair, a grid when either has several."""
    agent: str | None = None
    attempts: int | None = None
    concurrency: int | Literal["auto"] = 1
    hosted: bool = False
    evaluation_track: str | None = None
    """The Benchmark evaluation track the hosted Job is bound to, by id."""
    heldout: bool = False
    """Run the Benchmark's held-out Tasks too. Each such run is a counted peek."""
    run_id: str | None = None
    """The Job's run id; a detached run reuses the one its Job was planned with."""


@dataclass
class RunPlan:
    """A validated run: the Job to execute and every input it pins."""

    source: ResourceRef
    agents: tuple[Agent, ...]
    """One saved Agent, or one per model and Harness the run named."""
    agent_ref: ResourceRef | None
    inputs: list[ResourceRef]
    job: Job
    pins: dict[str, dict[str, str]] = field(default_factory=dict)
    concurrency_reason: str | None = None
    """Why ``auto`` chose the Job's concurrency; ``None`` when a number was given."""
    evaluation_track: str | None = None
    peek: tuple[str, ...] = ()
    """The held-out Tasks this run touches; a run with any is a peek."""

    @property
    def spec(self) -> JobSpec:
        """The Job specification."""
        return self.job.spec

    @property
    def harness(self) -> str:
        """The Harnesses the Agents run with, as the run named them; ``native`` by default."""
        return ", ".join(
            dict.fromkeys(
                str((agent.metadata.get("grid") or {}).get("harness") or _harness_name(agent))
                for agent in self.agents
            )
        )

    @property
    def model(self) -> str:
        """The models the Agents call."""
        return ", ".join(dict.fromkeys(str(agent.model) for agent in self.agents))

    @property
    def described(self) -> str:
        """The Agents, by name, for messages and the run record."""
        if self.agent_ref is not None:
            return str(self.agent_ref)
        return ", ".join(str(agent.name) for agent in self.agents)


CredentialSource = Callable[[JobSpec, str | None], Mapping[str, Mapping[str, CredentialValue]]]
"""Looks up a run's stored Agent credentials: the Job and the saved Agent's folder name."""


@dataclass(frozen=True)
class RunRecord:
    """Metadata written beside a local Job: what ran and where it came from."""

    job_id: str
    created_at: str
    source: str
    agent: str
    model: str
    harness: str
    location: Literal["local", "hosted"] = "local"
    inputs: dict[str, dict[str, str]] = field(default_factory=dict)
    rerun_of_job_id: str | None = None
    rerun_of_trial_id: str | None = None
    hosted_job_id: str | None = None
    """The hosted client Job this local Job is recorded as, once tracked or pushed."""
    hosted_project_id: str | None = None
    evaluation_track: str | None = None
    """The Benchmark evaluation track the hosted Job is bound to, by id."""

    def dump(self) -> dict[str, Any]:
        """JSON form.

        Returns:
            A JSON-compatible mapping.
        """
        return dict(self.__dict__)


@dataclass
class Tracking:
    """Record a local run in the hosted project while it executes.

    Pass one to ``run_local`` or a rerun. Afterwards ``hosted_job_id`` names
    the hosted Job, and ``errors`` lists what could not be reported even
    after one more upload once the run finished. ``retryable`` says whether
    ``plural job record`` could still upload the rest, which it can only
    when the failure was the network or the service, not the data.
    """

    client: Client
    hosted_job_id: str | None = None
    errors: list[str] = field(default_factory=list)
    retryable: bool = True
    client_job: ClientJob | None = None
    """The hosted Job, when it was created before the run, as for a detached run."""


@dataclass(frozen=True)
class ClientJob:
    """A hosted Job that records a local one."""

    record: dict[str, Any]
    agents: dict[str, tuple[str, str]]
    """Each local Agent binding's hosted Agent name and definition hash."""

    @property
    def job_id(self) -> str:
        """The hosted Job id."""
        return str(self.record["id"])


@dataclass(frozen=True)
class PushedJob:
    """The outcome of ``push_local_job``."""

    job: ClientJob
    executions: int
    """Local executions the hosted Job now records."""
    republished: int = 0
    """Of those, the ones it already held and were reported again."""


def _graded(workspace: Workspace, loaded: LocalResource) -> LocalResource:
    """A Task to run on its own, with the Verifiers of the Benchmarks that list it.

    Returns:
        The resource, its Task carrying its Benchmarks' Verifiers too.
    """
    graders = benchmark_graders(workspace, loaded.ref.name)
    if not graders:
        return loaded
    task = loaded.value
    graded = Task.model_validate(
        {
            **{name: getattr(task, name) for name in type(task).model_fields},
            "verifiers": attached(graders, task.verifiers),
        },
        context={"catalog": workspace.catalog},
    )
    return dataclasses.replace(loaded, value=graded)


def plan_run(
    workspace: Workspace, request: RunRequest, *, environ: Mapping[str, str] | None = None
) -> RunPlan:
    """Resolve a run request against the project.

    ``environ`` is the environment the run will use; ``auto`` concurrency reads
    the model endpoint and sandbox quota from it.

    Returns:
        The validated plan.

    Raises:
        ProjectError: When the request is ambiguous or an input is invalid.
    """
    if bool(request.task) == bool(request.benchmark):
        raise ProjectError("Name exactly one of --task or --benchmark.")
    if request.agent and (request.models or request.harnesses):
        raise ProjectError(
            "--agent already names a model and Harness. Use --agent alone, or --model with an "
            "optional --harness."
        )
    if not request.agent and not request.models:
        raise ProjectError("Name a model with --model, or a saved Agent with --agent.")
    source = (
        ResourceRef(TASK.name, str(request.task))
        if request.task
        else ResourceRef(BENCHMARK.name, str(request.benchmark))
    )
    loaded = workspace.load(source)
    if source.kind == TASK.name:
        loaded = _graded(workspace, loaded)
    agents, agent_ref, harness_refs = _agents(workspace, request)
    tasks = [loaded.value] if source.kind == TASK.name else list(loaded.value.tasks)
    for task in tasks:
        policy = task._environment_definition().harness_policy
        for harness_name in dict.fromkeys(_harness_name(agent) for agent in agents):
            if policy.mode == "allowlist" and harness_name not in policy.allowed_harnesses:
                allowed = ", ".join(policy.allowed_harnesses) or "none"
                raise ProjectError(
                    f"Environment {task._environment_definition().name!r} does not allow "
                    f"Harness {harness_name!r}. Allowed: {allowed}. Pass --harness <name>."
                )
    shared = [task.name for task in tasks if task._environment_definition().party is not None]
    if shared and len(agents) > 1:
        raise ProjectError(
            f"{', '.join(shared)} {'is' if len(shared) == 1 else 'are'} played by a party of "
            "Agents, so a grid can't run it: each Agent would need its own seating. Run one "
            "--model and --harness at a time."
        )
    if shared and source.kind == TASK.name:
        raise ProjectError(
            f"{', '.join(shared)} {'is' if len(shared) == 1 else 'are'} played by a party of "
            "Agents, and plural run -t runs one. Put the Task in a Benchmark, which seats your "
            "Agent against its opponents, or run it from Python with Job(task, agents=[...])."
        )
    opponents, opponent_refs = _opponents(workspace, loaded.value if shared else None)
    agent = agents[0]
    if agent.name and agent.name in {opponent.name for opponent in opponents}:
        raise ProjectError(
            f"{agent.name} is one of Benchmark {source.name}'s fixed opponents, so it can't "
            "also be ranked on it. Run another Agent against it."
        )
    attempts = _track_attempts(loaded.value, request) or request.attempts or 1
    auto = request.concurrency == "auto"
    is_benchmark = source.kind == BENCHMARK.name
    if request.heldout and not (is_benchmark and loaded.value.heldout):
        raise ProjectError(
            "--heldout runs a Benchmark's held-out Tasks, and "
            + (f"Benchmark {source.name} has none." if is_benchmark else "this is a Task.")
            + "\nNext: list some of the Benchmark's Tasks under heldout: in benchmark.yaml."
        )
    if is_benchmark and loaded.value.heldout:
        refuse_used_heldout(workspace, source.name, loaded.value.heldout)
    job = Job(
        loaded.value,
        agents=list(agents),
        opponents=opponents,
        attempts=attempts,
        concurrency=1 if auto else request.concurrency,
        catalog=workspace.catalog,
        heldout=request.heldout,
    )
    update: dict[str, Any] = {"run_id": request.run_id or uuid.uuid4().hex}
    reason = None
    if auto:
        advice = recommend_concurrency(
            job.spec,
            trial_count=job.plan.trial_count,
            environ=environ,
            hosted=request.hosted,
        )
        update["concurrency"] = update["per_runtime_concurrency"] = advice.trials
        reason = advice.reason
    job.spec = job.spec.model_copy(update=update)
    job.plan = job.spec.plan(workspace.catalog)
    inputs = workspace.dependency_order(
        [
            source,
            *([agent_ref] if agent_ref else []),
            *harness_refs,
            *opponent_refs,
        ]
    )
    pins = pinned_inputs(workspace, inputs)
    return RunPlan(
        source=source,
        agents=agents,
        agent_ref=agent_ref,
        inputs=inputs,
        job=job,
        pins=pins,
        concurrency_reason=reason,
        evaluation_track=request.evaluation_track,
        peek=tuple(loaded.value.heldout) if request.heldout else (),
    )


def _opponents(workspace: Workspace, benchmark: Any) -> tuple[list[Agent], list[ResourceRef]]:
    """A Benchmark's fixed opponents, loaded from the project.

    Returns:
        The Agents, and their references.

    Raises:
        ProjectError: When an opponent is not in the project, or not at its version.
    """
    agents: list[Agent] = []
    refs: list[ResourceRef] = []
    for item in getattr(benchmark, "opponents", ()) or ():
        name, _, version = str(item).partition("@")
        ref = ResourceRef(AGENT.name, name)
        agent = workspace.load(ref).value
        if version and agent.version != version:
            raise ProjectError(
                f"Benchmark opponent {item} is at version {agent.version} in this project. "
                "Opponents are fixed so scores stay comparable; restore that version, or "
                "release a new Benchmark version that names this one."
            )
        agents.append(agent)
        refs.append(ref)
    return agents, refs


def _track_attempts(source: object, request: RunRequest) -> int | None:
    """The attempts an evaluation track requires, checked against the request.

    Returns:
        The track's attempts per Task, or ``None`` when no track is named.

    Raises:
        ProjectError: When the source is not a Benchmark, has no such track,
            or the request asks for a different number of attempts.
    """
    if request.evaluation_track is None:
        return None
    if not isinstance(source, Benchmark):
        raise ProjectError("--evaluation-track needs --benchmark: only Benchmarks have tracks.")
    track = next((item for item in source.tracks if item.id == request.evaluation_track), None)
    if track is None:
        known = ", ".join(item.id for item in source.tracks) or "none"
        raise ProjectError(
            f"Benchmark {source.name!r} has no evaluation track "
            f"{request.evaluation_track!r}. Its tracks: {known}."
        )
    if request.attempts is not None and request.attempts != track.attempts:
        raise ProjectError(
            f"Track {track.id!r} requires {track.attempts} attempt(s) per Task; leave out "
            "--attempts to use it."
        )
    return track.attempts


def run_local(
    workspace: Workspace,
    plan: RunPlan,
    *,
    environ: Mapping[str, str],
    progress: Any = None,
    tracking: Tracking | None = None,
    credential_source: CredentialSource | None = None,
    episode_server: EpisodeServerOptions | None = None,
    model_identities: Mapping[str, LocalModelIdentity] | None = None,
    budget_usd: float | None = None,
) -> tuple[str, JobResult]:
    """Execute a plan on this machine and record it under ``.plural/jobs``.

    With ``tracking``, the Job is also recorded in the hosted project as it runs.
    ``budget_usd`` caps what its Agents spend on models.

    Returns:
        The Job id and its result.
    """
    spec, record = planned_record(workspace, plan)
    return _execute(
        workspace,
        spec,
        record,
        environ=environ,
        progress=progress,
        tracking=tracking,
        credential_source=credential_source,
        episode_server=episode_server,
        model_identities=model_identities,
        budget_usd=budget_usd,
    )


def without_docker(
    workspace: Workspace, plan: RunPlan, *, docker_running: bool | None = None
) -> list[str]:
    """Run the plan's Docker Environments on this machine when Docker isn't running.

    Only an Environment whose ``environment.yaml`` names no Runtime moves, and
    not one with ``isolation: required`` or party seats that must be isolated.
    Its Trials record the ``local`` Runtime, marked as a fallback, so their
    isolation is ``none`` with "Docker isn't running" as the reason.

    Returns:
        The Environments that moved, by name; empty when none did.

    Raises:
        ProjectError: When Docker isn't running and an Environment names it.
    """
    _, names = tasks_without_docker(workspace, plan.spec.tasks, docker_running=docker_running)
    if not names:
        return []
    source = plan.spec.source
    if isinstance(source, BenchmarkJobSource):
        benchmark = source.benchmark
        tasks, _ = tasks_without_docker(workspace, benchmark.tasks, docker_running=False)
        source = source.model_copy(
            update={"benchmark": benchmark.model_copy(update={"tasks": tuple(tasks)})}
        )
    else:
        (task,), _ = tasks_without_docker(workspace, [source.task], docker_running=False)
        source = source.model_copy(update={"task": task})
    plan.job.spec = plan.spec.model_copy(update={"source": source})
    plan.job.plan = plan.job.spec.plan(workspace.catalog)
    return names


def tasks_without_docker(
    workspace: Workspace,
    tasks: Sequence[TaskT],
    *,
    docker_running: bool | None = None,
) -> tuple[list[TaskT], list[str]]:
    """The Tasks, with their Docker Environments moved to this machine when Docker is down.

    The rule is :func:`without_docker`'s, for any list of Tasks, such as the
    ones ``validate`` probes. A Task may be a ``TaskDefinition`` or an authored
    ``Task``, whose Environment becomes its definition.

    Returns:
        The Tasks in order, and the names of the Environments that moved.

    Raises:
        ProjectError: When Docker isn't running and an Environment names it.
    """
    from plural.environments.definition import EnvironmentRuntime

    tasks = list(tasks)
    dockers = [task for task in tasks if task.environment.runtime.provider == "docker"]
    if not dockers:
        return tasks, []
    if docker_running is None:
        from plural.sandbox import DockerProvider

        docker_running = asyncio.run(DockerProvider().doctor()).healthy
    if docker_running:
        return tasks, []

    def movable(task: TaskT) -> bool:
        runtime, party = task.environment.runtime, getattr(task.environment, "party", None)
        return (
            runtime.isolation != "required"
            and (party is None or party.isolation == "shared")
            and not _names_runtime(workspace, task.environment.name)
        )

    named = sorted({task.environment.name for task in dockers if not movable(task)})
    if named:
        raise ProjectError(
            "Docker isn't running, and these Environments must run in it. Start Docker and "
            "run again, or remove runtime: from environment.yaml to let Plural run them on "
            "this machine instead (unverified).",
            named,
        )

    def moved(task: TaskT) -> TaskT:
        environment = task.environment
        if environment.runtime.provider != "docker":
            return task
        local = EnvironmentRuntime.local(
            packages=environment.runtime.packages,
            variables=environment.runtime.variables,
            placement={FALLBACK_PLACEMENT: "docker"},
        )
        if not isinstance(environment, BaseModel):
            environment = environment.definition()
        return task.model_copy(
            update={"environment": environment.model_copy(update={"runtime": local})}
        )

    return [moved(task) for task in tasks], sorted({task.environment.name for task in dockers})


def _names_runtime(workspace: Workspace, environment: str) -> bool:
    """Whether an Environment's ``environment.yaml`` names a Runtime itself.

    Returns:
        True when ``runtime`` has a ``provider`` or ``ref``, or the file can't be read.
    """
    import yaml

    path = workspace.project.manifest_path(ResourceRef(ENVIRONMENT.name, environment))
    try:
        data = yaml.safe_load(path.read_text())
    except (OSError, yaml.YAMLError):
        return True
    runtime = data.get("runtime") if isinstance(data, dict) else None
    return isinstance(runtime, str) or (
        isinstance(runtime, dict) and bool({"provider", "ref"} & set(runtime))
    )


def planned_record(workspace: Workspace, plan: RunPlan) -> tuple[JobSpec, RunRecord]:
    """The Job a plan runs, with its sources snapshotted, and the record it is kept with.

    Returns:
        The spec and its run record.
    """
    spec = _snapshot_sources(workspace, plan.spec)
    record = RunRecord(
        job_id=spec.job_id,
        created_at=_now(),
        source=str(plan.source),
        agent=plan.described,
        model=plan.model,
        harness=plan.harness,
        inputs=plan.pins,
        evaluation_track=plan.evaluation_track,
    )
    return spec, record


def rerun_local_job(
    workspace: Workspace,
    job_id: str,
    *,
    environ: Mapping[str, str],
    progress: Any = None,
    tracking: Tracking | None = None,
    credential_source: CredentialSource | None = None,
) -> tuple[str, JobResult]:
    """Run a recorded local Job again with its original pinned inputs.

    Returns:
        The new Job id and its result.
    """
    spec, record = _load_local(workspace, job_id)
    fresh = spec.model_copy(update={"run_id": uuid.uuid4().hex})
    new_record = RunRecord(
        **{
            **record.dump(),
            "job_id": fresh.job_id,
            "created_at": _now(),
            "rerun_of_job_id": job_id,
            "rerun_of_trial_id": None,
            "hosted_job_id": None,
            "hosted_project_id": None,
        }
    )
    return _execute(
        workspace,
        fresh,
        new_record,
        environ=environ,
        progress=progress,
        tracking=tracking,
        credential_source=credential_source,
    )


def rerun_local_trial(
    workspace: Workspace,
    trial_id: str,
    *,
    environ: Mapping[str, str],
    progress: Any = None,
    tracking: Tracking | None = None,
    credential_source: CredentialSource | None = None,
) -> tuple[str, JobResult]:
    """Run one recorded local Trial again as a new one-Trial Job.

    Returns:
        The new Job id and its result.
    """
    job_id, _ = find_local_trial(workspace, trial_id)
    spec, record = _load_local(workspace, job_id)
    trial = next(item for item in spec.plan().trials if item.trial_id == trial_id)
    task = next(item for item in spec.tasks if item.content_hash == trial.task_digest)
    agent = next(item for item in spec.agents if item.agent_id == trial.agent_id)
    fresh = spec.model_copy(
        update={
            "source": TaskJobSource(task=task),
            "agents": (agent,),
            "attempts": 1,
            "run_id": uuid.uuid4().hex,
        }
    )
    new_record = RunRecord(
        **{
            **record.dump(),
            "job_id": fresh.job_id,
            "created_at": _now(),
            "source": f"task/{task.task_id}",
            "rerun_of_job_id": job_id,
            "rerun_of_trial_id": trial_id,
            "hosted_job_id": None,
            "hosted_project_id": None,
            "evaluation_track": None,
        }
    )
    return _execute(
        workspace,
        fresh,
        new_record,
        environ=environ,
        progress=progress,
        tracking=tracking,
        credential_source=credential_source,
    )


def resume_local_trial(
    workspace: Workspace,
    trial_id: str,
    *,
    environ: Mapping[str, str],
    progress: Any = None,
    credential_source: CredentialSource | None = None,
    budget_usd: float | None = None,
) -> tuple[str, JobResult, Any]:
    """Continue an interrupted local Trial from its latest run checkpoint, in its own Job.

    The world is restored as the checkpoint holds it (App State, RNG, clock,
    scheduled events, and the workspace's files), the Agent gets its context back, and the new
    execution carries over the cost, turns, and time spent before it.

    Returns:
        The Job id, its result, and the resumed execution's resume record.

    Raises:
        ProjectError: When the Trial isn't interrupted, or has no run checkpoint.
    """
    from plural.apps.workspace import BUNDLE_FILE
    from plural.checkpoints import build_checkpoint
    from plural.execution.engine import ResumePoint
    from plural.execution.journal import RunJournal, interrupted
    from plural.jobs import ResumeRecord

    job_id, directory = find_local_trial(workspace, trial_id)
    spec, record = _load_local(workspace, job_id)
    trial = next(item for item in spec.plan(workspace.catalog).trials if item.trial_id == trial_id)
    journal = RunJournal.of(directory)
    if not journal.exists:
        raise ProjectError(
            f"Trial {trial_id} has no run checkpoints: only an Environment with "
            "checkpoint_every writes them. Run it again with plural trial rerun."
        )
    state = journal.state()
    if not interrupted(directory):
        execution = state.get("execution_id")
        if (directory / "executions" / str(execution) / "result.json").is_file():
            raise ProjectError(f"Trial {trial_id} finished; there is nothing to resume.")
        raise ProjectError(
            f"Trial {trial_id} is still running: its runner wrote its journal at "
            f"{state.get('updated_at')}. Resume it once that runner has stopped."
        )
    marker = journal.latest()
    if marker is None:
        raise ProjectError(
            f"Trial {trial_id} was interrupted before its first run checkpoint. "
            "Run it again with plural trial rerun."
        )
    step = int(marker["step"])
    task = next(item for item in spec.tasks if item.content_hash == trial.task_digest)
    agent = next(item for item in spec.agents if item.agent_id == trial.agent_id)
    try:
        checkpoint = build_checkpoint(
            journal.root,
            step,
            trial_id=trial_id,
            job_id=job_id,
            instructions=agent.agent.instructions,
            seats=tuple(item.seat for item in trial.seats),
            task_digest=task.content_hash,
            agent_digest=agent.content_hash,
        )
    except ValueError as exc:
        raise ProjectError(str(exc)) from None
    resumed = ResumeRecord(
        from_execution_id=int(state["execution_id"]),
        step=step,
        sim_time=marker.get("sim_time"),
        checkpoint_digest=checkpoint.digest,
        carried_cost_usd=journal.spent_through(step),
        carried_turns=int(marker.get("turn") or checkpoint.turns),
        carried_seconds=float(marker.get("t") or checkpoint.elapsed),
    )
    bundle: Path | None = None
    report: dict[str, Any] = {}
    held = journal.workspace_files()
    if held is not None and checkpoint.workspace.available:
        # The resumed execution starts its journal afresh, so the bundle moves out of it first.
        report, data = held
        bundle = Path(tempfile.mkdtemp(prefix="plural-resume-")) / BUNDLE_FILE
        bundle.write_bytes(data)
    point = ResumePoint(
        checkpoint=checkpoint,
        record=resumed,
        markers=tuple(item for item in journal.checkpoints() if int(item["step"]) <= step),
        bundle=bundle,
        workspace=report,
    )
    job_id, result = _execute(
        workspace,
        spec,
        record,
        environ=environ,
        progress=progress,
        credential_source=credential_source,
        budget_usd=budget_usd,
        resume_from={trial_id: point},
    )
    return job_id, result, resumed


def run_roots(plan: RunPlan) -> list[ResourceRef]:
    """The saved resources a run depends on directly: its source, and its Agent or Harness.

    Returns:
        The references, without their dependencies.
    """
    roots = [plan.source, *([plan.agent_ref] if plan.agent_ref else [])]
    if plan.agent_ref is None:
        for agent in plan.agents:
            harness_ref = _harness_ref(agent)
            if harness_ref is not None and harness_ref not in roots:
                roots.append(harness_ref)
    return roots


def push_run_inputs(
    workspace: Workspace, client: Client, binding: ProjectBinding, plan: RunPlan
) -> list[PushStep]:
    """Push every revision a run needs that the hosted project does not hold yet.

    Changed content becomes a new numbered revision. A resource someone else
    changed in the hosted project since this checkout synced it stops the
    push, so nothing is written on top of their work.

    Returns:
        The steps that added a revision; empty when everything was pushed already.

    Raises:
        ProjectError: When a resource cannot be pushed, before anything is uploaded.
    """
    push_plan = plan_project_push(workspace, client, binding.project_id, roots=run_roots(plan))
    if not push_plan.changes:
        return []
    steps = apply_project_push(workspace, client, binding, push_plan)
    return [step for step in steps if step.status == "pushed"]


def submit_client_job(
    workspace: Workspace,
    client: Client,
    spec: JobSpec,
    record: RunRecord,
    *,
    idempotency_key: str | None = None,
) -> ClientJob:
    """Create the hosted Job that records a local one, from the revisions it pinned.

    The hosted Job has executor ``client``, so no hosted worker runs it; the
    local executions are reported to it. The same local Job always maps to
    the same hosted Job.

    Returns:
        The hosted Job and the hosted Agent each local binding ran as.

    Raises:
        ProjectError: When an input the Job pinned is not pushed with the same content.
    """
    resolved = resolve_pinned(client, record.inputs, job_id=record.job_id)
    source = ResourceRef.parse(record.source)
    if source not in resolved:
        raise ProjectError(f"Job {record.job_id} does not pin its source {source}.")
    agent_ref = (
        ResourceRef(AGENT.name, record.agent.partition("/")[2])
        if (record.agent.startswith(f"{AGENT.name}/"))
        else None
    )
    if spec.fork is not None:
        return _submit_fork(
            workspace,
            client,
            spec,
            source=source,
            resolved=resolved,
            idempotency_key=idempotency_key or f"local:{record.job_id}",
            client_job_id=record.job_id,
        )
    harness_ref = (
        next((ref for ref in resolved if ref.kind == HARNESS.name), None)
        if agent_ref is None
        else None
    )
    return _submit(
        workspace,
        client,
        spec,
        source=source,
        agent_ref=agent_ref,
        harness_ref=harness_ref,
        resolved=resolved,
        idempotency_key=idempotency_key or f"local:{record.job_id}",
        client_job_id=record.job_id,
        evaluation_track=record.evaluation_track,
    )


def _submit_fork(
    workspace: Workspace,
    client: Client,
    spec: JobSpec,
    *,
    source: ResourceRef,
    resolved: Mapping[ResourceRef, HostedRevision],
    idempotency_key: str,
    client_job_id: str,
) -> ClientJob:
    """Create the hosted fork Job, linked to the hosted Job whose Trial it continues.

    The original Agent is the revision the forked Job pinned. A candidate that
    isn't a pushed revision, such as the Inspector's change to the Agent, is
    added to its Agent as a revision that doesn't become current.

    Returns:
        The hosted Job and the hosted Agent each local binding ran as.

    Raises:
        ProjectError: When the Job it forks was never recorded.
    """
    fork = spec.fork
    assert fork is not None
    forked = workspace.project.jobs_dir / fork.job_id / RUN_RECORD
    forked_from = (
        json.loads(forked.read_text("utf-8")).get("hosted_job_id") if forked.is_file() else None
    )
    if not forked_from:
        raise ProjectError(
            f"Job {fork.job_id} was never recorded, so its fork can't be. Record it first "
            f"with plural job record {fork.job_id}."
        )
    pinned = {ref.name: value for ref, value in resolved.items() if ref.kind == AGENT.name}
    control = next(item for item in spec.agents if item.agent_id == fork.control_agent_id)
    parent = pinned.get(control.name)
    revision_ids: list[str] = []
    agents: dict[str, tuple[str, str]] = {}
    for binding in spec.agents[: len(spec.agents) - len(spec.opponents)]:
        revision = pinned.get(binding.name)
        if revision is not None and revision.content_hash == binding.agent.content_hash:
            revision_ids.append(revision.revision_id)
            continue
        pushed = client.agents.push(
            _agent_value(workspace, binding.agent),
            resource_id=parent.resource_id if parent is not None else None,
            current=False,
            lineage=(
                [{"relation": "derived_from", "revision_id": parent.revision_id}]
                if parent is not None
                else ()
            ),
        )
        revision_ids.append(str(pushed["id"]))
        agents[binding.content_hash] = (binding.name, binding.agent.content_hash)
    _stamp_harness(client, spec, resolved)
    record = client.jobs.submit(
        spec,
        source_revision_id=resolved[source].revision_id,
        agent_revision_ids=revision_ids,
        idempotency_key=idempotency_key,
        name=f"Fork of {fork.trial_id} after step {fork.step}",
        client_job_id=client_job_id,
        forked_from_job_id=str(forked_from),
    )
    return ClientJob(record=record, agents=agents)


def push_local_job(workspace: Workspace, client: Client, job_id: str) -> PushedJob:
    """Record a finished local Job, and every execution it ran, in the hosted project.

    Pushing again, or pushing a Job that was tracked, reuses the same hosted
    Job: it uploads what the hosted Job does not hold yet, and republishes
    each execution it already holds, so every hosted Trial reflects the local
    one as it is now.

    Returns:
        The hosted Job and how many executions it records.

    Raises:
        ProjectError: When the Job is unknown, still running, or ran inputs
            that are not pushed.
    """
    from plural.execution.report import PublishError, publish_job
    from plural.execution.store import JobStore

    record = finished_local_job(workspace, job_id)
    directory = workspace.project.jobs_dir / job_id
    store = JobStore(workspace.project.jobs_dir)
    client_job = submit_client_job(workspace, client, store.load_spec(job_id), record)
    try:
        published = publish_job(
            client,
            store,
            job_id,
            client_job.job_id,
            worker_id="plural-cli",
            agents=client_job.agents,
            republish=True,
        )
    except PublishError as exc:
        raise ProjectError(f"Could not record Job {job_id}: {exc}") from None
    _write_record(
        directory,
        replace(record, hosted_job_id=client_job.job_id, hosted_project_id=client.project),
    )
    return PushedJob(
        job=client_job,
        executions=len(published),
        republished=sum(item.republished for item in published),
    )


_COPY_IGNORED = (".plural", ".git", ".venv", "node_modules", "__pycache__", ".DS_Store")


def push_pinned(
    workspace: Workspace, client: Client, binding: ProjectBinding, job_id: str
) -> list[PushStep]:
    """Push the exact inputs a finished local Job ran that the hosted project lacks.

    Each one is rebuilt in a scratch copy of the project from the copies the
    run kept in ``.plural/packages``, so your files are never touched. They are
    added as unversioned revisions that do not become current, so what the
    hosted project shows as current does not change.

    Returns:
        One step per revision pushed.

    Raises:
        ProjectError: Naming each input that neither its files nor a kept
            copy reproduce.
    """
    record = finished_local_job(workspace, job_id)
    missing = unpushed_pins(client, record.inputs)
    if not missing:
        return []
    wanted = {
        ResourceRef.parse(key): pin["content_hash"]
        for key, pin in record.inputs.items()
        if pin.get("content_hash")
    }
    kept = workspace.project.state_dir / "packages"
    with tempfile.TemporaryDirectory(prefix="plural-pinned-") as scratch:
        root = Path(scratch) / workspace.project.root.name
        shutil.copytree(workspace.project.root, root, ignore=shutil.ignore_patterns(*_COPY_IGNORED))
        order = Workspace(Project.at(root), catalog=workspace.catalog).dependency_order(
            list(wanted)
        )
        problems = [
            f"{ref}: neither its files nor a copy in .plural/packages hold the content "
            f"Job {job_id} ran ({wanted[ref]})"
            for ref in order
            if not _rebuild(root, ref, wanted[ref], kept, workspace)
        ]
        if problems:
            raise ProjectError(
                f"Cannot push what Job {job_id} ran; nothing was uploaded. Restore those "
                "files, for example with git, then record again.",
                problems,
            )
        copy = Workspace(Project.at(root), catalog=workspace.catalog)
        steps: dict[ResourceRef, PushStep] = {}
        for ref in copy.dependency_order(missing):
            if ref in steps:
                continue
            result = push(
                copy,
                client,
                binding,
                ref,
                with_deps=True,
                force=True,
                current=False,
                versioned=False,
            )
            for step in result.steps:
                if step.status == "pushed":
                    steps.setdefault(step.ref, step)
    return list(steps.values())


def _rebuild(root: Path, ref: ResourceRef, digest: str, kept: Path, workspace: Workspace) -> bool:
    """Make ``ref`` in the scratch project at ``root`` hold ``digest``.

    The working copy is tried first, then each copy a run kept of it.

    Returns:
        Whether some copy holds exactly that content.
    """
    project = Project.at(root)

    def holds() -> bool:
        try:
            loaded = Workspace(project, catalog=workspace.catalog).load(ref)
        except (ProjectError, ValidationError, ValueError):
            return False
        return loaded.content_hash == digest

    if holds():
        return True
    directory = project.resource_dir(ref)
    for candidate in sorted(kept.glob(f"{ref.kind}-{ref.name}-*")):
        if not candidate.is_dir():
            continue
        shutil.rmtree(directory, ignore_errors=True)
        shutil.copytree(candidate, directory)
        if holds():
            return True
    return False


def finished_local_job(workspace: Workspace, job_id: str) -> RunRecord:
    """The record of a local Job that has finished running.

    Returns:
        Its run record.

    Raises:
        ProjectError: When no local Job has this id, or it has not finished.
    """
    directory = workspace.project.jobs_dir / job_id
    record_path = directory / RUN_RECORD
    if not record_path.is_file():
        raise ProjectError(f"No local Job {job_id!r} in {workspace.project.jobs_dir}.")
    if not (directory / "result.json").is_file():
        raise ProjectError(
            f"Job {job_id} has not finished, so it cannot be pushed yet. To record a run "
            "while it happens, start it with `plural run --record`."
        )
    return RunRecord(**json.loads(record_path.read_text("utf-8")))


def _harness_ref(agent: Agent) -> ResourceRef | None:
    """The project Harness a ``--model`` run names.

    Returns:
        Its reference, or ``None`` for no Harness or a built-in one.
    """
    if agent.harness is None or isinstance(agent.harness, str):
        return None
    return ResourceRef(HARNESS.name, _harness_name(agent))


def _agent_value(workspace: Workspace, definition: AgentDefinition) -> Agent:
    """The Agent a ``--model`` run compiled to ``definition``, to record it hosted.

    Returns:
        An Agent whose definition hashes exactly as ``definition``.

    Raises:
        ProjectError: When the run used a project Harness, or the Agent cannot
            be rebuilt exactly.
    """
    harness = None
    if definition.harness_package is not None:
        from plural.harness.builtins import BUILTIN_HARNESS_NAMES

        harness = definition.harness_package.definition.name
        if harness not in BUILTIN_HARNESS_NAMES:
            raise ProjectError(
                f"This Job ran Harness {harness!r} without a saved Agent. Save one under "
                "agents/ and run with --agent to record runs of it."
            )
    agent = Agent.model_validate(
        {
            "name": definition.name,
            "version": definition.revision,
            "model": definition.model,
            "instructions": definition.instructions,
            **definition.routing.model_dump(),
            "harness": harness,
            # The definition keeps the context policy apart; the Agent keeps it here.
            "harness_config": with_context(
                definition.harness_config,
                definition.context.model_dump(mode="json") if definition.context else None,
            ),
            "auth": definition.auth,
            "secrets": definition.secrets,
            "endpoint": definition.endpoint,
            "endpoint_key": definition.endpoint_key,
            "external": definition.external,
            "credentials": definition.credentials,
            "tool_overrides": definition.tool_overrides,
            "volume": definition.volume,
            "metadata": definition.metadata,
        },
        context={"catalog": workspace.catalog, "root": workspace.project.root},
    )
    if agent.content_hash != definition.content_hash:
        raise ProjectError(f"Agent {definition.name!r} cannot be recorded exactly as it ran.")
    return agent


def _submit(
    workspace: Workspace,
    client: Client,
    spec: JobSpec,
    *,
    source: ResourceRef,
    agent_ref: ResourceRef | None,
    harness_ref: ResourceRef | None,
    resolved: Mapping[ResourceRef, HostedRevision],
    idempotency_key: str,
    client_job_id: str,
    evaluation_track: str | None = None,
) -> ClientJob:
    binding = spec.agents[0]
    agents: dict[str, tuple[str, str]] = {}
    agent_revision_ids: list[str] = []
    if agent_ref is not None:
        agents[binding.content_hash] = (binding.name, binding.agent.content_hash)
        agent_revision_ids.append(resolved[agent_ref].revision_id)
    else:
        for ranked in spec.agents[: len(spec.agents) - len(spec.opponents)]:
            saved = resolved.get(ResourceRef(AGENT.name, ranked.name))
            if saved is not None and saved.content_hash == ranked.agent.content_hash:
                # A saved Agent, such as a live roster's: record its revision by its name.
                agents[ranked.content_hash] = (ranked.name, ranked.agent.content_hash)
                agent_revision_ids.append(saved.revision_id)
                continue
            agent = _agent_value(workspace, ranked.agent)
            renamed = agent.model_copy(update={"name": _hosted_name(agent)})
            pushed = client.agents.push(
                renamed,
                harness_revision_id=resolved[harness_ref].revision_id if harness_ref else None,
            )
            agents[ranked.content_hash] = (renamed.name, renamed.content_hash)
            agent_revision_ids.append(str(pushed["id"]))
    names = [name for name, _ in agents.values()]
    _stamp_harness(client, spec, resolved)
    opponent_ids = []
    for opponent in spec.agents[len(spec.agents) - len(spec.opponents) :]:
        ref = ResourceRef(AGENT.name, opponent.name)
        if ref not in resolved:
            raise ProjectError(f"Job {client_job_id} does not pin its opponent {ref}.")
        opponent_ids.append(resolved[ref].revision_id)
        agents[opponent.content_hash] = (opponent.name, opponent.agent.content_hash)
    record = client.jobs.submit(
        spec,
        source_revision_id=resolved[source].revision_id,
        agent_revision_ids=agent_revision_ids,
        opponent_revision_ids=opponent_ids,
        idempotency_key=idempotency_key,
        name=f"{source.name} · {', '.join(names)}",
        client_job_id=client_job_id,
        evaluation_track=evaluation_track,
    )
    return ClientJob(record=record, agents=agents)


def _hosted_name(agent: Agent) -> str:
    """The hosted name of an Agent a ``--model`` run made.

    One labelled with its model and Harness keeps its name, which says both;
    any other is named for its full model id and built-in Harness.

    Returns:
        The name.
    """
    if isinstance(agent.metadata.get("grid"), Mapping):
        return agent.name
    return slugify(
        agent.model.replace("/", "-")
        + (f"-{_harness_name(agent)}" if agent.harness is not None else "")
    )


def refuse_used_heldout(workspace: Workspace, benchmark: str, heldout: Sequence[str]) -> None:
    """Refuse held-out Tasks this project's local Jobs have already run as dev Tasks.

    Raises:
        ProjectError: Naming each used Task and a Job that used it.
    """
    from plural.heldout import local_uses

    used = local_uses(workspace.project.state_dir, heldout)
    if used:
        lines = "\n".join(f"  {name}: ran in {job}" for name, job in sorted(used.items()))
        raise ProjectError(
            f"Benchmark {benchmark} holds out Tasks this project has already run, and a "
            f"held-out Task must be one nothing has touched:\n{lines}\n"
            "Next: keep them as dev Tasks, and hold out new ones."
        )


def local_jobs(workspace: Workspace) -> list[dict[str, Any]]:
    """Recorded local Jobs, newest first.

    Returns:
        One summary per Job.
    """
    root = workspace.project.jobs_dir
    if not root.is_dir():
        return []
    items = []
    for directory in root.iterdir():
        record_path = directory / RUN_RECORD
        if not record_path.is_file():
            continue
        record = json.loads(record_path.read_text(encoding="utf-8"))
        result_path = directory / "result.json"
        status = "interrupted" if _interrupted_trials(directory) else "running"
        score = None
        if result_path.is_file():
            try:
                result = JobResult.model_validate_json(result_path.read_text("utf-8"))
            except ValueError:
                items.append({**record, "status": "unreadable", "score": None})
                continue
            status = result.status
            scores = [item.mean_score for item in result.aggregates if item.mean_score is not None]
            score = sum(scores) / len(scores) if scores else None
        items.append({**record, "status": status, "score": score})
    return sorted(items, key=lambda item: str(item.get("created_at")), reverse=True)


def local_job(workspace: Workspace, job_id: str) -> dict[str, Any]:
    """One recorded local Job with its Trials.

    Returns:
        The Job summary with its Trials.

    Raises:
        ProjectError: When no local Job has this id.
    """
    directory = workspace.project.jobs_dir / job_id
    record_path = directory / RUN_RECORD
    if not record_path.is_file():
        raise ProjectError(f"No local Job {job_id!r} in {workspace.project.jobs_dir}.")
    record = json.loads(record_path.read_text(encoding="utf-8"))
    result_path = directory / "result.json"
    result = (
        JobResult.model_validate_json(result_path.read_text("utf-8"))
        if result_path.is_file()
        else None
    )
    threshold = _success_threshold(workspace, record.get("source"))
    if result is not None:
        away = _detached_record(directory)
        return {
            **record,
            **({"detached": away} if away is not None else {}),
            "status": result.status,
            "trials": [_trial_summary(item, _names(result.aggregates)) for item in result.trials],
            "aggregates": [item.model_dump(mode="json") for item in result.aggregates],
            "summaries": job_summaries(
                result.trials,
                job_id,
                threshold=threshold,
                names=_names(result.aggregates),
                opponents=_opponent_digests(result.aggregates),
            ),
            "directory": str(directory),
        }
    from plural.execution.engine import job_progress
    from plural.execution.store import JobStore

    progress = job_progress(JobStore(workspace.project.jobs_dir), job_id)
    away = _detached_record(directory)
    # A detached Job's copy is only as fresh as its last sync; its runner is alive.
    stopped = [] if away is not None else _interrupted_trials(directory)
    return {
        **record,
        **({"detached": away} if away is not None else {}),
        "status": "interrupted" if stopped else "running",
        "interrupted": stopped,
        "unfinished": [] if away is None else _running_trials(directory),
        "progress": {
            "planned": progress.planned,
            "finished": progress.finished,
            "running": max(0, progress.running - len(stopped)),
            "interrupted": len(stopped),
            "succeeded": progress.succeeded,
            "failed": progress.failed,
        },
        "trials": [_trial_summary(item, _names(progress.aggregates)) for item in progress.trials],
        "aggregates": [item.model_dump(mode="json") for item in progress.aggregates],
        "summaries": job_summaries(
            progress.trials,
            job_id,
            threshold=threshold,
            names=_names(progress.aggregates),
            opponents=_opponent_digests(progress.aggregates),
        ),
        "directory": str(directory),
    }


def job_summaries(
    trials: Sequence[TrialResult],
    job_id: str,
    *,
    threshold: float = 1.0,
    names: Mapping[str, str] | None = None,
    opponents: Collection[str] = (),
) -> list[dict[str, Any]]:
    """Each Agent's headline score with its interval, pass^k, and whether it is Verified.

    At a Task several Agents share, an Agent is scored by each seat it played.

    Args:
        trials: The Job's Trials.
        job_id: The Job, which seeds the interval.
        threshold: The score that counts as passing.
        names: Agent names by Agent digest, from the Job's aggregates.
        opponents: The digests of a Benchmark's fixed opponents, listed last.

    Returns:
        One summary per Agent, ranked Agents first, each in the order its first
        Trial appears: its name, the :class:`~plural.stats.ScoreSummary` as JSON
        (``None`` before any score), a one-line ``text``, whether it is an
        ``opponent``, and how many of its Trials carry each value of each label.
    """
    from plural.stats import score_summary, seed_for

    by_agent: dict[str, dict[str, list[float | None]]] = {}
    seen: dict[str, str] = {}
    labelled: dict[str, list[TrustLabels | None]] = {}
    scored = any(trial.scored for trial in trials)
    finished = {
        digest
        for trial in trials
        if trial.status == "succeeded"
        for digest in ([seat.agent_digest for seat in trial.seats] or [trial.receipt.agent_digest])
    }
    for trial in trials:
        played = [(seat.agent_digest, seat.agent_name, seat.score) for seat in trial.seats] or [
            (trial.receipt.agent_digest, trial.receipt.model.catalog_model_id, trial.score)
        ]
        for digest, fallback, score in played:
            seen.setdefault(digest, (names or {}).get(digest) or fallback)
            if trial.status == "succeeded":
                by_agent.setdefault(digest, {}).setdefault(trial.receipt.task_pin.name, []).append(
                    score
                )
        for digest in dict.fromkeys(item[0] for item in played):
            labelled.setdefault(digest, []).append(trial.trust)
    output = []
    for digest, name in sorted(seen.items(), key=lambda item: item[0] in opponents):
        summary = score_summary(
            by_agent.get(digest, {}), threshold=threshold, seed=seed_for(job_id, digest)
        )
        mix = label_counts(labelled.get(digest, []))
        verification = verification_counts(labelled.get(digest, []))
        trust = verification_text(verification)
        if not scored:
            headline = "measured"
        elif summary is not None:
            headline = summary.summary
        else:
            headline = "not judged" if digest in finished else "no score yet"
        output.append(
            {
                "agent_name": name,
                "summary": summary.model_dump(mode="json") if summary is not None else None,
                "text": ("fixed opponent: " if digest in opponents else "")
                + headline
                + (f"; {trust}" if trust else ""),
                "opponent": digest in opponents,
                "trust": mix,
                "verification": verification,
            }
        )
    return output


def _names(aggregates: Sequence[AgentAggregate]) -> dict[str, str]:
    return {item.agent_digest: item.agent_name for item in aggregates}


def _opponent_digests(aggregates: Sequence[AgentAggregate]) -> frozenset[str]:
    return frozenset(item.agent_digest for item in aggregates if item.opponent)


def _success_threshold(workspace: Workspace, source: Any) -> float:
    kind, _, name = str(source or "").partition("/")
    if kind != BENCHMARK.name or not name:
        return 1.0
    try:
        benchmark = workspace.load(ResourceRef(BENCHMARK.name, name)).value
    except (ProjectError, ValueError):
        return 1.0
    threshold = benchmark.scoring.success_threshold
    return 1.0 if threshold is None else float(threshold)


def local_job_spec(workspace: Workspace, job_id: str) -> JobSpec:
    """The specification a local Job ran with.

    Returns:
        The Job's specification, with its Python checks re-imported.

    Raises:
        ProjectError: When there is no such local Job.
    """
    return _load_local(workspace, job_id)[0]


def pinned_inputs(workspace: Workspace, inputs: Sequence[ResourceRef]) -> dict[str, dict[str, str]]:
    """Each input's content hash, and the pushed revision that holds it, if any.

    Returns:
        A pin for each input, by reference.
    """
    locked = workspace.project.read_lock().resources
    pins = {}
    for item in inputs:
        digest = workspace.load(item).content_hash
        entry = locked.get(str(item))
        pushed = entry is not None and entry.content_hash == digest
        pins[str(item)] = {
            "revision": revision_label(entry.number, entry.version, "pushed")
            if pushed and entry is not None
            else "local",
            "content_hash": digest,
        }
    return pins


def _detached_record(job_directory: Path) -> dict[str, Any] | None:
    path = job_directory / "detached.json"
    return json.loads(path.read_text("utf-8")) if path.is_file() else None


def _interrupted_trials(job_directory: Path) -> list[dict[str, Any]]:
    """The Trials of a local Job whose runner died mid-execution.

    Returns:
        Each one's id, with where it stood.
    """
    from plural.execution.journal import interrupted

    found = []
    for trial in sorted((job_directory / "trials").glob("trl_*")):
        if trial.is_dir() and interrupted(trial):
            found.append({"trial_id": trial.name, **_unfinished(trial)})
    return found


def _running_trials(job_directory: Path) -> list[dict[str, Any]]:
    """The Trials of a local Job that have started and not finished, with where each stands.

    Returns:
        Each one's id, with its journal's clock and latest run checkpoint.
    """
    return [
        {"trial_id": trial.name, **_unfinished(trial)}
        for trial in sorted((job_directory / "trials").glob("trl_*"))
        if trial.is_dir() and not (trial / "result.json").is_file()
    ]


def _unfinished(trial_directory: Path) -> dict[str, Any]:
    """A Trial with no result yet: running, or interrupted.

    Returns:
        Its status, with its journal's clock and latest run checkpoint.
    """
    from plural.execution.journal import RunJournal, interrupted

    journal = RunJournal.of(trial_directory)
    if not journal.exists:
        return {"status": "running"}
    return {
        "status": "interrupted" if interrupted(trial_directory) else "running",
        "run": {
            "clock": journal.state().get("clock"),
            "updated_at": journal.state().get("updated_at"),
            "checkpoint": journal.latest(),
        },
    }


def find_local_trial(workspace: Workspace, trial_id: str) -> tuple[str, Path]:
    """Locate a Trial among local Jobs.

    Returns:
        The owning Job id and the Trial directory.

    Raises:
        ProjectError: When no local Job has this Trial.
    """
    root = workspace.project.jobs_dir
    if root.is_dir():
        for directory in root.iterdir():
            candidate = directory / "trials" / trial_id
            if candidate.is_dir():
                return directory.name, candidate
    raise ProjectError(f"No local Trial {trial_id!r} in {root}.")


def local_trial(workspace: Workspace, trial_id: str) -> dict[str, Any]:
    """One local Trial: its result, Verifier evidence, and artifact paths.

    Returns:
        The Trial view.
    """
    job_id, directory = find_local_trial(workspace, trial_id)
    record = json.loads((directory.parent.parent / RUN_RECORD).read_text("utf-8"))
    result_path = directory / "result.json"
    result = (
        TrialResult.model_validate_json(result_path.read_text("utf-8"))
        if result_path.is_file()
        else None
    )
    executions = sorted(
        (item for item in (directory / "executions").glob("*") if item.is_dir()),
        key=lambda item: int(item.name) if item.name.isdigit() else -1,
    )
    latest = executions[-1] if executions else None
    return {
        "trial_id": trial_id,
        "job_id": job_id,
        "location": "local",
        "source": record.get("source"),
        "rerun_of_job_id": record.get("rerun_of_job_id"),
        "rerun_of_trial_id": record.get("rerun_of_trial_id"),
        **(_trial_summary(result) if result else _unfinished(directory)),
        "verifiers": (
            [item.model_dump(mode="json") for item in result.verifier_results] if result else []
        ),
        "credentials": (
            [item.model_dump(mode="json") for item in result.credentials] if result else []
        ),
        "trust": (
            result.trust.model_dump(mode="json", exclude={"facts"})
            if result and result.trust
            else None
        ),
        "verified": badge(result.trust) if result else None,
        "artifacts": str(latest / "artifacts") if latest else None,
        "logs": str(latest / "logs") if latest else None,
    }


def _agents(
    workspace: Workspace, request: RunRequest
) -> tuple[tuple[Agent, ...], ResourceRef | None, list[ResourceRef]]:
    """The run's Agents: a saved one, or one per ``--model`` and ``--harness`` pair.

    In a grid, or with a project ``loop:`` Harness, each Agent is named for its
    model and Harness, and its version is its content: the same pair with the
    same Harness is the same Agent.

    Returns:
        The Agents, the saved Agent's reference, and the project Harnesses named.

    Raises:
        ProjectError: When two pairs would share a name.
    """
    if request.agent:
        ref = ResourceRef(AGENT.name, request.agent)
        return (workspace.load(ref).value,), ref, []
    harnesses = request.harnesses or (DEFAULT_HARNESS,)
    grid = len(request.models) > 1 or len(harnesses) > 1
    agents: list[Agent] = []
    refs: list[ResourceRef] = []
    for model in dict.fromkeys(request.models):
        for harness in dict.fromkeys(harnesses):
            agent, harness_ref = _agent(workspace, model, harness, grid=grid)
            agents.append(agent)
            if harness_ref is not None and harness_ref not in refs:
                refs.append(harness_ref)
    names = [agent.name for agent in agents]
    clashing = sorted({str(name) for name in names if names.count(name) > 1})
    if clashing:
        raise ProjectError(
            f"Two models in the grid share a short name ({', '.join(clashing)}). Save one as "
            "an Agent with its own name, or run them separately."
        )
    return tuple(agents), None, refs


def _agent(
    workspace: Workspace, model: str, harness_name: str, *, grid: bool = False
) -> tuple[Agent, ResourceRef | None]:
    short = model.rsplit("/", 1)[-1]
    fields: dict[str, Any] = {"model": model, "name": short}
    labelled = grid
    harness_ref = None
    if harness_name != DEFAULT_HARNESS:
        from plural.harness.builtins import BUILTIN_HARNESS_NAMES, LoopHarness

        if harness_name in BUILTIN_HARNESS_NAMES:
            fields["harness"] = harness_name
        else:
            loaded = workspace.load(ResourceRef(HARNESS.name, harness_name)).value
            if isinstance(loaded, LoopHarness):
                # Its options alone don't name it, so the Agent's name and label do,
                # the same in every run, local or hosted.
                fields.update(loaded.agent_fields())
                labelled = True
            else:
                harness_ref = ResourceRef(HARNESS.name, harness_name)
                fields["harness"] = loaded
    if labelled:
        fields["name"] = f"{short}-{harness_name}"
        fields["metadata"] = {"grid": {"model": model, "harness": harness_name}}
    try:
        agent = Agent.model_validate(
            fields, context={"catalog": workspace.catalog, "root": workspace.project.root}
        )
    except ValidationError as exc:
        messages = [str(error["msg"]).removeprefix("Value error, ") for error in exc.errors()]
        raise ProjectError(" ".join(messages)) from None
    return agent, harness_ref


def _harness_name(agent: Agent) -> str:
    if agent.harness is None:
        package = agent._definition().harness_package
        return package.definition.name if package is not None else DEFAULT_HARNESS
    if isinstance(agent.harness, str):
        return agent.harness
    package = agent._resolved_package()
    return package.definition.name if package is not None else DEFAULT_HARNESS


def _stamp_harness(
    client: Client, spec: JobSpec, resolved: Mapping[ResourceRef, HostedRevision]
) -> None:
    """Record that each Environment admits each Agent's custom Harness.

    The server refuses to schedule a custom Harness in an Environment that has
    no compatibility stamp; the grant is computed from both definitions here.
    A Benchmark's opponents play too, so their Harnesses are stamped as well.
    """
    from plural.harness.builtins import BUILTIN_HARNESS_NAMES
    from plural.jobs import resolve_trial_harness_grant

    harnesses = {ref.name: value for ref, value in resolved.items() if ref.kind == HARNESS.name}
    seen: set[tuple[str, str]] = set()
    for binding in spec.agents:
        package = binding.harness_package
        if package is None or package.definition.name in BUILTIN_HARNESS_NAMES:
            continue
        harness = harnesses.get(package.definition.name)
        if harness is None and len(harnesses) == 1 and binding is spec.agents[0]:
            harness = next(iter(harnesses.values()))
        if harness is None:
            continue
        for task in spec.tasks:
            environment = ResourceRef(ENVIRONMENT.name, task.environment.name)
            revision = resolved.get(environment)
            if revision is None or (revision.revision_id, harness.revision_id) in seen:
                continue
            seen.add((revision.revision_id, harness.revision_id))
            grant = resolve_trial_harness_grant(task.environment, binding.agent)
            client.environments.stamp_harness(
                environment_id=revision.resource_id,
                revision_id=revision.revision_id,
                harness_revision_id=harness.revision_id,
                compatible=True,
                evidence=grant.model_dump(mode="json") if grant is not None else {"kind": "native"},
            )


def _execute(
    workspace: Workspace,
    spec: JobSpec,
    record: RunRecord,
    *,
    environ: Mapping[str, str],
    progress: Any,
    tracking: Tracking | None = None,
    credential_source: CredentialSource | None = None,
    episode_server: EpisodeServerOptions | None = None,
    model_identities: Mapping[str, LocalModelIdentity] | None = None,
    budget_usd: float | None = None,
    resume_from: Mapping[str, Any] | None = None,
) -> tuple[str, JobResult]:
    from plural.credentials import CredentialError
    from plural.credentials import resolve as resolve_credentials
    from plural.execution.apps import describe_missing, missing_app_secrets
    from plural.execution.engine import ExecutionFailure, JobRunner
    from plural.execution.report import HostedTracker
    from plural.execution.store import JobStore

    missing: dict[str, list[str]] = {}
    for task in spec.tasks:
        for app, names in missing_app_secrets(task.environment, environ).items():
            missing.setdefault(app, [])
            missing[app].extend(name for name in names if name not in missing[app])
    if missing:
        raise ProjectError(describe_missing(missing))
    if isinstance(spec.source, BenchmarkJobSource) and spec.source.heldout_tasks:
        from plural.heldout import record_peek

        record_peek(
            workspace.project.state_dir,
            benchmark=spec.source.benchmark.name,
            job_id=spec.job_id,
            purpose=spec.purpose,
            tasks=spec.source.heldout_tasks,
        )
    hosted_agent = (
        record.agent.removeprefix(f"{AGENT.name}/")
        if record.agent.startswith(f"{AGENT.name}/")
        else None
    )
    credentials = dict(credential_source(spec, hosted_agent)) if credential_source else {}
    for task in spec.tasks:
        for binding in spec.agents:
            try:
                resolve_credentials(
                    task.environment,
                    binding.agent,
                    credentials.get(binding.name, {}),
                    environ,
                )
            except CredentialError as exc:
                hint = (
                    "" if hosted_agent else "\nThis run used --model, which carries no credentials."
                )
                raise ProjectError(str(exc) + hint) from None
    for binding in spec.agents:
        key = binding.agent.endpoint_key
        if key and not environ.get(key):
            raise ProjectError(
                f"Agent {binding.agent.name!r} needs {key} for its endpoint. Export it, or "
                f"store it in the hosted project with `plural secret set {key}`."
            )
    needs_model = any(
        binding.auth != "none" and binding.agent.endpoint is None and binding.external is None
        for binding in spec.agents
    )
    if needs_model and not environ.get("PLURAL_API_KEY"):
        raise ProjectError(
            "This run calls a live model, which goes through the Plural gateway, and no "
            "Plural API key is available. Sign in with `plural auth login`, export "
            "PLURAL_API_KEY, or pass --env-file."
        )
    bound = workspace.project.read_binding()
    project_id = tracking.client.project if tracking is not None else None
    if project_id is None and bound is not None:
        project_id = bound.project_id
    if project_id:
        environ = {**environ, "PLURAL_PROJECT_ID": environ.get("PLURAL_PROJECT_ID") or project_id}
    tracker = None
    store = JobStore(workspace.project.jobs_dir)
    if tracking is not None and resume_from:
        raise ProjectError("A resumed Trial runs locally; record its Job afterwards.")
    if tracking is not None:
        client_job = tracking.client_job or submit_client_job(
            workspace, tracking.client, spec, record
        )
        tracking.hosted_job_id = client_job.job_id
        record = replace(
            record, hosted_job_id=client_job.job_id, hosted_project_id=tracking.client.project
        )
        tracker = HostedTracker(
            tracking.client,
            store,
            spec,
            spec.plan(workspace.catalog),
            client_job.job_id,
            agents=client_job.agents,
        )
        store.on_event = tracker.observe
    job_dir = store.job_path(spec.job_id)
    job_dir.mkdir(parents=True, exist_ok=True)
    _write_record(job_dir, record)
    options: dict[str, Any] = {
        "store": store,
        "catalog": workspace.catalog,
        "environ": environ,
        "credentials": credentials,
        "episode_server": episode_server,
        "model_identities": model_identities,
        "budget_usd": budget_usd,
    }
    if tracker is not None:
        options["gateway_keys"] = tracker.gateway_key
        options["gateway_usage"] = tracker.gateway_usage
        options["stream_records"] = True
    if progress is not None:
        options["progress"] = progress
    try:
        result = asyncio.run(
            JobRunner(spec, **options).run(resume=bool(resume_from), resume_from=resume_from)
        )
    except BaseException as exc:
        if tracker is not None and tracking is not None:
            tracking.errors = tracker.close(cancelled=True)
        if isinstance(exc, ExecutionFailure):
            raise ProjectError(str(exc)) from None
        raise
    if tracker is not None and tracking is not None:
        tracking.errors = tracker.close()
        if tracking.errors:
            _finish_recording(tracking, store, spec.job_id, client_job.agents)
    return spec.job_id, result


def _finish_recording(
    tracking: Tracking, store: Any, job_id: str, agents: Mapping[str, tuple[str, str]]
) -> None:
    """Upload what tracking missed; when that fails too, mark the hosted Job failed.

    ``publish_job`` is idempotent, so it uploads only what the hosted Job lacks.
    """
    from plural.execution.report import publish_job

    assert tracking.hosted_job_id is not None
    try:
        publish_job(
            tracking.client,
            store,
            job_id,
            tracking.hosted_job_id,
            worker_id="plural-cli",
            agents=agents,
        )
    except Exception as exc:  # noqa: BLE001 - reported, never raised past the run
        tracking.errors = [*tracking.errors, str(exc)]
        tracking.retryable = _transient(exc)
    else:
        tracking.errors = []
        return
    with contextlib.suppress(PluralError):
        tracking.client.jobs.transition(
            tracking.hosted_job_id,
            "failed",
            error_code="recording_incomplete",
            error_message=(
                f"The local run {job_id} finished, but not every Trial was uploaded: "
                f"{tracking.errors[-1]}"
            ),
        )


def _transient(exc: BaseException) -> bool:
    """Whether trying the same upload again could succeed.

    Returns:
        ``True`` for the network, rate limits, and server errors.
    """
    if isinstance(exc, PluralError):
        return exc.status_code is None or exc.status_code == 429 or exc.status_code >= 500
    return isinstance(exc, (OSError, TimeoutError)) or type(exc).__module__.startswith("httpx")


def _write_record(directory: Path, record: RunRecord) -> None:
    (directory / RUN_RECORD).write_text(
        json.dumps(record.dump(), indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )


def _snapshot_path(workspace: Workspace, kind: str, name: str, digest: str) -> Path:
    hex_digest = digest.rpartition(":")[2]
    return workspace.project.state_dir / "packages" / f"{kind}-{name}-{hex_digest[:16]}"


def planned_job_id(workspace: Workspace, plan: RunPlan) -> str:
    """The id :func:`run_local` gives the planned Job, once its sources are snapshotted.

    Returns:
        The Job id.
    """
    return _snapshot_sources(workspace, plan.spec).job_id


def _snapshot_sources(workspace: Workspace, spec: JobSpec) -> JobSpec:
    """Copy executed sources into ``.plural/packages`` and point the spec at them.

    Snapshots are content-addressed by tree digest, so they are shared between
    Jobs and never change once written.

    Returns:
        The spec with every local source pointing at its snapshot.
    """

    def snapshot(kind: str, name: str, source: Path, digest: str | None) -> Path:
        expected = digest or source_digest(source)
        target = _snapshot_path(workspace, kind, name, expected)
        if target.exists() and source_digest(target) == expected:
            return target
        staging = target.with_name(f".{target.name}.{uuid.uuid4().hex}")
        shutil.copytree(source, staging, ignore=shutil.ignore_patterns(*_SNAPSHOT_IGNORED))
        if source_digest(staging) != expected:
            shutil.rmtree(staging, ignore_errors=True)
            raise ProjectError(
                f"{kind} {name!r} changed while the run was being prepared. Run again."
            )
        return install_tree(staging, target, valid=lambda found: source_digest(found) == expected)

    def environment(definition: EnvironmentDefinition) -> EnvironmentDefinition:
        source = definition.source
        if source is None or source.kind != "local":
            return definition
        target = snapshot("environment", definition.name, Path(source.uri), source.digest)
        return definition.model_copy(
            update={"source": source.model_copy(update={"uri": str(target)})}
        )

    def verifiers(task: TaskDefinition) -> tuple[VerifierDefinition, ...]:
        for verifier in task.verifiers:
            if isinstance(verifier, CodeVerifier) and (
                verifier.run_fn is not None
                or verifier.reward_fn is not None
                or verifier.hindsight_fn is not None
            ):
                directory = workspace.project.resource_dir(
                    ResourceRef(VERIFIER.name, verifier.name)
                )
                snapshot("verifier", verifier.name, directory, verifier._source_digest)
        return task.verifiers

    def task(definition: TaskDefinition) -> TaskDefinition:
        return definition.model_copy(
            update={
                "environment": environment(definition.environment),
                "verifiers": verifiers(definition),
            }
        )

    if isinstance(spec.source, TaskJobSource):
        source: TaskJobSource | BenchmarkJobSource = TaskJobSource(task=task(spec.source.task))
    else:
        benchmark = spec.source.benchmark
        source = spec.source.model_copy(
            update={
                "benchmark": benchmark.model_copy(
                    update={"tasks": tuple(task(item) for item in benchmark.tasks)}
                )
            }
        )
    agents = []
    for binding in spec.agents:
        package = binding.harness_package
        if package is not None and package.source.kind == "local":
            target = snapshot(
                "harness", package.definition.name, Path(package.source.uri), package.source.digest
            )
            pinned = HarnessPackage(
                definition=package.definition,
                source=PackageSource(
                    kind="local", uri=str(target), digest=package.source.digest, trusted=True
                ),
            )
            binding = binding.model_copy(
                update={"agent": binding.agent.model_copy(update={"harness_package": pinned})}
            )
        agents.append(binding)
    return spec.model_copy(update={"source": source, "agents": tuple(agents)})


_SNAPSHOT_IGNORED = ("__pycache__", ".git", ".plural", ".DS_Store")


def _load_local(workspace: Workspace, job_id: str) -> tuple[JobSpec, RunRecord]:
    from plural.execution.store import read_job_spec

    directory = workspace.project.jobs_dir / job_id
    config = directory / "config.json"
    record_path = directory / RUN_RECORD
    if not config.is_file() or not record_path.is_file():
        raise ProjectError(f"No local Job {job_id!r} in {workspace.project.jobs_dir}.")
    spec = read_job_spec(config)
    record = RunRecord(**json.loads(record_path.read_text("utf-8")))
    return _rebind_checks(workspace, _relocate_sources(workspace, spec)), record


def _relocate_sources(workspace: Workspace, spec: JobSpec) -> JobSpec:
    """Point a Job's local sources at this project's snapshots of them.

    A Job that ran in another folder, such as a detached run's sandbox, names
    its snapshots by that folder's path. Its identity names them by content,
    so the same snapshot here serves, and the Job keeps its id.

    Returns:
        The spec, with each source that is missing here found by its digest.
    """

    def here(kind: str, name: str, source: PackageSource) -> PackageSource:
        if source.kind != "local" or source.digest is None or Path(source.uri).exists():
            return source
        target = _snapshot_path(workspace, kind, name, source.digest)
        return source.model_copy(update={"uri": str(target)}) if target.is_dir() else source

    def task(definition: TaskDefinition) -> TaskDefinition:
        environment = definition.environment
        if environment.source is None:
            return definition
        source = here("environment", environment.name, environment.source)
        return definition.model_copy(
            update={"environment": environment.model_copy(update={"source": source})}
        )

    agents = []
    for binding in spec.agents:
        package = binding.harness_package
        if package is not None:
            moved = package.model_copy(
                update={"source": here("harness", package.definition.name, package.source)}
            )
            binding = binding.model_copy(
                update={"agent": binding.agent.model_copy(update={"harness_package": moved})}
            )
        agents.append(binding)
    if isinstance(spec.source, TaskJobSource):
        source: TaskJobSource | BenchmarkJobSource = TaskJobSource(task=task(spec.source.task))
    else:
        benchmark = spec.source.benchmark
        source = spec.source.model_copy(
            update={
                "benchmark": benchmark.model_copy(
                    update={"tasks": tuple(task(item) for item in benchmark.tasks)}
                )
            }
        )
    return spec.model_copy(update={"source": source, "agents": tuple(agents)})


def _rebind_checks(workspace: Workspace, spec: JobSpec) -> JobSpec:
    """Re-import Python Verifier hooks from the Job's snapshot.

    A saved spec names each hook as ``file.py:function`` with a digest. The
    function is imported from the snapshot, and the resulting Verifier must
    hash exactly as it did when the Job first ran.

    Returns:
        The spec with callable hooks restored.
    """

    def load(verifier: CodeVerifier, directory: Path, reference: str) -> Any:
        file_name, _, function_name = reference.rpartition(":")
        path = directory / file_name
        if not path.is_file():
            raise ProjectError(
                f"Verifier {verifier.name!r} source is missing from the Job snapshot ({path})."
            )
        module_name = f"_plural_rerun_{uuid.uuid4().hex}"
        spec_obj = importlib.util.spec_from_file_location(module_name, path)
        assert spec_obj is not None and spec_obj.loader is not None
        module = importlib.util.module_from_spec(spec_obj)
        sys.path.insert(0, str(directory))
        try:
            spec_obj.loader.exec_module(module)
        finally:
            sys.path.remove(str(directory))
        function: Any = module
        for part in function_name.split("."):
            function = getattr(function, part)
        return function

    def rebind(verifier: VerifierDefinition) -> VerifierDefinition:
        if not isinstance(verifier, CodeVerifier):
            return verifier
        hooks = {
            field: hook
            for field, hook in (
                ("run", verifier.run),
                ("reward", verifier.reward),
                ("hindsight", verifier.hindsight),
                ("measure", verifier.measure),
            )
            if isinstance(hook, dict) and hook.get("python")
        }
        if not hooks:
            return verifier
        digests = {str(hook.get("digest") or "") for hook in hooks.values()}
        digest = next(iter(digests))
        if not digest or len(digests) > 1:
            raise ProjectError(
                f"Verifier {verifier.name!r} was recorded without a source digest and cannot "
                "be rerun."
            )
        directory = _snapshot_path(workspace, "verifier", verifier.name, digest)
        update = {
            field: load(verifier, directory, str(hook["python"])) for field, hook in hooks.items()
        }
        rebound = verifier.model_copy(update=update)
        rebound.bind_source(digest, directory)
        if rebound.content_hash != verifier.content_hash:
            raise ProjectError(
                f"Verifier {verifier.name!r} in the Job snapshot no longer matches the "
                "recorded revision."
            )
        return rebound

    def task(definition: TaskDefinition) -> TaskDefinition:
        return definition.model_copy(
            update={
                "verifiers": tuple(rebind(item) for item in definition.verifiers),
                "checkpoint_bundle": _checkpoint_bundle(workspace, definition),
            }
        )

    if isinstance(spec.source, TaskJobSource):
        return spec.model_copy(update={"source": TaskJobSource(task=task(spec.source.task))})
    benchmark = spec.source.benchmark
    return spec.model_copy(
        update={
            "source": spec.source.model_copy(
                update={
                    "benchmark": benchmark.model_copy(
                        update={"tasks": tuple(task(item) for item in benchmark.tasks)}
                    )
                }
            )
        }
    )


def _checkpoint_bundle(workspace: Workspace, task: TaskDefinition) -> str | None:
    """Where a saved Task's starting checkpoint keeps its workspace snapshots.

    A saved Job keeps the checkpoint but not this machine's path to its
    snapshots, so a rerun finds them again by the Task's ``from_checkpoint``,
    and uses them only when they belong to the very checkpoint the Job ran.

    Returns:
        The snapshots' path, or ``None`` when there are none to use; a run then
        says the workspace can't be restored.
    """
    from plural.project.forks import resolve_from_checkpoint

    if task.checkpoint is None or task.from_checkpoint is None:
        return task.checkpoint_bundle
    if not task.checkpoint.workspace.commit:
        return None
    try:
        checkpoint, bundle = resolve_from_checkpoint(workspace, task.from_checkpoint)
    except ProjectError:
        return None
    if checkpoint.digest != task.checkpoint.digest or bundle is None:
        return None
    return str(bundle)


def _trial_summary(result: TrialResult, agents: Mapping[str, str] | None = None) -> dict[str, Any]:
    return {
        "trial_id": result.receipt.trial_id,
        "status": result.status,
        **(
            {"agent": agents.get(result.receipt.agent_digest, result.receipt.agent_digest)}
            if agents is not None
            else {}
        ),
        "task": result.receipt.task_pin.name,
        "attempt": result.receipt.attempt,
        "model": result.receipt.model.catalog_model_id,
        "score": result.score,
        "scored": result.scored,
        "stop_reason": result.stop_reason or None,
        "seed": result.seed,
        "turns": result.turns,
        "cost_usd": result.receipt.cost_usd,
        "error": result.error_message,
        "reward_failures": [item.model_dump(mode="json") for item in result.reward_failures],
        "integrity": [item.model_dump(mode="json") for item in result.integrity],
        "trust": (
            result.trust.model_dump(mode="json", include=set(LABELS))
            if result.trust is not None
            else None
        ),
        "verified": verified(result.trust),
        "metrics": dict(result.metrics),
        "passed": result.passed,
        **({"fork": result.fork.model_dump(mode="json")} if result.fork is not None else {}),
        **(
            {
                "seats": [
                    {
                        "seat": seat.seat,
                        "agent": seat.agent_name,
                        "score": seat.score,
                        "steps": seat.steps,
                        "error": seat.error_message,
                    }
                    for seat in result.seats
                ]
            }
            if result.seats
            else {}
        ),
    }


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


__all__ = [
    "DEFAULT_HARNESS",
    "ClientJob",
    "PushedJob",
    "RunPlan",
    "RunRecord",
    "RunRequest",
    "Tracking",
    "find_local_trial",
    "finished_local_job",
    "local_job",
    "local_jobs",
    "local_trial",
    "plan_run",
    "push_local_job",
    "rerun_local_job",
    "rerun_local_trial",
    "run_local",
    "submit_client_job",
]
