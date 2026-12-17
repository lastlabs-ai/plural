"""The Runtime inside a detached or live run's sandbox, with the App host kept apart.

A detached run (``plural run --detach``) and a live run play every Trial inside
one Daytona sandbox. An Environment there says ``runtime: daytona``, where its
Agent runs, and the Trial runs in that sandbox rather than starting another; one
that says ``local`` runs there too. There, unlike on a person's machine, Plural can make OS
users: the App host runs as one and the Agent as another, as in any Daytona
sandbox, so the Agent can't read the Apps, their secrets, or the Verifiers. The
sandbox's network was enforced and its image chosen when it was created, so a
Trial reports that sandbox, not the local Runtime, and its isolation is the
one any Trial in such a sandbox gets.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from plural.common import FrozenModel
from plural.sandbox.daytona import (
    _CREATE_SEAT_USERS,
    _CREATE_USERS,
    _OPEN_WORKSPACE,
    AGENT_USER,
    APP_USER,
    SEAT_USER,
)
from plural.sandbox.egress import EgressEnforcement, install_local
from plural.sandbox.local import LocalProvider, resolve_local_command
from plural.sandbox.models import (
    AppIsolation,
    CapabilityError,
    ExecRequest,
    ExecResult,
    NetworkMode,
    ProviderCapabilities,
    SandboxCapability,
    SandboxError,
    SandboxHandle,
    SandboxRequirements,
)

SANDBOX_FILE = ".plural/detached-sandbox.json"
"""In a detached run's project: the sandbox it runs in, as the launching machine created it."""


class DetachedSandbox(FrozenModel):
    """The sandbox a detached run plays its Trials in.

    Attributes:
        provider: The provider that created it, such as ``"daytona"``.
        provider_version: That provider's version, which keys its conformance report.
        image_identity: The image it started from, as the provider reported it.
        network: The network mode it was created with.
        network_allowlist: The hosts it may reach, with ``allowlist``.
        network_denylist: On a ``public`` sandbox, the expanded hosts its Agent
            users can't reach: every deny list of the Job's Environments. Plural
            enforces it in the sandbox for the Trials that deny hosts.
        conformance: The launching machine's conformance report for the provider
            at that version, if it had one.
    """

    provider: str
    provider_version: str
    image_identity: str | None = None
    network: NetworkMode = NetworkMode.PUBLIC
    network_allowlist: tuple[str, ...] = ()
    network_denylist: tuple[str, ...] = ()
    conformance: dict[str, Any] | None = None


def read_sandbox(root: Path) -> DetachedSandbox | None:
    """The sandbox a detached project runs in, or None when it isn't detached.

    Returns:
        It, as the launching machine recorded it.
    """
    path = root / SANDBOX_FILE
    if not path.is_file():
        return None
    return DetachedSandbox.model_validate_json(path.read_text("utf-8"))


class DetachedProvider(LocalProvider):
    """The local Runtime in a detached run's sandbox, with OS users for the App host and Agent.

    Commands for a user run through ``sudo``, as on Daytona. Each Trial's
    folder is open to those users to pass through, its workspace to write in
    (sticky, so neither can remove the other's files), and nothing above it.
    """

    def __init__(self, sandbox: DetachedSandbox, *, base_dir: Path | None = None) -> None:
        super().__init__(base_dir=base_dir)
        self.sandbox = sandbox
        self._egress = asyncio.Lock()

    @property
    def sandbox_provider(self) -> str:
        return self.sandbox.provider

    async def version(self) -> str:
        return self.sandbox.provider_version

    async def capabilities(self) -> ProviderCapabilities:
        """Local controls, plus the network the sandbox was created with."""
        local = await super().capabilities()
        enforced = {
            NetworkMode.NONE: {SandboxCapability.NETWORK_NONE, SandboxCapability.NETWORK_ALLOWLIST},
            NetworkMode.ALLOWLIST: {SandboxCapability.NETWORK_ALLOWLIST},
        }.get(self.sandbox.network, set())
        if self.sandbox.network is NetworkMode.PUBLIC and self.sandbox.network_denylist:
            enforced = {SandboxCapability.NETWORK_DENYLIST}
        return local.model_copy(
            update={
                "capabilities": local.capabilities | enforced,
                "reason": f"the local Runtime inside a {self.sandbox.provider} sandbox",
            }
        )

    async def create(self, requirements: SandboxRequirements) -> SandboxHandle:
        """A Trial's folder in the sandbox, behind the network the sandbox enforces.

        Raises:
            CapabilityError: When the Trial asks for a network the sandbox doesn't keep.
        """
        outer = self.sandbox.network
        asked = requirements.network
        if asked is NetworkMode.ALLOWLIST and outer is NetworkMode.ALLOWLIST:
            wider = sorted(
                set(requirements.network_allowlist) - set(self.sandbox.network_allowlist)
            )
            if wider:
                raise CapabilityError(
                    f"The detached run's sandbox can't reach {', '.join(wider)}; "
                    "it was created for the Job's other Environments."
                )
        if requirements.network_denylist:
            unlisted = sorted(
                set(requirements.network_denylist) - set(self.sandbox.network_denylist)
            )
            if unlisted:
                raise CapabilityError(
                    f"The detached run's sandbox doesn't deny {', '.join(unlisted[:5])}; "
                    "it was created for the Job's other Environments."
                )
        handle = await super().create(requirements)
        root = self._root(handle)
        root.chmod(0o711)
        (root / "workspace").chmod(0o1777)
        return handle.model_copy(update={"image_identity": self.sandbox.image_identity})

    async def isolate_apps(self, handle: SandboxHandle) -> AppIsolation:
        """Create the App host's user and the Agent's, as a Daytona sandbox does.

        Returns:
            Both users, or neither when the sandbox has no passwordless sudo.
        """
        result = await self._as_root(handle, ("sh", "-c", _CREATE_USERS))
        if result.timed_out or result.exit_code != 0:
            return AppIsolation()
        return AppIsolation(app_user=APP_USER, agent_user=AGENT_USER)

    async def isolate_agent(
        self, handle: SandboxHandle, user: str, isolation: AppIsolation
    ) -> AppIsolation:
        """Create ``user`` for one Agent, and close the Trial's folder to every other.

        The folder becomes mode 0710, its group ``user``'s own, which the App
        host's user joins: only the Agent and the App host can enter it.

        Returns:
            ``isolation`` with ``user`` as its Agent user, or unchanged without
            passwordless sudo or an App host user.
        """
        if isolation.app_user is None:
            return isolation
        root = str(self._root(handle))
        result = await self._as_root(
            handle, ("sh", "-c", _ISOLATE_AGENT, "plural", user, root, isolation.app_user)
        )
        if result.timed_out or result.exit_code != 0:
            return isolation
        return isolation.model_copy(update={"agent_user": user})

    async def isolate_seats(self, handle: SandboxHandle, seats: Sequence[str]) -> dict[str, str]:
        """Create one unprivileged user for each seat's Harness.

        Returns:
            Seat to user, or empty without passwordless sudo.
        """
        names = [SEAT_USER.format(index=index) for index in range(len(seats))]
        result = await self._as_root(handle, ("sh", "-c", _CREATE_SEAT_USERS, "plural", *names))
        if result.timed_out or result.exit_code != 0:
            return {}
        return dict(zip(seats, names, strict=True))

    async def open_workspace(
        self, handle: SandboxHandle, isolation: AppIsolation, paths: Sequence[str]
    ) -> None:
        """Let the Agent's user write the staged folders.

        Raises:
            SandboxError: When they can't be opened to it.
        """
        if not isolation.agent_user or not paths:
            return
        local = [str(self._path(handle, "/", path.removeprefix("/"))) for path in paths]
        result = await self._as_root(handle, ("sh", "-c", _OPEN_WORKSPACE, "plural", *local))
        if result.timed_out or result.exit_code != 0:
            detail = (result.stderr or result.stdout).decode(errors="replace")[-500:]
            raise SandboxError(f"Could not open the workspace to the Agent's user: {detail}")

    async def enforce_deny_list(
        self, handle: SandboxHandle, *, users: Sequence[str], hosts: Sequence[str]
    ) -> EgressEnforcement:
        """Enforce the sandbox's deny list for ``users``, in this sandbox, idempotently.

        The sandbox has one deny list, the union the launching machine
        recorded, because every Trial's Agent shares the ``agent`` user. Trials
        run at once, so this keeps the proxy and rules other Trials rely on and
        only adds what is missing.

        Returns:
            What was put in place.

        Raises:
            SandboxError: When it can't be enforced.
        """
        import pwd

        del handle
        missing = sorted(set(hosts) - set(self.sandbox.network_denylist))
        if missing:
            raise SandboxError(
                f"The Trial denies {', '.join(missing)}, which the detached run's sandbox doesn't."
            )
        try:
            agents = [pwd.getpwnam(name).pw_uid for name in users]
            exempt = [pwd.getpwnam(APP_USER).pw_uid]
        except KeyError as exc:
            raise SandboxError(f"The sandbox has no user {exc.args[0]}") from None
        async with self._egress:
            done = await install_local(self.sandbox.network_denylist, agents, exempt)
        return EgressEnforcement(
            users=tuple(users), hosts=done.hosts, port=done.port, ipv6=done.ipv6
        )

    async def exec(self, handle: SandboxHandle, request: ExecRequest) -> ExecResult:
        """Run a command, as ``request.user`` through ``sudo`` when one is named.

        ``sudo`` replaces ``PATH`` with its own, so the command is found on the
        Runtime's ``PATH`` first and run with that ``PATH``.
        """
        if not request.user:
            return await super().exec(handle, request)
        root = self._root(handle)
        path = _runtime_path(root, request.env.get("PATH") or os.environ.get("PATH") or "")
        command = resolve_local_command(request.command)
        found = shutil.which(command[0], path=path) if "/" not in command[0] else None
        switch = () if request.user == "root" else ("-u", request.user)
        keep = sorted({*request.env, "PLURAL_SANDBOX_ROOT", "PLURAL_SANDBOX_OWNER"})
        wrapped = (
            "sudo",
            "-n",
            "-E",
            f"--preserve-env={','.join(keep)}",
            *switch,
            "--",
            "env",
            f"PATH={path}",
            found or command[0],
            *command[1:],
        )
        return await super().exec(
            handle, request.model_copy(update={"command": wrapped, "user": None})
        )

    async def destroy(self, handle: SandboxHandle) -> None:
        """Kill active work and remove the Trial's folder, files its users made included."""
        await self.cancel(handle)
        root = self._roots.get(handle.sandbox_id)
        if root is not None:
            process = await asyncio.create_subprocess_exec(
                "sudo",
                "-n",
                "rm",
                "-rf",
                "--",
                str(root),
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            await process.wait()
        await super().destroy(handle)

    async def _as_root(self, handle: SandboxHandle, command: Sequence[str]) -> ExecResult:
        return await self.exec(
            handle, ExecRequest(command=tuple(command), cwd="/", timeout_seconds=60, user="root")
        )


_ISOLATE_AGENT = """set -e
name=$1 root=$2 app=$3
id -u "$name" >/dev/null 2>&1 || useradd --user-group --create-home --shell /bin/sh "$name"
if sudo -n -u "$name" -- sudo -n true >/dev/null 2>&1; then
    echo "$name can sudo, so it would not be kept from the other Agents" >&2
    exit 1
fi
id -nG "$app" | tr ' ' '\n' | grep -qx "$name" || usermod -a -G "$name" "$app"
chgrp "$name" "$root"
chmod 0710 "$root"
"""


def _runtime_path(root: Path, path: str) -> str:
    """``PATH`` with each ``/workspace`` entry moved into the Trial's folder, as locally."""
    return os.pathsep.join(
        str(root / entry.removeprefix("/"))
        if entry == "/workspace" or entry.startswith("/workspace/")
        else entry
        for entry in path.split(os.pathsep)
        if entry
    )


def sandbox_json(sandbox: DetachedSandbox) -> bytes:
    """The record a detached project carries of its sandbox.

    Returns:
        ``SANDBOX_FILE``'s contents.
    """
    return (json.dumps(sandbox.model_dump(mode="json"), sort_keys=True) + "\n").encode()


def install(sandbox: DetachedSandbox, environ: Mapping[str, str] | None = None) -> DetachedProvider:
    """Run Trials in this sandbox, and keep the launcher's conformance report.

    An Environment naming the sandbox's own provider, such as ``daytona``, and
    one naming ``local`` both run here: the sandbox is already that provider's.

    Returns:
        The provider, registered as ``local`` and as the sandbox's provider.
    """
    from plural.sandbox import default_registry
    from plural.sandbox.conformance import ConformanceReport, save_report

    if sandbox.conformance is not None:
        save_report(ConformanceReport.model_validate(sandbox.conformance), environ)
    provider = DetachedProvider(sandbox)
    default_registry.register(provider, replace=True)
    default_registry.register(provider, replace=True, name=sandbox.provider)
    return provider


__all__ = [
    "SANDBOX_FILE",
    "DetachedProvider",
    "DetachedSandbox",
    "install",
    "read_sandbox",
    "sandbox_json",
]
