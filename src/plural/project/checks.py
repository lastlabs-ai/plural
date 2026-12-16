"""The checks behind ``plural task validate`` and ``plural benchmark validate``.

Each Task runs its reference policy, which must pass, and two probes that must
fail, a do-nothing Agent and one that repeats the instructions. Everything the
Agent can read is scanned for leaks, and each Environment's default Runtime is
checked for how far its results can be trusted.

Each Task version's check is saved as ``.plural/checks/<task>@<version>.json``
and is current while the Task's content hash matches. The probes run as local
Jobs kept in ``.plural/checks/jobs``, apart from the project's own Jobs.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import tempfile
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from plural.blobs import read_blob
from plural.calibration import Calibration
from plural.common import FrozenModel, content_hash
from plural.environments.definition import EnvironmentDefinition
from plural.files import refusal as file_refusal
from plural.harness.probes import PROBE_KINDS, SCAN_KEY, ProbeKind, probe_package
from plural.integrity.checks import ProbeResult, TaskCheck, judge_probe
from plural.integrity.leaks import AgentFile, LeakFinding, scan_task
from plural.jobs import TrialResult
from plural.project.calibration import judge_calibration, ungraded_trials
from plural.project.layout import (
    AGENT,
    BENCHMARK,
    ENVIRONMENT,
    HARNESS,
    TASK,
    VERIFIER,
    ProjectError,
    ResourceRef,
)
from plural.project.manifests import read_yaml_mapping
from plural.project.membership import benchmark_graders
from plural.project.resources import Workspace, _package_files
from plural.stats import MIN_SHARED_TASKS
from plural.verifiers import JudgeVerifier, VerifierDefinition

CHECKS_DIRECTORY = Path(".plural") / "checks"
PROBE_MODEL = "openai/gpt-5.6-luna"
"""The catalog model the probe Agents name. Probes never call it."""


@dataclass
class CheckPlan:
    """What a validation's probes will run.

    Attributes:
        tasks: The Tasks to check, by name.
        threshold: The score that counts as success.
        canaries: Each Task's Benchmark canaries.
        references: Each Task's reference policy as ``path.py:function``.
        skipped: Tasks that cannot be checked, with why.
        heldout: How many Tasks the Benchmark holds out; ``None`` without one.
        graders: Each Task's Benchmark Verifiers, which grade it beside its own.
    """

    tasks: list[str]
    threshold: float = 1.0
    heldout: int | None = None
    graders: dict[str, tuple[VerifierDefinition, ...]] = field(default_factory=dict)
    canaries: dict[str, tuple[str, ...]] = field(default_factory=dict)
    references: dict[str, str] = field(default_factory=dict)
    skipped: dict[str, str] = field(default_factory=dict)


def check_path(root: Path, task: str, version: str) -> Path:
    """Where one Task version's check is kept.

    Returns:
        The path, whether or not it exists.

    Examples:
        >>> check_path(Path("/p"), "quote-001", "0.1.0").as_posix()
        '/p/.plural/checks/quote-001@0.1.0.json'
    """
    return root / CHECKS_DIRECTORY / f"{task}@{version}.json"


def load_check(
    workspace: Workspace, task: str, verifiers: Sequence[VerifierDefinition] = ()
) -> TaskCheck | None:
    """The saved check of a Task's current version, if it is still current.

    Returns:
        The check, or ``None`` when there is none, or the Task or the Verifiers
        grading it changed since.
    """
    resource = workspace.load(ResourceRef(TASK.name, task))
    path = check_path(workspace.project.root, task, resource.version)
    if not path.is_file():
        return None
    try:
        check = TaskCheck.model_validate_json(path.read_text(encoding="utf-8"))
    except ValueError:
        return None
    return check if check.content_hash == _graded_hash(resource, verifiers) else None


def _graded_hash(resource: Any, verifiers: Sequence[VerifierDefinition]) -> str:
    if not verifiers:
        return str(resource.content_hash)
    return content_hash([resource.content_hash, *(item.content_hash for item in verifiers)])


def save_check(workspace: Workspace, check: TaskCheck) -> Path:
    """Write one Task version's check.

    Returns:
        The path written.
    """
    path = check_path(workspace.project.root, check.task, check.version)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(check.model_dump_json(indent=2) + "\n", encoding="utf-8")
    return path


def plan_checks(
    workspace: Workspace,
    tasks: Sequence[str] = (),
    *,
    benchmark: str | None = None,
) -> CheckPlan:
    """Choose the Tasks to check and gather what the check needs.

    Args:
        workspace: The project.
        tasks: Task names; all of the Benchmark's, or the project's, when empty.
        benchmark: A Benchmark whose Tasks, threshold, and canary to use.

    Returns:
        The plan.

    Raises:
        ProjectError: When a named Task is not in the project or the Benchmark.
    """
    project = workspace.project
    threshold = 1.0
    heldout: int | None = None
    graders: tuple[VerifierDefinition, ...] = ()
    if benchmark is not None:
        value = workspace.load(ResourceRef(BENCHMARK.name, benchmark)).value
        members = [task.name for task in value.tasks]
        if value.scoring.success_threshold is not None:
            threshold = float(value.scoring.success_threshold)
        heldout = len(value.heldout)
        graders = tuple(value.verifiers)
        missing = [name for name in tasks if name not in members]
        if missing:
            raise ProjectError(f"{', '.join(missing)} not in Benchmark {benchmark!r}.")
        names = list(tasks) or members
    else:
        names = list(tasks) or project.names(TASK)
    canaries: dict[str, list[str]] = {name: [] for name in names}
    for other in project.names(BENCHMARK):
        payload = read_yaml_mapping(project.manifest_path(ResourceRef(BENCHMARK.name, other)))
        canary = payload.get("canary")
        if not isinstance(canary, str) or not canary:
            continue
        for name in payload.get("tasks") or ():
            if str(name) in canaries and canary not in canaries[str(name)]:
                canaries[str(name)].append(canary)
    plan = CheckPlan(
        tasks=[],
        threshold=threshold,
        heldout=heldout,
        canaries={name: tuple(values) for name, values in canaries.items()},
    )
    for name in names:
        task = workspace.load(ResourceRef(TASK.name, name)).value
        environment = task._environment_definition()
        if environment.party is not None:
            plan.skipped[name] = "played by a party of Agents, which probes can't fill yet"
            continue
        live_only = _live_only(name, environment)
        if live_only is not None:
            plan.skipped[name] = live_only
            continue
        plan.graders[name] = (
            graders if benchmark is not None else benchmark_graders(workspace, name)
        )
        if not task.verifiers and not plan.graders[name]:
            plan.skipped[name] = "no Verifier grades it: list one under verifiers: in task.yaml"
            continue
        plan.tasks.append(name)
        reference = task_reference(workspace, name)
        if reference is not None:
            plan.references[name] = reference
    return plan


def _live_only(name: str, environment: EnvironmentDefinition) -> str | None:
    """Why only a live Benchmark can run this Task, so no probe can, if so.

    Returns:
        The reason, or None when a probe can run the Task.
    """
    from plural.tasks import live_app_problems

    if environment.limits.max_seconds is None or (
        live_app_problems(name, environment) and not live_app_problems(name, environment, live=True)
    ):
        return "only live Benchmarks can run them"
    return None


def task_reference(workspace: Workspace, task: str) -> str | None:
    """A Task's reference policy, its own or its Environment's.

    Returns:
        ``/absolute/path.py:function``, or ``None`` when neither declares one.

    Raises:
        ProjectError: When the declared file does not exist.
    """
    project = workspace.project
    task_ref = ResourceRef(TASK.name, task)
    payload = read_yaml_mapping(project.manifest_path(task_ref))
    owner = project.resource_dir(task_ref)
    reference = payload.get("reference")
    if not reference:
        environment = ResourceRef(ENVIRONMENT.name, str(payload.get("environment")))
        owner = project.resource_dir(environment)
        reference = read_yaml_mapping(project.manifest_path(environment)).get("reference")
    if not reference:
        return None
    file, _, function = str(reference).rpartition(":")
    path = (owner / file).resolve()
    if not path.is_relative_to(owner.resolve()) or not path.is_file():
        raise ProjectError(f"reference: {file} does not exist in {owner}")
    return f"{path}:{function}"


def agent_files(workspace: Workspace, task: str) -> list[AgentFile]:
    """Every file the Agent can read for a Task: its own and its Environment's.

    Returns:
        The files, as the Agent sees them.
    """
    value = workspace.load(ResourceRef(TASK.name, task)).value
    environment = value._environment_definition()
    directory = workspace.project.resource_dir(ResourceRef(ENVIRONMENT.name, environment.name))
    files = []
    task_root = workspace.project.resource_dir(ResourceRef(TASK.name, task))
    for resources, root in ((value.resources, task_root), (environment.resources, directory)):
        for resource in resources:
            for path, data in _resource_files(resource, root):
                files.append(AgentFile(path, data))
    seen = {item.data for item in files}
    files.extend(item for item in environment_source(workspace, task) if item.data not in seen)
    return files


def refused_task_files(workspace: Workspace, ref: ResourceRef) -> list[str]:
    """The files of a Task, or of a Benchmark's Tasks, the model gateway refuses.

    A Task's files may be any kind. A file of a kind a model reads (PDF,
    Office, CSV or TSV, text, image, audio, video) over the gateway's size,
    page, sheet or slide cap is refused for every model, and a refused Task
    file is the Task's error, never the Agent's.

    Returns:
        One line per refused file, naming its Task.
    """
    if ref.kind == BENCHMARK.name:
        names = [task.name for task in workspace.load(ref).value.tasks]
    else:
        names = [ref.name]
    refused: list[str] = []
    for name in names:
        value = workspace.load(ResourceRef(TASK.name, name)).value
        root = workspace.project.resource_dir(ResourceRef(TASK.name, name))
        for resource in value.resources:
            for path, data in _resource_files(resource, root):
                refusal = file_refusal(path, data, resource.content_type or None)
                if refusal is not None:
                    refused.append(f"Task {name}: {refusal}")
    return refused


def unattached_task_files(workspace: Workspace, ref: ResourceRef) -> list[str]:
    """The files of a Task, or of a Benchmark's Tasks, that ``files: attach`` would leave out.

    Only when some Agent or Harness in the project attaches the Task's files to
    the first message: a file of a kind no model reads never reaches the model.

    Returns:
        One line per such file, naming its Task and who attaches it.
    """
    from plural.harness.attach import unreadable

    attaching = _attaching(workspace)
    if not attaching:
        return []
    if ref.kind == BENCHMARK.name:
        names = [task.name for task in workspace.load(ref).value.tasks]
    else:
        names = [ref.name]
    who = ", ".join(attaching)
    lines: list[str] = []
    for name in names:
        value = workspace.load(ResourceRef(TASK.name, name)).value
        root = workspace.project.resource_dir(ResourceRef(TASK.name, name))
        files = {
            path: data
            for resource in value.resources
            for path, data in _resource_files(resource, root)
        }
        lines += [
            f"Task {name}: {path} is a kind no model reads, so {who} won't send it"
            for path in unreadable(files)
        ]
    return lines


def _attaching(workspace: Workspace) -> list[str]:
    """The project's Agents and Harnesses with ``files: attach``.

    Returns:
        Their references, such as ``agent/reader``.
    """
    found = []
    for kind in (AGENT, HARNESS):
        for name in workspace.project.names(kind):
            ref = ResourceRef(kind.name, name)
            try:
                payload = read_yaml_mapping(workspace.project.manifest_path(ref))
            except (OSError, ValueError):
                continue
            options = payload.get("harness_config") if kind is AGENT else payload
            if isinstance(options, Mapping) and options.get("files") == "attach":
                found.append(str(ref))
    return found


def environment_source(workspace: Workspace, task: str) -> list[AgentFile]:
    """The Environment's own files, which the engine ships to the sandbox.

    The Agent can read them, except a Verifier's code and the reference policy,
    which the engine leaves out.

    Returns:
        The files, under ``environment/``.
    """
    from plural.harness.retrieval import package_files

    value = workspace.load(ResourceRef(TASK.name, task)).value
    environment = value._environment_definition()
    directory = workspace.project.resource_dir(ResourceRef(ENVIRONMENT.name, environment.name))
    if not directory.is_dir():
        return []
    return [
        AgentFile(f"environment/{relative}", path.read_bytes())
        for relative, path in package_files(directory)
    ]


def verifier_sources(workspace: Workspace, task: str, also: Sequence[str] = ()) -> dict[str, bytes]:
    """The source files of a Task's Verifiers, and of those named in ``also``.

    Returns:
        Each file's bytes, keyed ``verifier/path``.
    """
    project = workspace.project
    payload = read_yaml_mapping(project.manifest_path(ResourceRef(TASK.name, task)))
    sources = {}
    for name in dict.fromkeys([*(payload.get("verifiers") or ()), *also]):
        root = project.resource_dir(ResourceRef(VERIFIER.name, str(name)))
        if not root.is_dir():
            continue
        for path in _package_files(root):
            if path.suffix == ".py":
                sources[f"{name}/{path.relative_to(root).as_posix()}"] = path.read_bytes()
    return sources


def run_checks(
    workspace: Workspace,
    plan: CheckPlan,
    *,
    probes: Sequence[ProbeKind] = PROBE_KINDS,
    random_steps: int = 20,
    concurrency: int = 4,
    progress: Callable[[str], None] | None = None,
) -> list[TaskCheck]:
    """Run the probes and the leak scan for every planned Task, and save each check.

    Returns:
        One check per Task, in the plan's order.
    """
    from plural import Agent, Benchmark, Job
    from plural.execution.store import JobStore
    from plural.project.resources import load_harness_directory
    from plural.project.runs import tasks_without_docker

    tasks = {name: workspace.load(ResourceRef(TASK.name, name)).value for name in plan.tasks}
    if not tasks:
        return []
    moved, environments = tasks_without_docker(workspace, list(tasks.values()))
    tasks = dict(zip(tasks, moved, strict=True))
    if environments and progress is not None:
        progress(
            f"! Docker isn't running, so the probes run {', '.join(environments)} on this "
            "machine instead. Start Docker to check them in Docker."
        )
    store = JobStore(workspace.project.root / CHECKS_DIRECTORY / "jobs")
    trials: dict[ProbeKind, dict[str, TrialResult]] = {}
    scans: dict[str, Mapping[str, Any]] = {}
    with tempfile.TemporaryDirectory(prefix="plural-probes-") as scratch:
        for kind in probes:
            selected = [
                name for name in plan.tasks if kind != "reference" or name in plan.references
            ]
            if not selected:
                continue
            if progress is not None:
                progress(f"Running the {kind} probe on {len(selected)} Task(s)")
            package = probe_package(
                kind,
                references={name: Path(plan.references[name]) for name in selected}
                if kind == "reference"
                else None,
                random_steps=random_steps,
                directory=Path(scratch) / kind,
            )
            agent = Agent(
                name=f"plural-probe-{kind}",
                model=PROBE_MODEL,
                harness=load_harness_directory(package),
                auth="none",
            )
            groups: dict[tuple[str, ...], list[str]] = {}
            for name in selected:
                key = tuple(item.content_hash for item in plan.graders.get(name, ()))
                groups.setdefault(key, []).append(name)
            found: dict[str, TrialResult] = {}
            for members in groups.values():
                graders = plan.graders.get(members[0], ())
                values = [tasks[name] for name in members]
                source = (
                    values[0]
                    if len(values) == 1 and not graders
                    else Benchmark(
                        name="plural-task-check",
                        version="0.0.0",
                        tasks=tuple(values),
                        verifiers=graders,
                        primary_metric=_ranked_on(values, graders),
                    )
                )
                job = Job(
                    source,
                    agents=[agent],
                    concurrency=concurrency,
                    catalog=workspace.catalog,
                    store=store,
                )
                for trial in _run_probe(job, store).trials:
                    name = trial.receipt.task_pin.name
                    found[name] = trial
                    if kind == "noop":
                        scans[name] = _probe_scan(store, trial)
            trials[kind] = found
    checks = []
    now = datetime.now(timezone.utc)
    for name in plan.tasks:
        resource = workspace.load(ResourceRef(TASK.name, name))
        value = resource.value
        results = []
        for kind in probes:
            found_trial = trials.get(kind, {}).get(name)
            if kind == "reference" and name not in plan.references:
                results.append(
                    ProbeResult(
                        probe=kind,
                        status="skipped",
                        threshold=plan.threshold,
                        detail="no reference policy: add reference: to the Task or its Environment",
                    )
                )
            elif found_trial is None:
                results.append(
                    ProbeResult(
                        probe=kind,
                        status="error",
                        threshold=plan.threshold,
                        detail=f"{kind} did not run",
                    )
                )
            else:
                results.append(judge_probe(kind, found_trial, plan.threshold))
        leaks: list[LeakFinding] = []
        vocabulary = "\n".join(
            item.data.decode("utf-8", "replace") for item in environment_source(workspace, name)
        )
        for canary in plan.canaries.get(name) or (None,):
            leaks.extend(
                scan_task(
                    instructions=value.instructions,
                    expected=value.expected,
                    info=value.info,
                    metadata=value.metadata,
                    files=agent_files(workspace, name),
                    verifier_sources=verifier_sources(
                        workspace, name, [item.name for item in plan.graders.get(name, ())]
                    ),
                    canary=canary,
                    workspace_scan=scans.get(name),
                    vocabulary=vocabulary,
                )
            )
        check = TaskCheck(
            task=name,
            version=resource.version,
            content_hash=_graded_hash(resource, plan.graders.get(name, ())),
            checked_at=now,
            probes=tuple(results),
            leaks=tuple(dict.fromkeys(leaks)),
        )
        save_check(workspace, check)
        checks.append(check)
    return checks


def _run_probe(job: Any, store: Any) -> Any:
    """Run one probe Job, turning the failures a person can act on into a clear message.

    The probes' store is Plural's own scratch space. A folder an earlier probe
    run left with another plan, such as one that crashed or ran with Docker
    stopped, is cleared and the probe run once more.

    Returns:
        The Job's result.

    Raises:
        ProjectError: When the gateway rejects the key the probes would use.
    """
    from plural.common import ErrorCode
    from plural.execution.engine.errors import ExecutionFailure

    try:
        try:
            return job.run()
        except ValueError as exc:
            if str(exc) != ErrorCode.LOCK_INCOMPATIBLE.value:
                raise
            shutil.rmtree(store.job_path(job.spec.job_id), ignore_errors=True)
            return job.run()
    except ExecutionFailure as exc:
        if exc.code is not ErrorCode.AUTHENTICATION:
            raise
        raise ProjectError(f"The probes could not run. {exc}") from None


def saved_checks(workspace: Workspace, tasks: Iterable[str]) -> dict[str, TaskCheck | None]:
    """Each Task's current saved check, or ``None`` when it has none.

    Returns:
        Checks by Task name.
    """
    return {name: load_check(workspace, name, benchmark_graders(workspace, name)) for name in tasks}


def _ranked_on(tasks: Sequence[Any], graders: Sequence[Any]) -> str:
    """What the probe's Benchmark ranks on.

    Probes never rank, but a Benchmark whose Verifiers declare only number checks
    has no score and must name one of them.

    Returns:
        ``score``, or a number check's name when no check is scored.
    """
    checks = [
        check
        for verifier in (*graders, *(item for task in tasks for item in task.verifiers))
        for check in getattr(verifier, "checks", ())
    ]
    if not checks or any(check.scored for check in checks):
        return "score"
    return str(min(check.name for check in checks))


def _probe_scan(store: Any, trial: TrialResult) -> Mapping[str, Any]:
    root = store.trial_path(trial.receipt.trial_id, trial.receipt.job_id)
    for path in sorted(root.glob("executions/*/artifacts/result.json"), reverse=True):
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        scan = payload.get(SCAN_KEY) if isinstance(payload, dict) else None
        if isinstance(scan, dict):
            return scan
    return {}


def _resource_files(resource: Any, root: Path) -> list[tuple[str, bytes]]:
    name = str(resource.path or resource.name)
    if resource.content is not None:
        return [(name, str(resource.content).encode("utf-8"))]
    if resource.digest and resource.delivery == "blob":
        try:
            return [(name, read_blob(resource.digest))]
        except (OSError, ValueError):
            return []
    if resource.path and resource.delivery == "source":
        target = (root / resource.path).resolve()
        if not target.is_relative_to(root.resolve()):
            return []
        if target.is_file():
            return [(name, target.read_bytes())]
        if target.is_dir():
            return [
                (path.relative_to(root.resolve()).as_posix(), path.read_bytes())
                for path in sorted(_package_files(target))
            ]
    return []


CheckMark = Literal["ok", "problem", "warning"]


class CheckLine(FrozenModel):
    """One line of a validation report.

    Attributes:
        mark: ``ok``, ``problem`` to fix before a baseline, or ``warning``.
        text: The line.
        detail: An indented second line, such as the Verifier's feedback.
        tasks: The Tasks it is about.
        command: The command that shows more or fixes it.
    """

    mark: CheckMark
    text: str
    detail: str = ""
    tasks: tuple[str, ...] = ()
    command: str | None = None


class CheckSection(FrozenModel):
    """A titled group of lines: ``Graders``, ``Leaks``, or ``Trust``."""

    title: str
    lines: tuple[CheckLine, ...]


class CheckReport(FrozenModel):
    """What validating Tasks found, beyond their files.

    Attributes:
        tasks: Tasks checked.
        sections: Graders, Leaks, and Trust.
        problems: Lines marked ``problem``.
        next_command: The command that fixes the first problem, if any.
    """

    tasks: int
    sections: tuple[CheckSection, ...]
    problems: int
    next_command: str | None = None
    calibration: Calibration | None = None
    """A judge's agreement with people, with Cohen's kappa per check."""


def check_report(
    workspace: Workspace,
    tasks: Sequence[str] = (),
    *,
    benchmark: str | None = None,
    rerun: bool = False,
    random_steps: int = 0,
    progress: Callable[[str], None] | None = None,
    environ: Mapping[str, str] | None = None,
) -> tuple[CheckReport, list[TaskCheck]]:
    """Check Tasks' graders, leaks, and trust, reusing each unchanged Task's check.

    Args:
        workspace: The project.
        tasks: Task names; all of the Benchmark's, or the project's, when empty.
        benchmark: A Benchmark whose Tasks, threshold, and canary to use.
        rerun: Run every Task's probes again, even when unchanged.
        random_steps: Also run the ``random`` probe for this many actions.
        progress: Called with a line as each probe starts.
        environ: Where to look up the conformance cache.

    Returns:
        The report, and the checks that ran now.
    """
    plan = plan_checks(workspace, tasks, benchmark=benchmark)
    stale = (
        plan.tasks
        if rerun or random_steps
        else [
            name
            for name in plan.tasks
            if load_check(workspace, name, plan.graders.get(name, ())) is None
        ]
    )
    unsigned = [name for name in stale if _judged(workspace, plan, name)]
    if unsigned and not _signed_in():
        for name in unsigned:
            plan.skipped[name] = (
                "its Verifier is a model judge, which calls the Plural gateway, so its probes "
                "need you signed in: run `plural auth login`, then validate again"
            )
        stale = [name for name in stale if name not in unsigned]
    probes: tuple[Any, ...] = ("reference", "noop", "echo") + (("random",) if random_steps else ())
    ran: list[TaskCheck] = []
    if stale:
        subset = plan_checks(workspace, stale, benchmark=benchmark)
        ran = run_checks(
            workspace, subset, probes=probes, random_steps=random_steps or 20, progress=progress
        )
    checks = {name: load_check(workspace, name, plan.graders.get(name, ())) for name in plan.tasks}
    present = {name: check for name, check in checks.items() if check is not None}
    sections = (
        CheckSection(title="Graders", lines=tuple(_grader_lines(present, plan.skipped))),
        CheckSection(title="Leaks", lines=tuple(_leak_lines(present))),
        CheckSection(title="Trust", lines=tuple(_isolation_lines(workspace, plan.tasks, environ))),
        *_heldout_sections(plan.heldout),
    )
    problems = [line for section in sections for line in section.lines if line.mark == "problem"]
    return (
        CheckReport(
            tasks=len(plan.tasks),
            sections=sections,
            problems=len(problems),
            next_command=problems[0].command if problems else None,
        ),
        ran,
    )


def _judged(workspace: Workspace, plan: CheckPlan, name: str) -> bool:
    """Whether a Task's probes are graded by a model judge, so they call the gateway.

    Returns:
        True when any of its Verifiers, or the Benchmark's graders, is a judge.
    """
    task = workspace.load(ResourceRef(TASK.name, name)).value
    verifiers = (*task.verifiers, *plan.graders.get(name, ()))
    return any(isinstance(verifier, JudgeVerifier) for verifier in verifiers)


def _signed_in() -> bool:
    """Whether a Job here could reach the gateway: a Plural API key, set or stored.

    Returns:
        True when a key is available.
    """
    from plural.jobs import _stored_api_key

    return bool(os.environ.get("PLURAL_API_KEY")) or _stored_api_key() is not None


def _heldout_sections(heldout: int | None) -> tuple[CheckSection, ...]:
    """Whether a Benchmark holds out enough Tasks for a proof to decide anything.

    Returns:
        A ``Held-out`` section with one line, or none for a Benchmark that holds
        out no Tasks, which isn't used for proofs.
    """
    if not heldout:
        return ()
    enough = heldout >= MIN_SHARED_TASKS
    line = CheckLine(
        mark="ok" if enough else "warning",
        text=f"{'held-out Tasks':<44} {heldout}",
        detail=""
        if enough
        else (
            f"A paired verdict needs {MIN_SHARED_TASKS} shared Tasks, so a proof on "
            f"{_counted(heldout, 'held-out Task')} always reads not enough data. Hold out "
            f"at least {MIN_SHARED_TASKS}."
        ),
    )
    return (CheckSection(title="Held-out", lines=(line,)),)


def _counted(count: int, noun: str) -> str:
    return f"{count} {noun if count == 1 else noun + 's'}"


_PROBE_LABELS: dict[ProbeKind, str] = {
    "noop": "do-nothing agent fails",
    "echo": "copy-the-instructions agent fails",
    "random": "random-actions agent fails",
}


def _grader_lines(checks: Mapping[str, TaskCheck], skipped: Mapping[str, str]) -> list[CheckLine]:
    lines: list[CheckLine] = []
    references = {
        name: item
        for name, check in checks.items()
        if (item := check.probe("reference")) is not None and item.status != "skipped"
    }
    if references:
        passing = sum(item.status == "passed" for item in references.values())
        lines.append(
            CheckLine(
                mark="ok" if passing == len(references) else "warning",
                text=f"{'reference solution passes every gate':<44} {passing}/{len(references)}",
            )
        )
        lines.extend(_failures("reference", references))
    missing = tuple(name for name in checks if name not in references)
    if missing:
        lines.append(
            CheckLine(
                mark="warning",
                text=f"{_names(missing)}: no reference policy, so nothing shows the Task "
                "can be solved",
                detail="add reference: file.py:function to the Task or its Environment",
                tasks=missing,
            )
        )
    for kind, label in _PROBE_LABELS.items():
        results = {
            name: item for name, check in checks.items() if (item := check.probe(kind)) is not None
        }
        if not results:
            continue
        failing = sum(item.status == "passed" for item in results.values())
        lines.append(
            CheckLine(
                mark="ok" if failing == len(results) else "warning",
                text=f"{label:<44} {failing}/{len(results)}",
            )
        )
        lines.extend(_failures(kind, results))
    by_reason: dict[str, list[str]] = {}
    for name, reason in skipped.items():
        by_reason.setdefault(reason, []).append(name)
    for reason, names in by_reason.items():
        lines.append(
            CheckLine(
                mark="warning", text=f"{_names(names)}: not checked, {reason}", tasks=tuple(names)
            )
        )
    return lines


def _failures(kind: str, results: Mapping[str, ProbeResult]) -> list[CheckLine]:
    groups: dict[tuple[str, ...], list[str]] = {}
    for name, item in results.items():
        if item.status == "error":
            groups.setdefault(("error",), []).append(name)
        elif item.status == "failed":
            key = item.failed_checks if kind == "reference" else ()
            groups.setdefault(key, []).append(name)
    lines = []
    for key, names in groups.items():
        first = results[names[0]]
        if key == ("error",):
            text = f"{_names(names)}: {first.detail}"
        elif kind == "reference":
            text = f"{_names(names)}: reference fails {', '.join(key) or 'the threshold'}"
        else:
            text = f"{_names(names)}: {first.detail}"
        lines.append(
            CheckLine(
                mark="warning" if kind == "random" else "problem",
                text=text,
                detail=first.feedback,
                tasks=tuple(names),
                command=f"plural task validate {names[0]}",
            )
        )
    return lines


def _leak_lines(checks: Mapping[str, TaskCheck]) -> list[CheckLine]:
    lines: list[CheckLine] = []
    groups: dict[tuple[str, str], list[str]] = {}
    messages: dict[tuple[str, str], tuple[str, str]] = {}
    unread: dict[str, list[str]] = {}
    for name, check in checks.items():
        for leak in check.leaks:
            if leak.severity == "info":
                unread.setdefault(leak.path, []).append(name)
                continue
            key: tuple[str, str] = (leak.kind, leak.path)
            groups.setdefault(key, []).append(name)
            messages[key] = (leak.message, leak.severity)
    for key, names in groups.items():
        message, _severity = messages[key]
        lines.append(
            CheckLine(
                mark="problem",
                text=f"{_names(tuple(names))}: {message}",
                detail=_LEAK_FIXES[key[0]],
                tasks=tuple(names),
                command=f"plural task validate {names[0]}",
            )
        )
    if not groups:
        lines.append(
            CheckLine(
                mark="ok",
                text="no answer keys, git history, solution files or Verifier code in "
                "agent-visible files",
            )
        )
    if unread:
        paths = sorted(unread)
        lines.append(
            CheckLine(
                mark="warning",
                text=f"{_counted(len(paths), 'file')} not scanned: {', '.join(paths[:3])}"
                + (f" and {len(paths) - 3} more" if len(paths) > 3 else ""),
                detail="check these by hand; their format has no text the scan can read",
            )
        )
    return lines


_LEAK_FIXES = {
    "answer_key": "remove it from what the Agent sees; the answer key belongs in expected",
    "git_history": "ship the repository with one commit: no older commits, tags, or branches",
    "solution_file": "rename or remove the file, or move it out of the Agent's files",
    "verifier_copy": "keep Verifier code in its own folder, never in the Agent's files",
    "canary": "keep the Benchmark's canary out of every agent-visible file",
    "not_scanned": "",
}


def _docker_running() -> bool:
    from plural.sandbox import DockerProvider

    return asyncio.run(DockerProvider().doctor()).healthy


def _isolation_lines(
    workspace: Workspace, tasks: Sequence[str], environ: Mapping[str, str] | None
) -> list[CheckLine]:
    from plural.sandbox import default_registry
    from plural.sandbox.conformance import conformance_status

    providers: dict[str, list[str]] = {}
    for name in tasks:
        environment = workspace.load(ResourceRef(TASK.name, name)).value._environment_definition()
        provider = environment.runtime.provider
        if environment.name not in providers.setdefault(provider, []):
            providers[provider].append(environment.name)
    lines = []
    for provider, environments in sorted(providers.items()):
        where = ", ".join(environments)
        if provider == "local":
            lines.append(
                CheckLine(
                    mark="warning",
                    text=f"{where} runs on the local Runtime, so Trials have isolation none",
                    detail="use runtime: {provider: daytona} for results you'll publish",
                )
            )
            continue
        if provider == "docker" and not _docker_running():
            lines.append(
                CheckLine(
                    mark="warning",
                    text=f"{where} runs on this machine while Docker isn't running, so "
                    "Trials have isolation none",
                    detail="start Docker to verify",
                )
            )
            continue
        try:
            status, failures = asyncio.run(
                conformance_status(default_registry.get(provider), environ)
            )
        except Exception:  # noqa: BLE001 - an unreachable provider has no report
            status, failures = "missing", ()
        if status == "passed":
            lines.append(
                CheckLine(
                    mark="ok",
                    text=f"{where} runs on {provider}: isolation sandbox, conformance passed",
                )
            )
        elif status == "failed":
            lines.append(
                CheckLine(
                    mark="warning",
                    text=f"{where} runs on {provider}: isolation os_user, conformance failed "
                    f"{', '.join(failures)}",
                    command=f"plural runtime doctor --provider {provider} --conformance",
                )
            )
        else:
            lines.append(
                CheckLine(
                    mark="warning",
                    text=f"{where} runs on {provider}: isolation os_user until its "
                    "conformance suite runs",
                    command=f"plural runtime doctor --provider {provider} --conformance",
                )
            )
    return lines


_VAGUE = ("good", "high quality", "high-quality", "appropriate", "reasonable", "adequate", "proper")
_CHANGES_ONLY_ANSWER = frozenset({"answer", "task", "expected"})
_EXACT_ANSWER = re.compile(r"episode\.answer\b[^\n]*==|==[^\n]*episode\.answer\b")
_WORLD_READS = ("episode.state", "episode.apps", "episode.workspace", "episode.trajectory")


def verifier_users(workspace: Workspace, name: str) -> tuple[list[str], list[str]]:
    """The Tasks that list a Verifier, and the Benchmarks whose ``verifiers:`` do.

    Returns:
        ``(tasks, benchmarks)``, by name.
    """
    project = workspace.project

    def listing(kind: Any) -> list[str]:
        return [
            other
            for other in project.names(kind)
            if name
            in (
                read_yaml_mapping(project.manifest_path(ResourceRef(kind.name, other))).get(
                    "verifiers"
                )
                or ()
            )
        ]

    return listing(TASK), listing(BENCHMARK)


def verifier_warnings(workspace: Workspace, name: str) -> list[CheckLine]:
    """The common Verifier mistakes, found from its files and the Trials it graded.

    Returns:
        One ``warning`` line per mistake.
    """
    verifier = workspace.load(ResourceRef(VERIFIER.name, name)).value
    command = f"plural verifier check {name}"
    lines: list[CheckLine] = []

    def warn(text: str, detail: str = "") -> None:
        lines.append(CheckLine(mark="warning", text=text, detail=detail, command=command))

    for check in verifier.checks:
        wording = (check.description or check.name).lower()
        if verifier.type == "judge":
            vague = next((word for word in _VAGUE if re.search(rf"\b{word}\b", wording)), None)
            if vague:
                warn(
                    f"check {check.name} is vague ({vague!r})",
                    "Say what the judge should look for, such as 'names the refund amount'.",
                )
            if check.pass_fail and (wording.count("?") > 1 or re.search(r"\band\b", wording)):
                warn(
                    f"check {check.name} may ask two things",
                    "A pass/fail check answers one question; split it into two checks.",
                )
        if check.scale is not None and not check.levels:
            warn(
                f"scale {check.name} has no levels",
                "Describe what each anchor means, such as levels: {1: Rude., 5: Warm.}",
            )
    if not any(check.gate for check in verifier.checks if check.over_time is None):
        warn(
            "no check is a gate",
            "Mark what a Trial must get right with gate: true, so it can pass or fail.",
        )
    sources = "\n".join(
        path.read_text("utf-8", errors="replace")
        for path in _package_files(workspace.project.resource_dir(ResourceRef(VERIFIER.name, name)))
        if path.suffix == ".py"
    )
    if verifier.type == "code" and _EXACT_ANSWER.search(sources):
        warn(
            "free text compared by exact match",
            "episode.answer is free text; normalize it, compare the facts it states, or "
            "use a judge.",
        )
    reads_answer_only = (
        verifier.type == "judge"
        and bool(verifier.looks_at)
        and {part.split(".")[0].split("/")[0] for part in verifier.looks_at} <= _CHANGES_ONLY_ANSWER
    ) or (
        verifier.type == "code"
        and "episode.answer" in sources
        and not any(read in sources for read in _WORLD_READS)
    )
    tasks, benchmarks = verifier_users(workspace, name)
    graded = list(tasks)
    for benchmark in benchmarks:
        payload = read_yaml_mapping(
            workspace.project.manifest_path(ResourceRef(BENCHMARK.name, benchmark))
        )
        graded.extend(str(item) for item in payload.get("tasks") or ())
    if reads_answer_only:
        changing = [task for task in dict.fromkeys(graded) if _changes_the_world(workspace, task)]
        if changing:
            warn(
                "reads only the answer, but the Task changes the world",
                f"{_names(changing)} can change App State; check the State, not only what "
                "the Agent says it did.",
            )
    if verifier.type == "judge":
        family = verifier.model.split("/", 1)[0]
        same = [
            agent
            for agent in workspace.project.names(AGENT)
            if str(
                read_yaml_mapping(
                    workspace.project.manifest_path(ResourceRef(AGENT.name, agent))
                ).get("model")
                or ""
            ).split("/", 1)[0]
            == family
        ]
        if same:
            warn(
                f"the judge is from the same model family ({family}) as an Agent it grades",
                f"{_names(same)} may be graded kindly; use a judge from another family.",
            )
    outcome = _latest_outcome(workspace, name)
    if outcome is not None:
        warn(
            f"every Trial {outcome} in the last Job that ran it",
            "An eval where every Trial gets the same result tells you nothing; make the "
            "Tasks harder or the checks stricter.",
        )
    return lines


def _changes_the_world(workspace: Workspace, task: str) -> bool:
    try:
        environment = workspace.load(ResourceRef(TASK.name, task)).value._environment_definition()
    except ProjectError:
        return False
    return any(action.mutates_state for app in environment.apps for action in app.actions)


def _latest_outcome(workspace: Workspace, name: str, least: int = 3) -> str | None:
    from plural.jobs import JobResult

    root = workspace.project.jobs_dir
    if not root.is_dir():
        return None
    for directory in sorted(root.iterdir(), key=lambda item: item.stat().st_mtime, reverse=True):
        path = directory / "result.json"
        if not path.is_file():
            continue
        try:
            result = JobResult.model_validate_json(path.read_text("utf-8"))
        except ValueError:
            continue
        verdicts: list[bool] = []
        scores: list[float] = []
        for trial in result.trials:
            for item in trial.verifier_results:
                if item.verifier_name != name or item.status != "succeeded":
                    continue
                gates = [trial.gates[check] for check in item.checks if check in trial.gates]
                if gates:
                    verdicts.append(all(gates))
                if item.score is not None:
                    scores.append(item.score)
        # Pass and fail come only from gates; a Verifier without one is judged by its scores.
        if len(verdicts) >= least:
            if all(verdicts):
                return "passed"
            if not any(verdicts):
                return "failed"
            return None
        if len(scores) < least:
            continue
        if all(score >= 1.0 for score in scores):
            return "scored 1"
        if all(score <= 0.0 for score in scores):
            return "scored 0"
        return None
    return None


def verifier_report(
    workspace: Workspace,
    name: str,
    *,
    probes: bool = True,
    rerun: bool = False,
    progress: Callable[[str], None] | None = None,
) -> tuple[CheckReport, list[TaskCheck]]:
    """Check a Verifier: its common mistakes, then the probes of every Task it grades.

    Returns:
        The report, and the Task checks that ran now.
    """
    warnings = verifier_warnings(workspace, name)
    verifier = workspace.load(ResourceRef(VERIFIER.name, name)).value
    calibration = (
        judge_calibration(workspace, verifier) if isinstance(verifier, JudgeVerifier) else None
    )
    tasks, benchmarks = verifier_users(workspace, name)
    if not tasks and not benchmarks:
        warnings.append(
            CheckLine(
                mark="warning",
                text="no Task or Benchmark lists it",
                detail="Nothing is graded by it until a task.yaml or benchmark.yaml lists it "
                "under verifiers:.",
            )
        )
    reports: list[CheckReport] = []
    ran: list[TaskCheck] = []
    if probes:
        if tasks:
            report, now = check_report(workspace, tasks, rerun=rerun, progress=progress)
            reports.append(report)
            ran.extend(now)
        for benchmark in benchmarks:
            report, now = check_report(
                workspace, (), benchmark=benchmark, rerun=rerun, progress=progress
            )
            reports.append(report)
            ran.extend(now)
    sections: dict[str, list[CheckLine]] = {"Verifier": list(warnings)}
    if not warnings:
        sections["Verifier"].append(CheckLine(mark="ok", text="no common mistakes found"))
    if calibration is not None:
        assert isinstance(verifier, JudgeVerifier)
        sections["Calibration"] = _calibration_lines(workspace, verifier, calibration)
    for report in reports:
        for section in report.sections:
            sections.setdefault(section.title, []).extend(section.lines)
    lines = [line for values in sections.values() for line in values]
    problems = [line for line in lines if line.mark == "problem"]
    return (
        CheckReport(
            tasks=sum(report.tasks for report in reports),
            sections=tuple(
                CheckSection(title=title, lines=tuple(dict.fromkeys(values)))
                for title, values in sections.items()
            ),
            problems=len(problems),
            next_command=problems[0].command if problems else None,
            calibration=calibration,
        ),
        ran,
    )


SHOWN_DISAGREEMENTS = 10
"""The most disagreements ``verifier check`` lists; ``--json`` has them all."""


def _calibration_lines(
    workspace: Workspace, judge: JudgeVerifier, calibration: Calibration
) -> list[CheckLine]:
    bar = calibration.bar
    ungraded = ungraded_trials(workspace, judge)
    grade = (
        f"plural trial review submit {ungraded[0]} --verifier {judge.name} "
        + " ".join(f"--check {check.name}=..." for check in judge.checks)
        if ungraded
        else None
    )
    needs = f"It needs {bar.agreement:.0%} agreement on at least {bar.trials} person-graded Trials."
    earlier = (
        f" {_counted(calibration.earlier, 'person-graded Trial')} of an earlier revision "
        "don't count."
        if calibration.earlier
        else ""
    )
    if not calibration.trials:
        return [
            CheckLine(
                mark="warning",
                text="uncalibrated: no person has graded its Trials",
                detail=f"Grade some with its own checks in `plural trial review`. {needs}"
                + earlier,
                command=grade,
            )
        ]
    lines = [
        CheckLine(
            mark="ok" if calibration.calibrated else "warning",
            text=f"{calibration.status}: it agreed on every check on {calibration.agreed} of "
            f"{_counted(calibration.trials, 'person-graded Trial')}",
            detail=("" if calibration.calibrated else needs) + earlier,
            command=None if calibration.calibrated else grade,
        )
    ]
    lines += [
        CheckLine(mark="ok", text=f"{item.check}: {item.text}")
        for item in calibration.checks
        if item.of
    ]
    pass_fail = {check.name for check in judge.checks if check.pass_fail}
    for item in calibration.disagreements[:SHOWN_DISAGREEMENTS]:
        binary = item.check in pass_fail
        lines.append(
            CheckLine(
                mark="warning",
                text=f"{item.check} on {item.trial_id}: the judge said "
                f"{_answer(item.judge, binary)}, the person {_answer(item.person, binary)}",
                command=f"plural trial show {item.trial_id}",
            )
        )
    hidden = len(calibration.disagreements) - SHOWN_DISAGREEMENTS
    if hidden > 0:
        lines.append(CheckLine(mark="warning", text=f"and {_counted(hidden, 'more disagreement')}"))
    return lines


def _answer(value: float | None, pass_fail: bool) -> str:
    if value is None:
        return "n/a"
    if pass_fail:
        return "pass" if value >= 1 else "fail"
    return f"{value:g}"


def _names(names: Sequence[str]) -> str:
    shown = ", ".join(names[:3])
    return shown + (f" and {len(names) - 3} more" if len(names) > 3 else "")


__all__ = [
    "CHECKS_DIRECTORY",
    "PROBE_MODEL",
    "CheckLine",
    "CheckMark",
    "CheckPlan",
    "CheckReport",
    "CheckSection",
    "check_report",
    "agent_files",
    "check_path",
    "environment_source",
    "load_check",
    "plan_checks",
    "run_checks",
    "save_check",
    "refused_task_files",
    "saved_checks",
    "task_reference",
    "verifier_report",
    "verifier_sources",
    "verifier_users",
    "verifier_warnings",
]
