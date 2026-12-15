"""``harness: self``: the seed loop, the Agent's own loop, and falling back from a broken one."""

from __future__ import annotations

import asyncio
import json
import shutil
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import unquote

import pytest

from plural import Agent
from plural.budget import BUDGET_EXHAUSTED, BudgetExhausted
from plural.execution.engine import execute
from plural.execution.engine.plan import LiveSegment
from plural.execution.engine.trial import TrialRunner
from plural.harness import native_runner
from plural.harness.builtins import BUILTIN_HARNESSES, SELF_LOOP_TOOLS, LoopHarness
from plural.harness.interface import HarnessCompletion, HarnessEnvironment, HarnessStep
from plural.harness.seed import SeedHarness
from plural.harness.segments import (
    SEGMENT_END_VARIABLE,
    SEGMENT_STARTED_VARIABLE,
    request_segment_end,
    segment_ending,
)
from plural.harness.self_loop import BAD_FILE, GOOD_FOLDER, SelfLoop, check_harness
from plural.sandbox.models import DownloadedFile
from plural.verifiers import STOP_REASONS
from plural.volumes import (
    SEED_REFERENCE,
    HostedVolumeStore,
    LocalVolumeStore,
    ManifestEntry,
    VolumeSnapshotter,
    harness_fingerprint,
    harness_path,
    version_event,
)

MODEL = "openai/gpt-5.6"

OWN_LOOP = """
from pathlib import Path

from plural import Harness, HarnessResult


class MyLoop(Harness):
    def run(self, task, agent, environment):
        environment.reset()
        reply = agent.complete([{"role": "user", "content": task.instructions}])
        Path(environment.raw["memory"], "custom.txt").write_text(reply.text)
        return HarnessResult(response="custom ran", metadata={"stop_reason": "agent_response"})
"""

SYNTAX_ERROR = "from plural import Harness\n\nclass Broken(Harness:\n    pass\n"

CRASHES = """
from plural import Harness


class Crashes(Harness):
    def run(self, task, agent, environment):
        environment.reset()
        raise RuntimeError("boom at runtime")
"""


def _call(name: str, **arguments: Any) -> HarnessCompletion:
    return HarnessCompletion(
        text="",
        tool_calls=(
            {
                "id": f"call-{name}",
                "type": "function",
                "function": {"name": name, "arguments": json.dumps(arguments)},
            },
        ),
    )


def _say(text: str) -> HarnessCompletion:
    return HarnessCompletion(text=text)


class _Model:
    """A scripted model behind ``agent.complete``: no gateway, no network."""

    def __init__(self, *script: Any) -> None:
        self.script = list(script)
        self.calls: list[dict[str, Any]] = []
        self.name = "trader"
        self.model = MODEL
        self.instructions = "Do the task well."
        self.context: dict[str, Any] | None = None
        self.raw: dict[str, Any] = {}
        self.harness_config: dict[str, Any] = {}

    def complete(
        self, messages: list[dict[str, Any]], *, tools: Any = None, **options: Any
    ) -> HarnessCompletion:
        self.calls.append(
            {
                "messages": [dict(item) for item in messages],
                "tools": [item["function"]["name"] for item in tools or ()],
                "options": options,
            }
        )
        if not self.script:
            return _say("Nothing more to do.")
        item = self.script.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item


class _Env(HarnessEnvironment):
    """An Environment with one action and no App host."""

    def __init__(self, memory: Path, workspace: Path, version: str | None = None) -> None:
        workspace.mkdir(parents=True, exist_ok=True)
        super().__init__(
            {
                "name": "desk",
                "memory": str(memory),
                "volume_version": version,
                "workspace": str(workspace),
                "limits": {"max_seconds": 600},
                "actions": [
                    {
                        "name": "observe",
                        "description": "Look at the desk.",
                        "parameters": {"type": "object", "properties": {}},
                    }
                ],
            }
        )
        self.resets = 0
        self.steps: list[str] = []

    def reset(self) -> Any:
        self.resets += 1
        self._observation = {"price": 100}
        return self._observation

    def step(self, action: str, /, **arguments: Any) -> HarnessStep:
        self.steps.append(action)
        self.turns += 1
        self._observation = {"price": 101}
        return HarnessStep(observation=self._observation)

    def record_tool(self, *args: Any, **kwargs: Any) -> int | None:
        return None


def _task() -> Any:
    from plural.harness.interface import HarnessTask

    return HarnessTask(id="t", instructions="Keep the desk tidy.")


@pytest.fixture(autouse=True)
def _offline(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (
        "PLURAL_SANDBOX_ROOT",
        "PLURAL_STOP_SECONDS",
        SEGMENT_END_VARIABLE,
        SEGMENT_STARTED_VARIABLE,
    ):
        monkeypatch.delenv(name, raising=False)


def _journal(memory: Path) -> str:
    entries = sorted((memory / "journal").glob("*.md"))
    assert len(entries) == 1, entries
    return entries[0].read_text()


# The seed loop


def test_the_seed_works_the_task_and_writes_a_journal_entry(tmp_path: Path) -> None:
    memory = tmp_path / "memory"
    memory.mkdir()
    (memory / "README.md").write_text("Index: notes.md has my rules.")
    model = _Model(
        _call("write_file", path="/memory/notes.md", content="Prices move by 1."),
        _call("observe"),
        _call("finish", summary="Desk observed."),
        _say("## What I did\nObserved once.\n## What worked\nNotes.\n## What to change\nMore."),
    )
    environment = _Env(memory, tmp_path / "ws")
    result = SelfLoop().run(_task(), model, environment)  # type: ignore[arg-type]
    assert result.response == "Desk observed."
    assert result.metadata["stop_reason"] == "agent_finished"
    assert result.metadata["harness_source"] == "seed"
    assert result.metadata["harness_fallback"] == []
    assert (memory / "notes.md").read_text() == "Prices move by 1."
    assert environment.steps == ["observe"]
    entry = _journal(memory)
    assert "Ended: agent_finished" in entry and "Observed once." in entry
    first = model.calls[0]
    system, opening = first["messages"][0]["content"], first["messages"][1]["content"]
    assert "Do the task well." in system and "/memory/harness/harness.py" in system
    assert "Index: notes.md has my rules." in opening and "first session" in opening
    assert {"observe", "read_file", "edit_file", "run", "reload_harness", "finish"} <= set(
        first["tools"]
    )
    reflection = model.calls[-1]
    assert reflection["options"] == {"max_tokens": 600}
    assert "journal entry" in reflection["messages"][-1]["content"]
    assert (memory / SEED_REFERENCE).read_bytes() == Path(
        __import__("plural.harness.seed", fromlist=["x"]).__file__
    ).read_bytes()


def test_the_next_session_reads_its_latest_journal_entries(tmp_path: Path) -> None:
    memory = tmp_path / "memory"
    (memory / "journal").mkdir(parents=True)
    (memory / "journal" / "2027-01-04T140000Z.md").write_text("Buy less on Mondays.")
    model = _Model(_call("finish", summary="ok"), _say("entry"))
    SelfLoop().run(_task(), model, _Env(memory, tmp_path / "ws"))  # type: ignore[arg-type]
    assert "Buy less on Mondays." in model.calls[0]["messages"][1]["content"]


def test_a_resumed_segment_tells_the_agent_how_long_it_was_paused(tmp_path: Path) -> None:
    memory = tmp_path / "memory"
    memory.mkdir()
    gap = "You were paused from 16:00 Mon to 09:30 Tue (market closed)."
    env = _Env(memory, tmp_path / "ws")
    env._resume = {"history": "none", "step": 3, "gap": gap}
    model = _Model(_call("finish", summary="ok"), _say("entry"))
    SelfLoop().run(_task(), model, env)  # type: ignore[arg-type]
    assert gap in model.calls[0]["messages"][1]["content"]


def test_the_journal_is_named_for_the_segment_start_on_the_runs_clock_and_the_task(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    memory = tmp_path / "memory"
    memory.mkdir()
    monkeypatch.setenv(SEGMENT_STARTED_VARIABLE, "2027-01-05T14:30:00+00:00")
    model = _Model(_call("finish", summary="ok"), _say("entry"))
    SelfLoop().run(_task(), model, _Env(memory, tmp_path / "ws"))  # type: ignore[arg-type]
    entry = memory / "journal" / "2027-01-05T143000Z-t.md"
    assert entry.is_file()
    assert entry.read_text().startswith("# Session 2027-01-05 14:30 UTC")


def test_a_live_segment_hands_the_harness_its_start_on_the_runs_clock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: dict[str, str] = {}

    class _Harnesses:
        def __init__(self, provider: Any) -> None:
            del provider

        async def run(self, *args: Any, env: dict[str, str], **kwargs: Any) -> Any:
            seen.update(env)

    monkeypatch.setattr(execute, "HarnessRunner", _Harnesses)
    monkeypatch.setattr(execute, "_harness_timeout", lambda *args: 60.0)
    origin = datetime(2027, 1, 5, 14, 30, tzinfo=timezone.utc).timestamp()
    runner = SimpleNamespace(
        _run_request=lambda task, player: {},
        _segment_seconds=lambda: 60.0,
        _segment=None,
        live=LiveSegment(seconds=60, speed=600, origin=origin),
        _seats_isolated=lambda task: False,
    )
    player = SimpleNamespace(
        binding=SimpleNamespace(external=None),
        package=SimpleNamespace(definition=None),
        env={},
        user=None,
        seat=None,
    )
    asyncio.run(execute._run_player(runner, None, None, None, player, {}))  # type: ignore[arg-type]
    assert seen[SEGMENT_STARTED_VARIABLE] == "2027-01-05T14:30:00+00:00"


def test_a_used_up_budget_skips_the_journal_with_a_note(tmp_path: Path) -> None:
    memory = tmp_path / "memory"
    memory.mkdir()
    refused = BudgetExhausted("This key reached its spending limit.")
    model = _Model(_call("observe"), refused)
    result = SelfLoop().run(_task(), model, _Env(memory, tmp_path / "ws"))  # type: ignore[arg-type]
    assert len(model.calls) == 2, "no reflection call after the budget ran out"
    assert result.metadata["stop_reason"] == BUDGET_EXHAUSTED
    assert result.metadata["truncated"] is True
    assert "Reflection skipped: the model budget was used up." in _journal(memory)
    assert any("budget" in line for line in result.logs)


def test_tool_errors_come_back_to_the_model_and_the_loop_goes_on(tmp_path: Path) -> None:
    memory = tmp_path / "memory"
    memory.mkdir()
    broken_arguments = HarnessCompletion(
        text="",
        tool_calls=(
            {"id": "x", "type": "function", "function": {"name": "observe", "arguments": "{"}},
        ),
    )
    model = _Model(
        _call("no_such_tool"),
        broken_arguments,
        _call("read_file", path="/etc/passwd"),
        _call("read_file", path="/memory/../outside.txt"),
        _call("edit_file", path="/memory/missing.md", old="a", new="b"),
        _call("finish", summary="done"),
        _say("entry"),
    )
    result = SelfLoop().run(_task(), model, _Env(memory, tmp_path / "ws"))  # type: ignore[arg-type]
    assert result.metadata["stop_reason"] == "agent_finished"
    results = [
        item["content"] for item in model.calls[-2]["messages"] if item.get("role") == "tool"
    ]
    assert "there is no tool 'no_such_tool'" in results[0]
    assert "could not read the arguments" in results[1]
    assert "outside the workspace" in results[2]
    assert "leaves /memory" in results[3]
    assert "Several calls in a row failed" in results[4]


def test_a_long_session_summarizes_its_older_turns(tmp_path: Path) -> None:
    memory = tmp_path / "memory"
    memory.mkdir()
    model = _Model(*[_call("observe") for _ in range(6)], _say("Summary: observed a lot."))
    model.context = {"strategy": "summarize", "max_tokens": 50, "keep_last_turns": 2}
    model.script.append(_call("finish", summary="done"))
    SelfLoop(config={"reflection": False}).run(_task(), model, _Env(memory, tmp_path / "ws"))  # type: ignore[arg-type]
    summarized = [call for call in model.calls if not call["tools"]]
    assert summarized, "a summary call without tools"
    after = model.calls[model.calls.index(summarized[0]) + 1]["messages"]
    assert any("Summary of the session so far" in str(item.get("content")) for item in after)
    assert after[0]["role"] == "system" and "Keep the desk tidy." in after[1]["content"]


def test_the_runner_can_end_the_segment_and_the_seed_still_reflects(tmp_path: Path) -> None:
    memory = tmp_path / "memory"
    memory.mkdir()
    request = tmp_path / "ws" / ".plural" / "segment-end-1.json"

    class _Ending(_Env):
        def step(self, action: str, /, **arguments: Any) -> HarnessStep:
            request_segment_end(request, "market_closed", grace_seconds=60)
            return super().step(action, **arguments)

    model = _Model(_call("observe"), _call("observe"), _say("Closed for the day."))
    environment = _Ending(memory, tmp_path / "ws")
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv(SEGMENT_END_VARIABLE, str(request))
        assert segment_ending() is None
        result = SelfLoop().run(_task(), model, environment)  # type: ignore[arg-type]
        ending = segment_ending()
    assert ending is not None and ending.reason == "market_closed"
    assert ending.grace_seconds == 60
    assert environment.steps == ["observe"]
    assert result.metadata["stop_reason"] == "segment_ended"
    assert result.metadata["truncated"] is True
    assert "Closed for the day." in _journal(memory)


def test_the_native_loop_reads_the_same_request(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert native_runner.SEGMENT_END_VARIABLE == SEGMENT_END_VARIABLE
    request = tmp_path / "end.json"
    monkeypatch.setenv(SEGMENT_END_VARIABLE, str(request))
    assert not native_runner._segment_end_requested()
    request_segment_end(request, "by_owner")
    assert native_runner._segment_end_requested()
    assert "segment_ended" in native_runner._BUDGET_STOPS


# The Agent's own loop


def test_an_agent_writes_its_own_loop_and_the_next_segment_runs_it(tmp_path: Path) -> None:
    store = LocalVolumeStore(tmp_path / "store")
    volume = store.create_volume("trader")
    first = VolumeSnapshotter(store, volume_id=volume, root=tmp_path / "one")
    first.start(None)
    model = _Model(
        _call("write_file", path="/memory/harness/harness.py", content=OWN_LOOP),
        _call("reload_harness", reason="a shorter loop"),
    )
    result = SelfLoop().run(_task(), model, _Env(first.root, tmp_path / "ws"))  # type: ignore[arg-type]
    assert result.metadata["stop_reason"] == "harness_reload"
    assert "harness_reload" in STOP_REASONS
    assert "Reloaded my own loop: a shorter loop" in _journal(first.root)
    one = first.end(execution_id=None, source="segment_end")
    assert one.version is not None and "harness/harness.py" in one.diff_summary["added"]
    event = version_event(one, agent_id="trader", source="segment_end")
    assert event is not None and event[0]["harness_changed"] is True

    second = VolumeSnapshotter(store, volume_id=volume, root=tmp_path / "two")
    second.start(None)
    model = _Model(_say("from my loop"))
    result = SelfLoop(config={"probation_turns": 1}).run(
        _task(),
        model,  # type: ignore[arg-type]
        _Env(second.root, tmp_path / "ws", version=one.version.version),
    )
    assert result.response == "custom ran"
    assert result.metadata["harness_source"] == f"volume@{one.version.version}"
    assert (second.root / "custom.txt").read_text() == "from my loop"
    good = json.loads((second.root / GOOD_FOLDER / "good.json").read_text())
    assert good["version"] == one.version.version
    two = second.end(execution_id=None, source="segment_end")
    assert two.version is not None
    assert [item["version"] for item in store.versions(volume)] == [
        two.version.version,
        one.version.version,
    ]
    assert "custom.txt" in two.diff_summary["added"]


def test_a_loop_with_a_syntax_error_falls_back_to_the_seed(tmp_path: Path) -> None:
    memory = tmp_path / "memory"
    (memory / "harness").mkdir(parents=True)
    (memory / "harness" / "harness.py").write_text(SYNTAX_ERROR)
    version = "a" * 64
    model = _Model(_call("finish", summary="seeded"), _say("entry"))
    result = SelfLoop().run(_task(), model, _Env(memory, tmp_path / "ws", version))  # type: ignore[arg-type]
    assert result.metadata["harness_source"] == "seed"
    [fallback] = result.metadata["harness_fallback"]
    assert fallback["failed_version"] == version and fallback["using"] == "seed"
    assert "SyntaxError" in fallback["error"] and len(fallback["error"]) <= 2000
    assert "did not pass the check" in model.calls[0]["messages"][1]["content"]
    assert len(json.loads((memory / BAD_FILE).read_text())) == 1
    again = SelfLoop().run(_task(), _Model(_say("x")), _Env(memory, tmp_path / "ws", version))  # type: ignore[arg-type]
    assert "marked bad earlier" in again.metadata["harness_fallback"][0]["error"]


def test_a_loop_that_raises_in_its_first_turns_falls_back_and_is_marked_bad(
    tmp_path: Path,
) -> None:
    memory = tmp_path / "memory"
    (memory / "harness").mkdir(parents=True)
    (memory / "harness" / "harness.py").write_text(CRASHES)
    version = "b" * 64
    environment = _Env(memory, tmp_path / "ws", version)
    model = _Model(_call("finish", summary="seeded"), _say("entry"))
    result = SelfLoop().run(_task(), model, environment)  # type: ignore[arg-type]
    assert result.metadata["harness_source"] == "seed"
    [fallback] = result.metadata["harness_fallback"]
    assert "boom at runtime" in fallback["error"] and fallback["using"] == "seed"
    assert environment.resets == 1, "the seed carries on from where the episode stands"
    assert "failed while running" in model.calls[0]["messages"][1]["content"]
    assert "boom at runtime" in next(iter(json.loads((memory / BAD_FILE).read_text()).values()))


def test_a_broken_new_loop_falls_back_to_the_last_good_one(tmp_path: Path) -> None:
    memory = tmp_path / "memory"
    (memory / "harness").mkdir(parents=True)
    (memory / "harness" / "harness.py").write_text(OWN_LOOP)
    good_version = "c" * 64
    SelfLoop(config={"probation_turns": 1}).run(
        _task(),
        _Model(_say("worked"), _say("entry")),  # type: ignore[arg-type]
        _Env(memory, tmp_path / "ws", good_version),
    )
    (memory / "harness" / "harness.py").write_text(CRASHES)
    result = SelfLoop().run(
        _task(),
        _Model(_say("good again")),  # type: ignore[arg-type]
        _Env(memory, tmp_path / "ws", "d" * 64),
    )
    assert result.response == "custom ran"
    assert result.metadata["harness_source"] == f"volume@{good_version}"
    [fallback] = result.metadata["harness_fallback"]
    assert fallback["failed_version"] == "d" * 64
    assert fallback["using"] == f"volume@{good_version}"
    assert (memory / "custom.txt").read_text() == "good again"


def test_reload_refuses_a_loop_that_does_not_load_and_the_session_goes_on(
    tmp_path: Path,
) -> None:
    memory = tmp_path / "memory"
    memory.mkdir()
    model = _Model(
        _call("write_file", path="/memory/harness/harness.py", content=SYNTAX_ERROR),
        _call("reload_harness", reason="try"),
        _call("finish", summary="kept the seed"),
        _say("entry"),
    )
    result = SelfLoop().run(_task(), model, _Env(memory, tmp_path / "ws"))  # type: ignore[arg-type]
    assert result.metadata["stop_reason"] == "agent_finished"
    reply = model.calls[2]["messages"][-1]["content"]
    assert "did not pass the check" in reply and "SyntaxError" in reply


def test_the_seed_reference_is_itself_a_loop_that_passes_the_check(tmp_path: Path) -> None:
    import plural.harness.seed as seed

    target = tmp_path / "harness" / "harness.py"
    target.parent.mkdir()
    shutil.copyfile(seed.__file__, target)
    assert check_harness(target, config={}) is None
    (tmp_path / "harness" / "two.py").write_text(OWN_LOOP)
    target.write_text(OWN_LOOP + "\n\nclass Second(MyLoop):\n    pass\n")
    problem = check_harness(target, config={})
    assert problem is not None and "exactly one" in problem


def test_a_check_that_hangs_times_out(tmp_path: Path) -> None:
    target = tmp_path / "harness.py"
    target.write_text("import time\ntime.sleep(60)\n")
    problem = check_harness(target, config={}, timeout=5)
    assert problem is not None and "longer than 5 s" in problem


# Versions, events, and the runner


def test_seed_reference_never_counts_as_a_change_to_the_agents_loop(tmp_path: Path) -> None:
    assert harness_path("harness/harness.py") and not harness_path(SEED_REFERENCE)
    empty = harness_fingerprint(tmp_path)
    (tmp_path / "harness").mkdir()
    (tmp_path / SEED_REFERENCE).write_text("seed")
    assert harness_fingerprint(tmp_path) == empty
    (tmp_path / "harness" / "harness.py").write_text("loop")
    assert harness_fingerprint(tmp_path) != empty


class _Result:
    def __init__(self, **fields: Any) -> None:
        self.fields = fields

    def model_copy(self, *, update: dict[str, Any]) -> _Result:
        return _Result(**{**self.fields, **update})


class _Runner(TrialRunner):
    """A TrialRunner whose sandbox steps are stubs, to see the self loop's wiring alone."""

    def __init__(self, volume: VolumeSnapshotter, report: dict[str, Any]) -> None:
        self.volume = volume
        self.volume_version = None
        self.volume_save = None
        self.events: list[tuple[str, dict[str, Any], str]] = []
        self.emit = lambda kind, payload, key: self.events.append((kind, payload, key))
        self.harness_watch_seconds = 0.05
        self.harness_source = None
        self._segment = None
        self.spec = SimpleNamespace(trial_id="trial-1")
        self.report = report
        self.recorded: list[Any] = []
        self._agent = SimpleNamespace(name="trader", agent=SimpleNamespace(volume=True))

    @property
    def agent(self) -> Any:
        return self._agent

    def _plan(self, retry: int, execution_id: int) -> Any:
        return SimpleNamespace(execution_id=execution_id, artifacts=(), secrets={"KEY": "s3cr3t"})

    def _begin(self, attempt: Any) -> Any:
        return None

    async def _authorize(self, attempt: Any) -> None:
        return None

    async def _provision(self, attempt: Any) -> Any:
        return None

    async def _setup(self, attempt: Any, handle: Any) -> None:
        return None

    async def _execute(self, attempt: Any, handle: Any) -> None:
        folder = self.volume.root / "harness"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "harness.py").write_text(OWN_LOOP)
        await asyncio.sleep(0.4)
        (self.volume.root / "notes.md").write_text("after the change")

    async def _collect(self, attempt: Any, handle: Any) -> None:
        attempt.artifacts = (
            DownloadedFile(path="result.json", data=json.dumps(self.report).encode()),
        )

    async def _verify(self, attempt: Any) -> None:
        return None

    async def _teardown(self, attempt: Any, handle: Any) -> None:
        return None

    async def _scored(self, attempt: Any) -> Any:
        return _Result(volume_in=None, volume_out=None)

    async def _record(self, attempt: Any, result: Any, heartbeat: Any) -> None:
        self.recorded.append(result)


def test_the_runner_saves_harness_changes_and_emits_version_and_fallback_events(
    tmp_path: Path,
) -> None:
    store = LocalVolumeStore(tmp_path / "store")
    volume = store.create_volume("trader")
    version = "e" * 64
    report = {
        "response": "ok",
        "harness_source": "seed",
        "harness_fallback": [
            {"failed_version": version, "error": "boom with s3cr3t", "using": "seed", "at": "t"}
        ],
    }
    runner = _Runner(VolumeSnapshotter(store, volume_id=volume, root=tmp_path / "m"), report)
    result = asyncio.run(runner.run(0, 7))
    kinds = [(kind, payload.get("source")) for kind, payload, _ in runner.events]
    assert kinds == [
        ("version", "harness_changed"),
        ("version", "segment_end"),
        ("harness_fallback", None),
    ]
    changed = runner.events[0][1]
    assert changed["harness_changed"] is True
    assert changed["diff_summary"]["added"] == ["harness/harness.py"]
    assert runner.events[1][1]["diff_summary"]["added"] == ["notes.md"]
    fallback, key = runner.events[2][1], runner.events[2][2]
    assert fallback == {
        "agent_id": "trader",
        "failed_version": version,
        "error": "boom with ***",
        "using": "seed",
        "at": "t",
    }
    assert key == f"7:harness_fallback:{version}"
    assert result.fields["harness_source"] == "seed"
    assert len(store.versions(volume)) == 2


def test_the_runner_ignores_a_harness_source_in_an_unexpected_shape(tmp_path: Path) -> None:
    store = LocalVolumeStore(tmp_path / "store")
    volume = store.create_volume("trader")
    runner = _Runner(
        VolumeSnapshotter(store, volume_id=volume, root=tmp_path / "m"),
        {"harness_source": "volume@../../etc"},
    )
    runner.emit = None  # type: ignore[assignment]
    result = asyncio.run(runner.run(0, 1))
    assert "harness_source" not in result.fields


def test_request_segment_end_writes_to_each_running_harness(tmp_path: Path) -> None:
    from plural.execution.engine.execute import _Segment

    uploads: list[tuple[str, str, bytes]] = []

    class _Provider:
        async def upload_files(self, handle: Any, files: Any, *, root: str) -> None:
            uploads.extend((root, item.path, item.data) for item in files)

        async def stop_user_processes(self, handle: Any, users: Any) -> None:
            uploads.append(("stopped", str(list(users)), b""))

    runner = _Runner(VolumeSnapshotter(LocalVolumeStore(tmp_path), volume_id="x"), {})
    assert asyncio.run(runner.request_segment_end("by_owner")) is False

    async def scenario() -> bool:
        player = SimpleNamespace(workspace="/workspace/harness", user="agent")
        runner._segment = _Segment(_Provider(), None, [player], ".plural/segment-end-3.json")  # type: ignore[arg-type]
        asked = await runner.request_segment_end("market_closed", grace_seconds=0.05)
        await asyncio.sleep(0.2)
        return asked

    assert asyncio.run(scenario()) is True
    root, path, data = uploads[0]
    assert (root, path) == ("/workspace/harness", ".plural/segment-end-3.json")
    assert json.loads(data)["reason"] == "market_closed"
    assert uploads[1] == ("stopped", "['agent']", b"")


class _Client:
    """A fake Plural API client: the Volume endpoints, over a local store."""

    def __init__(self, store: LocalVolumeStore) -> None:
        self.store = store
        self.requests: list[tuple[str, str]] = []
        self.volume = ""

    def request(self, method: str, path: str, **kwargs: Any) -> Any:
        self.requests.append((method, path))
        parts = unquote(path).strip("/").split("/")
        if method == "POST" and parts == ["volumes"]:
            self.volume = self.store.create_volume(kwargs["json"]["name"])
            return {"id": self.volume}
        if method == "PUT" and parts[0] == "blobs":
            self.store.put_blob(self.volume, parts[1].removeprefix("sha256:"), kwargs["content"])
            return {}
        volume = parts[1]
        if method == "POST" and parts[2:] == ["blobs", "check"]:
            given = kwargs["json"]["sha256"]
            return {"present": sorted(self.store.has_blobs(volume, given))}
        if method == "POST" and parts[2:] == ["versions"]:
            body = kwargs["json"]
            manifest = {
                path: ManifestEntry.from_json(entry) for path, entry in body["manifest"].items()
            }
            version = self.store.post_version(
                volume, parent=body["parent"], manifest=manifest, execution_id=None
            )
            assert version == body["version"]
            return {"version": version}
        if method == "GET" and parts[2:3] == ["versions"]:
            manifest = self.store.get_manifest(volume, parts[3])
            return {
                "files": [{"path": path, **entry.to_json()} for path, entry in manifest.items()]
            }
        if method == "GET" and len(parts) == 2:
            return {"latest_version": self.store.latest(volume)}
        raise AssertionError(f"unexpected {method} {path}")

    def request_bytes(self, method: str, path: str) -> bytes:
        self.requests.append((method, path))
        return self.store.get_blob(self.volume, unquote(path).split("sha256:")[1])


def test_versions_of_the_agents_own_loop_reach_the_api(tmp_path: Path) -> None:
    client = _Client(LocalVolumeStore(tmp_path / "server"))
    store = HostedVolumeStore(client)  # type: ignore[arg-type]
    volume = store.create_volume("trader")
    first = VolumeSnapshotter(store, volume_id=volume, root=tmp_path / "one")
    first.start(None)
    (first.root / "harness").mkdir()
    (first.root / "harness" / "harness.py").write_text(OWN_LOOP)
    saved = first.end(execution_id=None, source="harness_changed")
    assert saved.version is not None
    second = VolumeSnapshotter(store, volume_id=volume, root=tmp_path / "two")
    second.start(saved.version.version)
    assert (second.root / "harness" / "harness.py").read_text() == OWN_LOOP
    paths = {(method, unquote(path).split("/")[-1]) for method, path in client.requests}
    assert ("POST", "versions") in paths and ("POST", "check") in paths
    assert any(method == "PUT" and "sha256:" in unquote(path) for method, path in client.requests)


# The Agent and its options


def test_harness_self_needs_a_volume_and_its_options_are_checked() -> None:
    agent = Agent(model=MODEL, harness="self", volume=True)
    package = agent._resolved_package()
    assert package is not None
    assert package.definition.command[-1] == "self_loop.py:SelfLoop"
    assert package.definition.setup == ()
    with pytest.raises(ValueError, match="volume: true"):
        Agent(model=MODEL, harness="self")
    with pytest.raises(ValueError, match="reflection_turns"):
        Agent(model=MODEL, harness="self", volume=True, harness_config={"reflection_turns": 9})
    tuned = Agent(model=MODEL, harness="self", volume=True, harness_config={"reflection": False})
    assert tuned.content_hash != agent.content_hash
    LoopHarness(name="mine", version="0.1.0", description="", loop="self", options={}).check()
    with pytest.raises(ValueError, match="tool kits"):
        LoopHarness(
            name="mine",
            version="0.1.0",
            description="",
            loop="self",
            options={"toolkits": ["pdf_viewer"]},
        ).check()


def test_the_builtin_matches_the_seed_it_runs() -> None:
    spec = BUILTIN_HARNESSES["self"]
    assert spec.pinned_version == SeedHarness.version == SelfLoop.version
    assert SELF_LOOP_TOOLS == SeedHarness.tools() == SelfLoop.tools()
    assert spec.context_strategies == SeedHarness.context_strategies()
    assert "segment_ended" in STOP_REASONS


def test_two_tasks_starting_together_keep_their_own_journal_entries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from plural.harness.interface import HarnessTask

    memory = tmp_path / "memory"
    memory.mkdir()
    monkeypatch.setenv(SEGMENT_STARTED_VARIABLE, "2027-01-05T14:30:00+00:00")
    for task in ("make-money", "bollinger-rsi"):
        model = _Model(_call("finish", summary="ok"), _say(f"entry for {task}"))
        SelfLoop().run(  # type: ignore[arg-type]
            HarnessTask(id=task, instructions="Trade."), model, _Env(memory, tmp_path / task)
        )
    entries = sorted(path.name for path in (memory / "journal").iterdir())
    assert entries == ["2027-01-05T143000Z-bollinger-rsi.md", "2027-01-05T143000Z-make-money.md"]


# Tools the seed offers, and tools an Agent builds


def test_the_seed_offers_web_fetch_unless_its_tools_are_minimal(tmp_path: Path) -> None:
    memory = tmp_path / "memory"
    memory.mkdir()
    full = _Model(_say("Done."), _say("## What I did\nNothing."))
    SeedHarness().run(_task(), full, _Env(memory, tmp_path / "ws"))  # type: ignore[arg-type]
    assert "web_fetch" in full.calls[0]["tools"]
    assert "web_fetch reads a web page" in full.calls[0]["messages"][0]["content"]
    assert "pip install --target /memory/lib" in full.calls[0]["messages"][0]["content"]
    assert "can't create accounts or get API keys" in full.calls[0]["messages"][0]["content"]

    bare = _Model(_say("Done."), _say("## What I did\nNothing."))
    SeedHarness(config={"tools": "minimal"}).run(  # type: ignore[arg-type]
        _task(), bare, _Env(memory, tmp_path / "ws2")
    )
    assert "web_fetch" not in bare.calls[0]["tools"]
    assert {"read_file", "run", "reload_harness"} <= set(bare.calls[0]["tools"])


def test_web_fetch_reads_a_page_as_text(tmp_path: Path) -> None:
    import http.server
    import threading

    page = (
        b"<!doctype html><html><head><title>t</title><style>.x{}</style></head>"
        b"<body><script>alert(1)</script><h1>AAPL</h1><p>Up 2% on earnings.</p></body></html>"
    )

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802 - the stdlib's name
            body = page if self.path == "/" else b"nope"
            self.send_response(200 if self.path == "/" else 404)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args: Any) -> None:
            return None

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        memory = tmp_path / "memory"
        memory.mkdir()
        model = _Model(
            _call("web_fetch", url=url + "/"),
            _call("web_fetch", url=url + "/missing"),
            _call("web_fetch", url="file:///etc/passwd"),
            _say("Read the news."),
            _say("## What I did\nRead."),
        )
        SeedHarness().run(_task(), model, _Env(memory, tmp_path / "ws"))  # type: ignore[arg-type]
    finally:
        server.shutdown()
    results = [
        message["content"]
        for message in model.calls[3]["messages"]
        if message.get("role") == "tool"
    ]
    assert "AAPL" in results[0] and "Up 2% on earnings." in results[0]
    assert "alert(1)" not in results[0] and ".x{}" not in results[0]
    assert "404" in results[1]
    assert "must start with http" in results[2]


def test_an_agents_own_loop_adds_a_tool_and_every_call_is_recorded(tmp_path: Path) -> None:
    from plural.harness.seed import SeedTool

    recorded: list[tuple[str, Any]] = []

    class Mine(SeedHarness):
        def extra_tools(self, environment: HarnessEnvironment) -> list[SeedTool]:
            return [
                SeedTool(
                    name="sma",
                    description="The simple moving average of some prices.",
                    parameters={
                        "type": "object",
                        "properties": {"prices": {"type": "array"}},
                        "required": ["prices"],
                    },
                    run=lambda arguments: str(sum(arguments["prices"]) / len(arguments["prices"])),
                ),
                SeedTool(
                    name="run",
                    description="A clash with the seed's own run.",
                    parameters={"type": "object", "properties": {}},
                    run=lambda arguments: "never",
                ),
            ]

    class Recording(_Env):
        def record_tool(self, *args: Any, **kwargs: Any) -> int | None:
            recorded.append((args[0], args[2]))
            return None

    memory = tmp_path / "memory"
    memory.mkdir()
    model = _Model(
        _call("sma", prices=[1, 2, 3]),
        _say("The average is 2."),
        _say("## What I did\nAveraged."),
    )
    result = Mine().run(_task(), model, Recording(memory, tmp_path / "ws"))  # type: ignore[arg-type]
    assert result.response == "The average is 2."
    assert model.calls[0]["tools"].count("run") == 1
    assert "sma" in model.calls[0]["tools"]
    assert recorded == [("sma", "2.0")]


def test_packages_in_memory_lib_are_on_the_shells_path(tmp_path: Path) -> None:
    memory = tmp_path / "memory"
    (memory / "lib" / "hello").mkdir(parents=True)
    (memory / "lib" / "hello" / "__init__.py").write_text("GREETING = 'hi from memory'\n")
    model = _Model(
        _call("run", command="python3 -c 'import hello; print(hello.GREETING)'"),
        _say("Done."),
        _say("## What I did\nRan."),
    )
    SeedHarness().run(_task(), model, _Env(memory, tmp_path / "ws"))  # type: ignore[arg-type]
    output = [m["content"] for m in model.calls[1]["messages"] if m.get("role") == "tool"]
    assert "hi from memory" in output[0]
