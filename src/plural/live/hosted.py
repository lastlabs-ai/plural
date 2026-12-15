"""The hosted live runner: the backend's control, the hosted stream, checkpoints off the sandbox.

A live run's sandbox runs ``plural run --live-run ID`` with a runner key for
the run's Job. Each heartbeat reports every Agent and gets back the run's
desired state; credentials and each market day's model key come from the
backend for one segment at a time; each Trial's checkpoint is uploaded after
every segment and every few minutes during one, so a new sandbox (the next
morning, or after a crash) picks up where the last left off.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from datetime import date
from pathlib import Path
from typing import Any
from urllib.parse import quote

from plural.credentials import CredentialValue
from plural.errors import NotFoundError
from plural.execution.report import HostedTracker
from plural.hosted import Client
from plural.live.runner import Segment
from plural.live.schedule import DesiredState


class HostedControl:
    """The backend's side of a live run, over its runner endpoints."""

    def __init__(self, client: Client, live_run_id: str) -> None:
        self.client = client
        self.live_run_id = live_run_id
        self._root = f"/live-runs/{quote(live_run_id)}"

    async def _request(self, method: str, path: str, **options: Any) -> Any:
        return await asyncio.to_thread(self.client.request, method, self._root + path, **options)

    async def heartbeat(self, report: Mapping[str, Any]) -> DesiredState:
        """Report each Agent's state.

        Returns:
            The run's desired state.
        """
        answer = await self._request("POST", "/heartbeat", json=dict(report))
        return DesiredState.model_validate(answer)

    async def credentials(self, agent: str) -> dict[str, CredentialValue]:
        """The values bound to ``agent``'s credentials, for its next segment only.

        Returns:
            Each value, by credential name.
        """
        answer = await self._request("POST", "/credentials", json={"agent": agent})
        values = answer.get("values") if isinstance(answer, Mapping) else None
        return {
            str(name): CredentialValue(str(value), source="hosted")
            for name, value in dict(values or {}).items()
        }

    async def environ(self, agent: str, day: date) -> dict[str, str]:
        """The Agent's model key for market day ``day``, minted at the open with its budget.

        Returns:
            ``PLURAL_API_KEY`` for the Agent's Harness, when the run calls the gateway.
        """
        answer = await self._request(
            "POST", "/agent-keys", json={"agent": agent, "day": day.isoformat()}
        )
        key = answer.get("key") if isinstance(answer, Mapping) else None
        return {"PLURAL_API_KEY": str(key)} if key else {}

    def spent(self, agent: str, day: date, usd: float) -> None:
        """Nothing to do hosted: the gateway meters each key's spend."""
        del agent, day, usd


class HostedCheckpoints:
    """Each live Trial's checkpoint, kept by the backend between sandboxes."""

    def __init__(self, client: Client, live_run_id: str) -> None:
        self.client = client
        self._root = f"/live-runs/{quote(live_run_id)}/checkpoints"

    async def save(self, agent: str, task: str, data: bytes) -> None:
        """Upload the Trial's checkpoint, replacing the last one."""
        await asyncio.to_thread(
            self.client.request,
            "PUT",
            f"{self._root}/{quote(agent)}/{quote(task)}",
            content=data,
            content_type="application/gzip",
            timeout=300,
        )

    async def load(self, agent: str, task: str) -> bytes | None:
        """Download the Trial's latest checkpoint.

        Returns:
            Its bytes, or ``None`` before the first.
        """
        try:
            return await asyncio.to_thread(
                self.client.request_bytes, "GET", f"{self._root}/{quote(agent)}/{quote(task)}"
            )
        except NotFoundError:
            return None


class HostedSink:
    """Live events on each Trial's hosted stream, through the Job's tracker."""

    def __init__(self, tracker: HostedTracker) -> None:
        self.tracker = tracker

    def emit(
        self,
        kind: str,
        payload: dict[str, Any],
        *,
        trial_id: str,
        execution_id: int,
        ingest_key: str | None = None,
    ) -> None:
        """Queue the event on the tracker, addressed to the execution's hosted twin."""
        self.tracker.emit_live(
            kind, payload, trial_id=trial_id, execution_id=execution_id, ingest_key=ingest_key
        )

    def segment_done(self, segment: Segment, trial_dir: Path) -> None:
        """Nothing to add: the tracker streamed the segment's measurements as they happened."""
        del segment, trial_dir


__all__ = ["HostedCheckpoints", "HostedControl", "HostedSink"]
