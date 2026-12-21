"""A project's live Benchmark as a Job: every roster Agent on every Task, once.

:func:`start_live` starts one in the hosted project, which keeps its sandbox
running through each session and restarts it each morning and after any
crash. :func:`run_hosted_live` is what that sandbox runs.
"""

from __future__ import annotations

import asyncio
import sys
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from plural.agents import Agent
from plural.credentials import CredentialBinding, describe_unbound, live_required, unbound
from plural.hosted import Client
from plural.jobs import Job, JobSpec
from plural.project.layout import AGENT, BENCHMARK, Project, ProjectError, ResourceRef
from plural.project.resources import Workspace
from plural.project.runs import RunPlan, pinned_inputs
from plural.sandbox import NetworkMode
from plural.sandbox.detached import SANDBOX_FILE, DetachedSandbox, sandbox_json
from plural.tasks import Benchmark


def live_benchmark(workspace: Workspace, benchmark: str) -> Benchmark | None:
    """The project's Benchmark ``benchmark``, when it is live.

    Returns:
        The Benchmark, or ``None`` when it has no ``live:`` section.
    """
    loaded = workspace.load(ResourceRef(BENCHMARK.name, benchmark)).value
    return loaded if isinstance(loaded, Benchmark) and loaded.live is not None else None


def live_job(
    workspace: Workspace, benchmark: str, *, run_id: str | None = None
) -> tuple[Benchmark, list[Agent], Job]:
    """Load a live Benchmark and its roster.

    Returns:
        The Benchmark, the roster's Agents in roster order, and the Job.

    Raises:
        ProjectError: When the Benchmark is not live.
    """
    loaded = live_benchmark(workspace, benchmark)
    if loaded is None or loaded.live is None:
        raise ProjectError(
            f"Benchmark {benchmark!r} is not live. A live run needs a Benchmark with a live: "
            "section naming its schedule and roster."
        )
    agents = [workspace.load(ResourceRef(AGENT.name, name)).value for name in loaded.live.roster]
    job = Job(
        loaded,
        agents=agents,
        attempts=1,
        concurrency=max(1, len(agents) * len(loaded.tasks)),
        catalog=workspace.catalog,
    )
    job.spec = job.spec.model_copy(update={"run_id": run_id or uuid.uuid4().hex})
    job.plan = job.spec.plan(workspace.catalog)
    return loaded, agents, job


def live_spec(root: Path, benchmark: str, *, run_id: str | None = None) -> JobSpec:
    """The Job spec of the live Benchmark ``benchmark`` in the project at ``root``.

    Returns:
        The spec.
    """
    _, _, job = live_job(Workspace(Project.at(root)), benchmark, run_id=run_id)
    return job.spec


def plan_live(workspace: Workspace, benchmark: str, *, run_id: str | None = None) -> RunPlan:
    """A live Benchmark's Job as a run plan, pinning the Benchmark and every roster Agent.

    Returns:
        The plan.
    """
    loaded, agents, job = live_job(workspace, benchmark, run_id=run_id)
    assert loaded.live is not None
    source = ResourceRef(BENCHMARK.name, benchmark)
    inputs = workspace.dependency_order(
        [source, *(ResourceRef(AGENT.name, name) for name in loaded.live.roster)]
    )
    return RunPlan(
        source=source,
        agents=tuple(agents),
        agent_ref=None,
        inputs=inputs,
        job=job,
        pins=pinned_inputs(workspace, inputs),
    )


def required_credentials(benchmark: Benchmark) -> list[str]:
    """Every credential a live Benchmark's roster must have bound before it starts.

    Returns:
        The names, sorted.
    """
    assert benchmark.live is not None
    environments = [task._environment_definition() for task in benchmark.tasks]
    return live_required(environments, benchmark.live.credentials)


def refuse_unbound(benchmark: Benchmark, bindings: Sequence[CredentialBinding]) -> None:
    """Refuse a binding for an Agent off the roster, or a roster Agent left unbound.

    Raises:
        ProjectError: Naming each problem.
    """
    assert benchmark.live is not None
    roster = list(benchmark.live.roster)
    strangers = sorted({item.agent for item in bindings} - set(roster))
    if strangers:
        raise ProjectError(
            f"--credential names {', '.join(strangers)}, which "
            f"{'is' if len(strangers) == 1 else 'are'} not on Benchmark {benchmark.name}'s "
            f"roster: {', '.join(roster)}."
        )
    seen: set[tuple[str, str]] = set()
    for item in bindings:
        if (item.agent, item.name) in seen:
            raise ProjectError(f"--credential binds {item.agent}:{item.name} twice.")
        seen.add((item.agent, item.name))
    message = describe_unbound(unbound(roster, required_credentials(benchmark), bindings))
    if message:
        raise ProjectError(message)


def binding_payload(bindings: Sequence[CredentialBinding]) -> list[dict[str, str]]:
    """Bindings as the hosted API takes them: names only.

    Returns:
        One ``{agent, name, hosted}`` object per binding.
    """
    return [{"agent": item.agent, "name": item.name, "hosted": item.hosted} for item in bindings]


def refuse_unsaved(client: Client, bindings: Sequence[CredentialBinding]) -> None:
    """Refuse a binding to a hosted credential you have not saved.

    Raises:
        ProjectError: Naming each one.
    """
    saved = {str(item.get("name")) for item in client.credentials.list()}
    absent = sorted({item.hosted for item in bindings} - saved)
    if absent:
        raise ProjectError(
            f"You have no saved credential named {', '.join(absent)}. Save each with "
            "`plural secret set NAME --for agent`, then try again."
        )


@dataclass(frozen=True)
class LiveStart:
    """A live run the hosted project now keeps running."""

    job_id: str
    hosted_job_id: str
    live_run_id: str
    state: str
    next_open: str | None


def start_live(
    workspace: Workspace,
    client: Client,
    benchmark: str,
    bindings: Sequence[CredentialBinding],
    *,
    environ: Mapping[str, str],
) -> LiveStart:
    """Start a live Benchmark in the hosted project.

    The bindings name hosted credentials, saved with ``plural secret set NAME
    --for agent``; no value passes through here. The Benchmark and its roster
    must already be pushed, so the hosted Job pins them. The hosted project
    gets a bundle of the project to start each sandbox from, and the sandbox's
    network, and keeps the run going from then on.

    Returns:
        The run.

    Raises:
        ProjectError: When the Benchmark is not live, a credential is unbound,
            or a hosted credential is missing.
    """
    from plural.project import detach
    from plural.project.runs import planned_record, submit_client_job

    loaded = live_benchmark(workspace, benchmark)
    if loaded is None:
        raise ProjectError(f"Benchmark {benchmark!r} is not live.")
    refuse_unbound(loaded, bindings)
    refuse_unsaved(client, bindings)
    plan = plan_live(workspace, benchmark)
    detach.refuse_runtimes(plan)
    spec, record = planned_record(workspace, plan)
    client_job = submit_client_job(workspace, client, spec, record)
    network, hosts = detach.sandbox_network(plan, environ)
    sandbox = DetachedSandbox(
        provider="daytona",
        provider_version="live",
        network=network,
        network_allowlist=hosts,
        network_denylist=detach.sandbox_denylist(plan) if network is NetworkMode.PUBLIC else (),
    )
    extra = {
        **detach.recording_files(
            workspace.project.binding_path.read_bytes(),
            client_job.job_id,
            client_job.agents,
            spec.agents,
        ),
        SANDBOX_FILE: sandbox_json(sandbox),
    }
    client.jobs.live_bundle(client_job.job_id, detach.live_bundle(workspace, extra))
    assert spec.run_id is not None
    answer = client.jobs.live_start(
        client_job.job_id,
        run_id=spec.run_id,
        credentials=binding_payload(bindings),
        sandbox={"image": detach.IMAGE, "network": network.value, "allowlist": list(hosts)},
    )
    return LiveStart(
        job_id=spec.job_id,
        hosted_job_id=client_job.job_id,
        live_run_id=str(answer.get("id") or ""),
        state=str(answer.get("state") or "scheduled"),
        next_open=str(answer["next_open"]) if answer.get("next_open") else None,
    )


def run_hosted_live(
    workspace: Workspace, client: Client, live_run_id: str, *, environ: Mapping[str, str]
) -> Any:
    """Run a hosted live run in this sandbox until its session closes or it stops.

    The hosted project started this sandbox with a key for the run's Job alone.
    Each Trial resumes from its last checkpoint there, so a sandbox started
    after a crash, or the next morning, picks up where the last one left off.

    It runs as root. Each roster Agent's Harness runs as its own OS user, whose
    Trial folders only it and the App host can enter and whose Volume, at
    ``/memory/<agent>``, only it can read, and which starts from the project's
    ``memory/`` folder. The deny list is installed for every one of those users
    before any segment runs.

    Returns:
        The runner's :class:`~plural.live.LiveResult`.

    Raises:
        ProjectError: When the project was packaged for another run, or the
            sandbox can't give each Agent an OS user of its own.
    """
    from plural.execution.report import HostedTracker
    from plural.execution.store import JobStore
    from plural.live.hosted import HostedCheckpoints, HostedControl, HostedSink
    from plural.live.network import install_open_network
    from plural.live.runner import LiveRunner
    from plural.live.users import make_users, roster_users
    from plural.live.volumes import SEED_FOLDER, SharedVolume, seed_volume
    from plural.project import detach
    from plural.project.runs import planned_record
    from plural.sandbox.detached import install, read_sandbox
    from plural.sandbox.models import SandboxError
    from plural.volumes import MEMORY_MOUNT, HostedVolumeStore

    run = client.request("GET", f"/live-runs/{live_run_id}")
    sandbox = read_sandbox(workspace.project.root)
    if sandbox is None:
        raise ProjectError("This project was not packaged for a live run's sandbox.")
    # The App host, holding the credentials, and the Agent run as separate OS users.
    install(sandbox, environ)
    plan = plan_live(workspace, str(run["benchmark"]), run_id=str(run["run_id"]))
    spec, _ = planned_record(workspace, plan)
    hosted_job_id, hosted_agents = detach.read_recording(workspace.project.root, spec.agents)
    if str(run.get("job_id")) != hosted_job_id:
        raise ProjectError(f"This project was packaged to record Job {hosted_job_id}.")
    store = JobStore(workspace.project.jobs_dir)
    tracker = HostedTracker(
        client,
        store,
        spec,
        spec.plan(workspace.catalog),
        hosted_job_id,
        agents=hosted_agents,
        on_error=_log_reporting_error,
    )
    store.on_event = tracker.observe
    assert spec.live is not None
    users = roster_users(spec.live.roster)
    try:
        uids = make_users(users.values())
    except SandboxError as exc:
        raise ProjectError(
            f"{exc} A live run gives each Agent an OS user of its own, so it didn't start."
        ) from exc
    volumes = HostedVolumeStore(client)
    memory = {
        binding.name: SharedVolume(
            volumes,
            volume_id=volumes.create_volume(
                # One memory per Agent per live run: two arenas never share it.
                f"{binding.name}-memory-{live_run_id}",
                agent_id=hosted_agents[binding.name][0] if binding.name in hosted_agents else None,
                live_run_id=live_run_id,
            ),
            root=Path(MEMORY_MOUNT) / binding.name,
            owner_uid=uids[users[binding.name]],
        )
        for binding in spec.agents
        if binding.agent.volume and binding.name in users
    }
    for volume in memory.values():
        seed_volume(volume, workspace.project.root / SEED_FOLDER)
    runner = LiveRunner(
        spec,
        control=HostedControl(client, live_run_id),
        sink=HostedSink(tracker),
        checkpoints=HostedCheckpoints(client, live_run_id),
        exit_when_closed=True,
        store=store,
        catalog=workspace.catalog,
        environ=dict(environ),
        gateway_usage=tracker.gateway_usage,
        stream_records=True,
        volumes=memory,
        agent_users=users,
    )

    async def main() -> Any:
        await install_open_network(plan, uids.values())
        return await runner.run_live()

    try:
        return asyncio.run(main())
    finally:
        # Never cancelled: the hosted Job goes on in the next sandbox.
        tracker.close()


def _log_reporting_error(message: str) -> None:
    """Write a failure to send the run's record to the sandbox's log, where its owner looks."""
    print(
        f"plural: the run's record didn't reach the platform: {message}",
        file=sys.stderr,
        flush=True,
    )


__all__ = [
    "LiveStart",
    "binding_payload",
    "live_benchmark",
    "live_job",
    "live_spec",
    "plan_live",
    "refuse_unbound",
    "refuse_unsaved",
    "required_credentials",
    "run_hosted_live",
    "start_live",
]
