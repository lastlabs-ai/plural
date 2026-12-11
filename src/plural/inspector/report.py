"""``plural job report``: how an Agent performs, why it fails, what changed, and why to trust it.

Every number is computed here, as a :class:`Fact` that names the Trials it
comes from. A model may write the summary, but only by referring to facts by
id, such as ``{N3}``; :func:`validate_summary` rejects a summary that writes
any number itself, and the ids are replaced with the computed values.
"""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime, timezone
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Any

from pydantic import Field

from plural.calibration import Calibration
from plural.common import FrozenModel
from plural.inspector.evidence import JobEvidence
from plural.inspector.findings import breakdown, load_findings
from plural.jobs import BenchmarkJobSource, JobResult, JobSpec, TrialResult
from plural.metrics import MetricSpec, in_unit
from plural.project.calibration import judge_calibration
from plural.project.checks import saved_checks
from plural.project.layout import ProjectError
from plural.project.resources import Workspace
from plural.project.runs import _load_local, _success_threshold
from plural.stats import clustered_bootstrap, paired_bootstrap, pass_hat_k, seed_for
from plural.trust import LABELS, verified, why_not_verified
from plural.verifiers import JudgeVerifier

REPORT_FILE = "report.md"
REPORT_DATA = "report.json"
SUMMARY_MODEL = "openai/gpt-5.6-terra"
"""The model that writes a report's summary, by default."""

_PLACEHOLDER = re.compile(r"\{(N[0-9]+)\}")


def percent(share: float, *, signed: bool = False) -> str:
    """A share as a whole percent, a half rounded away from zero.

    Rounding the share's decimal form, not its binary float, keeps 29 of 40 and
    11 of 40 consistent.

    Returns:
        The percent, with a sign when ``signed``.

    Examples:
        >>> percent(29 / 40), percent(11 / 40), percent(0.45, signed=True)
        ('73%', '28%', '+45%')
    """
    whole = int((Decimal(repr(share)) * 100).quantize(Decimal(1), rounding=ROUND_HALF_UP))
    return f"{whole:+d}%" if signed else f"{whole}%"


_DIGIT = re.compile(r"[0-9]")


class Fact(FrozenModel):
    """One computed number in a report.

    Attributes:
        fact_id: Its id, such as ``N3``, which a summary refers to.
        label: What it measures.
        value: The number.
        display: The number as the report prints it.
        trial_ids: The Trials it was computed from.
    """

    fact_id: str
    label: str
    value: float | int | None
    display: str
    trial_ids: tuple[str, ...] = ()


FactId = str
"""A fact's id, such as ``N3``: the number is in the report's ``facts``."""


class FactInterval(FrozenModel):
    """An estimate and its 95% interval, as fact ids."""

    estimate: FactId
    interval: FactId


class MetricRow(FrozenModel):
    """One metric of one Agent.

    Attributes:
        name: The metric.
        kind: Its kind, such as ``binary``.
        unit: Its unit, if it has one.
        gate: Whether it is a gate.
        applicable: How many Trials it applies to.
        mean: Its mean and interval, over the Trials it applies to.
        gate_pass_rate: For a gate, the share of those Trials that passed it.
    """

    name: str
    kind: str
    unit: str | None = None
    direction: str = "higher"
    gate: bool = False
    applicable: FactId
    mean: FactInterval | None = None
    gate_pass_rate: FactId | None = None


class PerformanceRow(FrozenModel):
    """How one Agent performed.

    Attributes:
        agent: The Agent.
        trials: How many Trials finished.
        pass_rate: The share of judged Trials that passed every gate.
        scored: Whether the Agent's Tasks have a score; ``False`` when they
            declare only numbers, so there is no success rate or mean score.
        success_rate: The share of judged Trials whose score reached the
            threshold; a finished Trial with no score is left out.
        score: The mean score and its interval.
        splits: The pass rate on ``dev`` and on ``heldout`` Tasks.
        k: The most attempts any of the Agent's Tasks had.
        pass_k: pass^k: the share of Tasks where every attempt reached the
            success threshold. A failed attempt counts as not reaching it.
        categories: pass^k on the Tasks of each Benchmark category, keyed by
            the category's name; empty when the Benchmark has no categories.
        metrics: Every metric the Task's Verifiers declare.
    """

    agent: str
    scored: bool = True
    trials: FactId
    pass_rate: FactId | None = None
    success_rate: FactId | None = None
    score: FactInterval | None = None
    splits: dict[str, FactId | None] = Field(default_factory=dict)
    k: int = 1
    pass_k: FactId | None = None
    categories: dict[str, FactId] = Field(default_factory=dict)
    metrics: list[MetricRow] = Field(default_factory=list)


class CauseCount(FrozenModel):
    """How many failed Trials one cause explains, and how many Findings confirm it."""

    cause: str
    count: FactId
    confirmed: FactId


class FindingRow(FrozenModel):
    """One Finding, as the report lists it."""

    finding_id: str
    trial_id: str
    task: str
    cause: str
    status: str
    critical_step: int | None = None
    summary: str
    evidence: list[str] = Field(default_factory=list)
    forks: list[str] = Field(default_factory=list)


class FailuresSection(FrozenModel):
    """Why the Job's Trials failed, from its inspection.

    Attributes:
        failed: How many dev Trials failed.
        inspected_at: When the Job was inspected.
        depth: How deep the inspection went.
        breakdown: Failed Trials by cause.
        findings: Every Finding; empty when the report leaves them out.
    """

    failed: FactId
    inspected_at: datetime
    depth: str
    breakdown: list[CauseCount] = Field(default_factory=list)
    findings: list[FindingRow] = Field(default_factory=list)


class FailedSeat(FrozenModel):
    """One seat whose Harness failed, in a Trial several Agents shared.

    It counts as its Agent's failure, and fails the Trial.
    """

    trial_id: str
    seat: str
    agent: str
    error: str


class MeasureChange(FrozenModel):
    """One measure compared between two Jobs on one split.

    Attributes:
        verdict: What the paired comparison concluded.
        shared_tasks: How many Tasks both Jobs ran.
        new: The measure in the new Job.
        old: The measure in the old Job.
        delta: The change, when there is one.
        interval: The change's 95% interval, when there is one.
        unit: A metric's unit; rates have none.
        direction: Whether higher or lower is better.
    """

    verdict: str
    shared_tasks: FactId
    new: FactId
    old: FactId
    delta: FactId | None = None
    interval: FactId | None = None
    unit: str | None = None
    direction: str = "higher"


class ChangesSection(FrozenModel):
    """The paired comparison with another Job.

    Attributes:
        new: The Job reported on.
        old: The Job it is compared with.
        new_agents: The Agents in the new Job.
        old_agents: The Agents in the old Job.
        splits: By split (``dev``, ``heldout``), each measure's change.
    """

    new: str
    old: str
    new_agents: list[str] = Field(default_factory=list)
    old_agents: list[str] = Field(default_factory=list)
    splits: dict[str, dict[str, MeasureChange]] = Field(default_factory=dict)


class IntegritySection(FrozenModel):
    """Trials with an integrity finding, and how often each code appeared."""

    flagged: FactId
    codes: dict[str, int] = Field(default_factory=dict)


class ValidationSection(FrozenModel):
    """The Job's Tasks' saved checks.

    Attributes:
        tasks: How many Tasks the Job ran.
        checked: How many have a saved check.
        clean: How many checked Tasks have no problems.
        problems: Each problem Task's problems.
    """

    tasks: int
    checked: FactId
    clean: FactId
    problems: dict[str, list[str]] = Field(default_factory=dict)


class TrustSection(FrozenModel):
    """How far the numbers can be trusted.

    Attributes:
        verified: How many Trials are Verified.
        not_verified: Per reason a Trial isn't Verified, how many Trials it
            applies to.
        labels: Per fact (isolation, model calls, record), how many Trials
            carry each value.
        integrity: Integrity findings.
        validation: Task checks.
        judges: Each judge Verifier's calibration: how often it agreed with
            people, and whether that is enough to trust its results.
    """

    verified: FactId | None = None
    not_verified: dict[str, FactId] = Field(default_factory=dict)
    labels: dict[str, dict[str, FactId]] = Field(default_factory=dict)
    integrity: IntegritySection
    validation: ValidationSection
    judges: dict[str, str] = Field(default_factory=dict)


class GridCell(FrozenModel):
    """One model with one Harness in a grid.

    Attributes:
        model: The model.
        harness: The Harness, as the run named it.
        agent: The Agent the pair ran as.
        trials: How many Trials finished.
        measure: The mean of what the Job ranks on.
        cost: The Agent's mean cost per Trial.
        turns: The mean model turns per Trial.
    """

    model: str
    harness: str
    agent: str
    trials: FactId
    measure: FactId | None = None
    cost: FactId | None = None
    turns: FactId | None = None


class GridVerdict(FrozenModel):
    """One cell against the first cell of its row or column, paired by Task.

    Attributes:
        within: The row's model, or the column's Harness.
        candidate: The Harness, in a row, or the model, in a column, compared.
        baseline: The row's first Harness, or the column's first model.
        verdict: What the paired comparison concluded.
        shared_tasks: How many Tasks both ran.
        delta: The change, when there is one.
        interval: Its 95% interval, when there is one.
    """

    within: str
    candidate: str
    baseline: str
    verdict: str
    shared_tasks: FactId
    delta: FactId | None = None
    interval: FactId | None = None


class GridSection(FrozenModel):
    """A ``plural run`` grid: every model with every Harness, on dev Tasks.

    Attributes:
        measure: What each cell's ``measure`` is: ``score`` or a metric.
        models: The rows.
        harnesses: The columns.
        cells: Each pair's numbers.
        rows: Per model, each Harness against the first.
        columns: Per Harness, each model against the first.
    """

    measure: str
    models: list[str]
    harnesses: list[str]
    cells: list[GridCell] = Field(default_factory=list)
    rows: list[GridVerdict] = Field(default_factory=list)
    columns: list[GridVerdict] = Field(default_factory=list)


class JobReport(FrozenModel):
    """A Job's report: its sections, the facts they cite, and an optional summary.

    Attributes:
        job_id: The Job reported on.
        compare_job_id: The Job it was compared with, if any.
        primary_metric: What the Benchmark ranks on: ``score`` or a metric's name.
        generated_at: When.
        performance: Per Agent: pass and success rates, score, every metric.
        grid: For a run of several models or Harnesses, the grid.
        failures: The breakdown by cause and the Findings, when inspected.
        failed_seats: Each seat whose Harness failed, with why.
        changes: The paired comparison, on dev and held-out Tasks.
        trust: Whether the Trials are Verified, Task checks, and integrity findings.
        facts: Every number, with the Trials behind it.
        summary: A model's summary, with each fact id replaced by its value.
        summary_problems: Why a summary was rejected, when it was.
    """

    job_id: str
    compare_job_id: str | None = None
    primary_metric: str = "score"
    generated_at: datetime
    performance: list[PerformanceRow]
    grid: GridSection | None = None
    failures: FailuresSection | None = None
    failed_seats: list[FailedSeat] = Field(default_factory=list)
    changes: ChangesSection | None = None
    trust: TrustSection
    facts: tuple[Fact, ...]
    summary: str | None = None
    summary_problems: tuple[str, ...] = ()


class _Facts:
    def __init__(self) -> None:
        self.items: list[Fact] = []

    def add(
        self, label: str, value: float | int | None, display: str, trials: Iterable[str]
    ) -> str:
        fact = Fact(
            fact_id=f"N{len(self.items) + 1}",
            label=label,
            value=value,
            display=display,
            trial_ids=tuple(sorted(set(trials))),
        )
        self.items.append(fact)
        return fact.fact_id

    def rate(self, label: str, hits: Sequence[str], total: Sequence[str]) -> str | None:
        if not total:
            return None
        value = len(hits) / len(total)
        return self.add(label, value, f"{percent(value)} ({len(hits)} of {len(total)})", total)


class _Loaded:
    def __init__(self, workspace: Workspace, job_id: str) -> None:
        directory = workspace.project.jobs_dir / job_id
        self.spec: JobSpec
        self.spec, record = _load_local(workspace, job_id)
        path = directory / "result.json"
        if not path.is_file():
            raise ProjectError(f"Job {job_id} hasn't finished, so it has no report yet.")
        self.job_id = job_id
        self.root = workspace.project.root
        self.directory = directory
        self.result = JobResult.model_validate_json(path.read_text("utf-8"))
        source = self.spec.source
        benchmark = source.benchmark if isinstance(source, BenchmarkJobSource) else None
        self.heldout = set(benchmark.heldout) if benchmark is not None else set()
        self.primary_metric = benchmark.primary_metric if benchmark is not None else "score"
        self.categories = {
            category.name or category.id: set(category.tasks)
            for category in (benchmark.categories if benchmark is not None else ())
        }
        self.threshold = _success_threshold(workspace, record.source)
        self.tasks = {item.content_hash: item for item in self.spec.tasks}
        names = {item.content_hash: item.name for item in self.spec.agents}
        names.update({item.agent.content_hash: item.name for item in self.spec.agents})
        self.agent_names = names

    def task(self, trial: TrialResult) -> str:
        task = self.tasks.get(trial.receipt.task_digest)
        return task.task_id if task is not None else trial.receipt.task_digest

    def agent(self, trial: TrialResult) -> str:
        return self.agent_names.get(trial.receipt.agent_digest, trial.receipt.agent_digest)

    def finished(self) -> list[TrialResult]:
        return [item for item in self.result.trials if item.status == "succeeded"]

    def metrics(self) -> dict[str, MetricSpec]:
        specs: dict[str, MetricSpec] = {}
        for task in self.spec.tasks:
            for verifier in task.verifiers:
                for metric in verifier.metric_specs:
                    specs.setdefault(metric.name, metric)
        return specs


def build_report(
    workspace: Workspace,
    job_id: str,
    *,
    compare: str | None = None,
    findings: bool = True,
) -> JobReport:
    """Compute a Job's report.

    Returns:
        The report, without a summary.
    """
    job = _Loaded(workspace, job_id)
    facts = _Facts()
    attempts = _by_agent(job, job.result.trials)
    performance = [
        _performance(job, agent, trials, facts, attempts.get(agent, []))
        for agent, trials in _by_agent(job, job.finished()).items()
    ]
    grid = _grid(job, facts)
    failures = _failures(job, facts, include=findings)
    changes = None
    if compare is not None:
        changes = _changes(job, _Loaded(workspace, compare), facts)
    trust = _trust(workspace, job, facts)
    return JobReport(
        job_id=job_id,
        compare_job_id=compare,
        primary_metric=job.primary_metric,
        generated_at=datetime.now(timezone.utc),
        performance=performance,
        grid=grid,
        failures=failures,
        failed_seats=[
            FailedSeat(
                trial_id=trial.receipt.trial_id,
                seat=seat.seat,
                agent=seat.agent_name,
                error=seat.error_message.strip().splitlines()[0][:300],
            )
            for trial in job.result.trials
            for seat in trial.seats
            if seat.error_message and seat.error_message.strip()
        ],
        changes=changes,
        trust=trust,
        facts=tuple(facts.items),
    )


def _rated(trial: TrialResult) -> bool:
    """Whether a Trial counts toward the success rate.

    Returns:
        ``True`` when its Task has a score and the Trial was judged or failed. A
        finished Trial with no score is not judged.
    """
    return trial.scored and not (trial.status == "succeeded" and trial.score is None)


def _by_agent(job: _Loaded, trials: Iterable[TrialResult]) -> dict[str, list[TrialResult]]:
    grouped: dict[str, list[TrialResult]] = defaultdict(list)
    for item in trials:
        grouped[job.agent(item)].append(item)
    return dict(grouped)


def _pass_k(
    job: _Loaded, label: str, attempts: Iterable[TrialResult], facts: _Facts
) -> tuple[int, FactId | None]:
    """pass^k over the attempts' Tasks.

    Returns:
        ``k``, the most attempts any Task had, and the fact; ``None`` with no
        attempt that counts toward the success rate.
    """
    tasks: dict[str, list[bool]] = defaultdict(list)
    ids: list[str] = []
    for item in attempts:
        if not _rated(item):
            continue
        tasks[job.task(item)].append(item.score is not None and item.score >= job.threshold)
        ids.append(item.receipt.trial_id)
    if not tasks:
        return 1, None
    k = max(len(outcomes) for outcomes in tasks.values())
    share = pass_hat_k(list(tasks.values()))
    assert share is not None
    reliable = sum(all(outcomes) for outcomes in tasks.values())
    noun = "Task" if len(tasks) == 1 else "Tasks"
    display = f"{percent(share)} ({reliable} of {len(tasks)} {noun})"
    return k, facts.add(f"{label}: pass^{k}", share, display, ids)


def _performance(
    job: _Loaded,
    agent: str,
    trials: list[TrialResult],
    facts: _Facts,
    attempts: Sequence[TrialResult] = (),
) -> PerformanceRow:
    ids = [item.receipt.trial_id for item in trials]
    judged = [item for item in trials if item.passed is not None]
    passed = [item.receipt.trial_id for item in judged if item.passed]
    rated = [item for item in trials if _rated(item)]
    succeeded = [
        item.receipt.trial_id
        for item in rated
        if item.score is not None and item.score >= job.threshold
    ]
    split = {
        "dev": [item for item in trials if job.task(item) not in job.heldout],
        "heldout": [item for item in trials if job.task(item) in job.heldout],
    }
    row: dict[str, Any] = {
        "agent": agent,
        "scored": any(item.scored for item in trials),
        "trials": facts.add(f"{agent}: Trials", len(trials), str(len(trials)), ids),
        "pass_rate": facts.rate(
            f"{agent}: pass rate", passed, [item.receipt.trial_id for item in judged]
        ),
        "success_rate": facts.rate(
            f"{agent}: success rate", succeeded, [item.receipt.trial_id for item in rated]
        ),
        "score": _interval(
            facts,
            f"{agent}: mean score",
            _grouped(job, trials, lambda item: item.score),
            ids,
            seed_for(job.job_id, agent, "score"),
        ),
        "splits": {
            name: facts.rate(
                f"{agent}: pass rate on {name} Tasks",
                [item.receipt.trial_id for item in members if item.passed],
                [item.receipt.trial_id for item in members if item.passed is not None],
            )
            for name, members in split.items()
            if members
        },
        "metrics": [],
        "categories": {},
    }
    row["k"], row["pass_k"] = _pass_k(job, agent, attempts, facts)
    for category, members in job.categories.items():
        _, fact = _pass_k(
            job,
            f"{agent}, {category}",
            [item for item in attempts if job.task(item) in members],
            facts,
        )
        if fact is not None:
            row["categories"][category] = fact
    for name, spec in sorted(job.metrics().items()):
        values = _grouped(job, trials, lambda item, key=name: item.metrics.get(key))
        if not values:
            continue
        contributing = [
            item.receipt.trial_id for item in trials if item.metrics.get(name) is not None
        ]
        entry: dict[str, Any] = {
            "name": name,
            "kind": spec.kind,
            "unit": spec.unit,
            "direction": spec.direction,
            "gate": bool(spec.gate),
            "applicable": facts.add(
                f"{agent}: Trials where {name} applies",
                len(contributing),
                str(len(contributing)),
                contributing,
            ),
            "mean": _interval(
                facts,
                f"{agent}: {name}",
                values,
                contributing,
                seed_for(job.job_id, agent, name),
                unit=spec.unit,
            ),
        }
        if spec.gate:
            hits = [item.receipt.trial_id for item in trials if item.gates.get(name) is True]
            entry["gate_pass_rate"] = facts.rate(f"{agent}: gate {name} passed", hits, contributing)
        row["metrics"].append(entry)
    return PerformanceRow.model_validate(row)


def _grouped(job: _Loaded, trials: Iterable[TrialResult], read: Any) -> dict[str, list[float]]:
    grouped: dict[str, list[float]] = defaultdict(list)
    for item in trials:
        value = read(item)
        if value is not None:
            grouped[job.task(item)].append(float(value))
    return dict(grouped)


def _interval(
    facts: _Facts,
    label: str,
    values: Mapping[str, list[float]],
    trials: Sequence[str],
    seed: int,
    *,
    unit: str | None = None,
) -> dict[str, str] | None:
    interval = clustered_bootstrap([(1.0, items) for items in values.values()], seed=seed)
    if interval is None:
        return None
    return {
        "estimate": facts.add(label, interval.estimate, in_unit(interval.estimate, unit), trials),
        "interval": facts.add(
            f"{label}, 95% interval",
            None,
            f"{in_unit(interval.low, unit)} to {in_unit(interval.high, unit)}",
            trials,
        ),
    }


def _grid(job: _Loaded, facts: _Facts) -> GridSection | None:
    """The grid a run of several models or Harnesses made, from its Agents' ``grid`` labels.

    Returns:
        The grid, or ``None`` when the Job's Agents aren't one.
    """
    pairs: dict[tuple[str, str], str] = {}
    for binding in job.spec.agents:
        label = binding.agent.metadata.get("grid")
        if isinstance(label, Mapping):
            pairs[(str(label.get("model")), str(label.get("harness")))] = binding.name
    if len(pairs) < 2 or len(pairs) != len(job.spec.agents):
        return None
    models = list(dict.fromkeys(model for model, _ in pairs))
    harnesses = list(dict.fromkeys(harness for _, harness in pairs))
    spec = job.metrics().get(job.primary_metric)
    measure = spec.name if spec is not None else "score"
    unit = spec.unit if spec is not None else None
    higher = spec is None or spec.direction == "higher"
    trials = _by_agent(job, [item for item in job.finished() if job.task(item) not in job.heldout])

    def read(item: TrialResult) -> float | None:
        return item.score if spec is None else item.metrics.get(measure)

    def values(agent: str) -> dict[str, list[float]]:
        return _grouped(job, trials.get(agent, []), read)

    def mean(label: str, numbers: list[float], ids: list[str], show: Any) -> str | None:
        if not numbers:
            return None
        value = sum(numbers) / len(numbers)
        return facts.add(label, value, show(value), ids)

    cells = []
    for (model, harness), agent in pairs.items():
        members = trials.get(agent, [])
        ids = [item.receipt.trial_id for item in members]
        costs = [item.receipt.cost_usd for item in members if item.receipt.cost_usd is not None]
        cells.append(
            GridCell(
                model=model,
                harness=harness,
                agent=agent,
                trials=facts.add(f"{agent}: dev Trials", len(ids), str(len(ids)), ids),
                measure=mean(
                    f"{agent}: mean {measure}",
                    [value for items in values(agent).values() for value in items],
                    ids,
                    lambda value: in_unit(value, unit),
                ),
                cost=mean(f"{agent}: cost per Trial", costs, ids, lambda value: f"${value:.4f}"),
                turns=mean(
                    f"{agent}: turns per Trial",
                    [float(item.turns) for item in members],
                    ids,
                    lambda value: f"{value:.1f}",
                ),
            )
        )

    def verdicts(lines: list[tuple[str, list[tuple[str, str]]]]) -> list[GridVerdict]:
        found = []
        for within, members in lines:
            (base_name, baseline), *others = members
            for name, candidate in others:
                comparison = paired_bootstrap(
                    values(candidate),
                    values(baseline),
                    metric=measure,
                    higher_is_better=higher,
                    seed=seed_for(job.job_id, candidate, baseline, measure),
                )
                ids = [
                    item.receipt.trial_id
                    for agent in (candidate, baseline)
                    for item in trials.get(agent, [])
                ]
                label = f"{measure}, {candidate} against {baseline}"
                found.append(
                    GridVerdict(
                        within=within,
                        candidate=name,
                        baseline=base_name,
                        verdict=comparison.verdict,
                        shared_tasks=facts.add(
                            f"Tasks both ran ({label})",
                            comparison.shared_tasks,
                            str(comparison.shared_tasks),
                            ids,
                        ),
                        delta=None
                        if comparison.delta is None
                        else facts.add(
                            f"change in {label}",
                            comparison.delta,
                            in_unit(comparison.delta, unit, signed=True),
                            ids,
                        ),
                        interval=None
                        if comparison.low is None or comparison.high is None
                        else facts.add(
                            f"change in {label}, 95% interval",
                            None,
                            " to ".join(
                                in_unit(end, unit, signed=True)
                                for end in (comparison.low, comparison.high)
                            ),
                            ids,
                        ),
                    )
                )
        return found

    row_lines = [
        (
            model,
            [
                (harness, pairs[(model, harness)])
                for harness in harnesses
                if (model, harness) in pairs
            ],
        )
        for model in models
    ]
    column_lines = [
        (
            harness,
            [(model, pairs[(model, harness)]) for model in models if (model, harness) in pairs],
        )
        for harness in harnesses
    ]
    return GridSection(
        measure=measure,
        models=models,
        harnesses=harnesses,
        cells=cells,
        rows=verdicts(row_lines),
        columns=verdicts(column_lines),
    )


def _failures(job: _Loaded, facts: _Facts, *, include: bool) -> FailuresSection | None:
    record = load_findings(job.directory)
    if record is None:
        return None
    rows = []
    for row in breakdown(record):
        rows.append(
            {
                "cause": row.cause,
                "count": facts.add(
                    f"failed Trials caused by {row.cause}",
                    row.findings,
                    f"{row.findings} of {record.failed}",
                    row.trial_ids,
                ),
                "confirmed": facts.add(
                    f"confirmed Findings for {row.cause}",
                    row.confirmed,
                    str(row.confirmed),
                    row.trial_ids,
                ),
            }
        )
    failed_ids = [item.trial_id for item in JobEvidence(job.root, job.job_id).failed()]
    return FailuresSection.model_validate(
        {
            "failed": facts.add("failed dev Trials", record.failed, str(record.failed), failed_ids),
            "inspected_at": record.inspected_at.isoformat(),
            "depth": record.depth,
            "breakdown": rows,
            "findings": [
                {
                    "finding_id": item.finding_id,
                    "trial_id": item.trial_id,
                    "task": item.task,
                    "cause": item.cause,
                    "status": item.status,
                    "critical_step": item.critical_step,
                    "summary": item.summary,
                    "evidence": list(item.evidence),
                    "forks": [test.test_id for test in item.forks],
                }
                for item in record.findings
            ]
            if include
            else [],
        }
    )


MEASURES = {"pass_rate": "pass rate", "success_rate": "success rate"}
"""What a comparison is on: never one word for the other."""


def _changes(job: _Loaded, other: _Loaded, facts: _Facts) -> ChangesSection:
    splits: dict[str, Any] = {}
    for name in ("dev", "heldout"):
        measures: dict[str, Any] = {}
        for measure, words in MEASURES.items():
            new = _outcomes(job, name, measure)
            old = _outcomes(other, name, measure)
            if not new or not old:
                continue
            trials = [
                trial for grouped in (new, old) for _, ids in grouped.values() for trial in ids
            ]
            comparison = paired_bootstrap(
                {key: values for key, (values, _) in new.items()},
                {key: values for key, (values, _) in old.items()},
                metric=measure,
                seed=seed_for(job.job_id, other.job_id, name, measure),
            )
            entry: dict[str, Any] = {
                "verdict": comparison.verdict,
                "shared_tasks": facts.add(
                    f"Tasks both Jobs ran ({name}, {words})",
                    comparison.shared_tasks,
                    str(comparison.shared_tasks),
                    trials,
                ),
                "new": _rate_of(facts, f"{words} of {job.job_id} ({name})", new),
                "old": _rate_of(facts, f"{words} of {other.job_id} ({name})", old),
            }
            if comparison.delta is not None:
                entry["delta"] = facts.add(
                    f"change in {words} ({name})",
                    comparison.delta,
                    percent(comparison.delta, signed=True),
                    trials,
                )
            if comparison.low is not None and comparison.high is not None:
                entry["interval"] = facts.add(
                    f"change in {words} ({name}), 95% interval",
                    None,
                    " to ".join(
                        percent(end, signed=True) for end in (comparison.low, comparison.high)
                    ),
                    trials,
                )
            measures[measure] = entry
        primary = job.metrics().get(job.primary_metric)
        if primary is not None:
            change = _metric_change(job, other, primary, name, facts)
            if change is not None:
                measures[primary.name] = change
        if measures:
            splits[name] = measures
    return ChangesSection.model_validate(
        {
            "new": job.job_id,
            "old": other.job_id,
            "new_agents": sorted({job.agent(item) for item in job.result.trials}),
            "old_agents": sorted({other.agent(item) for item in other.result.trials}),
            "splits": splits,
        }
    )


def _metric_change(
    job: _Loaded, other: _Loaded, spec: MetricSpec, split: str, facts: _Facts
) -> dict[str, Any] | None:
    """The paired change in the metric a Benchmark ranks on, in its unit and direction.

    Returns:
        The change, or ``None`` when either Job has no value on the split.
    """
    new = _values(job, split, spec.name)
    old = _values(other, split, spec.name)
    if not new or not old:
        return None
    trials = [trial for grouped in (new, old) for _, ids in grouped.values() for trial in ids]
    comparison = paired_bootstrap(
        {key: values for key, (values, _) in new.items()},
        {key: values for key, (values, _) in old.items()},
        metric=spec.name,
        higher_is_better=spec.direction == "higher",
        seed=seed_for(job.job_id, other.job_id, split, spec.name),
    )
    label = f"{spec.name} ({split})"
    entry: dict[str, Any] = {
        "verdict": comparison.verdict,
        "shared_tasks": facts.add(
            f"Tasks both Jobs ran ({split}, {spec.name})",
            comparison.shared_tasks,
            str(comparison.shared_tasks),
            trials,
        ),
        "new": _mean_of(facts, f"mean {label} of {job.job_id}", new, spec.unit),
        "old": _mean_of(facts, f"mean {label} of {other.job_id}", old, spec.unit),
        "unit": spec.unit,
        "direction": spec.direction,
    }
    if comparison.delta is not None:
        entry["delta"] = facts.add(
            f"change in {label}",
            comparison.delta,
            in_unit(comparison.delta, spec.unit, signed=True),
            trials,
        )
    if comparison.low is not None and comparison.high is not None:
        entry["interval"] = facts.add(
            f"change in {label}, 95% interval",
            None,
            " to ".join(
                in_unit(end, spec.unit, signed=True) for end in (comparison.low, comparison.high)
            ),
            trials,
        )
    return entry


def _values(job: _Loaded, split: str, name: str) -> dict[str, tuple[list[float], list[str]]]:
    """Each Task's values of one metric on a split, from the Trials it applied to.

    Returns:
        Values and Trial ids, by Task.
    """
    grouped: dict[str, tuple[list[float], list[str]]] = {}
    for item in job.finished():
        task = job.task(item)
        value = item.metrics.get(name)
        if value is None or (task in job.heldout) != (split == "heldout"):
            continue
        values, ids = grouped.setdefault(task, ([], []))
        values.append(float(value))
        ids.append(item.receipt.trial_id)
    return grouped


def _mean_of(
    facts: _Facts,
    label: str,
    grouped: Mapping[str, tuple[list[float], list[str]]],
    unit: str | None,
) -> str:
    values = [value for items, _ in grouped.values() for value in items]
    ids = [trial for _, trials in grouped.values() for trial in trials]
    mean = sum(values) / len(values)
    return facts.add(label, mean, in_unit(mean, unit), ids)


def _outcomes(job: _Loaded, split: str, measure: str) -> dict[str, tuple[list[float], list[str]]]:
    """Each Task's outcomes on a split: passed, for judged Trials, or reached the threshold.

    Returns:
        Outcome values and Trial ids, by Task.
    """
    grouped: dict[str, tuple[list[float], list[str]]] = {}
    for item in job.finished():
        task = job.task(item)
        if (task in job.heldout) != (split == "heldout"):
            continue
        if measure == "pass_rate":
            if item.passed is None:
                continue
            value = float(item.passed)
        else:
            if not _rated(item):
                continue
            value = float(item.score is not None and item.score >= job.threshold)
        values, ids = grouped.setdefault(task, ([], []))
        values.append(value)
        ids.append(item.receipt.trial_id)
    return grouped


def _rate_of(
    facts: _Facts, label: str, grouped: Mapping[str, tuple[list[float], list[str]]]
) -> str:
    values = [value for items, _ in grouped.values() for value in items]
    ids = [trial for _, trials in grouped.values() for trial in trials]
    hits = sum(1 for value in values if value)
    rate = hits / len(values)
    return facts.add(label, rate, f"{percent(rate)} ({hits} of {len(values)})", ids)


def _trust(workspace: Workspace, job: _Loaded, facts: _Facts) -> TrustSection:
    labelled: dict[str, dict[str, list[str]]] = {label: defaultdict(list) for label in LABELS}
    for item in job.result.trials:
        for label in LABELS:
            value = str(getattr(item.trust, label)) if item.trust is not None else "unknown"
            labelled[label][value].append(item.receipt.trial_id)
    verified_ids = [item.receipt.trial_id for item in job.result.trials if verified(item.trust)]
    against: dict[str, list[str]] = defaultdict(list)
    for item in job.result.trials:
        for reason in why_not_verified(item.trust):
            against[reason].append(item.receipt.trial_id)
    flagged = [item.receipt.trial_id for item in job.result.trials if item.integrity]
    codes = Counter(finding.code for item in job.result.trials for finding in item.integrity)
    tasks = sorted({task.task_id for task in job.spec.tasks})
    checks = saved_checks(workspace, tasks)
    checked = [name for name, check in checks.items() if check is not None]
    clean = [name for name in checked if not checks[name].problems]  # type: ignore[union-attr]
    judges = {
        verifier.name: verifier
        for task in job.spec.tasks
        for verifier in task.verifiers
        if isinstance(verifier, JudgeVerifier)
    }
    return TrustSection.model_validate(
        {
            "judges": {
                name: _calibration_text(judge_calibration(workspace, judge))
                for name, judge in sorted(judges.items())
            },
            "verified": facts.add(
                "Verified Trials", len(verified_ids), str(len(verified_ids)), verified_ids
            ),
            "not_verified": {
                reason: facts.add(f"Trials not verified: {reason}", len(ids), str(len(ids)), ids)
                for reason, ids in sorted(against.items(), key=lambda item: -len(item[1]))
            },
            "labels": {
                label: {
                    value: facts.add(
                        f"Trials with {label.replace('_', ' ')} {value}",
                        len(ids),
                        str(len(ids)),
                        ids,
                    )
                    for value, ids in sorted(values.items())
                }
                for label, values in labelled.items()
                if values
            },
            "integrity": {
                "flagged": facts.add(
                    "Trials with an integrity finding", len(flagged), str(len(flagged)), flagged
                ),
                "codes": dict(sorted(codes.items())),
            },
            "validation": {
                "tasks": len(tasks),
                "checked": facts.add(
                    "Tasks with a saved check", len(checked), f"{len(checked)} of {len(tasks)}", []
                ),
                "clean": facts.add(
                    "checked Tasks with no problems",
                    len(clean),
                    f"{len(clean)} of {len(checked)}",
                    [],
                ),
                "problems": {
                    name: list(checks[name].problems)  # type: ignore[union-attr]
                    for name in checked
                    if name not in clean
                },
            },
        }
    )


def _calibration_text(calibration: Calibration) -> str:
    """A judge's calibration in one line.

    Returns:
        Such as ``uncalibrated: agreed on 3 of 5 person-graded Trials; needs 80% of 20``.
    """
    bar = calibration.bar
    agreed = (
        f"agreed on {calibration.agreed} of {calibration.trials} person-graded Trials"
        if calibration.trials
        else "no person has graded its Trials"
    )
    needs = "" if calibration.calibrated else f"; needs {bar.agreement:.0%} of {bar.trials}"
    return f"{calibration.status}: {agreed}{needs}"


def validate_summary(text: str, facts: Sequence[Fact]) -> list[str]:
    """Why a summary is rejected: it names an unknown fact, or writes a number itself.

    Returns:
        One line per problem; empty when the summary is accepted.

    Examples:
        >>> facts = [Fact(fact_id="N1", label="pass rate", value=0.5, display="50% (1 of 2)")]
        >>> validate_summary("Half passed: {N1}.", facts)
        []
        >>> validate_summary("It passed 3 times; see {N9}.", facts)
        ['it refers to N9, which is not a computed fact', "it writes a number itself: '3'"]
    """
    known = {item.fact_id for item in facts}
    problems = [
        f"it refers to {name}, which is not a computed fact"
        for name in dict.fromkeys(_PLACEHOLDER.findall(text))
        if name not in known
    ]
    rest = _PLACEHOLDER.sub("", text)
    numbers = re.findall(r"[0-9][0-9.,%]*", rest)
    if numbers:
        problems.append(
            "it writes a number itself: " + ", ".join(repr(item) for item in dict.fromkeys(numbers))
        )
    return problems


def render_summary(text: str, facts: Sequence[Fact]) -> str:
    """A validated summary with each fact id replaced by its value.

    Returns:
        The summary as a person reads it.
    """
    values = {item.fact_id: item.display for item in facts}
    return _PLACEHOLDER.sub(lambda match: values[match.group(1)], text)


def write_summary(
    report: JobReport,
    environ: Mapping[str, str],
    *,
    model: str = SUMMARY_MODEL,
    attempts: int = 2,
) -> JobReport:
    """Ask a model for a summary that refers only to facts, and keep it if it validates.

    Returns:
        The report with a summary, or with the reasons the last one was rejected.
    """
    base = (environ.get("PLURAL_GATEWAY_URL") or "").rstrip("/")
    key = environ.get("PLURAL_API_KEY") or ""
    if not base or not key:
        return report.model_copy(
            update={"summary_problems": ("no model gateway is configured, so no summary",)}
        )
    facts = report.facts
    outline = report.model_dump(mode="json", exclude={"facts", "summary", "summary_problems"})
    messages: list[dict[str, str]] = [
        {
            "role": "system",
            "content": (
                "You summarize an AI agent evaluation report for an engineer, in three to five "
                "sentences: how the agent performs, why it fails, what changed, and how far "
                "the numbers can be trusted. Never write a number or a digit yourself. Every "
                "number must be a fact id in braces, such as {N3}, which is replaced by the "
                "computed value. Use only the fact ids listed, and name what each one measures "
                "next to it, as in 'held-out pass rate rose to {N12} from {N13}'. Cite the "
                "few facts that matter most, never a list of them."
            ),
        },
        {
            "role": "user",
            "content": "Facts:\n"
            + "\n".join(f"{item.fact_id}: {item.label}" for item in facts)
            + "\n\nReport outline (values are fact ids):\n"
            + json.dumps(outline, indent=1)[:12000],
        },
    ]
    problems: list[str] = []
    for _ in range(max(1, attempts)):
        text = _complete(base, key, model, messages)
        problems = validate_summary(text, facts)
        if not problems:
            return report.model_copy(
                update={"summary": render_summary(text, facts), "summary_problems": ()}
            )
        messages += [
            {"role": "assistant", "content": text},
            {
                "role": "user",
                "content": "Rejected: " + "; ".join(problems) + ". Write it again.",
            },
        ]
    return report.model_copy(update={"summary": None, "summary_problems": tuple(problems)})


def _complete(base: str, key: str, model: str, messages: list[dict[str, str]]) -> str:
    request = urllib.request.Request(
        f"{base}/chat/completions",
        data=json.dumps({"model": model, "messages": messages}).encode(),
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {key}"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=120) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")[:300]
        raise ProjectError(f"The gateway refused the summary request: {detail}") from None
    choices = payload.get("choices") or [{}]
    return str((choices[0].get("message") or {}).get("content") or "").strip()


def render_markdown(report: JobReport) -> str:
    """The report as ``report.md``.

    Returns:
        Markdown, with every number from a fact and a table of the facts at the end.
    """
    values = {item.fact_id: item.display for item in report.facts}
    data = report.model_dump(mode="json")

    def v(fact_id: str | None) -> str:
        return values.get(fact_id or "", "n/a")

    lines = [f"# Job {report.job_id}", ""]
    if report.summary:
        lines += ["## Summary", "", report.summary, ""]
    elif report.summary_problems:
        lines += ["## Summary", "", "No summary: " + "; ".join(report.summary_problems) + ".", ""]
    lines += ["## How the Agent performs", ""]
    if report.primary_metric != "score":
        ranked = next(
            (
                metric
                for row in data["performance"]
                for metric in row["metrics"]
                if metric["name"] == report.primary_metric
            ),
            None,
        )
        better = "" if ranked is None else f", {ranked['direction']} is better"
        unit = "" if ranked is None or not ranked["unit"] else f", in {ranked['unit']}"
        lines += [f"Ranked on {report.primary_metric}{unit}{better}.", ""]
    for row in data["performance"]:
        score = row["score"] or {}
        lines += [
            f"### {row['agent']}",
            "",
            f"- Trials: {v(row['trials'])}",
            f"- Pass rate: {v(row['pass_rate'])}",
            *(
                [
                    f"- Success rate: {v(row['success_rate'])}",
                    f"- Mean score: {v(score.get('estimate'))} (95% {v(score.get('interval'))})",
                ]
                if row["scored"]
                else []
            ),
            *[f"- Pass rate on {name} Tasks: {v(fact)}" for name, fact in row["splits"].items()],
            *([f"- pass^{row['k']}: {v(row['pass_k'])}"] if row["pass_k"] else []),
            *(
                [f"- pass^{row['k']} by category:"]
                + [f"  - {name}: {v(fact)}" for name, fact in row["categories"].items()]
                if row["categories"]
                else []
            ),
            "",
            "| Metric | Kind | Better | Applies | Mean | 95% interval | Gate passed |",
            "| --- | --- | --- | --- | --- | --- | --- |",
        ]
        for metric in row["metrics"]:
            mean = metric["mean"] or {}
            lines.append(
                f"| {metric['name']} | {metric['kind']} | {metric['direction']} | "
                f"{v(metric['applicable'])} | "
                f"{v(mean.get('estimate'))} | {v(mean.get('interval'))} | "
                f"{v(metric.get('gate_pass_rate')) if metric['gate'] else ''} |"
            )
        lines.append("")
    grid = data["grid"]
    if grid is not None:
        lines += _grid_lines(grid, v)
    lines += ["## Why it fails", ""]
    if data["failed_seats"]:
        lines += [
            "Seats whose Harness failed, each its Agent's failure:",
            "",
            *[
                f"- Trial {item['trial_id']}, seat {item['seat']} ({item['agent']}): "
                f"{_escape(item['error'])}"
                for item in data["failed_seats"]
            ],
            "",
        ]
    failures = data["failures"]
    if failures is None:
        lines += ["Not inspected yet. Next: `plural job inspect " + report.job_id + "`.", ""]
    else:
        lines += [
            f"Failed dev Trials: {v(failures['failed'])} (inspected at {failures['depth']} depth).",
            "",
            "| Cause | Failed Trials | Confirmed |",
            "| --- | --- | --- |",
            *[
                f"| {row['cause']} | {v(row['count'])} | {v(row['confirmed'])} |"
                for row in failures["breakdown"]
            ],
            "",
        ]
        for item in failures["findings"]:
            lines += [
                f"- **{item['finding_id']}** {item['cause']}, {item['status']} (Trial "
                f"{item['trial_id']}, Task {item['task']}, "
                + (
                    "no critical step"
                    if item["critical_step"] is None
                    else f"step {item['critical_step']}"
                )
                + "): "
                f"{_escape(item['summary'])}",
            ]
        if failures["findings"]:
            lines.append("")
    lines += ["## What changed", ""]
    changes = data["changes"]
    if changes is None:
        lines += ["No comparison. Add `--compare OTHER_JOB`.", ""]
    else:
        lines += [
            f"Job {changes['new']} ({', '.join(changes['new_agents'])}) against "
            f"{changes['old']} ({', '.join(changes['old_agents'])}):",
            "",
        ]
        for name, measures in changes["splits"].items():
            for measure, entry in measures.items():
                lines.append(
                    f"- {name} Tasks, {MEASURES.get(measure, measure)}"
                    + (
                        ""
                        if measure in MEASURES
                        else f" ({entry['direction']} is better"
                        + (f", in {entry['unit']}" if entry["unit"] else "")
                        + ")"
                    )
                    + ": "
                    f"**{entry['verdict'].replace('_', ' ')}**, "
                    f"{v(entry['new'])} against {v(entry['old'])}, "
                    f"change {v(entry.get('delta'))} (95% {v(entry.get('interval'))}), "
                    f"over {v(entry['shared_tasks'])} shared Tasks"
                )
        if not changes["splits"]:
            lines.append("- The two Jobs share no Tasks.")
        lines.append("")
    trust = data["trust"]
    lines += [
        "## Why the numbers can be trusted",
        "",
        *(
            [f"- Verified: {v(trust['verified'])} Trials"]
            if trust.get("verified") is not None
            else []
        ),
        *[
            f"- Not verified, {_escape(reason)}: {v(fact)} Trials"
            for reason, fact in trust.get("not_verified", {}).items()
        ],
        f"- Integrity: {v(trust['integrity']['flagged'])} Trials flagged"
        + (
            " (" + ", ".join(trust["integrity"]["codes"]) + ")"
            if trust["integrity"]["codes"]
            else ""
        ),
        f"- Task checks: {v(trust['validation']['checked'])} checked, "
        f"{v(trust['validation']['clean'])} clean",
        *[
            f"  - {name}: {_escape('; '.join(problems))}"
            for name, problems in trust["validation"]["problems"].items()
        ],
        *[f"- Judge {name}: {_escape(text)}" for name, text in trust["judges"].items()],
        "",
        "## Facts",
        "",
        "Every number above, and the Trials it was computed from.",
        "",
        "| Id | Fact | Value | Trials |",
        "| --- | --- | --- | --- |",
        *[
            f"| {item.fact_id} | {item.label} | {item.display} | {_trials(item.trial_ids)} |"
            for item in report.facts
        ],
        "",
    ]
    return "\n".join(lines)


def _grid_lines(grid: Mapping[str, Any], v: Any) -> list[str]:
    """The grid as a table of cells, then each row's and column's paired verdicts.

    Returns:
        Markdown lines.
    """
    cells = {(cell["model"], cell["harness"]): cell for cell in grid["cells"]}
    lines = [
        "## The grid",
        "",
        f"Each cell: mean {grid['measure']}, cost per Trial, and turns per Trial on dev Tasks.",
        "",
        "| Model | " + " | ".join(grid["harnesses"]) + " |",
        "| --- |" + " --- |" * len(grid["harnesses"]),
    ]
    for model in grid["models"]:
        row = []
        for harness in grid["harnesses"]:
            cell = cells.get((model, harness))
            row.append(
                ""
                if cell is None
                else f"{v(cell['measure'])} · {v(cell['cost'])} · {v(cell['turns'])} turns"
            )
        lines.append(f"| {model} | " + " | ".join(row) + " |")
    lines.append("")
    for heading, entries in (("By model", grid["rows"]), ("By Harness", grid["columns"])):
        if not entries:
            continue
        lines += [f"{heading}, paired by Task:", ""]
        lines += [
            f"- {entry['within']}: {entry['candidate']} against {entry['baseline']}: "
            f"**{entry['verdict'].replace('_', ' ')}**, change {v(entry.get('delta'))} "
            f"(95% {v(entry.get('interval'))}), over {v(entry['shared_tasks'])} shared Tasks"
            for entry in entries
        ]
        lines.append("")
    return lines


def save_report(directory: Path, report: JobReport) -> Path:
    """Write ``report.md`` and ``report.json`` beside a Job's result.

    Returns:
        The Markdown file.
    """
    (directory / REPORT_DATA).write_text(report.model_dump_json(indent=2) + "\n", "utf-8")
    path = directory / REPORT_FILE
    path.write_text(render_markdown(report), "utf-8")
    return path


def _number(value: float) -> str:
    """A measured value as the report prints it.

    Returns:
        Thousands with separators, smaller values to three significant figures.

    Examples:
        >>> _number(3991.5), _number(0.66666), _number(1.0)
        ('3,992', '0.667', '1')
    """
    if abs(value) >= 1000:
        return f"{value:,.0f}"
    return f"{value:.3g}"


def _trials(ids: Sequence[str]) -> str:
    if len(ids) <= 4:
        return ", ".join(ids)
    return ", ".join(ids[:3]) + f" and {len(ids) - 3} more (report.json lists all)"


def _escape(text: str) -> str:
    return text.replace("|", "\\|").replace("<", "&lt;").replace(">", "&gt;")


__all__ = [
    "REPORT_DATA",
    "REPORT_FILE",
    "SUMMARY_MODEL",
    "CauseCount",
    "MeasureChange",
    "ChangesSection",
    "Fact",
    "FailedSeat",
    "FailuresSection",
    "FindingRow",
    "IntegritySection",
    "FactInterval",
    "JobReport",
    "MetricRow",
    "PerformanceRow",
    "TrustSection",
    "ValidationSection",
    "build_report",
    "percent",
    "render_markdown",
    "render_summary",
    "save_report",
    "validate_summary",
    "write_summary",
]
