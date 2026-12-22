"""Streaming a running execution's records to its hosted Trial, as they happen."""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from typing import Any

import pytest
from fakes import FakeProvider
from test_hosted_tracking import _client, _Hosted

from plural.agents import AgentBinding, AgentDefinition
from plural.apps import daemon
from plural.apps.definition import AppAction, AppDefinition
from plural.environments.definition import EnvironmentDefinition, EnvironmentRuntime
from plural.execution import JobRunner, JobStore
from plural.execution.apps import HostReport
from plural.execution.engine.collect import _with_host_steps
from plural.execution.journal import METRIC_FAILURES_FILE, live_folder
from plural.execution.report import (
    LIVE_KINDS,
    HostedTracker,
    _LiveTail,
    _records,
    _Seat,
    agent_pins,
    episode_events,
    live_event,
)
from plural.harness.episode import EPISODE_FILE, EpisodeRecorder
from plural.jobs import JobSpec, TaskJobSource
from plural.metrics import METRICS_FILE
from plural.sandbox import DownloadedFile
from plural.tasks import TaskDefinition
from plural.verifiers import Check, CodeVerifier, Episode, VerifierOutput

STEPS_FILE = "steps.jsonl"
SEAT = _Seat(
    agent="luna",
    task="trade",
    units={("portfolio", "portfolio_usd"): "USD"},
    running={"portfolio": ("portfolio_usd",)},
)
COMPARED = (
    "kind",
    "message",
    "payload",
    "parent_key",
    "source_sequence",
    "turn",
    "component",
    "execution_id",
    "stream_id",
    "phase",
)


def _host_step(number: int, action: str, **fields: Any) -> dict[str, Any]:
    return {
        "action": action,
        "arguments": {"symbol": "AAPL", "qty": number},
        "observation": {"text": f"filled {number}"},
        "reward": 0.5,
        "rewards": [{"verifier": "portfolio", "value": 0.5}],
        "terminated": False,
        "truncated": False,
        "info": {"step": number},
        "app": "broker",
        "turn": number,
        **fields,
    }


def _episode(path: Path) -> list[bytes]:
    """An episode of two turns, with a step the host never ran and one it ran twice."""
    recorder = EpisodeRecorder(path)
    lines: list[bytes] = []

    def mark() -> None:
        data = path.read_bytes()
        lines.append(data[sum(len(item) for item in lines) :])

    recorder.model_call(
        recorder.start(),
        model="openai/gpt-5.6-luna",
        messages=[{"role": "user", "content": "Trade."}],
        tools=[{"function": {"name": "buy"}}],
        tool_calls=({"name": "buy", "arguments": "{}"},),
    )
    mark()
    for number in (1, 2):
        recorder.step(recorder.start(), action="buy", arguments={}, info={"step": number})
        mark()
    recorder.model_call(
        recorder.start(),
        model="openai/gpt-5.6-luna",
        messages=[{"role": "user", "content": "Trade."}, {"role": "tool", "content": "ok"}],
        tools=[{"function": {"name": "sell"}}],
        text="Done for now.",
    )
    mark()
    recorder.step(recorder.start(), action="sell", arguments={}, info={"step": 3})
    mark()
    recorder.step(recorder.start(), action="sell", arguments={}, info={})
    mark()
    recorder.step(recorder.start(), action="sell", arguments={}, info={"step": 3})
    mark()
    return lines


def _finished(
    tmp_path: Path, episode: bytes, steps: list[dict[str, Any]] | None
) -> dict[str, dict[str, Any]]:
    """The events the finished execution's upload sends, through the real pipeline."""
    artifacts = (DownloadedFile(path=EPISODE_FILE, data=episode),)
    if steps is not None:
        artifacts = _with_host_steps(artifacts, HostReport(steps=steps))
    final = next(item for item in artifacts if item.path == EPISODE_FILE)
    path = tmp_path / "final" / EPISODE_FILE
    path.parent.mkdir(exist_ok=True)
    path.write_bytes(final.data)
    events = episode_events(_records(path), stream_id="trial-1", execution_id="ex-1")
    return {event["ingest_key"]: event for event in events}


def _tail(root: Path) -> _LiveTail:
    return _LiveTail(root, stream_id="trial-1", execution_id="ex-1", seat=SEAT)


def _drain(tail: _LiveTail, seen: dict[str, dict[str, Any]]) -> None:
    tail.read()
    for event in tail.take(10_000):
        assert event["ingest_key"] not in seen, "an event was queued twice"
        seen[event["ingest_key"]] = event


def _same(left: dict[str, Any], right: dict[str, Any]) -> None:
    for name in COMPARED:
        assert json.loads(json.dumps(left.get(name))) == json.loads(json.dumps(right.get(name))), (
            name
        )


def _append(path: Path, data: bytes) -> None:
    with path.open("ab") as handle:
        handle.write(data)


def _jsonl(rows: list[dict[str, Any]]) -> bytes:
    return "".join(json.dumps(row, sort_keys=True) + "\n" for row in rows).encode()


def test_tailed_events_match_the_finished_upload_key_for_key(tmp_path: Path) -> None:
    lines = _episode(tmp_path / "raw.jsonl")
    host = [_host_step(1, "buy"), _host_step(2, "buy"), _host_step(3, "sell")]
    root = tmp_path / "live"
    root.mkdir()
    (root / STEPS_FILE).write_bytes(b"")
    tail = _tail(root)
    seen: dict[str, dict[str, Any]] = {}

    # The model call, then a step record split mid-line: only whole lines are read.
    _append(root / EPISODE_FILE, lines[0] + lines[1][:17])
    _drain(tail, seen)
    assert [event["kind"] for event in seen.values()] == ["model_call"]
    # The step's record arrives before the host's account of it: it waits.
    _append(root / EPISODE_FILE, lines[1][17:])
    _drain(tail, seen)
    assert len(seen) == 1
    _append(root / STEPS_FILE, _jsonl(host[:1]))
    _drain(tail, seen)
    assert len(seen) == 2
    _append(root / STEPS_FILE, _jsonl(host[1:]))
    for line in lines[2:]:
        _append(root / EPISODE_FILE, line)
        _drain(tail, seen)

    finished = _finished(tmp_path, b"".join(lines), host)
    assert set(seen) == set(finished)
    for key, event in finished.items():
        _same(seen[key], event)
    steps = [event for event in finished.values() if event["kind"] == "action"]
    # Steps take the host's account; the unreported one and the repeat are unverified.
    assert steps[0]["payload"]["observation"] == {"text": "filled 1"}
    assert steps[0]["parent_key"] == "ex-1:episode:1"
    assert [step["payload"]["info"].get("unverified") for step in steps] == [
        None,
        None,
        None,
        True,
        True,
    ]


def test_a_step_the_host_never_records_is_left_to_the_finished_upload(tmp_path: Path) -> None:
    lines = _episode(tmp_path / "raw.jsonl")
    root = tmp_path / "live"
    root.mkdir()
    (root / STEPS_FILE).write_bytes(_jsonl([_host_step(1, "buy")]))
    (root / EPISODE_FILE).write_bytes(b"".join(lines))
    tail = _tail(root)
    seen: dict[str, dict[str, Any]] = {}
    _drain(tail, seen)

    finished = _finished(tmp_path, b"".join(lines), [_host_step(1, "buy")])
    # Steps 2 and 3 wait for a host account that never comes; the finished upload sends them.
    assert set(finished) - set(seen) == {"ex-1:episode:3", "ex-1:episode:5"}
    for key, event in seen.items():
        _same(event, finished[key])


def test_without_apps_the_episode_is_streamed_as_written(tmp_path: Path) -> None:
    lines = _episode(tmp_path / "raw.jsonl")
    root = tmp_path / "live"
    root.mkdir()
    tail = _tail(root)
    seen: dict[str, dict[str, Any]] = {}
    for line in lines:
        _append(root / EPISODE_FILE, line)
        _drain(tail, seen)

    finished = _finished(tmp_path, b"".join(lines), None)
    assert set(seen) == set(finished)
    for key, event in finished.items():
        _same(seen[key], event)


def test_a_forks_inherited_steps_shift_every_key_as_the_finished_upload_does(
    tmp_path: Path,
) -> None:
    lines = _episode(tmp_path / "raw.jsonl")
    inherited = [
        {**_host_step(number, "buy"), "info": {"step": number + 10}, "inherited": True}
        for number in (1, 2)
    ]
    host = [_host_step(1, "buy"), _host_step(2, "buy"), _host_step(3, "sell")]
    root = tmp_path / "live"
    root.mkdir()
    (root / STEPS_FILE).write_bytes(_jsonl([*inherited, *host]))
    (root / EPISODE_FILE).write_bytes(b"".join(lines))
    tail = _tail(root)
    seen: dict[str, dict[str, Any]] = {}
    _drain(tail, seen)

    finished = _finished(tmp_path, b"".join(lines), [*inherited, *host])
    assert min(event["source_sequence"] for event in seen.values()) == 3
    assert set(seen) == {
        key for key, event in finished.items() if not event["payload"].get("inherited")
    }
    for key, event in seen.items():
        _same(event, finished[key])


def test_two_host_steps_with_one_number_stop_the_tail(tmp_path: Path) -> None:
    root = tmp_path / "live"
    root.mkdir()
    (root / STEPS_FILE).write_bytes(_jsonl([_host_step(1, "buy"), _host_step(1, "sell")]))
    tail = _tail(root)
    tail.read()
    assert tail.stopped


def test_wall_clock_points_and_failures_become_measurements(tmp_path: Path) -> None:
    root = tmp_path / "live"
    root.mkdir()
    (root / STEPS_FILE).write_bytes(b"")
    points = [
        {
            "step": 0,
            "t": 1.0,
            "verifier": "portfolio",
            "values": {"portfolio_usd": 100_000.5},
            "at": 1_800_000_000.0,
        },
        {"step": 1, "t": 2.0, "verifier": "portfolio", "values": {"portfolio_usd": 99.0}},
        {
            "step": 0,
            "verifier": "portfolio",
            "values": {"portfolio_usd": 1.0},
            "at": 1.0,
            "inherited": True,
        },
    ]
    (root / METRICS_FILE).write_bytes(_jsonl(points))
    (root / METRIC_FAILURES_FILE).write_bytes(
        _jsonl(
            [{"step": 0, "verifier": "portfolio", "error": "broker down", "at": 1_800_000_900.0}]
        )
    )
    tail = _tail(root)
    tail.read()
    measured = tail.take(10)

    assert [event["kind"] for event in measured] == ["measurement", "measurement"]
    point, failure = measured
    assert point["ingest_key"] == "ex-1:measure:portfolio_usd:2027-01-15T08:00:00+00:00"
    assert point["payload"] == {
        "agent_id": "luna",
        "task_id": "trade",
        "trial_id": "trial-1",
        "metric": "portfolio_usd",
        "value": 100_000.5,
        "unit": "USD",
        "at": "2027-01-15T08:00:00+00:00",
        "ok": True,
        "error": None,
    }
    assert point["stream_type"] == "trial" and point["execution_id"] == "ex-1"
    assert failure["payload"]["ok"] is False
    assert failure["payload"]["value"] is None
    assert failure["payload"]["error"] == "broker down"
    assert failure["payload"]["metric"] == "portfolio_usd"


def test_live_event_takes_only_the_live_kinds() -> None:
    event = live_event(
        "status",
        {"agent_id": None, "state": "paused", "reason": "market_closed", "at": "t", "detail": None},
        stream_id="trial-1",
        execution_id="ex-1",
        ingest_key="ex-1:status:1",
        timestamp="2026-12-14T21:00:00+00:00",
    )
    assert event["kind"] == "status" and event["message"] == "paused (market_closed)"
    assert set(LIVE_KINDS) == {"measurement", "status", "version", "harness_fallback"}
    with pytest.raises(ValueError, match="Unknown live event kind"):
        live_event("score", {}, stream_id="t", execution_id="x", ingest_key="k", timestamp="t")


class _Recording(_Hosted):
    """A hosted API that keeps each batch of events, with when it arrived."""

    def __init__(self, spec: JobSpec) -> None:
        super().__init__(spec)
        self.events: list[tuple[float, dict[str, Any]]] = []
        self.finished_at: float | None = None

    def request(self, method: str, path: str, **kwargs: Any) -> dict[str, Any]:
        body = kwargs.get("json") or {}
        if path == "/events/batch":
            now = time.monotonic()
            self.events.extend((now, event) for event in body["events"])
            return {"items": []}
        if path.endswith("/transition") and body.get("status") == "verifying":
            self.finished_at = time.monotonic()
        return super().request(method, path, **kwargs)


def _closed_tracker(
    tmp_path: Path, hosted: _Hosted, spec: JobSpec, **options: Any
) -> HostedTracker:
    tracker = HostedTracker(
        _client(hosted),
        JobStore(tmp_path / "jobs"),
        spec,
        spec.plan(),
        "hosted-job",
        agents=agent_pins(spec),
        **options,
    )
    tracker.close()
    return tracker


def test_the_tail_posts_at_most_its_cap_each_second(tmp_path: Path) -> None:
    spec = _spec()
    hosted = _Recording(spec)
    tracker = _closed_tracker(tmp_path, hosted, spec, events_per_second=5)
    root = tmp_path / "live"
    root.mkdir()
    tail = _tail(root)
    tail.tokens = 5
    tracker._tails[("local", 0)] = tail
    (root / METRICS_FILE).write_bytes(
        _jsonl(
            [
                {
                    "verifier": "portfolio",
                    "values": {"portfolio_usd": index},
                    "at": 1_800_000_000.0 + index,
                }
                for index in range(40)
            ]
        )
    )
    tracker._last_tail = time.monotonic()
    tracker._stream()
    assert len(hosted.events) == 5
    tracker._last_tail -= 1.0
    tracker._stream()
    assert len(hosted.events) == 10
    # A long pause earns one second's worth, never a burst of everything waiting.
    tracker._last_tail -= 30.0
    tracker._stream()
    assert len(hosted.events) == 15
    assert len({event["ingest_key"] for _, event in hosted.events}) == 15
    assert tail.sent == {event["ingest_key"] for _, event in hosted.events}


def test_emitted_events_are_posted_from_any_thread(tmp_path: Path) -> None:
    spec = _spec()
    hosted = _Recording(spec)
    tracker = HostedTracker(
        _client(hosted),
        JobStore(tmp_path / "jobs"),
        spec,
        spec.plan(),
        "hosted-job",
        agents=agent_pins(spec),
        tail_seconds=0.05,
    )
    event = live_event(
        "version",
        {"agent_id": "luna", "volume_id": "v", "version": "abc", "parent": None},
        stream_id="trial-1",
        execution_id="ex-1",
        ingest_key="v:version:abc",
        timestamp="2026-12-14T21:00:00+00:00",
    )
    import threading

    threading.Thread(target=tracker.emit, args=(event,)).start()
    deadline = time.monotonic() + 5
    while not hosted.events and time.monotonic() < deadline:
        time.sleep(0.02)
    assert tracker.close() == []
    assert [item["ingest_key"] for _, item in hosted.events] == ["v:version:abc"]


# End to end: the Job mirrors, the tracker streams, and the finished upload adds the rest.


def _check(episode: Episode) -> VerifierOutput:
    return VerifierOutput(checks={"sold": True}, evidence=("sold",))


def _spec() -> JobSpec:
    task = TaskDefinition(
        task_id="trade",
        instructions="Trade.",
        environment=EnvironmentDefinition(
            name="desk",
            apps=(
                AppDefinition(
                    name="game",
                    kind="python",
                    python="game.py:Game",
                    actions=(AppAction(name="buy", description="Buy."),),
                ),
            ),
            runtime=EnvironmentRuntime(provider="docker"),
        ),
        verifiers=(
            CodeVerifier(name="sold", run=_check, checks=(Check(name="sold", pass_fail=True),)),
        ),
    )
    return JobSpec(
        source=TaskJobSource(task=task),
        agents=(AgentBinding(agent=AgentDefinition(name="luna", model="test/model")),),
    )


class _Streaming(FakeProvider):
    """A Harness that writes its episode over a few seconds, and a host that reports progress."""

    def __init__(self, lines: list[bytes], steps: list[dict[str, Any]]) -> None:
        super().__init__("docker")
        self.lines = lines
        self.script_steps = steps
        self.written: list[float] = []
        self.points: list[dict[str, Any]] = []

    async def exec(self, handle: Any, request: Any) -> Any:
        harness = request.stdin is not None and request.command[:2] not in (
            ("python", "-m"),
            ("python", "-c"),
        )
        if harness:
            files = self.files[handle.sandbox_id]
            files[EPISODE_FILE] = b""
            for index, line in enumerate(self.lines):
                if index < len(self.script_steps):
                    self.host_steps.append(self.script_steps[index])
                files[EPISODE_FILE] += line
                self.written.append(time.monotonic())
                self.points.append(
                    {"verifier": "sold", "values": {"sold": 1.0}, "at": time.time(), "step": index}
                )
                await asyncio.sleep(1.2)
            self.episode = files[EPISODE_FILE]
        return await super().exec(handle, request)

    def _app_host(self, handle: Any, request: Any) -> Any:
        if request.command[3] != "start":
            raw = request.stdin or __import__("base64").b64decode(request.command[5])
            sent = json.loads(raw)
            if sent["op"] == "progress":
                since = sent.get("since") or {}
                result = {
                    "steps": self.host_steps[int(since.get("steps") or 0) :],
                    "metrics": self.points[int(since.get("metrics") or 0) :],
                    "metric_failures": [],
                }
                token = str(self.bootstraps[handle.sandbox_id]["token"])
                payload = json.loads(daemon.canonical({"ok": True, "result": result}))
                signed = {**payload, "mac": daemon._mac(token, sent["nonce"], payload)}
                from plural.sandbox import ExecResult

                return ExecResult(
                    exit_code=0, stdout=(json.dumps(signed) + "\n").encode(), duration_seconds=0.001
                )
        return super()._app_host(handle, request)


async def test_a_recorded_run_streams_each_record_within_seconds_and_records_it_once(
    tmp_path: Path,
) -> None:
    raw = tmp_path / "raw.jsonl"
    recorder = EpisodeRecorder(raw)
    lines: list[bytes] = []
    for number in (1, 2):
        recorder.model_call(
            recorder.start(),
            model="model",
            messages=[{"role": "user", "content": f"Turn {number}"}],
            tools=[{"function": {"name": "buy"}}],
        )
        recorder.step(recorder.start(), action="buy", arguments={}, info={"step": number})
    data = raw.read_bytes().splitlines(keepends=True)
    lines = [data[0] + data[1], data[2] + data[3]]
    steps = [_host_step(1, "buy"), _host_step(2, "buy")]
    spec = _spec()
    hosted = _Recording(spec)
    store = JobStore(tmp_path / "jobs")
    tracker = HostedTracker(
        _client(hosted),
        store,
        spec,
        spec.plan(),
        "hosted-job",
        agents=agent_pins(spec),
        heartbeat_seconds=0.5,
        tail_seconds=0.2,
    )
    store.on_event = tracker.observe
    provider = _Streaming(lines, steps)

    result = await JobRunner(spec, provider=provider, store=store, stream_records=True).run()
    assert result.status == "succeeded", result.trials[0].error_message
    assert tracker.close() == []

    episode = [
        (at, event) for at, event in hosted.events if event["kind"] in ("model_call", "action")
    ]
    keys = [event["ingest_key"] for _, event in episode]
    # Every record arrived once, through the stream or the finished upload, never both.
    assert sorted(keys) == sorted(set(keys))
    assert len(keys) == 4
    first_call = next(at for at, event in episode if event["ingest_key"].endswith(":episode:1"))
    assert hosted.finished_at is not None and first_call < hosted.finished_at
    assert first_call - provider.written[0] < 5
    streamed = {event["kind"] for at, event in episode if at < hosted.finished_at}
    assert streamed == {"model_call", "action"}
    measured = [event for _, event in hosted.events if event["kind"] == "measurement"]
    assert len(measured) == 2
    assert {event["payload"]["agent_id"] for event in measured} == {"luna"}
    # The tracker removed the live folder once it had read it.
    trial = spec.plan().trials[0]
    assert not live_folder(store.trial_path(trial.trial_id, spec.job_id), 0).exists()


def test_measurements_keep_flowing_after_the_records_stop(tmp_path: Path) -> None:
    # Seen on 22 Dec 2026: a restored segment's steps repeated a step number, the
    # tail stopped, and with it every later portfolio reading: the chart went blank
    # for hours while the App host measured every minute.
    root = tmp_path / "live"
    root.mkdir()
    step = {"step": 71, "action": "wait", "info": {"step": 71}}
    (root / STEPS_FILE).write_bytes(_jsonl([step, step]))
    tail = _tail(root)
    tail.read()
    assert tail.stopped
    for minute in range(3):
        _append(
            root / METRICS_FILE,
            _jsonl(
                [
                    {
                        "step": 71,
                        "verifier": "portfolio",
                        "values": {"portfolio_usd": 10_000.0 + minute},
                        "at": 1_800_000_000.0 + 60 * minute,
                    }
                ]
            ),
        )
        tail.read()
    values = [event["payload"]["value"] for event in tail.take(10)]
    assert values == [10_000.0, 10_001.0, 10_002.0]
