"""Run a Job: preflight, schedule its Trials, retry them, and report progress."""

from __future__ import annotations

import asyncio
import contextlib
import math
import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

from plural.auth import check_gateway_key
from plural.catalog import ModelCatalog
from plural.common import ErrorCode, content_hash
from plural.credentials import CredentialError, CredentialValue
from plural.credentials import resolve as resolve_credentials
from plural.execution.apps import describe_missing, missing_app_secrets
from plural.execution.engine import policy, verify
from plural.execution.engine.errors import ExecutionFailure
from plural.execution.engine.plan import GatewayKeys, GatewayUsageReader, ResumePoint, _package_for
from plural.execution.engine.policy import _check_external, _refuse_shared_files
from plural.execution.engine.score import _agent_aggregates
from plural.execution.engine.trial import TrialRunner
from plural.execution.episode_server import EpisodeServer, EpisodeServerOptions
from plural.execution.inputs import ResourceResolver
from plural.execution.policy import ProjectPolicy, verifier_score_sandbox
from plural.execution.scheduler import drain
from plural.execution.store import JobStore
from plural.jobs import (
    AgentAggregate,
    JobResult,
    JobSpec,
    TrialReceipt,
    TrialResult,
    TrialSpec,
)
from plural.local_models import LocalModelIdentity
from plural.sandbox import (
    ProviderRegistry,
    SandboxProvider,
    default_registry,
)
from plural.verifiers import HumanVerifier


@dataclass(frozen=True)
class JobProgress:
    """A Job's standing so far, read from its store while Trials still run.

    The aggregates use the same Benchmark scoring as the final result, over the
    Trials that have finished, so ``coverage`` shows how much of it they cover.
    """

    planned: int
    finished: int
    running: int
    succeeded: int
    failed: int
    trials: tuple[TrialResult, ...]
    aggregates: tuple[AgentAggregate, ...]


def job_progress(store: JobStore, job_id: str) -> JobProgress:
    """Summarize a local Job from its per-Trial results and events.

    Returns:
        Counts and partial aggregates for the Trials recorded so far.
    """
    spec = store.load_spec(job_id)
    planned: int | None = None
    order: dict[str, int] = {}
    started: set[str] = set()
    for event in store.events(job_id):
        if event.type == "planned" and planned is None:
            planned = int(event.data.get("trial_count") or 0)
        if event.trial_id is None:
            continue
        order.setdefault(event.trial_id, event.sequence)
        if event.type == "provisioning":
            started.add(event.trial_id)
    trials = tuple(
        sorted(
            store.trial_results(job_id),
            key=lambda item: order.get(item.receipt.trial_id, math.inf),
        )
    )
    finished = {item.receipt.trial_id for item in trials}
    return JobProgress(
        planned=planned if planned is not None else spec.plan().trial_count,
        finished=len(trials),
        running=len(started - finished),
        succeeded=sum(item.status == "succeeded" for item in trials),
        failed=sum(item.status == "failed" for item in trials),
        trials=trials,
        aggregates=_agent_aggregates(spec, trials),
    )


class JobRunner:
    """Bounded async Job scheduler across Environment-owned runtimes."""

    _model_identity = policy._model_identity
    _agent_credentials = policy._agent_credentials
    _check_gateway_key = policy._check_gateway_key
    submit_review = verify.submit_review
    _review_hindsight = verify._review_hindsight

    def __init__(
        self,
        spec: JobSpec,
        *,
        provider: SandboxProvider | None = None,
        providers: Mapping[str, SandboxProvider] | None = None,
        registry: ProviderRegistry = default_registry,
        store: JobStore | None = None,
        environ: Mapping[str, str] | None = None,
        resource_resolvers: Mapping[str, ResourceResolver] | None = None,
        progress: Callable[[TrialSpec, TrialResult], None] | None = None,
        project_policy: ProjectPolicy | None = None,
        catalog: ModelCatalog | None = None,
        credentials: Mapping[str, Mapping[str, CredentialValue | str]] | None = None,
        episode_server: EpisodeServerOptions | None = None,
        gateway_keys: GatewayKeys | None = None,
        gateway_usage: GatewayUsageReader | None = None,
        model_identities: Mapping[str, LocalModelIdentity] | None = None,
        key_check: Callable[[str, str], None] | None = check_gateway_key,
        budget_usd: float | None = None,
        stream_records: bool = False,
    ) -> None:
        self.spec = spec
        self.stream_records = stream_records
        """Mirror each running execution's records into its Trial's ``live/`` folder,
        for a tracker that streams them (:class:`plural.execution.report.HostedTracker`)."""
        self.key_check = key_check
        self.budget_usd = budget_usd
        """At most what the Job's Agents may spend on models. Each Trial gets an
        even share as its cost limit, and no Trial starts once it is spent."""
        self._spent = 0.0
        self._budget_trials = 0
        self.model_identities = dict(model_identities or {})
        self.credentials = dict(credentials or {})
        self.gateway_keys = gateway_keys
        self.gateway_usage = gateway_usage
        self.episode_server_options = episode_server
        self._episode_server: EpisodeServer | None = None
        self.catalog = catalog or ModelCatalog()
        self.plan = spec.plan(self.catalog)
        self._provider_override = provider
        self._providers = dict(providers or {})
        self.registry = registry
        self.store = store or JobStore()
        self.environ = os.environ if environ is None else environ
        self.resource_resolvers = resource_resolvers or {}
        self.progress = progress
        allow_local = any(task.environment.runtime.allow_unsafe_local for task in spec.tasks)
        self.project_policy = project_policy or ProjectPolicy.permissive(
            allow_unsafe_local=allow_local
        )
        self._trials: set[TrialRunner] = set()
        self.stopped: str | None = None
        """Why the Job stopped early, when a Trial's failure means every Trial would fail."""

    def _provider_for(self, name: str) -> SandboxProvider:
        if self._provider_override is not None:
            return self._provider_override
        if name in self._providers:
            return self._providers[name]
        return self.registry.get(name)

    async def cancel(self) -> None:
        """Request cancellation and stop active sandboxes."""
        self.store.request_cancel(self.plan.job_id)
        await asyncio.gather(*(trial.cancel() for trial in tuple(self._trials)))

    async def preflight(self) -> None:
        """Validate every Environment/Harness/Verifier runtime before launching.

        Raises:
            ExecutionFailure: When any Environment's Apps are missing secrets.
        """
        for task in self.spec.tasks:
            source = task.environment.source
            if source is not None and source.kind == "local":
                _refuse_shared_files(task, Path(source.uri).expanduser().resolve())
        missing: dict[str, list[str]] = {}
        for task in self.spec.tasks:
            for app, names in missing_app_secrets(task.environment, self.environ).items():
                missing.setdefault(app, [])
                missing[app].extend(name for name in names if name not in missing[app])
        if missing:
            raise ExecutionFailure(ErrorCode.AUTHENTICATION, describe_missing(missing))
        await self._check_gateway_key()
        for agent in self.spec.agents:
            if agent.external is not None:
                _check_external(agent, self.environ)
        for task in self.spec.tasks:
            for agent in self.spec.agents:
                try:
                    resolve_credentials(
                        task.environment,
                        agent.agent,
                        self.credentials.get(agent.name, {}),
                        self.environ,
                    )
                except CredentialError as exc:
                    raise ExecutionFailure(ErrorCode.AUTHENTICATION, str(exc)) from None
        checked: set[tuple[str, str, str]] = set()
        for task in self.spec.tasks:
            for agent in self.spec.agents:
                package = _package_for(agent, task)
                key = (
                    task.environment.content_hash,
                    agent.content_hash,
                    package.content_hash,
                )
                if key in checked:
                    continue
                checked.add(key)
                trial = next(
                    item
                    for item in self.plan.trials
                    if item.task_digest == task.content_hash and agent.agent_id in item.agent_ids
                )
                runtime = TrialRunner(
                    trial,
                    job_spec=self.spec,
                    provider_for=self._provider_for,
                    store=self.store,
                    environ=self.environ,
                    resource_resolvers=self.resource_resolvers,
                    project_policy=self.project_policy,
                )
                await runtime._preflight_harness(
                    self._provider_for(task.environment.runtime.provider),
                    package,
                )
            for verifier in task.verifiers:
                if isinstance(verifier, HumanVerifier) or not verifier.grades:
                    continue
                provider_name, requirements = verifier_score_sandbox(
                    task.environment, verifier.runtime
                )
                provider = self._provider_for(provider_name)
                await provider.preflight(requirements)

    async def run(
        self,
        *,
        resume: bool = False,
        resume_from: Mapping[str, ResumePoint] | None = None,
    ) -> JobResult:
        """Execute all ready Trials with global and per-runtime bounds.

        With ``resume_from``, only those Trials run, each continuing from its
        run checkpoint as a new execution; every other Trial keeps its result.
        """
        live = self.spec.live
        if live is not None:
            raise ExecutionFailure(
                ErrorCode.CONFIGURATION,
                "This Job runs a live Benchmark, whose Trials run in segments for as long as "
                "the run lasts. Start it hosted with `plural run --benchmark NAME`; live runs "
                "never run as an ordinary Job.",
            )
        resume_from = dict(resume_from or {})
        self._budget_trials = len(resume_from) or self.plan.trial_count
        self.store.initialize(self.spec, self.plan)
        if resume:
            self.store.clear_cancel(self.plan.job_id)
        if not (self.store.job_path(self.plan.job_id) / "events.jsonl").exists():
            self.store.emit(
                self.plan.job_id,
                "planned",
                "planned",
                data={"trial_count": self.plan.trial_count, "mode": self.spec.mode.value},
            )
        await self.preflight()
        global_limit = asyncio.Semaphore(self.spec.concurrency)
        runtime_limits = {
            content_hash(task.environment.runtime): asyncio.Semaphore(
                self.spec.per_runtime_concurrency
            )
            for task in self.spec.tasks
        }
        results: dict[str, TrialResult] = {}

        async def execute(trial_spec: TrialSpec) -> None:
            if resume_from and trial_spec.trial_id not in resume_from:
                kept = self._kept_result(trial_spec)
                if kept is not None:
                    results[trial_spec.trial_id] = kept
                    return
            existing = self.store.successful_result(trial_spec)
            if existing is not None:
                results[trial_spec.trial_id] = existing
                return
            task = next(
                item for item in self.spec.tasks if item.content_hash == trial_spec.task_digest
            )
            self.store.emit(
                self.plan.job_id,
                "queued",
                "queued",
                trial_id=trial_spec.trial_id,
                data={"runtime": task.environment.runtime.provider},
            )
            async with global_limit, runtime_limits[content_hash(task.environment.runtime)]:
                if self.store.cancel_requested(self.plan.job_id) or (
                    self.budget_usd is not None and self._spent >= self.budget_usd
                ):
                    result = self._cancelled_result(trial_spec)
                else:
                    trial = TrialRunner(
                        trial_spec,
                        job_spec=self.spec,
                        provider_for=self._provider_for,
                        store=self.store,
                        environ=self.environ,
                        resource_resolvers=self.resource_resolvers,
                        project_policy=self.project_policy,
                        credentials=self._agent_credentials(trial_spec),
                        episode_server=self._episode_server,
                        gateway_keys=self.gateway_keys,
                        gateway_usage=self.gateway_usage,
                        model_identity=self._model_identity(trial_spec),
                        resume_from=resume_from.get(trial_spec.trial_id),
                        budget_usd=self._trial_budget(),
                        stream_records=self.stream_records,
                    )
                    self._trials.add(trial)
                    try:
                        result = await self._run_with_retries(trial)
                    finally:
                        self._trials.discard(trial)
                    self._spent += result.receipt.cost_usd or 0.0
                results[trial_spec.trial_id] = result
                if self.progress:
                    self.progress(trial_spec, result)
            if result.error_code is ErrorCode.AUTHENTICATION and self.stopped is None:
                # A rejected key fails every Trial alike, and each retry from the same
                # address counts toward the gateway's lockout, so stop them all now.
                self.stopped = (
                    f"Stopped the Job: Trial {trial_spec.trial_id} failed to authenticate, "
                    "so the others were cancelled rather than fail the same way. "
                    f"{(result.error_message or '').strip()[:500]}"
                ).strip()
                self.store.emit(
                    self.plan.job_id,
                    "cancelled",
                    "cancelled",
                    message=self.stopped,
                    data={"reason": "authentication", "trial_id": trial_spec.trial_id},
                )
                await self.cancel()

        async with contextlib.AsyncExitStack() as stack:
            if any(agent.external is not None for agent in self.spec.agents):
                self._episode_server = await stack.enter_async_context(
                    EpisodeServer(self.episode_server_options)
                )
            await drain(self.spec.concurrency, self.plan.trials, execute)
        self._episode_server = None
        ordered = tuple(results[item.trial_id] for item in self.plan.trials)
        status: Literal["succeeded", "failed", "cancelled", "awaiting_review"]
        if any(item.status == "awaiting_review" for item in ordered):
            status = "awaiting_review"
        elif any(item.status == "failed" for item in ordered):
            status = "failed"
        elif any(item.status == "cancelled" for item in ordered):
            status = "cancelled"
        else:
            status = "succeeded"
        result = JobResult(
            job_id=self.plan.job_id,
            plan_hash=content_hash(self.plan),
            status=status,
            trials=ordered,
            benchmark=self.plan.lock.benchmark,
            aggregates=_agent_aggregates(self.spec, ordered),
            stopped=self.stopped,
        )
        self.store.write_job_result(result)
        self.store.emit(
            self.plan.job_id,
            "completed",
            status,
            data={
                "succeeded": sum(item.status == "succeeded" for item in ordered),
                "failed": sum(item.status == "failed" for item in ordered),
                "awaiting_review": sum(item.status == "awaiting_review" for item in ordered),
            },
        )
        return result

    def _trial_budget(self) -> float | None:
        """One Trial's share of the Job's budget, and never more than is left of it.

        Returns:
            The cap in dollars, or ``None`` without a budget.
        """
        if self.budget_usd is None:
            return None
        budget = float(self.budget_usd)
        share = budget / max(1, self._budget_trials or self.plan.trial_count)
        return max(0.0, min(share, budget - self._spent))

    def _kept_result(self, trial: TrialSpec) -> TrialResult | None:
        """The result a Trial already has, whatever its status, for a Job that resumes others.

        Returns:
            The Trial's latest result, or ``None`` when it has none.
        """
        path = self.store.trial_path(trial) / "result.json"
        if not path.is_file():
            return None
        return TrialResult.model_validate_json(path.read_text(encoding="utf-8"))

    async def _run_with_retries(self, trial: TrialRunner) -> TrialResult:
        result: TrialResult | None = None
        for retry in range(self.spec.retry.max_retries + 1):
            execution_id = self.store.next_execution_id(trial.spec)
            result = await trial.run(retry, execution_id)
            if (
                result.status != "failed"
                or result.error_code not in self.spec.retry.retryable_codes
                # A Harness that timed out mid-episode keeps its outcome rather than a re-roll.
                or (result.error_code is ErrorCode.TIMEOUT and trial.episode_recorded)
            ):
                return result
            if retry < self.spec.retry.max_retries:
                delay = min(
                    self.spec.retry.max_backoff_seconds,
                    self.spec.retry.initial_backoff_seconds * self.spec.retry.multiplier**retry,
                )
                self.store.emit(
                    self.plan.job_id,
                    "retrying",
                    "queued",
                    trial_id=trial.spec.trial_id,
                    execution_id=execution_id,
                    data={"retry": retry + 1, "delay_seconds": delay},
                )
                await asyncio.sleep(delay)
        if result is None:
            raise RuntimeError("Trial did not execute")
        return result

    def _cancelled_result(self, trial: TrialSpec) -> TrialResult:
        task = next(item for item in self.spec.tasks if item.content_hash == trial.task_digest)
        agent = next(item for item in self.spec.agents if item.agent_id == trial.agent_id)
        now = datetime.now(timezone.utc)
        result = TrialResult(
            status="cancelled",
            scored=task.scored,
            receipt=TrialReceipt(
                trial_id=trial.trial_id,
                job_id=trial.job_id,
                execution_id=self.store.next_execution_id(trial),
                attempt=trial.attempt,
                task_digest=trial.task_digest,
                task_pin=trial.task_pin,
                benchmark=trial.benchmark,
                model=trial.model,
                environment_digest=task.environment.content_hash,
                verifier_digests=trial.verifier_digests,
                agent_digest=agent.content_hash,
                harness_digest=trial.harness.digest if trial.harness else "",
                harness_grant=trial.harness_grant,
                mode=self.spec.mode,
                runtime_provider=task.environment.runtime.provider,
                placement=task.environment.runtime.placement,
                started_at=now,
                completed_at=now,
            ),
        )
        self.store.write_trial_execution(
            trial,
            result.receipt.execution_id,
            result,
        )
        self.store.emit(
            self.plan.job_id,
            "cancelled",
            "cancelled",
            trial_id=trial.trial_id,
            execution_id=result.receipt.execution_id,
        )
        return result
