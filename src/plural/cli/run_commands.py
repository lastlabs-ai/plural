"""``plural run`` and the Job, Trial, and review commands that follow it.

Every Job runs from this machine, in the Runtime each Environment declares;
the selected scope never moves a run. Local records live in ``.plural/jobs``.
``--record`` also records a run in the hosted project as it happens, and
``plural job record`` records a finished one. Show commands look locally first
and label the result.
"""

from __future__ import annotations

import asyncio
import os
import re
import sys
import uuid
from collections.abc import Awaitable, Iterable, Mapping, Sequence
from contextlib import AbstractContextManager, nullcontext
from pathlib import Path
from typing import Any, Literal, TypeVar

import typer
from pydantic import ValidationError

from plural.agents import AgentBinding
from plural.apps.mcp import use_credential_source
from plural.auth import Session
from plural.cli.common import (
    JSON_OPTION,
    REF_HELP,
    counted,
    emit,
    handled,
    project_client,
    relative,
    removed,
    removed_command,
    rows,
    session,
    signed_in,
    workspace,
)
from plural.cli.credential_commands import account_credential_source, stored_credentials
from plural.cli.credits import CreditWatch
from plural.cli.runtime_commands import _project_client
from plural.config import is_local_url
from plural.errors import PluralError
from plural.execution.bootstrap import RUNTIME_VERSION_VARIABLE
from plural.execution.episode_server import EpisodeServerOptions
from plural.heldout import peeks
from plural.hosted import Client
from plural.jobs import (
    AgentAggregate,
    BenchmarkJobSource,
    JobResult,
    JobSpec,
    TrialResult,
    TrialSpec,
)
from plural.local_models import (
    LocalModelError,
    LocalModelIdentity,
    Status,
    review_local_models,
)
from plural.metrics import in_unit
from plural.project import ProjectError, Workspace
from plural.project.calibration import grade_judge, judge_calibration
from plural.project.layout import (
    AGENT,
    BENCHMARK,
    HARNESS,
    TASK,
    Project,
    ResourceRef,
    split_version,
)
from plural.project.live import live_benchmark
from plural.project.runs import (
    DEFAULT_HARNESS,
    ClientJob,
    CredentialSource,
    RunPlan,
    RunRequest,
    Tracking,
    find_local_trial,
    finished_local_job,
    local_job,
    local_job_spec,
    local_jobs,
    local_trial,
    plan_run,
    planned_record,
    push_local_job,
    push_pinned,
    push_run_inputs,
    rerun_local_job,
    rerun_local_trial,
    run_local,
    run_roots,
    submit_client_job,
    without_docker,
)
from plural.project.sync import REBUILT_NOTE, PullStep, PushStep, dropped_versions, pull_missing
from plural.project.versions import holds_version, version_workspace, versioned
from plural.sandbox import DaytonaProvider, default_registry
from plural.sandbox.catalog import runtime_provider
from plural.sandbox.hosted_daytona import HostedDaytonaAdapter
from plural.trust import verification_counts, verification_text
from plural.verifiers import JudgeVerifier

job_app = typer.Typer(help="List, inspect, rerun, and export Jobs.", no_args_is_help=True)
trial_app = typer.Typer(
    help="Inspect, rerun, checkpoint, fork, review, and export Trials.", no_args_is_help=True
)
review_app = typer.Typer(help="List and submit human reviews.", no_args_is_help=True)

HOSTED_RUNS = (
    "Plural runs every Job from your machine; it does not run Jobs on its servers. Add "
    "--record to record the Job in your hosted project as it runs, and set an "
    "Environment's runtime to a cloud provider such as daytona to run its Trials in "
    "remote sandboxes."
)


def _not_here(kind: str, item_id: str) -> str:
    return (
        f"{kind} {item_id} did not run from this checkout, so it cannot be rerun here. "
        "Rerun it from the checkout that ran it, or start a new Job with "
        "`plural run ... --record`; NAME@REF pins the exact pushed revisions."
    )


TRACK_OPTION = typer.Option(False, "--track", hidden=True)


@handled
def run(
    tasks: list[str] | None = typer.Option(None, "--task", "-t", help=f"Task to run: {REF_HELP}."),
    benchmark: str | None = typer.Option(
        None,
        "--benchmark",
        "-b",
        help=f"Benchmark to run: {REF_HELP}.",
    ),
    models: list[str] | None = typer.Option(
        None,
        "--model",
        "-m",
        help="Catalog model id. Repeat it, or --harness, to run one Agent per pair (a grid).",
    ),
    harnesses: list[str] | None = typer.Option(
        None,
        "--harness",
        help=f"Harness for --model. Default: {DEFAULT_HARNESS} (Plural's built-in tool loop).",
    ),
    agents: list[str] | None = typer.Option(
        None, "--agent", "-a", help=f"Saved Agent to run: {REF_HELP}."
    ),
    hosted: bool = typer.Option(False, "--hosted", hidden=True),
    record: bool | None = typer.Option(
        None,
        "--record/--no-record",
        help=(
            "Run here, and record the Job in the hosted project as it runs, so Plural can "
            "verify its Trials. Inputs the hosted project lacks are pushed first. On by "
            "default in a bound project you're signed in to; --no-record keeps the run on "
            "this machine."
        ),
    ),
    track: bool = TRACK_OPTION,
    evaluation_track: str | None = typer.Option(
        None,
        "--evaluation-track",
        help=(
            "Run a Benchmark under one of its evaluation tracks, by id, so the results "
            "can be published. Implies --record, and uses the track's attempts."
        ),
    ),
    attempts: int | None = typer.Option(
        None, "--attempts", min=1, help="Advanced: Trials per Task (default 1)."
    ),
    heldout: bool = typer.Option(
        False,
        "--heldout",
        help="Run only the Benchmark's held-out Tasks. Each such run is a peek, and is counted.",
    ),
    concurrency: str = typer.Option(
        "auto",
        "--concurrency",
        "-n",
        help=(
            "Trials to run at once: a number, or auto to size it from this machine, "
            "the runtime, and where the model runs."
        ),
    ),
    plural_version: str | None = typer.Option(
        None,
        "--plural-version",
        help=(
            "Plural to install in Docker and remote sandboxes: a version, or latest. "
            "Default: this CLI's own code."
        ),
    ),
    dry_run: bool = typer.Option(
        False, "--dry-run", help="Advanced: validate and show the plan without running."
    ),
    follow: bool = typer.Option(False, "--follow", hidden=True),
    listen: str = typer.Option(
        "127.0.0.1:0",
        "--listen",
        help="For an external Agent: HOST:PORT where this run serves its episodes.",
    ),
    public_url: str | None = typer.Option(
        None,
        "--public-url",
        help="For an external Agent: the https base URL it reaches this run at, when that "
        "differs from --listen, such as behind a proxy.",
    ),
    tls_cert: Path | None = typer.Option(
        None, "--tls-cert", help="For an external Agent: the certificate to serve https with."
    ),
    tls_key: Path | None = typer.Option(
        None, "--tls-key", help="For an external Agent: the key of --tls-cert."
    ),
    yes: bool = typer.Option(
        False,
        "--yes",
        "-y",
        help="Use an endpoint Agent's model without asking, even one you have not accepted.",
    ),
    budget_usd: float | None = typer.Option(
        None,
        "--budget-usd",
        min=0,
        help=(
            "At most what the Agents may spend on models. Each Trial gets an even share as "
            "its cost limit, and no Trial starts once it is spent."
        ),
    ),
    detach: bool = typer.Option(
        False,
        "--detach",
        help=(
            "Run the Job in a Daytona sandbox the hosted project starts, instead of on this "
            "machine, and return. Only a Plural key is needed. Its Environments must use the "
            "local Runtime, which runs inside the sandbox. It records the Job in the hosted "
            "project as it runs. Follow it with plural job show."
        ),
    ),
    runtime: str | None = typer.Option(
        None,
        "--runtime",
        help="With --detach: the project's Daytona Runtime to start the sandbox for, on "
        "Plural's account or its own stored credentials. Needed when it has several.",
    ),
    credentials: list[str] | None = typer.Option(
        None,
        "--credential",
        help=(
            "For a live Benchmark: AGENT:NAME=HOSTED_NAME binds a roster Agent's credential "
            "to one saved with `plural secret set HOSTED_NAME --for agent`. Repeat it; names "
            "only, never a value."
        ),
    ),
    run_id: str | None = typer.Option(None, "--run-id", hidden=True),
    recorded_as: str | None = typer.Option(None, "--recorded-as", hidden=True),
    live_run: str | None = typer.Option(None, "--live-run", hidden=True),
    as_json: bool = JSON_OPTION,
) -> None:
    """Run one Task or Benchmark with a model or a saved Agent. Every run is a new Job.

    The Job runs from this machine. Its Trials execute in the Runtime each
    Environment declares: local, docker, or a cloud sandbox such as daytona.
    In a bound project you're signed in to, it is recorded there; --no-record keeps it
    local.

    NAME@REF runs that exact pushed revision even after your files have
    moved on. It is restored under .plural/versions without touching them.

    For an Agent with its own endpoint, the run first asks the server what
    model it is running and shows it with a fingerprint. Accept it once and
    later runs of the same model go ahead; if the fingerprint changes, you
    are asked again.
    """
    if hosted or follow:
        raise ProjectError(HOSTED_RUNS)
    if runtime and not detach:
        raise ProjectError("--runtime picks where a detached run's sandbox starts; add --detach.")
    agent = _one(agents, "--agent")
    if tasks and len(tasks) > 1:
        raise ProjectError(
            "Pass --task once. To run several Tasks in one Job, list them in a Benchmark "
            "and pass --benchmark."
        )
    task = tasks[0] if tasks else None
    try:
        episode_server = EpisodeServerOptions(
            listen=listen, public_url=public_url, tls_cert=tls_cert, tls_key=tls_key
        )
    except ValidationError as exc:
        raise ProjectError(exc.errors()[0]["msg"].removeprefix("Value error, ")) from None
    space = workspace()
    current = session()
    asked = _recording(record, track) or bool(evaluation_track and not dry_run)
    record = bool(asked) or (record is None and not dry_run and _bound_session(space, current))
    environ = _run_environ(current, space)
    if plural_version:
        environ[RUNTIME_VERSION_VARIABLE] = plural_version
    if live_run:
        _run_live_sandbox(space, current, live_run, environ)
        return
    task, task_version = _split(task, TASK.label)
    benchmark, benchmark_version = _split(benchmark, BENCHMARK.label)
    if benchmark and not benchmark_version and live_benchmark(space, benchmark) is not None:
        others = {
            "--task": task,
            "--agent": agent,
            "--model": models,
            "--harness": harnesses,
            "--attempts": attempts,
            "--heldout": heldout,
            "--evaluation-track": evaluation_track,
            "--detach": detach,
            "--budget-usd": budget_usd,
        }
        named = [flag for flag, value in others.items() if value]
        if named:
            raise ProjectError(
                f"Benchmark {benchmark} is live: it runs its roster, with the budgets in its "
                f"live: section, in the hosted project. Drop {', '.join(named)}."
            )
        _start_live(
            space,
            current,
            benchmark,
            credentials or [],
            environ,
            dry_run=dry_run,
            as_json=as_json,
        )
        return
    if credentials:
        raise ProjectError("--credential binds a live Benchmark's credentials; add --benchmark.")
    agent, agent_version = _split(agent, AGENT.label)
    request = RunRequest(
        task=task,
        benchmark=benchmark,
        models=tuple(models or ()),
        harnesses=tuple(harnesses or ()),
        agent=agent,
        attempts=attempts,
        concurrency=_concurrency(concurrency),
        evaluation_track=evaluation_track,
        heldout=heldout,
        run_id=_run_id(run_id) if run_id else (uuid.uuid4().hex if detach else None),
    )
    requested = {
        ResourceRef(kind.name, name): version
        for kind, name, version in (
            (TASK, task, task_version),
            (BENCHMARK, benchmark, benchmark_version),
            (AGENT, agent, agent_version),
        )
        if name and version
    }
    retained = {
        ref: version for ref, version in requested.items() if not holds_version(space, ref, version)
    }
    if retained:
        client, binding = project_client(space, current)
        space = version_workspace(
            space, client, binding, retained, carry=_carried(space, request, retained)
        )
        _print_retained(retained, space, err=as_json)
    root = space.project.root
    if not dry_run:
        pulled = _pull_run_sources(space, request)
        if pulled:
            _print_pulled(pulled, err=as_json)
            space = Workspace(Project.at(root))
    use_credential_source(account_credential_source())
    plan = plan_run(space, request, environ=environ)
    unfinished = space.unfinished(run_roots(plan))
    if unfinished and record and not asked:
        record = False
        typer.echo(
            "Not recording this run, so its Trials won't be Verified: these files are "
            "unfinished. Finish them and delete each PLURAL-TODO line to record it.",
            err=True,
        )
    if unfinished and record:
        raise ProjectError(
            "--record records this run in the hosted project, and these files are unfinished. "
            "Finish them and delete each PLURAL-TODO line, or run without --record to try it.",
            unfinished,
        )
    for marker in unfinished:
        typer.echo(f"Unfinished: {marker}", err=True)
    if dry_run:
        payload = _plan_payload(plan)
        emit(payload, as_json=as_json, text=lambda: _print_plan(payload))
        return
    if detach:
        if retained:
            raise ProjectError("--detach runs the project's own files; drop the @version.")
        _detach(
            space,
            current,
            plan,
            request,
            environ,
            budget_usd=budget_usd,
            runtime=runtime,
            as_json=as_json,
        )
        return
    tracking = None
    if recorded_as:
        # A detached run's sandbox: the hosted Job exists, and its inputs were pushed.
        from plural.project import detach as detaching
        from plural.sandbox import detached as detached_sandbox

        client, _ = project_client(space, current)
        hosted_job_id, hosted_agents = detaching.read_recording(
            root, planned_record(space, plan)[0].agents
        )
        if hosted_job_id != recorded_as:
            raise ProjectError(f"This project was packaged to record Job {hosted_job_id}.")
        sandbox = detached_sandbox.read_sandbox(root)
        if sandbox is not None:
            detached_sandbox.install(sandbox, environ)
        tracking = Tracking(
            client, client_job=ClientJob(record={"id": hosted_job_id}, agents=hosted_agents)
        )
    elif record:
        client, binding = project_client(space, current)
        pushed = push_run_inputs(space, client, binding, plan)
        if pushed:
            _print_pushed(pushed, err=as_json)
            space = Workspace(Project.at(root))
            plan = plan_run(space, request, environ=environ)
        tracking = Tracking(client)
    if not recorded_as:
        moved = without_docker(space, plan)
        if moved:
            typer.echo(
                f"! Docker isn't running, so {', '.join(moved)} "
                f"{'runs' if len(moved) == 1 else 'run'} on this machine instead, and its "
                "Trials won't be Verified. Start Docker to verify.",
                err=True,
            )
    total = len(plan.job.plan.trials)
    revision = plan.pins[str(plan.source)]["revision"]
    typer.echo(
        f"Running {plan.source}{'' if revision == 'local' else f' {revision}'} "
        f"with {plan.described} ({plan.model}) locally: "
        f"{counted(total, 'Trial')}, {_pace(plan)}."
        + (" Recording it in the hosted project as it runs." if tracking else ""),
        err=as_json,
    )
    _heldout_notice(space, plan, err=as_json)
    _judge_notice(space, plan, err=as_json)
    _runtime_credentials(space, plan, err=as_json)
    _project_secrets(space, plan.spec, environ, err=as_json)
    identities = _review_local_models(plan.spec.agents, environ, yes=yes, err=as_json)
    with _credit_watch(current, environ, err=as_json):
        job_id, result = run_local(
            space,
            plan,
            environ=environ,
            progress=_progress(as_json, total),
            tracking=tracking,
            credential_source=_stored_credentials(as_json),
            episode_server=episode_server,
            model_identities=identities,
            budget_usd=budget_usd,
        )
    _finish_local(space, job_id, result, tracking, as_json=as_json)


def _run_id(value: str) -> str:
    if not re.fullmatch(r"[0-9a-f]{32}", value):
        raise ProjectError("--run-id is 32 lowercase hex digits.")
    return value


def _detach(
    space: Workspace,
    current: Session,
    plan: RunPlan,
    request: RunRequest,
    environ: Mapping[str, str],
    *,
    budget_usd: float | None,
    runtime: str | None,
    as_json: bool,
) -> None:
    """Start the planned Job in a Daytona sandbox, recorded in the hosted project.

    The hosted project starts the sandbox for one of its Daytona Runtimes and
    relays every command and file, so no Daytona key or SDK is needed here.
    The hosted Job is created here, after the inputs are pushed, and the
    sandbox gets the project's binding and a key that records that Job and
    calls models for it, and nothing else.
    """
    from plural.project import detach
    from plural.sandbox.daytona import DaytonaProvider

    detach.refuse_runtimes(plan)
    api = current.api_url.rstrip("/")
    gateway = environ.get("PLURAL_GATEWAY_URL") or f"{api}/v1"
    detach.refuse_unreachable(api)
    if detach.calls_models(plan):
        detach.refuse_unreachable(gateway)
    client, binding = project_client(space, current)
    sandboxes = _detach_runtime(client, runtime)
    pushed = push_run_inputs(space, client, binding, plan)
    if pushed:
        _print_pushed(pushed, err=as_json)
        space = Workspace(Project.at(space.project.root))
        plan = plan_run(space, request, environ=environ)
    spec, record = planned_record(space, plan)
    job_id = spec.job_id
    client_job = submit_client_job(space, client, spec, record)
    minted = client.jobs.runner_key(job_id, ttl_seconds=int(detach.lifetime_seconds(plan)))
    env = {
        "PLURAL_API_KEY": str(minted["key"]),
        "PLURAL_API_URL": api,
        "PLURAL_GATEWAY_URL": gateway,
    }
    expires_at = str(minted.get("expires_at") or "") or None
    extra = detach.recording_files(
        space.project.binding_path.read_bytes(), client_job.job_id, client_job.agents, spec.agents
    )
    assert request.run_id is not None
    args = [
        *(
            ("--task", str(request.task))
            if request.task
            else ("--benchmark", str(request.benchmark))
        ),
        *(("--agent", request.agent) if request.agent else ()),
        *(item for model in request.models for item in ("--model", model)),
        *(item for harness in request.harnesses for item in ("--harness", harness)),
        "--attempts",
        str(plan.spec.attempts),
        "--concurrency",
        str(plan.spec.concurrency),
        *(("--heldout",) if request.heldout else ()),
        *(("--budget-usd", str(budget_usd)) if budget_usd is not None else ()),
        "--run-id",
        request.run_id,
        "--recorded-as",
        client_job.job_id,
        "--yes",
    ]
    typer.echo(
        f"Detaching {plan.source} with {plan.described} to a Daytona sandbox for Runtime "
        f"{sandboxes}: {counted(len(plan.job.plan.trials), 'Trial')}"
        + ", with a key that records this Job alone.",
        err=as_json,
    )
    try:
        provider = DaytonaProvider(
            adapter=HostedDaytonaAdapter(
                client, runtime=sandboxes, detached_job_id=client_job.job_id
            )
        )
        launched = asyncio.run(
            _closing(
                provider,
                detach.launch(
                    space,
                    plan,
                    provider=provider,
                    args=args,
                    env=env,
                    key_expires_at=expires_at,
                    extra=extra,
                    runtime=sandboxes,
                ),
            )
        )
    except BaseException:
        client.jobs.end_runner_key(job_id)
        raise
    payload = {**launched.to_json(), "hosted_job_id": client_job.job_id}
    emit(
        payload,
        as_json=as_json,
        text=lambda: typer.echo(
            f"Job {job_id} is running in Daytona sandbox {launched.sandbox_id}, recorded as "
            f"hosted Job {client_job.job_id}; it no longer needs this machine.\n"
            f"Follow it: plural job show {job_id}"
        ),
    )


def _start_live(
    space: Workspace,
    current: Session,
    benchmark: str,
    credentials: Sequence[str],
    environ: Mapping[str, str],
    *,
    dry_run: bool,
    as_json: bool,
) -> None:
    """Start a live Benchmark in the hosted project, which keeps it running from then on."""
    from plural.credentials import CredentialBinding, CredentialError
    from plural.project.live import plan_live, refuse_unbound, start_live

    try:
        bindings = [CredentialBinding.parse(item) for item in credentials]
    except CredentialError as exc:
        raise ProjectError(str(exc)) from None
    loaded = live_benchmark(space, benchmark)
    assert loaded is not None and loaded.live is not None
    refuse_unbound(loaded, bindings)
    plan = plan_live(space, benchmark)
    if dry_run:
        payload = {
            **_plan_payload(plan),
            "live": True,
            "credentials": [
                {"agent": item.agent, "name": item.name, "hosted": item.hosted} for item in bindings
            ],
        }
        emit(payload, as_json=as_json, text=lambda: _print_plan(payload))
        return
    if space.unfinished(run_roots(plan)):
        raise ProjectError(
            "A live run is recorded in the hosted project, and these files are unfinished. "
            "Finish them and delete each PLURAL-TODO line.",
            space.unfinished(run_roots(plan)),
        )
    client, binding = project_client(space, current)
    pushed = push_run_inputs(space, client, binding, plan)
    if pushed:
        _print_pushed(pushed, err=as_json)
        space = Workspace(Project.at(space.project.root))
    started = start_live(space, client, benchmark, bindings, environ=environ)
    payload = {
        "job_id": started.job_id,
        "hosted_job_id": started.hosted_job_id,
        "live_run_id": started.live_run_id,
        "state": started.state,
        "next_open": started.next_open,
    }
    opens = f" It opens {started.next_open}." if started.next_open else ""
    emit(
        payload,
        as_json=as_json,
        text=lambda: typer.echo(
            f"Live run of {benchmark} started as hosted Job {started.hosted_job_id}, with "
            f"{', '.join(loaded.live.roster) if loaded.live else ''}. The hosted project runs "
            f"each session and stops between them.{opens}\n"
            f"Pause or stop it: plural job pause|resume|stop {started.hosted_job_id}"
        ),
    )


def _run_live_sandbox(
    space: Workspace, current: Session, live_run: str, environ: Mapping[str, str]
) -> None:
    """Run a hosted live run's session in the sandbox the hosted project started for it."""
    from plural.execution.engine import ExecutionFailure
    from plural.project.live import run_hosted_live

    # The hosted project started this sandbox and gave it its own address.
    client, _ = project_client(space, current, platform_url=True)
    try:
        run_hosted_live(space, client, live_run, environ=environ)
    except ExecutionFailure as exc:
        raise ProjectError(str(exc)) from None


def _detach_runtime(client: Client, ref: str | None) -> str:
    """The project Daytona Runtime a detached run's sandbox starts for.

    Returns:
        Its slug.

    Raises:
        ProjectError: When the project has none, several and none was named,
            or the one named isn't a Daytona Runtime.
    """
    runtimes = client.runtimes.list()
    if ref is not None:
        found = next((item for item in runtimes if ref in {item["slug"], item["id"]}), None)
        if found is None:
            raise ProjectError(f"This project has no Runtime {ref}. See plural runtime list.")
        if found["provider"] != "daytona":
            raise ProjectError(
                f"Runtime {ref} starts {found['provider']} sandboxes; a detached run's "
                "sandbox is a Daytona one."
            )
        return str(found["slug"])
    daytona = [item for item in runtimes if item["provider"] == "daytona"]
    if len(daytona) == 1:
        return str(daytona[0]["slug"])
    if not daytona:
        raise ProjectError(
            "A detached run's sandbox starts for one of the project's Daytona Runtimes, and "
            "it has none. Add one: plural runtime create NAME --provider daytona, on "
            "Plural's account (billed to credits) or with your own Daytona key."
        )
    names = ", ".join(sorted(str(item["slug"]) for item in daytona))
    raise ProjectError(
        f"This project has several Daytona Runtimes ({names}); pick one with --runtime."
    )


def _sync_detached(space: Workspace, job_id: str) -> None:
    """Copy a detached Job back from its sandbox; once it has finished, revoke its key."""
    from plural.project import detach
    from plural.sandbox.daytona import DaytonaProvider

    record = detach.detached(space, job_id)
    if record is None or record.finished:
        return
    current = session()

    def finished(item: detach.Detached) -> None:
        if item.key_expires_at:
            client, _ = project_client(space, current)
            client.jobs.end_runner_key(job_id)

    if record.runtime is not None:
        client, _ = project_client(space, current)
        provider = DaytonaProvider(adapter=HostedDaytonaAdapter(client, runtime=record.runtime))
    else:
        # Detached before the hosted project started its sandboxes.
        provider = DaytonaProvider(environ=_run_environ(current))
    asyncio.run(
        _closing(provider, detach.sync(space, job_id, provider=provider, on_finish=finished))
    )


_T = TypeVar("_T")


async def _closing(provider: Any, work: Awaitable[_T]) -> _T:
    """Await ``work``, then close the provider's client."""
    try:
        return await work
    finally:
        await provider.close()


def _heldout_notice(space: Workspace, plan: RunPlan, *, err: bool) -> None:
    """Say what a Benchmark run leaves out, and count a run that peeks at held-out Tasks."""
    source = plan.spec.source
    if not isinstance(source, BenchmarkJobSource) or not source.benchmark.heldout:
        return
    held = source.benchmark.heldout
    if not plan.peek:
        typer.echo(
            f"Running the {len(source.benchmark.dev_tasks)} dev Tasks; "
            f"{counted(len(held), 'held-out Task')} stay hidden. "
            "--heldout runs them alone, as a counted peek.",
            err=err,
        )
        return
    count = len(peeks(space.project.state_dir, source.benchmark.name)) + 1
    typer.echo(
        f"PEEK: this run is the {counted(len(held), 'held-out Task')} of "
        f"{source.benchmark.name}. It is peek {count}; every peek makes the held-out "
        "result a little less of a test.",
        err=err,
    )


def _judge_notice(space: Workspace, plan: RunPlan, *, err: bool) -> None:
    """Warn when a Benchmark is graded by a judge no person has calibrated yet."""
    source = plan.spec.source
    if not isinstance(source, BenchmarkJobSource):
        return
    judges = {
        verifier.name: verifier
        for task in plan.spec.tasks
        for verifier in task.verifiers
        if isinstance(verifier, JudgeVerifier)
    }
    for name, judge in sorted(judges.items()):
        calibration = judge_calibration(space, judge)
        if calibration.calibrated:
            continue
        typer.echo(
            f"! Judge {name} is uncalibrated ({calibration.agreed} of "
            f"{counted(calibration.trials, 'person-graded Trial')} agree; it needs "
            f"{calibration.bar.agreement:.0%} of {calibration.bar.trials}), so the results it "
            f"grades show as uncalibrated. `plural verifier check {name}` shows how to "
            "calibrate it.",
            err=True,
        )


def _interactive() -> bool:
    return sys.stdin.isatty()


def _review_local_models(
    agents: Sequence[AgentBinding], environ: Mapping[str, str], *, yes: bool, err: bool
) -> dict[str, LocalModelIdentity]:
    """Show each endpoint Agent's model and ask, once per fingerprint, to use it.

    Returns:
        The identities by Agent name.

    Raises:
        ProjectError: When a model is unreachable or not accepted.
    """

    def show(line: str) -> None:
        typer.echo(line, err=err)

    def decide(
        name: str,
        identity: LocalModelIdentity,
        status: Status,
        record: dict[str, Any] | None,
    ) -> Literal["confirmed", "known", "allowed"]:
        accepted = str((record or {}).get("accepted_at", ""))[:10]
        if status == "known":
            show(
                f"{name}: {identity.weights or identity.requested}, {identity.fingerprint}, "
                f"as you accepted on {accepted}."
            )
            for warning in identity.warnings:
                show(f"  warning: {warning}")
            return "known"
        if status == "answers_like":
            show(f"WARNING: AGENT {name.upper()}'S MODEL IS NOT WHAT ITS NAME SAYS.")
            for line in identity.describe():
                show(f"  {line}")
            if yes:
                return "allowed"
            raise ProjectError(
                "Nothing ran. Load the model the Agent names on the server, or pass --yes to "
                "run it anyway."
            )
        if status == "serving_changed" and record is not None:
            show(
                f"The server behind Agent {name} changed, and the same weights answer differently."
            )
            show(
                f"When you accepted it on {accepted} it ran {record.get('server')} "
                f"{record.get('server_version') or 'of an unknown version'}. Serving changed, so "
                "accept it again:"
            )
        elif status == "changed" and record is not None:
            show(f"WARNING: THE MODEL BEHIND AGENT {name.upper()} HAS CHANGED.")
            show(
                f"When you accepted it on {accepted} it was "
                f"{record.get('weights') or 'unknown weights'}, {record.get('fingerprint')}. "
                "It is now:"
            )
        else:
            show(f"Agent {name} runs a local model you have not accepted yet:")
        for line in identity.describe():
            show(f"  {line}")
        if yes:
            return "allowed"
        if not _interactive():
            raise ProjectError(
                "Check that this is the model you mean, then pass --yes to run without a prompt."
            )
        if not typer.confirm("Is this the model you mean to evaluate?", default=False):
            raise ProjectError(
                "Nothing ran. Point the Agent at the model you mean, or load it on the server."
            )
        return "confirmed"

    try:
        return review_local_models(agents, environ, decide)
    except LocalModelError as exc:
        raise ProjectError(str(exc)) from None


@job_app.command("list")
@handled
def job_list(
    local: bool = typer.Option(False, "--local", help="Only local Jobs."),
    hosted: bool = typer.Option(False, "--hosted", help="Only hosted Jobs."),
    as_json: bool = JSON_OPTION,
) -> None:
    """List Jobs, newest first, labeled local or hosted."""
    _exclusive(local, hosted)
    space = workspace()
    items: list[dict[str, Any]] = []
    if not hosted:
        items.extend(
            {
                "location": "local",
                "job_id": item["job_id"],
                "source": item["source"],
                "agent": item["agent"],
                "status": item["status"],
                "score": item.get("score"),
                "created_at": item["created_at"],
                "rerun_of": item.get("rerun_of_job_id"),
                "hosted_job_id": item.get("hosted_job_id"),
            }
            for item in local_jobs(space)
        )
    recorded = {item["hosted_job_id"] for item in items if item.get("hosted_job_id")}
    note = None
    if not local:
        client = _hosted_client(space, required=hosted)
        if client is None:
            note = "Hosted Jobs not shown: this directory is not registered or you are signed out."
        else:
            items.extend(
                {
                    "location": "hosted",
                    "job_id": item.get("id"),
                    "source": item.get("name"),
                    "agent": item.get("agent") or "",
                    "status": item.get("status"),
                    "score": item.get("score"),
                    "created_at": item.get("created_at"),
                    "rerun_of": item.get("rerun_of_job_id"),
                    "executor": item.get("executor") or "hosted",
                    "client_job_id": item.get("client_job_id"),
                }
                for item in client.jobs.list()
                if item.get("id") not in recorded
            )

    def text() -> None:
        if items:
            rows(
                (
                    (
                        item["job_id"],
                        _where(item),
                        item["status"],
                        item["source"],
                        _agent_label(item["agent"]),
                        "—" if item.get("score") is None else f"{item['score']:.3f}",
                        item["created_at"] or "",
                    )
                    for item in items
                ),
                ("job", "where", "status", "source", "agent", "score", "created"),
            )
        else:
            typer.echo("No Jobs yet. Start one with `plural run --task <name> --model <model>`.")
        if note:
            typer.echo(note)

    emit(items, as_json=as_json, text=text)


@job_app.command("show")
@handled
def job_show(
    job_id: str = typer.Argument(help="Job id."),
    follow: bool = typer.Option(False, "--follow", help="Stream progress until it finishes."),
    as_json: bool = JSON_OPTION,
) -> None:
    """Show a Job and its Trials (local first, then hosted)."""
    space = workspace()
    if (space.project.jobs_dir / job_id).is_dir():
        _sync_detached(space, job_id)
        if follow:
            _follow_local(space, job_id)
        payload = {"location": "local", **local_job(space, job_id)}
        if payload.get("hosted_job_id"):
            payload["verification"] = _hosted_verification(space, payload["hosted_job_id"])
        emit(payload, as_json=as_json, text=lambda: _print_job(payload))
        return
    client = _hosted_or_missing(space, "Job", job_id)
    if follow:
        _follow_hosted(client, job_id)
    record = client.jobs.get(job_id)
    trials = client.jobs.trials(job_id)
    payload = {
        "location": "hosted",
        **record,
        "trials": [
            {
                "trial_id": item.get("id"),
                "status": item.get("status"),
                "task": item.get("task_name") or item.get("task_revision_id"),
                "attempt": item.get("attempt"),
                "score": item.get("score"),
                "error": item.get("error_message"),
            }
            for item in trials
        ],
    }
    emit(payload, as_json=as_json, text=lambda: _print_job(payload))


@job_app.command("record")
@handled
def job_record(
    job_id: str = typer.Argument(help="Finished local Job to record in the hosted project."),
    push_pinned_inputs: bool = typer.Option(
        False,
        "--push-pinned",
        help="First push the exact inputs the Job ran that are not hosted yet, from the "
        "copies the run kept, as unversioned revisions that do not become current. "
        "Your files are not touched.",
    ),
    as_json: bool = JSON_OPTION,
) -> None:
    """Record a finished local Job in the hosted project, with every Trial execution.

    The hosted Job pins the pushed revisions the local Job ran, so push those
    first, or pass --push-pinned when your files changed since the run.
    Recording again, or recording a Job that ran with --record, uploads what
    the hosted Job does not hold yet and republishes each Trial it already
    holds, so its outcome, score, seats, and gates match the local Job now.
    """
    space = workspace()
    finished_local_job(space, job_id)
    client, binding = project_client(space, session())
    pinned = push_pinned(space, client, binding, job_id) if push_pinned_inputs else []
    pushed = push_local_job(space, client, job_id)
    hosted = client.jobs.get(pushed.job.job_id)
    payload = {
        "job_id": job_id,
        "hosted_job_id": pushed.job.job_id,
        "project": binding.project_slug,
        "executions": pushed.executions,
        "republished": pushed.republished,
        "status": hosted.get("status"),
        "pushed": [{"resource": str(step.ref), "revision": step.label} for step in pinned],
    }

    def text() -> None:
        if pinned:
            typer.echo("Pushed the inputs this Job ran, without making them current:")
            for step in pinned:
                typer.echo(f"  {step.ref} {step.label}")
        typer.echo(
            f"Recorded local Job {job_id} as hosted Job {pushed.job.job_id} in project "
            f"{binding.project_slug}: {counted(pushed.executions, 'execution')}"
            + (f" ({pushed.republished} republished)" if pushed.republished else "")
            + f", {hosted.get('status')}."
        )

    emit(payload, as_json=as_json, text=text)


removed_command(job_app, "push", "plural job push", "use `plural job record`")


LIVE_AGENT_OPTION = typer.Option(
    None, "--agent", "-a", help="One roster Agent; by default the whole live run."
)


def _live_job(space: Workspace, job_id: str) -> tuple[Client, str]:
    """The hosted live Job ``job_id`` names: a hosted id, or a local Job that recorded one.

    Returns:
        A client for the project and the hosted Job id.
    """
    client, _ = project_client(space, session())
    if (space.project.jobs_dir / job_id).is_dir():
        hosted = local_job(space, job_id).get("hosted_job_id")
        if not hosted:
            raise ProjectError(f"Local Job {job_id} is not a hosted live run.")
        return client, str(hosted)
    return client, job_id


def _live_action(job_id: str, action: str, agent: str | None, as_json: bool) -> None:
    space = workspace()
    client, hosted = _live_job(space, job_id)
    answer = client.jobs.live_control(hosted, action, agent=agent)
    who = f"Agent {agent} of live Job {hosted}" if agent else f"Live Job {hosted}"
    done = {"pause": "is paused", "resume": "resumes", "stop": "is stopping"}[action]
    note = {
        "pause": " Its Apps are still measured each session.",
        "resume": " It acts again from its next segment in an open session.",
        "stop": " Each Agent's Trial ends after the close measurement.",
    }[action]
    emit(answer, as_json=as_json, text=lambda: typer.echo(f"{who} {done}.{note}"))


@job_app.command("pause")
@handled
def job_pause(
    job_id: str = typer.Argument(help="Live Job id."),
    agent: str | None = LIVE_AGENT_OPTION,
    as_json: bool = JSON_OPTION,
) -> None:
    """Pause a live run, or one roster Agent, until you resume it. Measuring goes on."""
    _live_action(job_id, "pause", agent, as_json)


@job_app.command("resume")
@handled
def job_resume(
    job_id: str = typer.Argument(help="Live Job id."),
    agent: str | None = LIVE_AGENT_OPTION,
    as_json: bool = JSON_OPTION,
) -> None:
    """Resume a live run, or one roster Agent, you paused."""
    _live_action(job_id, "resume", agent, as_json)


@job_app.command("stop")
@handled
def job_stop(
    job_id: str = typer.Argument(help="Live Job id."),
    as_json: bool = JSON_OPTION,
) -> None:
    """Stop a live run for good: each Trial finishes with a last measurement."""
    _live_action(job_id, "stop", None, as_json)


@job_app.command("credentials")
@handled
def job_credentials(
    job_id: str = typer.Argument(help="Live Job id."),
    credentials: list[str] = typer.Option(
        ...,
        "--credential",
        help="AGENT:NAME=HOSTED_NAME, as for plural run. Repeat it; names only.",
    ),
    as_json: bool = JSON_OPTION,
) -> None:
    """Rebind a live run's credentials. Each applies at that Agent's next segment."""
    from plural.credentials import CredentialBinding, CredentialError
    from plural.project.live import binding_payload, refuse_unsaved

    try:
        bindings = [CredentialBinding.parse(item) for item in credentials]
    except CredentialError as exc:
        raise ProjectError(str(exc)) from None
    space = workspace()
    client, hosted = _live_job(space, job_id)
    refuse_unsaved(client, bindings)
    answer = client.jobs.live_credentials(hosted, binding_payload(bindings))
    emit(
        answer,
        as_json=as_json,
        text=lambda: typer.echo(
            f"Rebound {counted(len(bindings), 'credential')} of live Job {hosted}; each applies "
            "at its Agent's next segment."
        ),
    )


@job_app.command("rerun")
@handled
def job_rerun(
    job_id: str = typer.Argument(help="Job to run again with its original pinned inputs."),
    record: bool = typer.Option(
        False, "--record", help="Record the rerun in the hosted project as it runs."
    ),
    track: bool = TRACK_OPTION,
    as_json: bool = JSON_OPTION,
) -> None:
    """Run a Job again with the exact inputs it used. Creates a new, linked Job."""
    space = workspace()
    if (space.project.jobs_dir / job_id).is_dir():
        tracking = _tracking(space, session()) if _recording(record, track) else None
        environ = _project_secrets(
            space, local_job_spec(space, job_id), _run_environ(session(), space), err=as_json
        )
        with _credit_watch(session(), environ, err=as_json):
            new_id, result = rerun_local_job(
                space,
                job_id,
                environ=environ,
                progress=_progress(as_json),
                tracking=tracking,
                credential_source=_stored_credentials(as_json),
            )
        _finish_local(space, new_id, result, tracking, as_json=as_json)
        return
    raise ProjectError(_not_here("Job", job_id))


@trial_app.command("show")
@handled
def trial_show(
    trial_id: str = typer.Argument(help="Trial id."),
    follow: bool = typer.Option(False, "--follow", help="Stream progress until it finishes."),
    as_json: bool = JSON_OPTION,
) -> None:
    """Show a Trial's result, Verifier evidence, and artifacts (local first, then hosted)."""
    space = workspace()
    try:
        job_id, _ = find_local_trial(space, trial_id)
    except ProjectError:
        job_id = None
    if job_id is not None:
        if follow:
            _follow_local(space, job_id, trial_id=trial_id)
        payload = local_trial(space, trial_id)
        emit(payload, as_json=as_json, text=lambda: _print_trial(payload))
        return
    client = _hosted_or_missing(space, "Trial", trial_id)
    if follow:
        for event in client.trials.watch(trial_id):
            _print_event(event)
    record = client.trials.get(trial_id)
    payload = {"location": "hosted", **record, "trial_id": record.get("id")}
    emit(payload, as_json=as_json, text=lambda: _print_trial(payload))


@trial_app.command("rerun")
@handled
def trial_rerun(
    trial_id: str = typer.Argument(help="Trial to run again."),
    record: bool = typer.Option(
        False, "--record", help="Record the rerun in the hosted project as it runs."
    ),
    track: bool = TRACK_OPTION,
    as_json: bool = JSON_OPTION,
) -> None:
    """Run one Trial again with its pinned inputs, as a new one-Trial Job."""
    space = workspace()
    try:
        owner, _ = find_local_trial(space, trial_id)
    except ProjectError:
        owner = None
    if owner is not None:
        tracking = _tracking(space, session()) if _recording(record, track) else None
        environ = _project_secrets(
            space, local_job_spec(space, owner), _run_environ(session(), space), err=as_json
        )
        with _credit_watch(session(), environ, err=as_json):
            new_id, result = rerun_local_trial(
                space,
                trial_id,
                environ=environ,
                progress=_progress(as_json),
                tracking=tracking,
                credential_source=_stored_credentials(as_json),
            )
        _finish_local(space, new_id, result, tracking, as_json=as_json)
        return
    raise ProjectError(_not_here("Trial", trial_id))


def _fork_source(
    space: Workspace, given: str, *, carry: Sequence[ResourceRef] = ()
) -> tuple[Workspace, str, Any, str | None]:
    """The Trial a checkpoint or fork starts from, and the workspace to run it in.

    A local Trial, or the local run a hosted Trial recorded, is used as it is.
    Any other hosted Trial is rebuilt from the hosted project, so a Trial can be
    forked from any folder linked to its project.

    Returns:
        The workspace, the Trial's id there, the Trial, and its hosted id when known.
    """
    from plural.project.forks import hosted_trial_source, local_trial_id, trial_source

    try:
        trial_id = local_trial_id(space, given, lambda: project_client(space, session())[0])
    except ProjectError:
        if given.startswith("trl_"):
            raise
        client = _hosted_client(space, required=True)
        binding = space.project.read_binding()
        assert client is not None and binding is not None
        shadow, source = hosted_trial_source(space, client, binding, given, carry=carry)
        return shadow, given, source, given
    return space, trial_id, trial_source(space, trial_id), given if given != trial_id else None


@trial_app.command("resume")
@handled
def trial_resume(
    trial_id: str = typer.Argument(help="Interrupted local Trial to continue."),
    budget_usd: float | None = typer.Option(
        None,
        "--budget-usd",
        min=0,
        help="At most what the resumed execution may spend on models, on top of what it had.",
    ),
    as_json: bool = JSON_OPTION,
) -> None:
    """Continue a Trial whose runner died from its latest run checkpoint.

    An Environment with checkpoint_every marks run checkpoints as the episode
    runs. The world, the workspace, the clock, and the Agent's context are
    restored as they stood there, and the cost, turns, and time spent before carry over.
    """
    from plural.project.runs import resume_local_trial

    space = workspace()
    job_id, _ = find_local_trial(space, trial_id)
    environ = _project_secrets(
        space, local_job_spec(space, job_id), _run_environ(session(), space), err=as_json
    )
    with _credit_watch(session(), environ, err=as_json):
        job_id, result, resumed = resume_local_trial(
            space,
            trial_id,
            environ=environ,
            progress=_progress(as_json),
            credential_source=_stored_credentials(as_json),
            budget_usd=budget_usd,
        )
    trial = next(item for item in result.trials if item.receipt.trial_id == trial_id)
    payload = {
        "job_id": job_id,
        "trial_id": trial_id,
        "status": trial.status,
        "resumed": resumed.model_dump(mode="json"),
        "score": trial.score,
        "metrics": trial.metrics,
        "cost_usd": trial.receipt.cost_usd,
        "stop_reason": trial.stop_reason,
    }

    def text() -> None:
        at = f" (time {resumed.sim_time:g})" if resumed.sim_time is not None else ""
        typer.echo(
            f"Resumed Trial {trial_id} after step {resumed.step}{at} as execution "
            f"{trial.receipt.execution_id}: {trial.status}, stop reason {trial.stop_reason}."
        )
        if trial.scored and trial.status == "succeeded":
            typer.echo(f"  score {score_cell({'score': trial.score, 'status': trial.status})}")
        if resumed.carried_cost_usd:
            carried = resumed.carried_cost_usd
            typer.echo(f"  carried over ${carried:.4f} spent before the checkpoint")

    emit(payload, as_json=as_json, text=text)
    if trial.status in {"failed", "cancelled"}:
        raise typer.Exit(1)


@trial_app.command("checkpoint")
@handled
def trial_checkpoint(
    trial_id: str = typer.Argument(
        help="Trial to take the checkpoint from: a local Trial, or a hosted one by its id."
    ),
    step: int = typer.Option(..., "--step", help="The step the checkpoint is after."),
    name: str = typer.Option(
        ..., "--name", help="A lowercase name; a Task names it as TRIAL/NAME."
    ),
    as_json: bool = JSON_OPTION,
) -> None:
    """Name the moment after one step of a Trial, to fork from it or start a Task there."""
    from plural.checkpoints import load_checkpoint
    from plural.project.forks import save_trial_checkpoint

    space, trial_id, source, _hosted = _fork_source(workspace(), trial_id)
    path = save_trial_checkpoint(space, trial_id, step=step, name=name, source=source)
    checkpoint = load_checkpoint(path)
    payload = {
        "trial_id": trial_id,
        "step": step,
        "name": name,
        "reference": f"{trial_id}/{name}",
        "digest": checkpoint.digest,
        "path": str(path),
        "warnings": list(checkpoint.warnings),
    }

    def text() -> None:
        typer.echo(f"Saved checkpoint {trial_id}/{name}, after step {step}.")
        for warning in checkpoint.warnings:
            typer.echo(f"! {warning}", err=True)
        typer.echo(f"Start a Task there with from_checkpoint: {trial_id}/{name}")

    emit(payload, as_json=as_json, text=text)


@trial_app.command("fork")
@handled
def trial_fork(
    trial_id: str = typer.Argument(
        help="Trial to continue: a local Trial, or a hosted one by its id."
    ),
    step: int | None = typer.Option(None, "--step", help="Continue after this step."),
    checkpoint: str | None = typer.Option(
        None, "--checkpoint", help="Continue from this Trial's checkpoint, by name."
    ),
    agent: list[str] = typer.Option(
        [], "--agent", help="A saved Agent to fork into. Repeat for several."
    ),
    model: list[str] = typer.Option(
        [], "--model", help="A model to fork into, with --harness. Repeat for several."
    ),
    harness: str | None = typer.Option(None, "--harness", help="Harness for --model."),
    attempts: int = typer.Option(
        3, "--attempts", min=1, help="Forks per Agent, and as many controls."
    ),
    seat: str | None = typer.Option(
        None, "--seat", help="For a Trial several Agents share: the seat to replace."
    ),
    change: str | None = typer.Option(
        None, "--change", help="Change one thing at the fork point: a diagnostic fork."
    ),
    payload: str | None = typer.Option(None, "--payload", help="The change's JSON payload."),
    gate: list[str] = typer.Option(
        [],
        "--gate",
        help="Judge forks and controls on this gate, not the whole Trial. Repeat for several.",
    ),
    record: bool = typer.Option(
        False, "--record", help="Record the fork Job in the hosted project as it runs."
    ),
    track: bool = TRACK_OPTION,
    as_json: bool = JSON_OPTION,
) -> None:
    """Continue a Trial from step k with other Agents, beside controls that rerun the original.

    The world (App State and workspace) is restored exactly. How the history
    reaches each Agent follows one rule: as its own conversation when it has
    every tool the history used, as a transcript when it lacks some, and not
    at all when it can't accept one. Each case but the first prints why.
    """
    import json as json_module

    from plural.project.forks import ForkRequest, fork_local_trial, fork_results, hosted_trial_id

    here = workspace()
    carry = [ResourceRef(AGENT.name, name) for name in agent]
    if harness and here.project.has(ResourceRef(HARNESS.name, harness)):
        carry.append(ResourceRef(HARNESS.name, harness))
    space, trial_id, source, hosted = _fork_source(here, trial_id, carry=carry)
    recording = _recording(record, track)
    if hosted is None and recording:
        hosted = hosted_trial_id(space, project_client(space, session())[0], trial_id)
    try:
        payload_value = json_module.loads(payload) if payload is not None else None
    except json_module.JSONDecodeError as exc:
        raise ProjectError(f"--payload is not JSON: {exc}") from None
    if payload is not None and change is None:
        raise ProjectError("--payload goes with --change.")
    if gate and source.result is not None:
        unknown = sorted(set(gate) - set(source.result.gates))
        if unknown:
            known = ", ".join(sorted(source.result.gates)) or "none"
            raise ProjectError(
                f"--gate: Trial {trial_id} has no gate {', '.join(unknown)}. Its gates: {known}."
            )
    request = ForkRequest(
        trial_id=trial_id,
        step=step,
        checkpoint=checkpoint,
        agents=tuple(agent),
        models=tuple(model),
        harness=harness,
        attempts=attempts,
        seat=seat,
        change=change,
        payload=payload_value,
        hosted_trial_id=hosted,
    )
    tracking = _tracking(here, session()) if recording else None
    environ = _project_secrets(here, source.spec, _run_environ(session(), here), err=as_json)
    with _credit_watch(session(), environ, err=as_json):
        job_id, result, spec = fork_local_trial(
            space,
            request,
            environ=environ,
            progress=_progress(as_json),
            tracking=tracking,
            credential_source=_stored_credentials(as_json),
            source=source,
        )
    outcome = fork_results(spec, result, source.passed, gates=tuple(gate))
    view = {"job_id": job_id, "of_trial_id": trial_id, "gates": list(gate), **outcome}

    def text() -> None:
        for warning in outcome["warnings"]:
            typer.echo(f"! {warning}", err=True)
        kind = "Diagnostic fork" if outcome["diagnostic"] else "Fork"
        judged = f", judged on {', '.join(gate)}" if gate else ""
        typer.echo(f"{kind} {job_id} of Trial {trial_id} after step {outcome['step']}{judged}:")
        for name, summary in outcome["summaries"].items():
            typer.echo(f"  {name}: {summary}")
        reproduced = outcome["controls_reproduced"]
        if reproduced is not None:
            typer.echo(
                f"  controls repeated the original outcome in {reproduced:.0%} of "
                f"{outcome['controls']}"
            )
        histories = ", ".join(f"{count} {kind}" for kind, count in outcome["history"].items())
        if histories:
            typer.echo(f"  history: {histories}")

    emit(view, as_json=as_json, text=text)
    if result.status in {"failed", "cancelled"}:
        raise typer.Exit(1)


@review_app.command("list")
@handled
def review_list(
    hosted: bool = typer.Option(False, "--hosted", help="Hosted review assignments."),
    as_json: bool = JSON_OPTION,
) -> None:
    """List Trials waiting for a human score."""
    space = workspace()
    if hosted:
        client = _hosted_client(space, required=True)
        assert client is not None
        items = client.reviews.list(status="awaiting_review")
        emit(items, as_json=as_json, text=lambda: _print_hosted_reviews(items))
        return
    pending = []
    for job in local_jobs(space):
        result = _local_result(space, job["job_id"])
        if result is None:
            continue
        for trial in result.trials:
            waiting = [
                item.verifier_name
                for item in trial.verifier_results
                if item.status == "awaiting_review"
            ]
            if waiting:
                pending.append(
                    {
                        "job_id": job["job_id"],
                        "trial_id": trial.receipt.trial_id,
                        "verifiers": waiting,
                    }
                )

    def text() -> None:
        if not pending:
            typer.echo("No local Trials are waiting for review.")
            return
        rows(
            ((item["trial_id"], item["job_id"], ", ".join(item["verifiers"])) for item in pending),
            ("trial", "job", "verifiers"),
        )

    emit(pending, as_json=as_json, text=text)


@review_app.command("submit")
@handled
def review_submit(
    target: str = typer.Argument(help="Trial id, or a review assignment id with --hosted."),
    check: list[str] = typer.Option(
        [],
        "--check",
        help="`check=value`: pass or fail for a pass_fail check, a number for a scale "
        "or number, n/a when it does not apply. Repeatable.",
    ),
    score: list[str] = typer.Option([], "--score", hidden=True),
    verifier: str | None = typer.Option(None, "--verifier", help="Human Verifier (local)."),
    feedback: str = typer.Option("", "--feedback", help="Notes for the record."),
    hosted: bool = typer.Option(False, "--hosted", help="Submit a hosted assignment."),
) -> None:
    """Record a person's grades for a human Verifier's checks, or a judge's.

    With ``--verifier`` naming a judge, the grades calibrate it: they are kept
    beside the Trial and never change its score. Submissions are append-only.
    """
    if score:
        raise ProjectError("--score was removed. Grade each check with --check name=value.")
    if not check:
        raise ProjectError("Grade each check with --check name=value.")
    values = _check_values(check)
    space = workspace()
    if hosted:
        client = _hosted_client(space, required=True)
        assert client is not None
        client.reviews.submit(
            target,
            checks=values,
            idempotency_key=uuid.uuid4().hex,
            feedback=feedback,
        )
        typer.echo(f"Submitted review {target}.")
        return
    from plural.execution.engine import JobRunner
    from plural.execution.store import JobStore

    job_id, _ = find_local_trial(space, target)
    store = JobStore(space.project.jobs_dir)
    spec = store.load_spec(job_id)
    graders = [
        item
        for task in spec.tasks
        for item in task.verifiers
        if (item.type == "human" and verifier is None)
        or (item.type in {"human", "judge"} and item.name == verifier)
    ]
    names = sorted({item.name for item in graders})
    if len(names) != 1:
        raise ProjectError(
            "Name the human Verifier with --verifier."
            if names
            else f"Trial {target} has no human Verifier"
            + (f" or judge named {verifier!r}." if verifier else ".")
        )
    judge = next((item for item in graders if item.type == "judge"), None)
    if judge is not None:
        grade_judge(store, job_id, target, judge, values, feedback=feedback)
        typer.echo(
            f"Recorded your grades of trial {target} for judge {judge.name}. They calibrate "
            f"the judge and never change the score; `plural verifier check {judge.name}` "
            "shows how often it agrees with you."
        )
        return
    JobRunner(spec, store=store).submit_review(target, names[0], values, feedback=feedback)
    typer.echo(f"Recorded review of trial {target} for verifier {names[0]}.")


_CHECK_WORDS = {"pass": 1.0, "true": 1.0, "yes": 1.0, "fail": 0.0, "false": 0.0, "no": 0.0}


def _check_values(values: list[str]) -> dict[str, float | None]:
    checks: dict[str, float | None] = {}
    for item in values:
        name, separator, raw = item.partition("=")
        if not separator or not name.strip():
            raise ProjectError(f"--check {item!r}: give it as name=value.")
        word = raw.strip().lower()
        if word in {"n/a", "na", "none"}:
            checks[name.strip()] = None
        elif word in _CHECK_WORDS:
            checks[name.strip()] = _CHECK_WORDS[word]
        else:
            try:
                checks[name.strip()] = float(raw)
            except ValueError:
                raise ProjectError(
                    f"--check {item!r}: expected pass, fail, a number, or n/a."
                ) from None
    return checks


def _where(item: dict[str, Any]) -> str:
    if item.get("hosted_job_id"):
        return f"local, recorded as {item['hosted_job_id']}"
    if item.get("executor") == "client":
        return "hosted, run by a client"
    return str(item["location"])


def _exclusive(local: bool, hosted: bool) -> None:
    if local and hosted:
        raise ProjectError("Choose --local or --hosted, not both.")


def _pull_run_sources(space: Workspace, request: RunRequest) -> list[PullStep]:
    """Pull the named Task, Benchmark, or Agent when only the hosted project has it."""
    refs = [
        ResourceRef(TASK.name, request.task)
        if request.task
        else ResourceRef(BENCHMARK.name, str(request.benchmark))
    ]
    if request.agent:
        refs.append(ResourceRef(AGENT.name, request.agent))
    if all(space.project.manifest_path(ref).is_file() for ref in refs):
        return []
    client = _hosted_client(space, required=False)
    binding = space.project.read_binding()
    if client is None or binding is None:
        return []
    return pull_missing(space, client, refs, project_id=binding.project_id)


def _split(reference: str | None, what: str) -> tuple[str | None, str | None]:
    if reference is None:
        return None, None
    return split_version(reference, what)


def _carried(
    space: Workspace, request: RunRequest, retained: dict[ResourceRef, str]
) -> list[ResourceRef]:
    """Working-copy resources a run against retained versions still uses."""
    refs = []
    if request.agent:
        refs.append(ResourceRef(AGENT.name, request.agent))
    refs += [ResourceRef(HARNESS.name, harness) for harness in request.harnesses]
    return [ref for ref in refs if ref not in retained and space.project.has(ref)]


def _print_retained(retained: dict[ResourceRef, str], space: Workspace, *, err: bool) -> None:
    typer.echo("Using retained revisions from the hosted project:", err=err)
    for ref, version in sorted(retained.items()):
        typer.echo(f"  {versioned(ref, version)}", err=err)
    where = relative(space.project.root, space.project.root.parents[2])
    typer.echo(f"Restored under {where}; your working copy is unchanged.", err=err)


def _print_pulled(steps: list[PullStep], *, err: bool) -> None:
    typer.echo("Pulled from the hosted project, since this project did not have them:", err=err)
    for step in steps:
        typer.echo(f"  {step.ref} {step.label}", err=err)
    if any(step.rebuilt for step in steps):
        typer.echo(REBUILT_NOTE, err=err)


def _hosted_client(space: Workspace, *, required: bool) -> Client | None:
    current = session()
    if space.project.read_binding() is None or current.token is None:
        if required:
            signed_in(current)
            project_client(space, current)
        return None
    return project_client(space, current)[0]


def _hosted_verification(space: Workspace, hosted_job_id: str) -> dict[str, Any] | None:
    """Whether Plural verified a recorded Job's Trials; None when it can't be asked."""
    client = _hosted_client(space, required=False)
    if client is None:
        return None
    try:
        verification = client.jobs.get(hosted_job_id).get("verification")
    except PluralError:
        return None
    return verification if isinstance(verification, dict) else None


def _hosted_or_missing(space: Workspace, kind: str, item_id: str) -> Client:
    """The hosted project to look in once a local lookup found nothing."""
    client = _hosted_client(space, required=False)
    if client is not None:
        return client
    reason = (
        "you are not signed in"
        if session().token is None
        else "this directory is not registered with a hosted project"
    )
    jobs = relative(space.project.jobs_dir, space.project.root)
    raise ProjectError(
        f"No local {kind} {item_id!r} under {jobs}, and hosted {kind}s were not "
        f"searched because {reason}."
    )


def _runtime_credentials(space: Workspace, plan: RunPlan, *, err: bool) -> None:
    """Load provider credentials for Environments that use a project Runtime.

    Sandbox providers read credentials from this process's environment, so
    missing ones are set there, never in the Job's environment. Variables you
    already exported always win, and nothing is fetched when they cover the
    provider or when the Runtime's owner does not allow local runs to use its
    credentials. A Runtime on Plural's own account gets no credentials at all:
    its sandboxes start through Plural, which bills them as compute usage.
    """
    refs = {
        task.environment.runtime.ref: task.environment.runtime.provider
        for task in plan.spec.tasks
        if task.environment.runtime.ref
    }
    if not refs:
        return
    client = _hosted_client(space, required=False)
    if client is None:
        return
    hosted: dict[str, str] = {}
    own: dict[str, str] = {}
    for ref, provider in sorted(refs.items()):
        spec = runtime_provider(provider)
        if spec is None or not any(
            item.required and not os.environ.get(item.key) for item in spec.credentials
        ):
            continue
        try:
            grant = client.runtimes.credentials(ref)
        except PluralError as exc:
            typer.echo(f"! Runtime {ref}: {exc} Using credentials from your environment.", err=True)
            continue
        if grant.get("credentials") == "plural":
            hosted.setdefault(provider, ref)
            continue
        own.setdefault(provider, ref)
        for key, value in (grant.get("environ") or {}).items():
            os.environ.setdefault(str(key), str(value))
        typer.echo(f"Using credentials from project Runtime {ref}.", err=err)
    for provider, ref in sorted(hosted.items()):
        if provider in own:
            raise ProjectError(
                f"Runtime {ref} starts {provider} sandboxes on Plural's account and "
                f"Runtime {own[provider]} on your own. Run their Environments separately."
            )
        if provider != "daytona":
            continue
        default_registry.register(
            DaytonaProvider(adapter=HostedDaytonaAdapter(client, runtime=ref)), replace=True
        )
        typer.echo(
            f"Starting Daytona sandboxes on Plural's account for Runtime {ref}. "
            "They are billed to your credits as compute usage.",
            err=err,
        )


def _stored_credentials(err: bool) -> CredentialSource:
    """Look up your saved credentials when the run starts."""
    return lambda spec, agent: stored_credentials(spec, agent, err=err)


def _needed_secrets(spec: JobSpec) -> list[str]:
    """Secret names the Job's Apps, Verifiers, and endpoint and external Agents need."""
    names: set[str] = set()
    for task in spec.tasks:
        names.update(item.name for item in task.environment.secrets)
        for verifier in task.verifiers:
            names.update(item.name for item in verifier.secrets)
    for agent in spec.agents:
        if agent.agent.endpoint_key:
            names.add(agent.agent.endpoint_key)
        if agent.external is not None:
            names.add(agent.external.signing_key)
    return sorted(names)


def _project_secrets(
    space: Workspace, spec: JobSpec, environ: dict[str, str], *, err: bool
) -> dict[str, str]:
    """Fill secrets the run needs, and you have not exported, from the hosted project.

    Values go into the Job's environment, which passes each to the App host,
    Verifier, or endpoint that declared it, and never into this process's own.
    Variables you already exported always win. Without a hosted project, or
    when you may not read its secrets, the run uses what you exported, and
    its preflight names anything still missing.
    """
    wanted = [name for name in _needed_secrets(spec) if not environ.get(name)]
    if not wanted:
        return environ
    try:
        client, _ = _project_client()
    except ProjectError:
        return environ
    try:
        grant = client.secrets.resolve(wanted)
    except PluralError as exc:
        typer.echo(f"! Project secrets: {exc} Using secrets from your environment.", err=True)
        return environ
    found = {str(key): str(value) for key, value in (grant.get("environ") or {}).items()}
    for key, value in found.items():
        environ.setdefault(key, value)
    if found:
        typer.echo(f"Using project secrets: {', '.join(sorted(found))}.", err=err)
    return environ


def _run_environ(current: Session, space: Workspace | None = None) -> dict[str, str]:
    """Process environment for a local run, with the gateway credential added.

    Every model call goes through the gateway, which accepts API keys, not the
    session a browser login from an older CLI stored.
    """
    environ = dict(os.environ)
    if current.api_key and not environ.get("PLURAL_API_KEY"):
        environ["PLURAL_API_KEY"] = current.api_key
    if environ.get("PLURAL_API_KEY"):
        environ.setdefault("PLURAL_GATEWAY_URL", current.api_url.rstrip("/") + "/v1")
    if space is not None:
        _stale_gateway(space, current, environ)
    return environ


def _stale_gateway(space: Workspace, current: Session, environ: dict[str, str]) -> None:
    """Warn when ``PLURAL_GATEWAY_URL`` is on this machine but the project is hosted.

    A gateway left over from local development rejects the hosted key on every
    call. When the session is signed in to the bound platform, its gateway is
    used instead.
    """
    gateway = environ.get("PLURAL_GATEWAY_URL")
    try:
        binding = space.project.read_binding()
    except ProjectError:
        return
    if not gateway or binding is None or not is_local_url(gateway):
        return
    bound = binding.api_url.rstrip("/")
    if is_local_url(bound):
        return
    if current.api_url.rstrip("/") == bound:
        environ["PLURAL_GATEWAY_URL"] = f"{bound}/v1"
        typer.echo(
            f"! PLURAL_GATEWAY_URL is {gateway}, on this machine, but this project is "
            f"bound to {bound}. Using {bound}/v1 instead; unset PLURAL_GATEWAY_URL to "
            "stop this warning.",
            err=True,
        )
        return
    typer.echo(
        f"! PLURAL_GATEWAY_URL is {gateway}, on this machine, but this project is bound "
        f"to {bound} and you are signed in to {current.api_url}. Its model calls go to "
        "the local gateway.",
        err=True,
    )


def _recording(record: bool | None, track: bool) -> bool:
    if track:
        removed("--track", "use --record")
    return bool(record)


def _bound_session(space: Workspace, current: Session) -> bool:
    """Whether this project is bound to the platform you're signed in to, so runs record."""
    binding = space.project.read_binding()
    return (
        binding is not None
        and current.token is not None
        and current.api_url.rstrip("/") == binding.api_url.rstrip("/")
    )


def _credit_watch(
    current: Session, environ: Mapping[str, str], *, err: bool
) -> AbstractContextManager[object]:
    """Warn about the balance while a run draws on the account's credits."""
    if current.token is None or not environ.get("PLURAL_GATEWAY_URL"):
        return nullcontext()
    return CreditWatch(current.client(project=False), err=err)


def _print_pushed(steps: list[PushStep], *, err: bool) -> None:
    typer.echo("Pushed to the hosted project first, so the Job can pin them:", err=err)
    for step in steps:
        typer.echo(f"  {step.ref} {step.label}", err=err)
    summary = dropped_versions(steps)
    if summary:
        typer.echo(f"Note: {summary}", err=err)


def _tracking(space: Workspace, current: Session) -> Tracking:
    return Tracking(project_client(space, current)[0])


def _one(values: list[str] | None, flag: str) -> str | None:
    """The one value a repeatable flag was given, refusing several."""
    if values and len(values) > 1:
        raise ProjectError(
            f"Pass {flag} once: a run is one Job with one saved Agent. To compare models or "
            "Harnesses, pass --model and --harness several times instead."
        )
    return values[0] if values else None


def _finish_local(
    space: Workspace,
    job_id: str,
    result: JobResult,
    tracking: Tracking | None,
    *,
    as_json: bool,
) -> None:
    payload = {"location": "local", **local_job(space, job_id)}
    peek = next((item for item in peeks(space.project.state_dir) if item["job_id"] == job_id), None)
    if peek is not None:
        payload["peek_revealed_nothing"] = peek["revealed_nothing"]
    if tracking is not None:
        payload["hosted_job_id"] = tracking.hosted_job_id
        payload["recording_errors"] = tracking.errors
        payload["recording_retryable"] = tracking.retryable

    def text() -> None:
        _print_result(job_id, result, payload.get("summaries") or ())
        if payload.get("peek_revealed_nothing"):
            typer.echo(
                "This held-out run revealed nothing: every Trial errored before a verdict. "
                "It still counts as a peek.",
                err=True,
            )
        if result.stopped:
            typer.echo(result.stopped, err=True)
            typer.echo(
                "Next: plural auth login, or export a current PLURAL_API_KEY, then run "
                f"plural job rerun {job_id}",
                err=True,
            )
        if tracking is None:
            return
        if not tracking.errors:
            typer.echo(f"Recorded in the hosted project as Job {tracking.hosted_job_id}.")
            return
        typer.echo(
            f"Not every Trial reached hosted Job {tracking.hosted_job_id}, so it is marked failed:",
            err=True,
        )
        for error in dict.fromkeys(tracking.errors):
            typer.echo(f"  {error}", err=True)
        if tracking.retryable:
            typer.echo(f"Upload the rest with `plural job record {job_id}`.", err=True)

    emit(payload, as_json=as_json, text=text)
    if result.status in {"failed", "cancelled"}:
        raise typer.Exit(1)


def _concurrency(value: str) -> int | Literal["auto"]:
    if value.strip().lower() == "auto":
        return "auto"
    try:
        number = int(value)
    except ValueError:
        number = 0
    if number < 1:
        raise ProjectError(f"--concurrency {value!r}: expected auto or a number of at least 1.")
    return number


def _pace(plan: RunPlan) -> str:
    at_once = f"{plan.spec.concurrency} at a time"
    return f"{at_once} (auto: {plan.concurrency_reason})" if plan.concurrency_reason else at_once


def _progress(quiet: bool, total: int | None = None) -> Any:
    """Print each finished Trial with the Job's running tally.

    Trials finish out of order under concurrency; the tally is what is known so
    far, and the final aggregate applies the Benchmark's own scoring.
    """
    done = succeeded = failed = 0
    scores: list[float] = []

    def report(trial: TrialSpec, result: TrialResult) -> None:
        nonlocal done, succeeded, failed
        done += 1
        succeeded += result.status == "succeeded"
        failed += result.status == "failed"
        if result.score is not None:
            scores.append(result.score)
        if quiet:
            return
        score = "-" if result.score is None else f"{result.score:.3f}"
        mean = f"{sum(scores) / len(scores):.3f}" if scores else "-"
        count = f"{done}/{total}" if total else str(done)
        typer.echo(
            f"  [{count}] {trial.trial_id}  {trial.task_id}  {result.status}  score={score}"
            f"  | {succeeded} succeeded, {failed} failed, mean {mean}"
        )

    return report


def _plan_payload(plan: RunPlan) -> dict[str, Any]:
    return {
        "location": "local",
        "source": str(plan.source),
        "agent": plan.described,
        "model": plan.model,
        "harness": plan.harness,
        "concurrency": plan.spec.concurrency,
        "concurrency_reason": plan.concurrency_reason,
        "trials": [
            {"trial_id": item.trial_id, "task": item.task_id, "attempt": item.attempt}
            for item in plan.job.plan.trials
        ],
        "inputs": plan.pins,
    }


def _print_plan(payload: dict[str, Any]) -> None:
    typer.echo(
        f"Would run {payload['source']} with {payload['agent']} "
        f"({payload['model']}, harness {payload['harness']}) "
        f"{payload['location']}ly: {counted(len(payload['trials']), 'Trial')}, "
        f"{payload['concurrency']} at a time"
        + (f" (auto: {payload['concurrency_reason']})." if payload["concurrency_reason"] else ".")
    )
    rows(
        (
            (name, pin.get("revision") or pin.get("version", ""), pin["content_hash"][:19])
            for name, pin in payload["inputs"].items()
        ),
        ("input", "revision", "content hash"),
    )


def _agent_label(agent: str | None) -> str:
    """The Agent a Job ran, without the ``agent/`` prefix local records keep."""
    if not agent:
        return "—"
    return agent.removeprefix("agent/")


def _print_result(
    job_id: str, result: JobResult, summaries: Sequence[Mapping[str, Any]] = ()
) -> None:
    typer.echo(f"Job {job_id} {result.status}.")
    texts = {item["agent_name"]: item["text"] for item in summaries}
    for aggregate in ranked(result.aggregates):
        primary = aggregate.metrics.get(aggregate.primary_metric)
        ranked_on = (
            f"{aggregate.primary_metric} "
            + (
                "-"
                if primary is None or primary.mean is None
                else in_unit(primary.mean, primary.unit)
            )
            + (
                ""
                if primary is None
                else f" (over {primary.n} of {primary.total}, {primary.direction} is better)"
            )
            if aggregate.primary_metric != "score"
            else ""
        )
        if aggregate.agent_name in texts:
            line = ", ".join(item for item in (ranked_on, texts[aggregate.agent_name]) if item)
        elif not aggregate.scored:
            line = (
                f"{ranked_on}{', ' if ranked_on else ''}{counted(aggregate.count, 'Trial')}, "
                f"{aggregate.successes} finished without an error"
            )
        else:
            mean = "-" if aggregate.mean_score is None else f"{aggregate.mean_score:.3f}"
            line = (
                f"{ranked_on}{', ' if ranked_on else ''}mean score {mean} over "
                f"{counted(aggregate.count, 'Trial')}, "
                f"{aggregate.successes} finished without an error, "
                f"coverage {aggregate.coverage:.0%}"
            )
        if aggregate.pass_rate is not None:
            line += f"; pass rate {aggregate.pass_rate:.0%} of judged Trials"
        typer.echo(f"  {aggregate.agent_name}: {line}")
        for seat_line in _seat_lines(aggregate.model_dump(mode="json").get("seats") or {}):
            typer.echo(seat_line)
    verification = verification_text(verification_counts(trial.trust for trial in result.trials))
    if verification and not texts:
        typer.echo("  " + verification)
    for trial in result.trials:
        for seat in trial.seats:
            if seat.error_message:
                reason = seat.error_message.strip().splitlines()[0][:200]
                typer.echo(
                    f"! Trial {trial.receipt.trial_id}: seat {seat.seat} ({seat.agent_name}) "
                    f"failed, which counts as {seat.agent_name}'s failure: {reason}",
                    err=True,
                )
    for line in _reward_warnings(result.trials):
        typer.echo(f"! {line}", err=True)
    typer.echo(f"Details: plural job show {job_id}")


def score_cell(trial: Mapping[str, Any]) -> str:
    """A Trial's score as a table shows it: the score, ``not judged``, or ``-``.

    Returns:
        ``not judged`` for a finished Trial none of whose pass/fail or scale checks
        applied; ``-`` for one that has no score yet or failed.
    """
    score = trial.get("score")
    if score is not None:
        return f"{score:.3f}"
    return "not judged" if trial.get("status") == "succeeded" else "-"


def gates_cell(passed: bool | None) -> str:
    """Whether a Trial passed its gates: ``passed``, ``failed``, or ``-`` without one."""
    return "-" if passed is None else ("passed" if passed else "failed")


def ranked(aggregates: Iterable[AgentAggregate]) -> list[AgentAggregate]:
    """Leaderboard order: best on the primary metric first, Agents without a value last.

    A Benchmark's fixed opponents follow every ranked Agent.

    Returns:
        The aggregates, ranked.
    """
    items = list(aggregates)

    def key(item: AgentAggregate) -> tuple[bool, bool, float]:
        if item.primary is None:
            return (item.opponent, True, 0.0)
        spec = item.metrics.get(item.primary_metric)
        lower = spec is not None and spec.direction == "lower"
        return (item.opponent, False, item.primary if lower else -item.primary)

    return sorted(items, key=key)


def _seat_lines(seats: Mapping[str, Any]) -> list[str]:
    """One line per seat an Agent played: its mean score, metric means, and pass rate there.

    Returns:
        The lines, indented under the Agent's.
    """
    lines = []
    for seat, item in seats.items():
        mean = item.get("mean_score")
        parts = [f"score {'-' if mean is None else f'{mean:.2f}'}"] + [
            f"{name} {value:,.2f}" for name, value in (item.get("metrics") or {}).items()
        ]
        if item.get("pass_rate") is not None:
            parts.append(f"pass rate {item['pass_rate']:.0%}")
        lines.append(f"    as {seat}: {', '.join(parts)} ({counted(item['count'], 'Trial')})")
    return lines


def _reward_warnings(trials: Iterable[TrialResult]) -> list[str]:
    """One line per Verifier whose ``reward`` raised, across every Trial.

    Returns:
        The lines, in the order the Verifiers first failed.
    """
    steps: dict[str, int] = {}
    failed_trials: dict[str, int] = {}
    first: dict[str, str] = {}
    for trial in trials:
        for failure in trial.reward_failures:
            steps[failure.verifier] = steps.get(failure.verifier, 0) + failure.steps
            failed_trials[failure.verifier] = failed_trials.get(failure.verifier, 0) + 1
            first.setdefault(failure.verifier, failure.error)
    return [
        f"Verifier {name}'s reward raised on {counted(count, 'step')} in "
        f"{counted(failed_trials[name], 'Trial')}, which earned it no reward there: "
        f"{first[name]}"
        for name, count in steps.items()
    ]


def _print_job(payload: dict[str, Any]) -> None:
    job_id = payload.get("job_id") or payload.get("id")
    typer.echo(f"Job {job_id} ({payload['location']}) {payload.get('status')}")
    if payload.get("source"):
        typer.echo(f"  Source: {payload['source']}")
    if payload.get("model"):
        typer.echo(f"  Model:  {payload['model']} via {payload.get('harness')}")
    if payload.get("rerun_of_job_id"):
        typer.echo(f"  Rerun of job {payload['rerun_of_job_id']}")
    if payload.get("hosted_job_id"):
        typer.echo(f"  Recorded as hosted Job {payload['hosted_job_id']}")
    verification = payload.get("verification")
    if isinstance(verification, dict) and verification.get("text"):
        typer.echo(f"  Trust:  {verification['text']}")
    if payload.get("executor") == "client":
        client = payload.get("client_job_id")
        typer.echo("  Run by a client" + (f", as local Job {client}" if client else ""))
    progress = payload.get("progress")
    if progress:
        typer.echo(
            f"  Progress: {progress['finished']}/{progress['planned']} finished, "
            f"{progress['running']} running, {progress['succeeded']} succeeded, "
            f"{progress['failed']} failed"
            + (f", {progress['interrupted']} interrupted" if progress.get("interrupted") else "")
        )
    away = payload.get("detached")
    if isinstance(away, dict):
        typer.echo(
            f"  Detached: on {away['provider']} sandbox {away['sandbox_id']}, "
            f"last synced {away.get('synced_at') or 'never'}"
        )
        for item in payload.get("unfinished") or []:
            typer.echo(f"  Running: {item['trial_id']}{_run_position(item.get('run'))}")
    for item in payload.get("interrupted") or []:
        typer.echo(f"  Interrupted: {item['trial_id']}{_run_position(item.get('run'))}")
        if ((item.get("run") or {}).get("checkpoint") or {}).get("step") is not None:
            typer.echo(f"    Next: plural trial resume {item['trial_id']}")
    texts = {
        item["agent_name"]: item["text"]
        for item in payload.get("summaries") or []
        if isinstance(item, dict) and "agent_name" in item
    }
    for aggregate in payload.get("aggregates") or []:
        if not isinstance(aggregate, dict) or "agent_name" not in aggregate:
            continue
        if aggregate["agent_name"] in texts:
            typer.echo(f"  {aggregate['agent_name']}: {texts[aggregate['agent_name']]}")
            for line in _seat_lines(aggregate.get("seats") or {}):
                typer.echo(line)
            continue
        if not aggregate.get("scored", True):
            typer.echo(f"  {aggregate['agent_name']}: {counted(aggregate['count'], 'Trial')}")
            continue
        mean = aggregate.get("mean_score")
        typer.echo(
            f"  {aggregate['agent_name']}: mean score "
            f"{'-' if mean is None else f'{mean:.3f}'} over "
            f"{counted(aggregate['count'], 'Trial')}, "
            f"coverage {aggregate.get('coverage', 0):.0%}"
        )
    trials = payload.get("trials") or []
    if trials:
        scored = any(item.get("scored", True) for item in trials)
        rows(
            (
                (
                    item["trial_id"],
                    item.get("task") or "",
                    item.get("status"),
                    *((score_cell(item),) if scored else ()),
                    gates_cell(item.get("passed")),
                )
                for item in trials
            ),
            ("trial", "task", "status", *(("score",) if scored else ()), "gates"),
        )
    failed = [item for item in trials if item.get("error")]
    for item in failed:
        reason = str(item["error"]).strip().splitlines()[0][:200]
        typer.echo(f"  {item['trial_id']} failed: {reason}")
    if failed:
        typer.echo(f"Details: plural trial show {failed[0]['trial_id']}")


def _run_position(run: Any) -> str:
    """Where an unfinished Trial's journal stood: its clock, and the checkpoint to resume from."""
    if not isinstance(run, dict):
        return ""
    parts = []
    clock = run.get("clock") or {}
    if clock.get("now") is not None:
        parts.append(f"at sim time {clock['now']:g}")
    checkpoint = run.get("checkpoint") or {}
    if checkpoint.get("step") is not None:
        where = f"step {checkpoint['step']}"
        if checkpoint.get("sim_time") is not None:
            where += f", sim time {checkpoint['sim_time']:g}"
        parts.append(f"resumable from {where}")
    else:
        parts.append("no run checkpoint yet, so it can't be resumed")
    return " (" + "; ".join(parts) + ")"


def _print_trial(payload: dict[str, Any]) -> None:
    typer.echo(f"Trial {payload['trial_id']} ({payload['location']}) {payload.get('status')}")
    for label, key in (
        ("Job", "job_id"),
        ("Task", "task"),
        ("Score", "score"),
        ("Stopped", "stop_reason"),
        ("Seed", "seed"),
        ("Turns", "turns"),
        ("Cost (USD)", "cost_usd"),
        ("Error", "error"),
        ("Artifacts", "artifacts"),
        ("Logs", "logs"),
        ("Rerun of trial", "rerun_of_trial_id"),
    ):
        if payload.get(key) is not None:
            typer.echo(f"  {label + ':':<15} {payload[key]}")
    if payload.get("status") == "interrupted":
        typer.echo(f"  {'Interrupted:':<15} the runner stopped{_run_position(payload.get('run'))}")
        if ((payload.get("run") or {}).get("checkpoint") or {}).get("step") is not None:
            typer.echo(f"  Next: plural trial resume {payload['trial_id']}")
    if payload.get("verified"):
        typer.echo(f"  {'Trust:':<15} {payload['verified']}")
    for seat in payload.get("seats") or []:
        score = "-" if seat.get("score") is None else f"{seat['score']:.3f}"
        line = (
            f"  Seat {seat.get('seat')} ({seat.get('agent') or seat.get('agent_name')}): "
            f"score {score}, {counted(int(seat.get('steps') or 0), 'step')}"
        )
        error = seat.get("error") or seat.get("error_message")
        typer.echo(line + (f", failed: {str(error).strip()[:200]}" if error else ""))
    for verifier in payload.get("verifiers") or []:
        typer.echo(
            f"  Verifier {verifier.get('verifier_name')}: {verifier.get('status')} "
            f"score={verifier.get('score')}"
        )
        for line in verifier.get("evidence") or []:
            typer.echo(f"    - {line}")
    for failure in payload.get("reward_failures") or []:
        typer.echo(
            f"  Verifier {failure['verifier']}: reward raised on "
            f"{counted(failure['steps'], 'step')}: {failure['error']}"
        )
    for finding in payload.get("integrity") or []:
        typer.echo(f"  Integrity ({finding.get('code')}, not scored): {finding.get('message')}")
    for credential in payload.get("credentials") or []:
        scopes = ", ".join(credential.get("scopes") or []) or "no scopes listed"
        typer.echo(
            f"  Credential {credential.get('name')} for App {credential.get('app')}: "
            f"Agent {credential.get('agent')} {credential.get('agent_revision')} ({scopes}), "
            f"from {credential.get('source')}, {credential.get('fingerprint')}"
        )


def _print_hosted_reviews(items: list[dict[str, Any]]) -> None:
    if not items:
        typer.echo("No hosted reviews are waiting.")
        return
    rows(
        ((item.get("id"), item.get("trial_id"), item.get("verifier_name")) for item in items),
        ("assignment", "trial", "verifier"),
    )


def _print_event(event: Any) -> None:
    payload = event if isinstance(event, dict) else {}
    status = payload.get("status") or payload.get("kind") or ""
    trial = payload.get("trial_id") or ""
    typer.echo(
        f"{payload.get('sequence', ''):>5} {status:<16} {trial} {payload.get('message') or ''}"
    )


def _follow_local(space: Workspace, job_id: str, *, trial_id: str | None = None) -> None:
    from plural.execution.store import JobStore

    for event in JobStore(space.project.jobs_dir).events(job_id, follow=True):
        if trial_id is None or event.trial_id == trial_id:
            _print_event(event.model_dump(mode="json"))


def _follow_hosted(client: Client, job_id: str) -> None:
    for event in client.jobs.watch(job_id):
        _print_event(event)


def _local_result(space: Workspace, job_id: str) -> JobResult | None:
    path = space.project.jobs_dir / job_id / "result.json"
    return JobResult.model_validate_json(path.read_text("utf-8")) if path.is_file() else None
