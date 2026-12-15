"""Mirror a running execution's records into its live folder, for a tracker to stream.

The Harness writes ``episode.jsonl`` in the sandbox and the App host keeps its
steps and metric points in memory, so neither is readable from the Job's side
while the episode runs. Once a second, while a tracker streams the Job, the
Job copies what is new into the Trial's ``live/<execution>/`` folder: the
Harness's episode lines as written, and the host's steps, metric points, and
metric failures masked the way the finished execution's are. Each file only
grows, so a reader can follow it by offset.
"""

from __future__ import annotations

import contextlib
import json
import shutil
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

from plural.execution.apps import AppHostSession
from plural.execution.engine.collect import _redact_json
from plural.execution.engine.plan import _Attempt, _Player
from plural.execution.journal import METRIC_FAILURES_FILE, live_folder
from plural.execution.steps import STEPS_FILE
from plural.harness.episode import EPISODE_FILE
from plural.metrics import METRICS_FILE
from plural.sandbox import SandboxHandle, SandboxProvider

if TYPE_CHECKING:
    from plural.execution.engine.trial import TrialRunner

_Source = tuple[SandboxProvider, SandboxHandle, AppHostSession | None, _Player, dict[str, str]]
"""What a mirror reads: the Runtime, the sandbox, the App host if any, the player, and
the values to mask."""

STREAM_SECONDS = 1.0
"""How often a streamed execution's records are mirrored."""
_UNREAD = 1 << 62
"""A cursor past every record, for the host streams the mirror never reads."""
_HOST_STREAMS = {
    "steps": STEPS_FILE,
    "metrics": METRICS_FILE,
    "metric_failures": METRIC_FAILURES_FILE,
}


def _begin_stream(self: TrialRunner, attempt: _Attempt) -> None:
    """Get ready to mirror one execution, when a tracker streams the Job."""
    self._stream = None
    self._stream_dir = None
    if not self.stream_records:
        return
    self._stream_dir = live_folder(self.store.trial_path(self.spec), attempt.execution_id)
    self._stream_cursors = dict.fromkeys(_HOST_STREAMS, 0)
    self._stream_episode = 0


def _open_stream(self: TrialRunner, attempt: _Attempt, handle: SandboxHandle) -> None:
    """Start mirroring once the sandbox, the App host, and the Harness's folder are ready.

    A party's seats and an External Agent are not mirrored: their records are
    rebuilt per seat, or reported by the Agent, when the execution ends.
    """
    folder = self._stream_dir
    if folder is None or self.seat_names or attempt.players[0].binding.external is not None:
        return
    shutil.rmtree(folder, ignore_errors=True)
    folder.mkdir(parents=True)
    host = attempt.host
    if host is not None:
        # Whole, and present before any episode line, so a reader knows the steps
        # come from the host and how many a fork inherited.
        checkpoint = self.checkpoint
        inherited = [
            {**item, "inherited": True}
            for item in (checkpoint.prefix_steps if checkpoint is not None else ())
        ]
        staged = folder / f".{STEPS_FILE}.tmp"
        staged.touch()
        _append(staged, _redact_json(inherited, attempt.secrets))
        staged.replace(folder / STEPS_FILE)
    self._stream = (attempt.provider, handle, host, attempt.players[0], attempt.secrets)


async def _mirror(self: TrialRunner) -> None:
    """Copy what the host and the Harness recorded since the last call."""
    async with self._stream_lock:
        source, folder = self._stream, self._stream_dir
        if source is not None and folder is not None:
            await _mirror_once(self, source, folder)


async def _mirror_once(self: TrialRunner, source: _Source, folder: Path) -> None:
    provider, handle, host, player, secrets = source
    if host is not None:
        since: dict[str, int] = {
            "states": _UNREAD,
            "checkpoints": _UNREAD,
            "personas": _UNREAD,
            **self._stream_cursors,
        }
        async with self._journal_lock:
            progress = await host.request("progress", timeout=30, since=since)
        if isinstance(progress, Mapping):
            for key, name in _HOST_STREAMS.items():
                rows = [dict(item) for item in progress.get(key) or () if isinstance(item, Mapping)]
                _append(folder / name, _redact_json(rows, secrets))
                self._stream_cursors[key] += len(rows)
    try:
        files = await provider.download_files(handle, (EPISODE_FILE,), root=player.workspace)
    except (FileNotFoundError, KeyError, OSError):
        return
    if not files:
        return
    data = files[0].data
    end = data.rfind(b"\n") + 1
    if end > self._stream_episode:
        with (folder / EPISODE_FILE).open("ab") as handle_out:
            handle_out.write(data[self._stream_episode : end])
        self._stream_episode = end


async def _close_stream(self: TrialRunner, *, last: bool = False) -> None:
    """Stop mirroring; the finished execution's own files hold everything now.

    ``last`` mirrors once more first, while the host still answers. The tracker
    removes the folder once it has read it.
    """
    if last and self._stream is not None:
        with contextlib.suppress(Exception):
            await self._mirror()
    self._stream = None


def _append(path: Path, rows: Iterable[Mapping[str, Any]]) -> None:
    text = "".join(json.dumps(dict(row), sort_keys=True, default=str) + "\n" for row in rows)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(text)


__all__ = ["STREAM_SECONDS"]
