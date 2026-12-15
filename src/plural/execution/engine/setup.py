"""Provision the Runtime and set up the Harness, the workspace and the App host."""

from __future__ import annotations

import asyncio
import contextlib
import fnmatch
import shlex
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

from plural.apps.daemon import MANAGED
from plural.common import ErrorCode, HarnessPackage
from plural.execution.apps import (
    WORKSPACE,
    AppHostSession,
    app_private_files,
    host_files,
    host_inputs,
    trial_key,
    verifier_sources,
)
from plural.execution.bootstrap import (
    RUNTIME_VERSION_VARIABLE,
    PluralDistribution,
    install_plural,
    missing_packages,
    needed_extras,
    needs_plural,
    prepare_requirements,
    resolve_distribution,
)
from plural.execution.engine.errors import ExecutionFailure
from plural.execution.engine.plan import _Attempt, _Player, _requirements, _runtime_image
from plural.execution.engine.policy import _refuse_shared_files
from plural.execution.inputs import resource_uploads
from plural.execution.policy import resolve_effective_policy
from plural.execution.seats import (
    SeatSetupError,
    prepare_seats,
    restore_workspace,
    seat_environment,
)
from plural.files import refusal
from plural.harness.retrieval import (
    materialize_package,
    reference_files,
    retrieve_archive,
    source_digest,
)
from plural.harness.runner import HarnessRunner
from plural.jobs import JobMode
from plural.mcp import TASK_RESOURCES
from plural.sandbox import (
    AppIsolation,
    CapabilityError,
    FileUpload,
    SandboxError,
    SandboxHandle,
    SandboxProvider,
)
from plural.sandbox.conformance import conformance_status, open_network_status
from plural.sandbox.egress import enforce_deny_list
from plural.snapshots import GitBundle
from plural.tasks import validate_task_state

if TYPE_CHECKING:
    from plural.execution.engine.trial import TrialRunner


"""What the gateway metered on a local Trial execution's key, or None."""
ISOLATION_REQUIRED = (
    "This Trial did not run: the sandbox could not keep the agent away from the graders.\n"
    "The image needs passwordless sudo and useradd, or start from Plural's base image:\n"
    "  image: ghcr.io/lastlabs-ai/plural-sandbox:py3.12\n"
    "To run anyway for a quick local check, set isolation: best_effort (results will be "
    "labelled isolation none)."
)


def _restore_inputs(self: TrialRunner) -> dict[str, Any]:
    """What the App host restores, with a diagnostic change's edits to step *k*."""
    checkpoint = self.checkpoint
    if checkpoint is None:
        return {}
    restore = checkpoint.restore_inputs()
    point = self._fork_point()
    if point is None:
        return {"restore": restore}
    return {
        "restore": {
            **restore,
            "observation": point.observation,
            "rendered": point.rendered,
            "forced": point.forced,
        },
        "oracles": point.oracles,
    }


async def _restore_workspace(
    self: TrialRunner,
    provider: SandboxProvider,
    handle: SandboxHandle,
    seat_users: Mapping[str, str | None] | None = None,
) -> None:
    """Put the checkpoint's workspace snapshot back, before the App host restores the Apps.

    A seat's folder is restored by the seat's own OS user, named in
    ``seat_users``, so the files in it are the seat's.

    Raises:
        ExecutionFailure: When the snapshot can't be read.
    """
    checkpoint = self.checkpoint
    if checkpoint is None or not checkpoint.workspace.commit:
        return
    bundle = self._checkpoint_bundle()
    if bundle is None:
        raise ExecutionFailure(
            ErrorCode.CONFIGURATION,
            f"The checkpoint after step {checkpoint.step} of Trial {checkpoint.trial_id} "
            "has a workspace snapshot, but its workspace.bundle is not on this machine, so "
            "the workspace can't be restored. Run it from the project that holds the Trial.",
        )
    try:
        entries = await asyncio.to_thread(GitBundle(bundle).entries, checkpoint.workspace.commit)
    except (OSError, RuntimeError) as exc:
        raise ExecutionFailure(
            ErrorCode.ENVIRONMENT_FAILED,
            f"Could not read the checkpoint's workspace snapshot: {exc}",
        ) from exc
    try:
        await restore_workspace(provider, handle, entries, seat_users or {})
    except SeatSetupError as exc:
        raise ExecutionFailure(
            ErrorCode.ENVIRONMENT_FAILED, f"Could not restore the workspace: {exc}"
        ) from exc


def _snapshot_ignore(self: TrialRunner, players: Sequence[_Player]) -> list[str]:
    """What a workspace snapshot leaves out.

    The Job's resources, the Harnesses' own files, and the Apps' private
    files, which the host can read and the Agent never may.
    """
    ignored: list[str] = ["resources/"]
    for name in app_private_files(self.task.environment):
        # A recordings entry may name a folder.
        ignored.extend((f"environment/{name}", f"environment/{name}/"))
    for player in players:
        source = player.source
        if source is None or not Path(source).is_dir():
            continue
        prefix = player.stage.removeprefix("/workspace/").strip("/")
        # Python's bytecode for the Harness's own modules, written as it loads.
        ignored.append(f"{prefix}/__pycache__/")
        for path in Path(source).rglob("*"):
            if path.is_file():
                ignored.append(f"{prefix}/{path.relative_to(source).as_posix()}")
    return ignored


async def _preflight_harness(
    self: TrialRunner, provider: SandboxProvider, package: HarnessPackage
) -> None:
    agent = self.agent
    manifest = package.definition
    if manifest.implementation != "runnable":
        raise ExecutionFailure(ErrorCode.CONFIGURATION, "Harness is not runnable")
    if not any(fnmatch.fnmatchcase(agent.model, item) for item in manifest.supported_models):
        raise CapabilityError(f"Harness {manifest.name!r} does not support model {agent.model!r}")
    if self.job_spec.mode is JobMode.TRAIN and not manifest.supports_tito:
        raise ExecutionFailure(
            ErrorCode.TITO_UNSUPPORTED,
            f"train mode requires exact TITO capture; Harness {manifest.name!r} "
            "does not declare supports_tito",
        )
    declared = await provider.capabilities()
    resolve_effective_policy(
        environment=self.task.environment,
        agent=agent.agent,
        grant=self.spec.harness_grant,
        project=self.project_policy,
        provider=declared,
        requested_target=self.task.environment.runtime.requested_target,
    )
    await provider.preflight(_requirements(self.task, package))
    packages = self.task.environment.runtime.packages.python
    if provider.name == "local" and packages:
        missing = missing_packages(packages)
        if missing:
            quoted = " ".join(shlex.quote(item) for item in missing)
            raise ExecutionFailure(
                ErrorCode.CONFIGURATION,
                "The Environment needs Python packages this Python does not have: "
                f"{', '.join(missing)}. The local Runtime installs nothing, so install "
                f"them into {sys.executable}, such as with `pip install {quoted}`.",
            )
    if agent.external is not None:
        return
    source = materialize_package(package)
    if (
        source is not None
        and package.source.digest is not None
        and source_digest(source) != package.source.digest
    ):
        raise ValueError(f"Harness source lock mismatch for {agent.name!r}")


def _plural_distribution(
    self: TrialRunner, provider: SandboxProvider, package: HarnessPackage
) -> PluralDistribution | None:
    """The Plural a non-local sandbox needs for this Trial, and the
    Environment's packages, if it runs Plural code or installs any."""
    packages = self.task.environment.runtime.packages.python
    # A tool kit runs Plural's own code, with its pinned renderer, in the sandbox.
    toolkits = bool(self.agent.harness_config.get("toolkits"))
    if provider.name == "local" or not (
        packages or needs_plural(self.task, package) or self._wants_host() or toolkits
    ):
        return None
    extras = (*needed_extras(self.task), *(("files",) if toolkits else ()))
    return resolve_distribution(self.environ.get(RUNTIME_VERSION_VARIABLE), extras, packages)


async def _stage_environment(
    self: TrialRunner, provider: SandboxProvider, handle: SandboxHandle
) -> Sequence[FileUpload]:
    """Upload the Environment's source and files, and the Task's.

    Returns:
        The files under ``/workspace/resources``.
    """
    source = self.task.environment.source
    root = None
    if source is not None:
        if source.kind == "oci":
            raise ExecutionFailure(
                ErrorCode.CONFIGURATION, "OCI Environment source staging is unsupported"
            )
        root = (
            Path(source.uri).expanduser().resolve()
            if source.kind == "local"
            else retrieve_archive(source.uri, source.digest or "")
        )
        if source.digest is not None and source_digest(root) != source.digest:
            raise ValueError("Environment source lock mismatch")
        await provider.upload_files(
            handle, self._environment_uploads(root), root="/workspace/environment"
        )
    uploads = await asyncio.to_thread(
        resource_uploads,
        self.task.environment.resources,
        self.task.resources,
        root,
        self.resource_resolvers,
    )
    await asyncio.to_thread(_refuse_task_files, uploads)
    await provider.upload_files(handle, uploads, root="/workspace/resources")
    if self.task.state:
        validate_task_state(
            task_id=self.task.task_id,
            environment=self.task.environment,
            state=self.task.state,
        )
    return uploads


def _refuse_task_files(uploads: Sequence[FileUpload]) -> None:
    """Fail the Trial as the Task's error when the model gateway refuses one of its files.

    Raises:
        ExecutionFailure: ``task_error``, before the Agent runs, so the
            refusal never counts against it.
    """
    for upload in uploads:
        if not upload.path.startswith(f"{TASK_RESOURCES}/"):
            continue
        refused = refusal(upload.path.removeprefix(f"{TASK_RESOURCES}/"), upload.data)
        if refused is not None:
            raise ExecutionFailure(
                ErrorCode.TASK_ERROR,
                f"The model gateway refuses this Task's {refused}. This is the Task's error, "
                "not the Agent's; `plural task validate` finds it before a run.",
            )


def _environment_uploads(self: TrialRunner, root: Path) -> list[FileUpload]:
    """The Environment's source files, without any Verifier's code or reference.

    The Agent can read the Environment's workspace, so a Verifier or a
    reference policy kept in the same folder is left out.

    Returns:
        The files to upload.

    Raises:
        ExecutionFailure: When an App's own file is also a Verifier's.
        ValueError: When the source holds a symlink.
    """
    root = root.resolve()
    hidden = [path for path in verifier_sources(self.task) if path.is_relative_to(root)]
    hidden.extend(root / name for name in reference_files(root))
    _refuse_shared_files(self.task, root)
    uploads: list[FileUpload] = []
    for path in sorted(root.rglob("*")):
        if path.is_symlink():
            raise ValueError(f"bundle contains a symlink: {path.relative_to(root)}")
        if not path.is_file() or any(path == item or path.is_relative_to(item) for item in hidden):
            continue
        uploads.append(
            FileUpload(
                path=path.relative_to(root).as_posix(),
                data=path.read_bytes(),
                mode=path.stat().st_mode & 0o777,
            )
        )
    return uploads


async def _provision(self: TrialRunner, attempt: _Attempt) -> SandboxHandle:
    task, package, players, provider = (
        attempt.task,
        attempt.package,
        attempt.players,
        attempt.provider,
    )
    async with attempt.phase("agent_setup"):
        for player in players:
            if player is players[0] or player.package is not players[0].package:
                await self._preflight_harness(provider, player.package)
            if player.binding.external is None:
                player.source = materialize_package(player.package)
        requirements = _requirements(task, package)
        if any(
            _runtime_image(_requirements(task, item.package)) != _runtime_image(requirements)
            for item in players
        ):
            raise ExecutionFailure(
                ErrorCode.CONFIGURATION,
                "The seats' Harnesses need different Runtime images, but every seat "
                "of a Trial runs in one Runtime. Give their Agents Harnesses that "
                "share one.",
            )
    requirements = await self._execution_requirements(
        provider, task, requirements, attempt.execution_id
    )
    attempt.sandbox_requirements = requirements
    attempt.requirements = requirements
    distribution = self._plural_distribution(provider, package)
    attempt.distribution = distribution
    self._hosted = self._wants_host()
    external = [item.binding.name for item in players if item.binding.external is not None]
    if requirements.network_denylist and external:
        raise ExecutionFailure(
            ErrorCode.CONFIGURATION,
            f"Agent {external[0]!r} runs as its own service, so the Runtime's deny list "
            "can't hold it. Use network: allowlist or public for an External Agent.",
        )
    checkpoint = self.checkpoint
    if checkpoint is not None:
        apps = task.environment.apps
        # A live segment refreshes an App whose State lives outside instead of restoring it.
        live_problem = "; ".join(
            problem
            for item in apps
            if not item.external_state and (problem := item.restore_problem)
        )
        environment_problem = (
            live_problem or None if self.live is not None else task.environment.fork_problem
        )
        problem = environment_problem or (
            None
            if self._hosted
            else "its Agent runs as its own service, with no App host to restore"
        )
        if problem:
            raise ExecutionFailure(
                ErrorCode.CONFIGURATION,
                f"This Trial starts from step {checkpoint.step} of Trial "
                f"{checkpoint.trial_id}, but its Environment can't be restored: {problem}.",
            )
    async with attempt.phase("environment_setup"):
        if distribution is not None:
            requirements = await prepare_requirements(provider, requirements, distribution)
            attempt.requirements = requirements
        handle = await provider.create(requirements)
    self._active[(provider.name, handle.sandbox_id)] = handle
    attempt.sandbox = handle
    attempt.conformance = await conformance_status(provider)
    if requirements.network_denylist:
        attempt.open_network_conformance = await open_network_status(provider)
    self.store.emit(
        self.spec.job_id,
        "environment_ready",
        "running",
        trial_id=self.spec.trial_id,
        execution_id=attempt.execution_id,
        data={"provider": provider.name, "image": handle.image_identity},
    )
    return handle


async def _enforce_deny_list(
    provider: SandboxProvider, handle: SandboxHandle, attempt: _Attempt, isolation: AppIsolation
) -> None:
    """Route every Agent user's traffic through the egress proxy, before any of it runs.

    Raises:
        ExecutionFailure: When the sandbox can't enforce the list, so the
            Trial doesn't run with an Agent that could reach a denied host.
    """
    requirements = attempt.requirements
    assert requirements is not None
    users = [player.user for player in attempt.players]
    if isolation.app_user is None or any(user == isolation.app_user for user in users):
        raise ExecutionFailure(
            ErrorCode.ENVIRONMENT_FAILED,
            f"Runtime {provider.name} gave the Agent no OS user apart from the App host, so "
            "it can't keep the deny list on the Agent alone. Use a Daytona Runtime whose "
            "image has passwordless sudo and useradd, or use network: allowlist.",
        )
    try:
        await enforce_deny_list(provider, handle, users=users, hosts=requirements.network_denylist)
    except SandboxError as exc:
        raise ExecutionFailure(ErrorCode.ENVIRONMENT_FAILED, str(exc)) from exc
    attempt.egress_enforced = True


async def _setup(self: TrialRunner, attempt: _Attempt, handle: SandboxHandle) -> None:
    task, players, provider = attempt.task, attempt.players, attempt.provider
    requirements, distribution, host_env = (
        attempt.requirements,
        attempt.distribution,
        attempt.host_env,
    )
    assert requirements is not None
    async with attempt.phase("agent_setup"):
        for player in players:
            if player.source is not None:
                await provider.upload_bundle(handle, player.source, root=player.stage)
    async with attempt.phase("environment_setup"):
        staged_files = await self._stage_environment(provider, handle)
        self._resource_files = {item.path: item.data for item in staged_files}
        if distribution is not None:
            plural_env = await install_plural(
                provider, handle, distribution, network=requirements.network
            )
            for player in players:
                player.env.update(plural_env)
            host_env.update(plural_env)
    # Setup runs as root, so it runs before any App secret, seat token, or
    # other seat's file is in the Runtime for it to read.
    async with attempt.phase("agent_setup"):
        for player in players:
            await HarnessRunner(provider).setup(
                handle,
                player.package.definition,
                self._run_request(task, player).model_copy(update={"workspace": player.stage}),
                env=player.env,
                timeout_seconds=task.environment.limits.max_seconds,
            )
    async with attempt.phase("environment_setup"):
        if self._hosted:
            try:
                staged = host_files(task, rewards=self.job_spec.mode is JobMode.TRAIN)
            except ValueError as exc:
                raise ExecutionFailure(ErrorCode.CONFIGURATION, str(exc)) from exc
            isolation = await provider.isolate_apps(handle)
            if isolation.app_user is None and requirements.isolation == "required":
                raise ExecutionFailure(ErrorCode.ENVIRONMENT_FAILED, ISOLATION_REQUIRED)
            if self.agent_user is not None and not self.seat_names:
                isolation = await provider.isolate_agent(handle, self.agent_user, isolation)
                if isolation.agent_user != self.agent_user:
                    raise ExecutionFailure(
                        ErrorCode.ENVIRONMENT_FAILED,
                        f"Runtime {provider.name} could not run Agent "
                        f"{self.spec.agent_name!r} as an OS user of its own, apart from "
                        "the run's other Agents, so its segment did not start.",
                    )
            await provider.upload_files(handle, staged, root=WORKSPACE)
            isolated = self._seats_isolated(task)
            if self.seat_names:
                seat_users = (
                    await provider.isolate_seats(handle, self.seat_names) if isolated else {}
                )
                for player in players:
                    player.user = seat_users.get(str(player.seat)) or (isolation.agent_user)
                try:
                    separated = await prepare_seats(
                        provider,
                        handle,
                        {str(item.seat): item.user for item in players},
                        shared=(WORKSPACE, "/workspace/resources"),
                    )
                except SeatSetupError as exc:
                    raise ExecutionFailure(ErrorCode.ENVIRONMENT_FAILED, str(exc)) from exc
                if isolated and not separated:
                    raise ExecutionFailure(
                        ErrorCode.ENVIRONMENT_FAILED,
                        f"Runtime {provider.name} could not give each seat an "
                        "OS user of its own that cannot read another seat's "
                        "folder, so the party did not play. Docker and Daytona "
                        "can; a Daytona image needs passwordless sudo and "
                        "useradd.",
                    )
                attempt.seat_isolation = "os_user" if isolated else "none"
            else:
                players[0].user = isolation.agent_user
            if requirements.network_denylist:
                await _enforce_deny_list(provider, handle, attempt, isolation)
            await self._restore_workspace(
                provider,
                handle,
                {str(item.seat): item.user for item in players} if self.seat_names else None,
            )
            host = AppHostSession(
                provider,
                handle,
                env=host_env,
                token=attempt.control,
                isolation=isolation,
                private_files=app_private_files(task.environment),
            )
            attempt.host = host
            await host.start(
                secrets=attempt.app_secrets,
                inputs={
                    **host_inputs(task, seed=attempt.seed),
                    "trial_key": trial_key(
                        run_id=self.job_spec.run_id,
                        job_id=self.spec.job_id,
                        trial_id=self.spec.trial_id,
                        agent=self.spec.agent_name,
                        task=self.spec.task_id,
                        live=self.live is not None,
                    ),
                    "workspace": "/workspace",
                    "snapshot_mib": task.environment.limits.workspace_snapshot_mib,
                    "snapshot_ignore": self._snapshot_ignore(players),
                    **self._restore_inputs(),
                    **(
                        {
                            "live": {
                                "speed": self.live.speed,
                                "origin": self.live.origin,
                                "measure_every_seconds": self.live.measure_every_seconds,
                            }
                        }
                        if self.live is not None
                        else {}
                    ),
                },
                seats={str(item.seat): str(item.token) for item in players if item.seat},
            )
            attempt.app_isolation = "os_user" if host.isolated else "none"
            self._live = (provider, handle, host, players[0])
            if not host.isolated and requirements.isolation == "required":
                raise ExecutionFailure(ErrorCode.ENVIRONMENT_FAILED, ISOLATION_REQUIRED)
            if not self.seat_names:
                await provider.open_workspace(
                    handle,
                    isolation,
                    ("/workspace/harness", WORKSPACE, "/workspace/resources"),
                )
            elif not isolated:
                # Isolated seats share these read-only, so none can leave
                # another a file outside the Apps; shared seats may.
                await provider.open_workspace(
                    handle, isolation, (WORKSPACE, "/workspace/resources")
                )
            for player in players:
                player.env[MANAGED] = "1"
    for player in players:
        if player.seat is not None:
            player.env.update(seat_environment(player.seat, str(player.token)))
    request = self._run_request(task, players[0])
    self.store.emit(
        self.spec.job_id,
        "running",
        "running",
        trial_id=self.spec.trial_id,
        execution_id=attempt.execution_id,
        data={
            "task_id": task.task_id,
            "mode": self.job_spec.mode.value,
            "capability_denials": list(request.capability_denials),
        },
        message=(
            "Environment denied harness tools; Trial continues"
            if request.capability_denials
            else ""
        ),
    )
    with contextlib.suppress(OSError):
        self._open_stream(attempt, handle)


async def _teardown(self: TrialRunner, attempt: _Attempt, handle: SandboxHandle) -> None:
    provider = attempt.provider
    await self._close_stream()
    self._active.pop((provider.name, handle.sandbox_id), None)
    async with attempt.phase("cleanup"):
        try:
            if attempt.host is not None:
                await attempt.host.stop()
        finally:
            await provider.destroy(handle)
