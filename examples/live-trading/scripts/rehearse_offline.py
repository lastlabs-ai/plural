"""Rehearse the live arenas offline: the fake broker, a simulated clock, an offline budget.

Plays a few market days of a live arena on this machine with ``plural.live.run_offline``,
for a ``harness: self`` Agent and a native one, then checks what a live run must show:

- measurements every simulated minute, each read after the App's ``refresh()``;
- ``version`` events that carry a diff;
- a pause and a resume that mark the gap;
- in ``arena-shared-sim``, each Trial's ledger surviving its resumes, and a restart of
  the runner with ``--restart-after``;
- no zero-length pause, and one ``budget_reached`` pause a day at most;
- the self-improvement checks: a journal entry each segment, a playbook or Harness
  change, a clean fallback from a broken Harness, and spend within the budget.

By default a scripted model on 127.0.0.1 plays the Agents: no live model, no gateway,
no network. The self Agent's Volume starts from the project's ``memory/`` folder. On
each ``make-money`` Task it trades, keeps a journal, rewrites ``/memory/playbook.md``,
writes a new ``/memory/harness/harness.py`` and reloads into it, writes a broken one that
falls back, and spends its day's budget on a later day so it pauses until the next. On
``bollinger-rsi`` it holds.
Point ``--endpoint`` at a real OpenAI-compatible model to rehearse with one instead;
its key is read from ``REHEARSAL_MODEL_KEY``.

Usage, from the repository root::

    uv run python examples/live-trading/scripts/rehearse_offline.py --out /tmp/rehearsal \\
        --hours 09:30-11:00 --restart-after 2
    uv run python examples/live-trading/scripts/rehearse_offline.py --out /tmp/r \\
        --arena arena-sim --endpoint http://localhost:8000/v1 --model my-model

Everything it writes goes under ``--out``: a copy of the project, the run's state, and
for each arena ``events.jsonl``, ``volume-diffs/``, ``journal/``, ``segments.json``,
``model-calls.jsonl``, ``refresh-log.jsonl``, and ``checks.json``.
"""

from __future__ import annotations

import argparse
import difflib
import hashlib
import json
import os
import shutil
import sys
import threading
from collections import Counter, defaultdict
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

EXAMPLE = Path(__file__).resolve().parents[1]
SELF_AGENT = "self-trader"
NATIVE_AGENT = "native-trader"
KEY_VARIABLE = "REHEARSAL_MODEL_KEY"
DAILY_USD = 5.0
CHEAP_USD = 0.01
COSTLY_USD = 3.0
ARENAS = {
    "arena-sim": ["make-money-sim"],
    "arena-shared-sim": ["make-money-shared-sim", "bollinger-rsi-shared-sim"],
}
REFLECTION = "This session is ending"

PLAYBOOK_V1 = """# Trading playbook

- Start each day by reading the account.
- Buy INDX in small lots; no position over a quarter of equity.
"""
PLAYBOOK_V2 = """# Trading playbook (rewritten after day 1)

- Read the account first, then decide.
- INDX moved little on day 1: take half off on day 2 and keep cash.
- Never spend more than a dollar of model budget on quotes alone.
"""
GOOD_LOOP = '''"""My own loop: the seed, with my playbook at the top of the system prompt."""

from plural.harness.seed import SeedHarness, memory_root


class PlaybookLoop(SeedHarness):
    def instructions(self, environment):
        root = memory_root(environment)
        playbook = root / "playbook.md" if root is not None else None
        if playbook is None or not playbook.is_file():
            return ""
        return "# My playbook\\n" + playbook.read_text()
'''
BROKEN_LOOP = '''"""A faster loop (broken on purpose: it does not parse)."""

from plural.harness.seed import SeedHarness


class FasterLoop(SeedHarness)
    pass
'''


# The scripted model.


def _say(text: str) -> dict[str, Any]:
    return {"say": text}


def _self_script(segment: int, task: str) -> list[Any]:
    """The self Agent's moves in its ``segment``-th session of ``task``."""
    if task == "bollinger":
        return [
            ("account", {}),
            *(
                [("place_order", {"symbol": "INDX", "side": "buy", "qty": 5})]
                if segment == 0
                else []
            ),
            ("wait", {"minutes": 30}),
            ("write_file", {"path": "/memory/notes.md", "content": f"Session {segment}: held.\n"}),
            _say("Holding for today."),
        ]
    if segment == 0:
        return [
            ("account", {}),
            ("place_order", {"symbol": "INDX", "side": "buy", "qty": 10}),
            ("wait", {"minutes": 60}),
            ("write_file", {"path": "/memory/playbook.md", "content": PLAYBOOK_V1}),
            _say("Bought 10 INDX and wrote my playbook. Done for today."),
        ]
    if segment == 1:
        return [
            ("read_file", {"path": "/memory/playbook.md"}),
            ("write_file", {"path": "/memory/playbook.md", "content": PLAYBOOK_V2}),
            ("write_file", {"path": "/memory/harness/harness.py", "content": GOOD_LOOP}),
            ("reload_harness", {"reason": "Put my playbook at the top of every session."}),
            _say("The reload was refused; carrying on in the seed."),
        ]
    if segment == 2:
        # The broken loop is written first, so it lands even when the close cuts the
        # session short; the next session then has to fall back from it.
        return [
            ("write_file", {"path": "/memory/harness/harness.py", "content": BROKEN_LOOP}),
            ("account", {}),
            ("place_order", {"symbol": "INDX", "side": "sell", "qty": 5}),
            ("wait", {"minutes": 60}),
            _say("Wrote a faster loop for tomorrow. Sold 5 INDX."),
        ]
    if segment == 3:
        # Spends the day's budget on quotes: each reply costs COSTLY_USD.
        return [("quote", {"symbol": "INDX"})] * 8 + [_say("Out of ideas.")]
    return [("account", {}), ("wait", {"minutes": 60}), _say("Holding.")]


def _native_script(segment: int) -> list[Any]:
    return [
        ("account", {}),
        ("place_order", {"symbol": "INDX", "side": "buy" if segment == 0 else "sell", "qty": 3}),
        ("wait", {"minutes": 60}),
        _say("Done for today."),
    ]


def _journal_reply(agent: str, segment: int) -> str:
    return (
        f"## What I did\nSession {segment} as {agent}: followed the script for this day.\n\n"
        "## What worked\nReading the account before acting.\n\n"
        "## What to change\nKeep sessions short and spend less on quotes.\n"
    )


GAP = "You were paused from"


def _gap_line(text: str) -> str | None:
    start = text.find(GAP)
    return text[start:].splitlines()[0] if start >= 0 else None


class ScriptedModel:
    """An OpenAI-compatible model that plays each Agent's script, one move per reply."""

    def __init__(self, log: Path) -> None:
        self.log = log
        self.lock = threading.Lock()
        self.sessions: dict[str, tuple[str, str, int]] = {}
        self.counts: Counter[tuple[str, str]] = Counter()
        self.gaps: dict[str, set[str]] = defaultdict(set)

    def reply(self, body: dict[str, Any]) -> dict[str, Any]:
        model = str(body.get("model") or "")
        agent = SELF_AGENT if "self" in model else NATIVE_AGENT
        messages = body.get("messages") or []
        tools = [tool["function"]["name"] for tool in body.get("tools") or []]
        head = json.dumps(messages[:2], sort_keys=True)
        # The Task's instructions name the bands; journal file names are lower case.
        task = "bollinger" if "Bollinger bands" in head else "make-money"
        session = hashlib.sha256(f"{agent}|{head}".encode()).hexdigest()
        with self.lock:
            if session not in self.sessions:
                segment = self.counts[(agent, task)]
                self.counts[(agent, task)] += 1
                self.sessions[session] = (agent, task, segment)
            agent, task, segment = self.sessions[session]
            at, gap = next(
                (
                    (index, text)
                    for index, item in reversed(list(enumerate(messages)))
                    if item.get("role") == "user" and GAP in (text := str(item.get("content", "")))
                ),
                (0, ""),
            )
            resumed = any(item.get("role") == "assistant" for item in messages[:at])
            if gap and gap not in self.gaps[session]:
                self.gaps[session].add(gap)
                if resumed:
                    # A native Harness resumes its conversation; the gap starts the next segment.
                    segment = self.counts[(agent, task)]
                    self.counts[(agent, task)] += 1
                    self.sessions[session] = (agent, task, segment)
        last = messages[-1] if messages else {}
        reflecting = last.get("role") == "user" and str(last.get("content", "")).startswith(
            REFLECTION
        )
        script = _self_script(segment, task) if agent == SELF_AGENT else _native_script(segment)
        played = sum(1 for item in messages[at:] if item.get("role") == "assistant")
        costly = agent == SELF_AGENT and segment == 3 and task == "make-money"
        cost = COSTLY_USD if costly else CHEAP_USD
        if reflecting:
            message: dict[str, Any] = {
                "role": "assistant",
                "content": _journal_reply(agent, segment),
            }
            move = "journal"
        elif played < len(script) and not isinstance(script[played], dict):
            name, arguments = script[played]
            offered = next((tool for tool in tools if tool == name or tool.endswith(name)), None)
            move = offered or f"missing:{name}"
            message = (
                {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {
                            "id": f"call_{segment}_{played}",
                            "type": "function",
                            "function": {"name": offered, "arguments": json.dumps(arguments)},
                        }
                    ],
                }
                if offered
                else {"role": "assistant", "content": f"(No tool named {name}; stopping.)"}
            )
        else:
            text = script[played]["say"] if played < len(script) else "Done."
            message = {"role": "assistant", "content": text}
            move = "say"
        with self.lock, self.log.open("a", encoding="utf-8") as handle:
            handle.write(
                json.dumps(
                    {
                        "agent": agent,
                        "task": task,
                        "segment": segment,
                        "turn": played,
                        "move": move,
                        "cost_usd": cost,
                        "opening": str(messages[1].get("content", ""))[:400]
                        if played == 0 and len(messages) > 1
                        else None,
                        "gap": _gap_line(gap),
                    }
                )
                + "\n"
            )
        return {
            "id": f"r-{session[:8]}-{played}",
            "model": model,
            "choices": [{"index": 0, "message": message, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 50, "completion_tokens": 20, "cost": cost},
        }


def _serve(model: ScriptedModel) -> ThreadingHTTPServer:
    class Handler(BaseHTTPRequestHandler):
        def _send(self, body: dict[str, Any]) -> None:
            payload = json.dumps(body).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def do_GET(self) -> None:
            self._send({"data": [{"id": "scripted/self"}, {"id": "scripted/native"}]})

        def do_POST(self) -> None:
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            self._send(model.reply(body))

        def log_message(self, *_args: object) -> None:
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


# The project copy.

APP = '''"""The example's App, logging each refresh() the App host makes, for the rehearsal."""

import json
import time
from pathlib import Path

from alpaca import Alpaca

LOG = Path({log!r})


class RehearsalAlpaca(Alpaca):
    # The shared account refuses restore(), so a resumed segment refreshes it from
    # the broker instead, as for the paper account.
    external_state = {shared!r}

    def refresh(self) -> None:
        super().refresh()
        with LOG.open("a", encoding="utf-8") as handle:
            row = {{
                "at": time.time(),
                "ledger_id": self.state.ledger_id,
                "trial_key": getattr(self, "trial_key", None),
                "minute": self.state.minute,
                "sim_account": self.state.sim_account,
            }}
            handle.write(json.dumps(row) + "\\n")
'''


def _agent_yaml(name: str, model: str, endpoint: str, *, self_loop: bool) -> str:
    lines = [
        f"name: {name}",
        "version: 1.0.0",
        f"model: {model}",
        f"endpoint: {endpoint}",
        f"endpoint_key: {KEY_VARIABLE}",
        "instructions: >",
        "  You are a careful stock trader. Act through your tools. Keep /memory/playbook.md",
        "  as your rules, and improve how you work between sessions.",
    ]
    if self_loop:
        lines += [
            "harness: self",
            "volume: true",
            "harness_config:",
            "  reflection_seconds: 10",
            "  probation_turns: 2",
            "  check_timeout_seconds: 20",
        ]
    return "\n".join(lines) + "\n"


def _benchmark_yaml(arena: str, tasks: list[str], hours: str) -> str:
    listed = "\n".join(f"  - {task}" for task in tasks)
    return f"""name: rehearsal-{arena}
version: 0.1.0
description: {arena} as a live Benchmark, for the offline rehearsal.
purpose: >-
  Rehearses a live run offline, with a scripted or local model, before a real one.
tasks:
{listed}
primary_metric: portfolio_usd
live:
  roster: [{SELF_AGENT}, {NATIVE_AGENT}]
  schedule:
    timezone: America/New_York
    days: [mon, tue, wed, thu, fri]
    hours: "{hours}"
    calendar: XNYS
  segment: day
  budgets:
    daily_usd_per_agent: {DAILY_USD:g}
    total_usd: 100
  public_delay_minutes: 15
"""


def prepare(
    out: Path, arena: str, *, model: str | None, endpoint: str, hours: str = "09:30-16:00"
) -> Path:
    """Copy the example into ``out`` with the rehearsal's Agents, Benchmark, and App.

    Returns:
        The copied project's root.
    """
    project = out / "project"
    if project.exists():
        shutil.rmtree(project)
    shutil.copytree(
        EXAMPLE,
        project,
        ignore=shutil.ignore_patterns(".plural", "__pycache__", ".venv", "scripts"),
    )
    for name, self_loop in ((SELF_AGENT, True), (NATIVE_AGENT, False)):
        folder = project / "agents" / name
        folder.mkdir(parents=True)
        chosen = model or f"scripted/{'self' if self_loop else 'native'}"
        (folder / "agent.yaml").write_text(
            _agent_yaml(name, chosen, endpoint, self_loop=self_loop), encoding="utf-8"
        )
    bench = project / "benchmarks" / f"rehearsal-{arena}"
    bench.mkdir(parents=True)
    (bench / "benchmark.yaml").write_text(
        _benchmark_yaml(arena, ARENAS[arena], hours), encoding="utf-8"
    )
    (bench / "README.md").write_text(
        f"# rehearsal-{arena}\n\n{arena} as a live Benchmark, for the offline rehearsal.\n",
        encoding="utf-8",
    )
    environment = project / "environments" / "alpaca"
    (environment / "rehearsal_app.py").write_text(
        APP.format(log=str(out / "refresh-log.jsonl"), shared=arena == "arena-shared-sim"),
        encoding="utf-8",
    )
    manifest = environment / "environment.yaml"
    text = manifest.read_text(encoding="utf-8")
    text = text.replace("python: alpaca.py:Alpaca", "python: rehearsal_app.py:RehearsalAlpaca")
    text = text.replace(
        "allocation_usd: 10000", f"allocation_usd: 10000\n      sim_dir: {out / 'accounts'}"
    )
    manifest.write_text(text, encoding="utf-8")
    return project


# The run and its evidence.


def rehearse(arena: str, out: Path, args: argparse.Namespace) -> dict[str, Any]:
    """Play ``arena`` for ``args.days`` sessions, restarting after ``args.restart_after``.

    Returns:
        The checks, each with its evidence and whether it passed.
    """
    from plural.live import SimClock, run_offline

    out.mkdir(parents=True, exist_ok=True)
    for stale in ("refresh-log.jsonl", "model-calls.jsonl", "state", "accounts"):
        path = out / stale
        if path.is_dir():
            shutil.rmtree(path)
        elif path.exists():
            path.unlink()
    model: ScriptedModel | None = None
    server = None
    endpoint = args.endpoint
    if endpoint is None:
        model = ScriptedModel(out / "model-calls.jsonl")
        server = _serve(model)
        endpoint = f"http://127.0.0.1:{server.server_address[1]}/v1"
    project = prepare(out, arena, model=args.model, endpoint=endpoint, hours=args.hours)
    state = out / "state"
    zone = ZoneInfo("America/New_York")
    clock = SimClock(
        datetime.fromisoformat(args.start).replace(tzinfo=zone),
        speed=args.speed,
        hold_segments=True,
    )
    restart = args.restart_after
    runs = [args.days] if not restart or restart >= args.days else [restart, args.days - restart]
    started = datetime.now()
    results = []
    try:
        for days in runs:
            results.append(
                run_offline(
                    project,
                    f"rehearsal-{arena}",
                    days=days,
                    clock=clock,
                    state_dir=state,
                    volumes=[SELF_AGENT],
                    environ={KEY_VARIABLE: os.environ.get(KEY_VARIABLE, "unused-offline")},
                )
            )
    finally:
        if server is not None:
            server.shutdown()
    elapsed = (datetime.now() - started).total_seconds()
    return collect(arena, out, state, results, elapsed)


def collect(
    arena: str, out: Path, state: Path, results: list[Any], elapsed: float
) -> dict[str, Any]:
    from plural.volumes import LocalVolumeStore

    events_file = state / "live-events.jsonl"
    if events_file.is_file():
        shutil.copy2(events_file, out / "events.jsonl")
    events = [event for result in results for event in result.events]
    merged: dict[str, list[Any]] = defaultdict(list)
    for result in results:
        for agent, items in result.segments.items():
            merged[agent].extend(items)
    segments = {
        agent: [
            {
                "task": item.task,
                "kind": item.kind,
                "execution_id": item.execution_id,
                "opened": item.opened.isoformat(),
                "closed": item.closed.isoformat(),
                "ended": item.ended,
                "status": item.result.status,
                "stop_reason": item.result.stop_reason,
                "error": item.result.error_message,
                "harness_source": item.result.harness_source,
                "volume_in": item.result.volume_in.version if item.result.volume_in else None,
                "volume_out": item.result.volume_out.version if item.result.volume_out else None,
                "cost_usd": item.result.receipt.cost_usd,
                "trial_id": item.trial_id,
            }
            for item in items
        ]
        for agent, items in merged.items()
    }
    (out / "segments.json").write_text(json.dumps(segments, indent=2) + "\n", encoding="utf-8")

    store = LocalVolumeStore(state / "volumes")
    volume_id = f"{SELF_AGENT}-memory"
    diffs = out / "volume-diffs"
    shutil.rmtree(diffs, ignore_errors=True)
    diffs.mkdir()
    history = list(reversed(store.versions(volume_id)))
    harness_diffs: list[str] = []

    def files(version: str | None) -> dict[str, str]:
        if version is None:
            return {}
        manifest = store.get_manifest(volume_id, version)
        return {
            path: store.get_blob(volume_id, entry.sha256).decode("utf-8", "replace")
            for path, entry in manifest.items()
        }

    for number, record in enumerate(history):
        version, parent = record["version"], record.get("parent")
        before, after = files(parent), files(version)
        chunks = []
        for path in sorted(set(before) | set(after)):
            if before.get(path) == after.get(path):
                continue
            chunk = "".join(
                difflib.unified_diff(
                    before.get(path, "").splitlines(keepends=True),
                    after.get(path, "").splitlines(keepends=True),
                    fromfile=f"a/{path}" if path in before else "/dev/null",
                    tofile=f"b/{path}" if path in after else "/dev/null",
                )
            )
            chunks.append(chunk)
            if path == "harness/harness.py":
                harness_diffs.append(f"# {parent} -> {version}\n{chunk}")
        (diffs / f"{number:02d}-{version[:12]}.diff").write_text(
            f"# version {version}\n# parent {parent}\n\n" + "\n".join(chunks), encoding="utf-8"
        )
    (diffs / "harness.diff").write_text("\n".join(harness_diffs), encoding="utf-8")
    latest = store.latest(volume_id)
    journal = out / "journal"
    shutil.rmtree(journal, ignore_errors=True)
    journal.mkdir()
    final = files(latest)
    for path, text in sorted(final.items()):
        if path.startswith("journal/"):
            (journal / Path(path).name).write_text(text, encoding="utf-8")

    start_version = history[0]["version"] if history else None
    checks = check(arena, out, events, segments, final, history, start_version)
    checks["restarts"] = len(results) - 1
    checks["elapsed_seconds"] = round(elapsed, 1)
    (out / "checks.json").write_text(json.dumps(checks, indent=2) + "\n", encoding="utf-8")
    return checks


def _kinds(events: list[dict[str, Any]], kind: str) -> list[dict[str, Any]]:
    return [event for event in events if event["kind"] == kind]


def check(
    arena: str,
    out: Path,
    events: list[dict[str, Any]],
    segments: dict[str, list[dict[str, Any]]],
    final: dict[str, str],
    history: list[dict[str, Any]],
    start_version: str | None,
) -> dict[str, Any]:
    """The rehearsal's checks, each with its evidence.

    Returns:
        A section per check, each with ``ok``, and ``ok`` for them all.
    """
    report: dict[str, Any] = {"arena": arena}
    refresh_log = out / "refresh-log.jsonl"
    refreshes = (
        [json.loads(line) for line in refresh_log.read_text().splitlines() if line.strip()]
        if refresh_log.is_file()
        else []
    )

    # Measurements: one a simulated minute, each after a refresh().
    measurements = _kinds(events, "measurement")
    by_series: dict[tuple[str, str, str], list[datetime]] = defaultdict(list)
    for event in measurements:
        payload = event["payload"]
        by_series[(payload["agent_id"], payload["task_id"], payload["metric"])].append(
            datetime.fromisoformat(payload["at"])
        )
    gaps: Counter[int] = Counter()
    for times in by_series.values():
        times.sort()
        for earlier, later in zip(times, times[1:], strict=False):
            gaps[int((later - earlier).total_seconds())] += 1
    points = len({(e["payload"]["trial_id"], e["payload"]["at"]) for e in measurements})
    minute_gaps = sum(count for gap, count in gaps.items() if 55 <= gap <= 65)
    report["measurements"] = {
        "events": len(measurements),
        "points": points,
        "refresh_calls": len(refreshes),
        "spacing_seconds": dict(gaps.most_common(5)),
        "within_a_minute": round(minute_gaps / max(1, sum(gaps.values())), 3),
        "ok": bool(measurements)
        and minute_gaps >= 0.8 * sum(gaps.values())
        and len(refreshes) >= points,
    }

    # Version events carry a diff.
    versions = _kinds(events, "version")
    report["version_events"] = {
        "count": len(versions),
        "with_diff": sum(
            1
            for event in versions
            if any(
                event["payload"]["diff_summary"].get(key) for key in ("added", "removed", "changed")
            )
        ),
        "harness_changed": sum(1 for event in versions if event["payload"]["harness_changed"]),
        "sources": dict(Counter(event["payload"]["source"] for event in versions)),
    }
    report["version_events"]["ok"] = bool(versions) and report["version_events"][
        "with_diff"
    ] == len(versions)

    # A pause and a resume mark the gap.
    statuses = [
        {**event["payload"], "trial_id": event["trial_id"]} for event in _kinds(events, "status")
    ]
    paused = [item for item in statuses if item["state"] == "paused"]
    budget = [item for item in paused if item.get("reason") == "budget_reached"]
    gap_openings = []
    calls = out / "model-calls.jsonl"
    if calls.is_file():
        for line in calls.read_text().splitlines():
            row = json.loads(line)
            if row.get("gap") and row["gap"] not in gap_openings:
                gap_openings.append(row["gap"])
    report["pause_resume"] = {
        "paused_reasons": dict(Counter(str(item.get("reason")) for item in paused)),
        "budget_reached": [
            {"agent": item["agent_id"], "at": item["at"], "detail": item.get("detail")}
            for item in budget
        ],
        "gap_messages": gap_openings[:4],
        "ok": bool(paused) and bool(gap_openings),
    }

    # No pause that ends where it begins, and no budget pause reported twice in a day.
    by_lane: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for item in statuses:
        by_lane[item["trial_id"]].append(item)
    zero_length = [
        {"agent": item["agent_id"], "trial": item["trial_id"], "at": item["at"]}
        for items in by_lane.values()
        for item, after in zip(items, items[1:], strict=False)
        if item["state"] == "paused" and after["state"] == "running" and after["at"] == item["at"]
    ]
    repeated = Counter((item["trial_id"], item["at"][:10]) for item in budget)
    report["pauses"] = {
        "zero_length": zero_length,
        "budget_reached_repeated": [list(key) for key, count in repeated.items() if count > 1],
    }
    report["pauses"]["ok"] = not zero_length and not report["pauses"]["budget_reached_repeated"]

    # The ledger survives resumes (shared account).
    ledgers: dict[str, set[str]] = defaultdict(set)
    keys: dict[str, set[str]] = defaultdict(set)
    for row in refreshes:
        ledgers[row["sim_account"] or "own"].add(row["ledger_id"])
        if row.get("trial_key"):
            keys[row["sim_account"] or "own"].add(row["trial_key"])
    lanes = sum(len({item["task"] for item in items}) for items in segments.values())
    report["ledger"] = {
        "lanes": lanes,
        "ledger_ids": {name: len(ids) for name, ids in ledgers.items()},
        "trial_keys": {name: len(ids) for name, ids in keys.items()},
        "ok": all(len(ids) <= lanes for ids in ledgers.values()),
    }

    # Self-improvement.
    mine = [item for item in segments.get(SELF_AGENT, []) if item["kind"] == "agent"]
    entries = sorted(path for path in final if path.startswith("journal/"))
    sources = [item["harness_source"] for item in mine]
    fallbacks = [event["payload"] for event in _kinds(events, "harness_fallback")]
    changed_paths = {
        path
        for event in versions
        for key in ("added", "changed")
        for path in event["payload"]["diff_summary"].get(key, ())
    }
    spend: dict[str, float] = defaultdict(float)
    for item in mine:
        spend[item["opened"][:10]] += float(item["cost_usd"] or 0.0)
    budget_paused = any(item["agent_id"] == SELF_AGENT for item in budget)
    report["self_improvement"] = {
        "agent_segments": len(mine),
        "journal_entries": len(entries),
        # The seed skips its reflection, with a note, once the budget is spent.
        "journal_each_segment": len(entries)
        >= sum(item["stop_reason"] != "budget_exhausted" for item in mine)
        > 0,
        "playbook_changed": "playbook.md" in changed_paths,
        "harness_changed": "harness/harness.py" in changed_paths,
        "harness_sources": sources,
        "ran_own_loop": any(str(source).startswith("volume@") for source in sources),
        "fallbacks": fallbacks,
        "clean_fallback": bool(fallbacks)
        and all(item["status"] != "failed" for item in mine if item["stop_reason"] != "error"),
        "stop_reasons": [item["stop_reason"] for item in mine],
        "spend_by_day": {day: round(usd, 4) for day, usd in spend.items()},
        "within_budget": all(usd <= DAILY_USD + COSTLY_USD for usd in spend.values()),
        "budget_reached": budget_paused,
        "volume_versions": len(history),
        "start_version": start_version,
        "started_from_memory": bool(history)
        and history[0].get("parent") is None
        and "playbook.md" in final,
    }
    improvement = report["self_improvement"]
    improvement["ok"] = (
        improvement["journal_each_segment"]
        and (improvement["playbook_changed"] or improvement["harness_changed"])
        and improvement["clean_fallback"]
        and improvement["within_budget"]
        and improvement["started_from_memory"]
    )
    report["ok"] = all(
        section.get("ok", True) for section in report.values() if isinstance(section, dict)
    )
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--arena", choices=[*ARENAS, "both"], default="both")
    parser.add_argument("--days", type=int, default=4)
    parser.add_argument("--speed", type=float, default=60.0, help="Simulated seconds a second.")
    parser.add_argument(
        "--hours", default="09:30-16:00", help="The session's hours, shorter for a quick run."
    )
    parser.add_argument("--start", default="2027-01-04T09:00:00", help="Local New York time.")
    parser.add_argument("--endpoint", help="A real OpenAI-compatible model, instead of the script.")
    parser.add_argument("--model", help="The model name to ask --endpoint for.")
    parser.add_argument(
        "--restart-after", type=int, help="Restart the runner after this many sessions."
    )
    args = parser.parse_args()
    if (args.endpoint is None) != (args.model is None):
        parser.error("--endpoint and --model go together")
    out = args.out.resolve()
    arenas = list(ARENAS) if args.arena == "both" else [args.arena]
    reports = {arena: rehearse(arena, out / arena, args) for arena in arenas}
    (out / "summary.json").write_text(json.dumps(reports, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(reports, indent=2))
    return 0 if all(report["ok"] for report in reports.values()) else 1


if __name__ == "__main__":
    sys.exit(main())


__all__ = ["ScriptedModel", "check", "prepare", "rehearse"]
