"""Score a TrialExecution, record its result, and aggregate results across Trials."""

from __future__ import annotations

import asyncio
import contextlib
import math
import shutil
import time
from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any, Literal, cast

from plural.benchmarks.results import AttemptEvidence, aggregate_configuration
from plural.benchmarks.rules import BenchmarkScoring
from plural.common import ErrorCode
from plural.execution.apps import HostReport
from plural.execution.engine.collect import (
    _answer,
    _episode_outcome,
    _episode_records,
    _redact_bytes,
)
from plural.execution.engine.errors import _classify
from plural.execution.engine.plan import _Attempt, _Player
from plural.execution.integrity import audit_external
from plural.execution.metering import GatewayUsage, reported_usage, usage_findings
from plural.execution.seats import (
    seat_results,
    seat_scores,
)
from plural.execution.trial_metrics import (
    seat_metrics,
    task_metric_specs,
    trial_metrics,
)
from plural.harness.builtins import BUILTIN_HARNESS_NAMES
from plural.harness.runner import HarnessExecutionError
from plural.integrity.detectors import TrialEvidence, detect
from plural.jobs import (
    AgentAggregate,
    BenchmarkJobSource,
    IntegrityFinding,
    JobMode,
    JobSpec,
    SeatAggregate,
    SeatResult,
    TrialResult,
    VerifierResult,
)
from plural.metrics import (
    BUILTIN_METRICS,
    MetricAggregate,
    MetricSpec,
    aggregate_metric,
    judge,
    metric_failures,
)
from plural.rewards import (
    LEDGER_FILE,
    parse_ledger,
    reward_failures,
)
from plural.sandbox import (
    DownloadedFile,
)
from plural.sandbox.models import NetworkMode
from plural.sandbox.network import provider_key_names
from plural.sim import environment_cost
from plural.tasks import TaskDefinition
from plural.trust import (
    AWAITING,
    FALLBACK_PLACEMENT,
    ConformanceStatus,
    TrustFacts,
    TrustLabels,
    trust_labels,
)
from plural.verifiers import score_of, scored_values

if TYPE_CHECKING:
    from plural.execution.engine.trial import TrialRunner


def _integrity(
    player: _Player, artifacts: Sequence[DownloadedFile], *, gateway_calls: int | None = None
) -> tuple[IntegrityFinding, ...]:
    """An External Agent's trace set beside what the App host observed; empty otherwise."""
    run = player.run
    if run is None or run.started_at is None or run.finished_at is None:
        return ()
    return audit_external(
        artifacts,
        actions=run.actions,
        started_at=run.started_at,
        finished_at=run.finished_at,
        gateway_calls=gateway_calls,
    )


def _trust(
    self: TrialRunner, provider: str, attempt: _Attempt, metered: GatewayUsage | None
) -> TrustLabels | None:
    """The Trial's labels from what the engine observed.

    None when no episode started: before a sandbox, or before the App host. An
    External Agent with no Apps has no App host, so its episode starts without one.
    An External Agent calls models itself, so the gateway has its calls only
    when it logged some on the Trial's key.
    """
    handle, requirements = attempt.sandbox, attempt.sandbox_requirements
    if handle is None or requirements is None:
        return None
    if attempt.app_isolation is None and self._hosted:
        return None
    status, failures = attempt.conformance
    binding = self.agent
    agent = binding.agent
    own: Literal["key", "account"] | None = None
    if binding.auth == "oauth":
        own = "account"
    elif binding.auth == "api_key" or (
        binding.auth == "environment"
        and agent.endpoint is None
        and binding.external is None
        and not self._job_environ.get("PLURAL_API_KEY")
    ):
        own = "key"
    gateway_log = self._gateway_key is not None
    if agent.external is not None:
        gateway_log = gateway_log and metered is not None and metered.calls > 0
    return trust_labels(
        TrustFacts(
            provider=provider,
            app_isolation=attempt.app_isolation,
            network=requirements.network.value,
            image_identity=handle.image_identity,
            image_pinned=handle.image_pinned,
            snapshot=handle.metadata.get("snapshot"),
            conformance=cast(ConformanceStatus, status),
            conformance_failures=failures,
            host_report_signed=attempt.host_signed,
            gateway_log=gateway_log,
            own_endpoint=agent.endpoint is not None,
            external=agent.external is not None,
            custom_harness=agent.harness_package is not None
            and agent.harness_package.definition.name not in BUILTIN_HARNESS_NAMES,
            docker_missing=provider == "local"
            and self.task.environment.runtime.placement.get(FALLBACK_PLACEMENT) == "docker",
            own_credentials=own,
            model_vendor=self.spec.model.catalog_model_id.partition("/")[0] or None,
            denied_hosts=(
                self.task.environment.runtime.denied_hosts
                if requirements.network is NetworkMode.OPEN
                else ()
            ),
            egress_enforced=attempt.egress_enforced,
            open_network_conformance=cast(ConformanceStatus, attempt.open_network_conformance),
            provider_key_exposed=any(
                provider_key_names(
                    player.env,
                    plural_keys=(self._gateway_key or "", self.environ.get("PLURAL_API_KEY", "")),
                )
                for player in attempt.players
            ),
        ),
        record=(AWAITING,) if self._gateway_key is not None and not gateway_log else (),
    )


def _metered_cost(
    cost_usd: float | None, totals: dict[str, Any], metered: GatewayUsage | None
) -> float | None:
    """The gateway's cost for the execution, and its calls as turns where the Harness gave none.

    Returns:
        The cost the gateway metered when it served any call; otherwise ``cost_usd``.
    """
    if metered is None or not metered.calls:
        return cost_usd
    if not totals["turns"]:
        totals["turns"] = metered.calls
    return metered.cost_usd if metered.cost_usd is not None else cost_usd


def _episode_totals(
    artifacts: Sequence[DownloadedFile], *, failed: bool, training: bool = False
) -> dict[str, Any]:
    """How the episode ended, its per-step reward total, and its turns, for the TrialResult.

    Returns:
        ``stop_reason``, ``step_reward_total`` (``None`` outside a training Job),
        ``reward_failures``, and ``turns``.
    """
    outcome = _episode_outcome(artifacts)
    ledger = next((item for item in artifacts if item.path == LEDGER_FILE), None)
    records = parse_ledger(ledger.data) if ledger is not None else []
    return {
        "stop_reason": outcome.stop_reason or ("error" if failed else ""),
        "step_reward_total": math.fsum(
            record.value * record.weight for record in records if record.source == "step"
        )
        if training
        else None,
        "reward_failures": reward_failures(_episode_records(artifacts)),
        "turns": max(outcome.turns, 0),
    }


def _fork_fields(self: TrialRunner, players: Sequence[_Player]) -> dict[str, Any]:
    """The Trial's ``tools_offered`` and, from a checkpoint, its ``fork`` record."""
    if not players:
        return {}
    seat = self.spec.fork.seat if self.spec.fork is not None else None
    player = next((item for item in players if item.seat == seat), players[0])
    resume, record = self._history(player)
    if self.resume_from is not None:
        history = resume.history if resume is not None else "none"
        return {
            "tools_offered": self._tools_offered(player),
            "resumed": self.resume_from.record.model_copy(update={"history": history}),
        }
    fields: dict[str, Any] = {"tools_offered": self._tools_offered(player), "fork": record}
    if record is not None and record.volume is not None:
        # A fork starts from the Volume version its checkpoint held.
        fields["volume_in"] = record.volume
    return fields


async def _metered(self: TrialRunner, execution_id: int) -> GatewayUsage | None:
    """What the gateway metered on this execution's own key, or None if it had none."""
    if self.gateway_usage is None or self._gateway_key is None:
        return None
    try:
        return await asyncio.to_thread(self.gateway_usage, self.spec.trial_id, execution_id)
    except Exception:  # noqa: BLE001 - unmetered usage is missing, not a failed Trial
        return None


def _canary(self: TrialRunner) -> str | None:
    source = self.job_spec.source
    benchmark = getattr(source, "benchmark", None)
    return getattr(benchmark, "canary", None)


def _carried_turns(self: TrialRunner, turns: int) -> int:
    """This execution's turns, plus the interrupted one's before its checkpoint."""
    return turns + (self.resume_from.record.carried_turns if self.resume_from else 0)


def _carried_cost(self: TrialRunner, cost_usd: float | None) -> float | None:
    """This execution's cost, plus what the interrupted one spent before its checkpoint."""
    carried = self.resume_from.record.carried_cost_usd if self.resume_from else None
    if carried is None:
        return cost_usd
    return carried + (cost_usd or 0.0)


def _gates(
    self: TrialRunner, metrics: Mapping[str, float | None], *, awaiting: bool
) -> dict[str, Any]:
    """The Trial's gates, from the metrics its Verifiers mark ``gate: true``.

    Returns:
        ``gates`` and ``passed`` as ``TrialResult`` fields; no verdict while a
        Verifier awaits review.
    """
    if awaiting:
        return {}
    verdict = judge(task_metric_specs(self.task).values(), metrics)
    return {"gates": verdict.gates, "passed": verdict.passed}


def _seat_results(
    self: TrialRunner,
    players: Sequence[_Player],
    scores: Mapping[str, float | None],
    report: HostReport,
    artifacts: Sequence[DownloadedFile],
) -> tuple[SeatResult, ...]:
    ledger_file = next((item for item in artifacts if item.path == LEDGER_FILE), None)
    return seat_results(
        self.seat_names,
        agents={
            str(item.seat): (
                item.binding.agent_id,
                item.binding.name,
                item.binding.content_hash,
            )
            for item in players
        },
        scores=scores,
        steps=report.steps,
        ledger=(parse_ledger(ledger_file.data) if ledger_file is not None else [])
        if self.job_spec.mode is JobMode.TRAIN
        else None,
        traces={
            str(item.seat): item.execution.trace_id if item.execution is not None else None
            for item in players
        },
        costs={str(item.seat): item.cost_usd for item in players},
        errors={str(item.seat): item.error for item in players if item.error},
        metrics=seat_metrics(self.task, artifacts, turns=len(report.steps), lines=report.metrics),
        specs=task_metric_specs(self.task).values(),
    )


def _aggregate(
    task: TaskDefinition,
    results: Sequence[VerifierResult],
) -> tuple[float | None, dict[str, float]]:
    """The Trial's score: the mean of every applicable pass/fail and scale check.

    Returns:
        The score, ``None`` while a review is pending or when no such check
        applied, and each Verifier's own score.
    """
    verifiers = {verifier.content_hash: verifier for verifier in task.verifiers}
    final = [item for item in results if item.verifier_digest in verifiers]
    if any(item.status == "awaiting_review" for item in final):
        return None, {}
    graded = [item for item in final if item.status == "succeeded"]
    if not graded:
        return None, {}
    shares = [
        share
        for item in graded
        for share in scored_values(verifiers[item.verifier_digest].checks, item.checks)
    ]
    scores = {
        f"verifier.{item.verifier_name}": item.score for item in graded if item.score is not None
    }
    return score_of(shares), scores


def _agent_aggregates(
    spec: JobSpec,
    results: Sequence[TrialResult],
) -> tuple[AgentAggregate, ...]:
    source = spec.source
    release = source.benchmark if isinstance(source, BenchmarkJobSource) else None
    scoring = release.scoring if release is not None else BenchmarkScoring()
    categories = release.categories if release is not None else ()
    tasks = [task.task_id for task in spec.tasks]
    scored = any(task.scored for task in spec.tasks)
    rows: list[AgentAggregate] = []
    for agent in spec.agents:
        selected = [
            item
            for item in results
            if any(seat.agent_digest == agent.content_hash for seat in item.seats)
            or (not item.seats and item.receipt.agent_digest == agent.content_hash)
        ]
        costs = [item.receipt.cost_usd for item in selected if item.receipt.cost_usd is not None]
        latencies = [
            item.receipt.timings["total_seconds"]
            for item in selected
            if "total_seconds" in item.receipt.timings
        ]
        # At a Task with seats an Agent is scored by each seat it played.
        played: list[tuple[TrialResult, float | None]] = []
        for item in selected:
            mine = [seat.score for seat in item.seats if seat.agent_digest == agent.content_hash]
            played.extend((item, score) for score in (mine if item.seats else [item.score]))
        combined = aggregate_configuration(
            tasks,
            [
                AttemptEvidence(
                    task=item.receipt.task_pin.name,
                    attempt=item.receipt.attempt,
                    status=item.status,
                    score=score,
                    error_code=item.error_code.value if item.error_code else None,
                    stop_reason=item.stop_reason or None,
                    cost_usd=item.receipt.cost_usd,
                    latency_seconds=item.receipt.timings.get("total_seconds"),
                    trial_id=item.receipt.trial_id,
                )
                for item, score in played
            ],
            scoring=scoring,
            categories=categories,
            required_attempts=spec.attempts,
            declared=release is not None,
        )
        metrics = _metric_aggregates(spec, selected, agent.content_hash)
        primary_metric = release.primary_metric if release is not None else "score"
        verdicts = [
            passed
            for item in selected
            for passed in _verdicts(item, agent.content_hash)
            if passed is not None
        ]
        primary = (
            (combined.score if scored else None)
            if primary_metric == "score"
            else metrics[primary_metric].mean
            if primary_metric in metrics
            else None
        )
        rows.append(
            AgentAggregate(
                agent_name=agent.name,
                agent_digest=agent.content_hash,
                model_id=agent.model,
                count=len(selected),
                successes=sum(item.status == "succeeded" for item in selected),
                mean_score=combined.score if scored else None,
                scored=scored,
                coverage=combined.coverage if scored else 0,
                total_cost=sum(costs) if costs else None,
                mean_latency_seconds=sum(latencies) / len(latencies) if latencies else None,
                metrics=metrics,
                primary_metric=primary_metric,
                primary=primary,
                pass_rate=sum(verdicts) / len(verdicts) if verdicts else None,
                seats=_seat_aggregates(selected, agent.content_hash),
                opponent=agent.name in spec.opponents,
            )
        )
    return tuple(rows)


def _verdicts(trial: TrialResult, digest: str) -> list[bool | None]:
    """Whether the Agent ``digest`` passed: once per seat it played, by the seat's own
    gates where one applied to it, else by the Trial's; once for a Trial without seats."""
    if not trial.seats:
        return [trial.passed] if trial.receipt.agent_digest == digest else []
    return [
        trial.passed if seat.passed is None else seat.passed
        for seat in trial.seats
        if seat.agent_digest == digest
    ]


def _seat_aggregates(trials: Sequence[TrialResult], digest: str) -> dict[str, SeatAggregate]:
    """One Agent's results from each seat it played, in seat order.

    Returns:
        Each seat's count, mean score, metric means, pass rate, and per-seat gate pass
        rates; empty without seats.
    """
    scores: dict[str, list[float]] = {}
    counts: dict[str, int] = {}
    values: dict[str, dict[str, list[float]]] = {}
    judged: dict[str, list[bool]] = {}
    gates: dict[str, dict[str, list[bool]]] = {}
    for trial in trials:
        for seat in trial.seats:
            if seat.agent_digest != digest:
                continue
            counts[seat.seat] = counts.get(seat.seat, 0) + 1
            if seat.score is not None:
                scores.setdefault(seat.seat, []).append(seat.score)
            for name, value in seat.metrics.items():
                if value is not None:
                    values.setdefault(seat.seat, {}).setdefault(name, []).append(value)
            verdict = trial.passed if seat.passed is None else seat.passed
            if verdict is not None:
                judged.setdefault(seat.seat, []).append(verdict)
            for name, passed in seat.gates.items():
                gates.setdefault(seat.seat, {}).setdefault(name, []).append(passed)
    return {
        seat: SeatAggregate(
            count=counts[seat],
            mean_score=math.fsum(scores[seat]) / len(scores[seat]) if scores.get(seat) else None,
            metrics={
                name: math.fsum(items) / len(items)
                for name, items in sorted(values.get(seat, {}).items())
            },
            pass_rate=sum(judged[seat]) / len(judged[seat]) if judged.get(seat) else None,
            gates={
                name: sum(items) / len(items) for name, items in sorted(gates.get(seat, {}).items())
            },
        )
        for seat in sorted(counts, key=lambda name: int(name.rpartition("_")[2] or 0))
    }


def _metric_aggregates(
    spec: JobSpec, trials: Sequence[TrialResult], digest: str | None = None
) -> dict[str, MetricAggregate]:
    """Each metric across one Agent's Trials, grouped by Task for pass^k and pass@k.

    A Trial without a value, because the metric did not apply or the Trial
    failed before its checks, counts toward the total and not toward ``n``.
    At a Task several Agents share, each seat the Agent ``digest`` played
    counts once, with that seat's own value of a metric a Verifier declares.

    Returns:
        Each metric's aggregate, the built-ins first.
    """
    specs: dict[str, MetricSpec] = dict(BUILTIN_METRICS)
    for task in spec.tasks:
        for name, item in task_metric_specs(task).items():
            specs.setdefault(name, item)
    rows: dict[str, MetricAggregate] = {}
    for name, item in specs.items():
        by_task: dict[str, list[float | None]] = {}
        for trial in trials:
            mine = [seat for seat in trial.seats if seat.agent_digest == digest]
            found = trial.metrics.get(name)
            by_task.setdefault(trial.receipt.task_pin.name, []).extend(
                [seat.metrics.get(name, found) for seat in mine] if mine else [found]
            )
        if any(value is not None for values in by_task.values() for value in values):
            rows[name] = aggregate_metric(item, by_task)
    return rows


async def _scored(self: TrialRunner, attempt: _Attempt) -> TrialResult:
    task, players, provider = attempt.task, attempt.players, attempt.provider
    execution_id, verifier_results, host_report = (
        attempt.execution_id,
        attempt.verifier_results,
        attempt.host_report,
    )
    awaiting = any(item.status == "awaiting_review" for item in verifier_results)
    score, scores = _aggregate(task, verifier_results)
    attempt.artifacts = self._with_ledger(
        attempt.artifacts,
        apps=attempt.app_report,
        score=None if awaiting else score,
        hindsight=not awaiting,
    )
    artifacts = attempt.artifacts
    for player in players:
        why = host_report.forfeited.get(str(player.seat)) if player.seat else None
        # A seat that held its turn too long stopped playing: its Agent's failure.
        if isinstance(why, dict) and why.get("reason") == "turn_timeout" and not player.error:
            player.error = f"Forfeited: it {why.get('detail') or 'held its turn too long'}"
    if self.seat_names:
        attempt.seats_out = self._seat_results(
            players,
            {} if awaiting else seat_scores(task, self.seat_names, verifier_results),
            host_report,
            artifacts,
        )
    metered = await self._metered(execution_id)
    integrity = (
        *self.identity_findings,
        *_integrity(
            players[0],
            artifacts,
            gateway_calls=metered.calls if metered is not None else None,
        ),
        *usage_findings(reported_usage(artifacts), metered),
        *detect(
            TrialEvidence(
                task=task,
                artifacts=artifacts,
                logs=attempt.stdout + attempt.stderr,
                verifier_results=verifier_results,
                answer=_answer(artifacts),
                canary=self._canary(),
            )
        ),
    )
    status: Literal["succeeded", "failed", "awaiting_review"] = (
        "awaiting_review" if awaiting else "succeeded"
    )
    lost = [item for item in players if item.error] if self.seat_names else []
    failure: dict[str, Any] = {}
    if lost:
        # A seat whose Harness failed is its Agent's failure, and the Trial's.
        status = "failed"
        failure = {
            "error_code": ErrorCode.HARNESS_FAILED,
            "error_message": "; ".join(
                f"Seat {item.seat} ({item.binding.name}) failed: {item.error}" for item in lost
            )[:1000],
        }
        failed_seats = {str(item.seat) for item in lost}
        attempt.seats_out = tuple(
            seat.model_copy(
                update={"score": None, "passed": None if seat.passed is None else False}
            )
            if seat.seat in failed_seats
            else seat
            for seat in attempt.seats_out
        )
    totals = _episode_totals(artifacts, failed=False, training=self.job_spec.mode is JobMode.TRAIN)
    attempt.cost_usd = _metered_cost(attempt.cost_usd, totals, metered)
    totals["turns"] = self._carried_turns(totals["turns"])
    if host_report.clock.get("horizon_reached"):
        totals["stop_reason"] = "horizon_reached"
    elif host_report.stalled:
        totals["stop_reason"] = "seat_forfeited"
    attempt.cost_usd = self._carried_cost(attempt.cost_usd)
    receipt = self._receipt(
        execution_id=execution_id,
        retry=attempt.retry,
        started=attempt.started,
        artifacts=artifacts,
        trace_id=attempt.trace_id,
        tito=attempt.tito,
        timings={"total_seconds": time.monotonic() - attempt.clock},
        phases=attempt.phases,
        cost_usd=attempt.cost_usd,
    )
    metrics = trial_metrics(
        task,
        verifier_results,
        artifacts,
        cost_usd=attempt.cost_usd,
        latency_seconds=receipt.timings.get("total_seconds"),
        turns=totals["turns"],
        stop_reason=totals["stop_reason"],
        succeeded=not lost,
        total_tokens=metered.total_tokens if metered and metered.calls else None,
    )
    gates = self._gates(metrics, awaiting=awaiting)
    if lost and any(spec.gate for spec in task_metric_specs(task).values()):
        gates["passed"] = False
    return TrialResult(
        status=status,
        receipt=receipt,
        score=None if awaiting or lost else score,
        scored=task.scored,
        scores={} if awaiting or lost else scores,
        verifier_results=verifier_results,
        trace_id=attempt.trace_id,
        credentials=attempt.credential_uses,
        app_isolation=attempt.app_isolation,
        seats=attempt.seats_out,
        seat_isolation=attempt.seat_isolation,
        seed=attempt.seed,
        integrity=integrity,
        trust=_trust(self, provider.sandbox_provider, attempt, metered),
        model_identity=self.model_identity,
        metrics=metrics,
        metric_failures=metric_failures(host_report.metric_failures),
        environment_cost_usd=environment_cost(host_report.personas),
        **gates,
        **self._fork_fields(players),
        **totals,
        **failure,
    )


async def _failed(self: TrialRunner, attempt: _Attempt, exc: BaseException) -> TrialResult:
    players, provider, secrets, host_report = (
        attempt.players,
        attempt.provider,
        attempt.secrets,
        attempt.host_report,
    )
    if isinstance(exc, HarnessExecutionError):
        attempt.stdout = _redact_bytes(exc.stdout, secrets)
        attempt.stderr = _redact_bytes(exc.stderr, secrets)
    code = _classify(exc)
    if code is not ErrorCode.AUTHENTICATION and self.store.cancel_requested(self.spec.job_id):
        # Killed by the cancel, so its failure is the cancel's, not its own.
        code = ErrorCode.CANCELLED
    if host_report.steps and not any(item.path == LEDGER_FILE for item in attempt.artifacts):
        # The episode ran, so its step rewards stand even when a check failed.
        with contextlib.suppress(Exception):
            attempt.artifacts = self._with_ledger(
                attempt.artifacts, apps=attempt.app_report, score=None
            )
    artifacts = attempt.artifacts
    metered = await self._metered(attempt.execution_id)
    totals = _episode_totals(
        artifacts,
        failed=code is not ErrorCode.CANCELLED,
        training=self.job_spec.mode is JobMode.TRAIN,
    )
    cost_usd = _metered_cost(attempt.cost_usd, totals, metered)
    receipt = self._receipt(
        execution_id=attempt.execution_id,
        retry=attempt.retry,
        started=attempt.started,
        artifacts=artifacts,
        trace_id=attempt.trace_id,
        tito=attempt.tito,
        timings={"total_seconds": time.monotonic() - attempt.clock},
        phases=attempt.phases,
        cost_usd=cost_usd,
    )
    totals["turns"] = self._carried_turns(totals["turns"])
    cost_usd = self._carried_cost(cost_usd)
    if self.harness_killed and code is ErrorCode.TIMEOUT:
        totals["stop_reason"] = "harness_timeout"
    return TrialResult(
        status="cancelled" if code is ErrorCode.CANCELLED else "failed",
        receipt=receipt,
        scored=self.task.scored,
        verifier_results=attempt.verifier_results,
        trace_id=attempt.trace_id,
        credentials=attempt.credential_uses,
        app_isolation=attempt.app_isolation,
        seats=self._seat_results(players, {}, host_report, artifacts)
        if self.seat_names and host_report.steps
        else (),
        seat_isolation=attempt.seat_isolation,
        seed=attempt.seed,
        trust=_trust(self, provider.sandbox_provider, attempt, metered),
        model_identity=self.model_identity,
        metrics=trial_metrics(
            self.task,
            (),
            artifacts,
            cost_usd=cost_usd,
            latency_seconds=receipt.timings.get("total_seconds"),
            turns=totals["turns"],
            stop_reason=totals["stop_reason"],
            succeeded=False,
            checked=False,
            total_tokens=metered.total_tokens if metered and metered.calls else None,
        ),
        metric_failures=metric_failures(host_report.metric_failures),
        environment_cost_usd=environment_cost(host_report.personas),
        passed=False if any(spec.gate for spec in task_metric_specs(self.task).values()) else None,
        **self._fork_fields(players),
        **totals,
        error_code=None if code is ErrorCode.CANCELLED else code,
        error_message=_redact_bytes(str(exc).encode(), secrets).decode(errors="replace")[:1000],
    )


async def _record(
    self: TrialRunner, attempt: _Attempt, result: TrialResult, heartbeat: asyncio.Task[None]
) -> None:
    execution_id, secrets = attempt.execution_id, attempt.secrets
    self.store.write_trial_execution(
        self.spec,
        execution_id,
        result,
        stdout=attempt.stdout,
        stderr=attempt.stderr,
        artifacts=attempt.artifacts,
        verifier_stdout=_redact_bytes(attempt.verifier_stdout, secrets),
        verifier_stderr=_redact_bytes(attempt.verifier_stderr, secrets),
    )
    if self._scratch is not None:
        shutil.rmtree(self._scratch, ignore_errors=True)
        self._scratch = None
    self._workspace_report = {}
    for stream, payload in (("stdout", attempt.stdout), ("stderr", attempt.stderr)):
        if payload:
            self.store.emit(
                self.spec.job_id,
                "log",
                result.status,
                trial_id=self.spec.trial_id,
                execution_id=execution_id,
                data={
                    "stream": stream,
                    "chunk": payload.decode(errors="replace")[:20_000],
                },
                secret_values=secrets.values(),
            )
    event_type = (
        "awaiting_review"
        if result.status == "awaiting_review"
        else "cancelled"
        if result.status == "cancelled"
        else "succeeded"
        if result.status == "succeeded"
        else "failed"
    )
    self.store.emit(
        self.spec.job_id,
        event_type,
        result.status,
        trial_id=self.spec.trial_id,
        execution_id=execution_id,
        message=result.error_message or "",
        data={"score": result.score, "scores": result.scores},
        secret_values=secrets.values(),
    )
    heartbeat.cancel()
    await asyncio.gather(heartbeat, return_exceptions=True)
