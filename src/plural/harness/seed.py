"""The seed loop of ``harness: self``: a general agent loop on the class Harness API.

An Agent with ``harness: self`` starts in this loop and may replace it. Plural
copies this file to ``/memory/harness/seed_reference.py`` each segment, so the
Agent can copy it to ``/memory/harness/harness.py`` and change it, or subclass
:class:`SeedHarness` there. Either way the new loop is an ordinary
:class:`plural.Harness`: it calls models only through ``agent.complete`` and
acts only through ``environment.step``.

Each segment the loop:

1. Reads what the Agent keeps in ``/memory``: ``README.md``, ``notes.md``, and
   its latest journal entries, and puts them in its first message.
2. Works the Task with the Environment's actions and its own tools:
   ``read_file``, ``write_file``, ``edit_file``, ``list_files`` (the workspace
   and ``/memory``), ``run`` (a shell in the workspace), ``web_fetch`` (a web
   page or API as text; left out with ``tools: minimal``), ``reload_harness``,
   and any the Agent's own loop adds with ``extra_tools``.
3. Keeps its context within bounds with the Agent's context policy, or by
   summarizing older turns.
4. Stops when the Environment ends the episode, the Agent finishes, time or the
   budget runs out, the runner ends the segment, or the Agent reloads its loop.
5. Writes a short journal entry to ``/memory/journal/``: what it did, what
   worked, and what to change. It is skipped, with a note, when the budget is
   used up.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import subprocess
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, ClassVar

from plural.budget import BUDGET_EXHAUSTED, BudgetExhausted
from plural.common import ContextStrategy, HarnessTool
from plural.harness.deadline import episode_deadline
from plural.harness.interface import (
    HarnessAgent,
    HarnessCompletion,
    HarnessEnvironment,
    HarnessResult,
    HarnessTask,
)
from plural.harness.models import Harness
from plural.harness.segments import segment_ending, segment_started_at

MEMORY_MOUNT = "/memory"
HARNESS_FILE = "harness/harness.py"
JOURNAL_FOLDER = "journal"

_OUTPUT_CHARS = 20_000
_LIST_LIMIT = 300
_RUN_SECONDS = 120.0
_RUN_MAX_SECONDS = 600.0
_RETRY_SECONDS = (2.0, 5.0, 15.0)
_MAX_TOOL_ERRORS_IN_A_ROW = 10
_HIDDEN = {".git", "__pycache__", ".plural", "node_modules"}
_FETCH_SECONDS = 30.0
_FETCH_MAX_BYTES = 2 * 1024 * 1024
_FETCH_USER_AGENT = "Plural-Agent/1.0 (+https://pluralintel.com)"
LIBRARY_FOLDER = "lib"
"""``/memory/lib``: packages the Agent installs with ``pip install --target``, kept."""
TOOL_SETS = ("full", "minimal")
_TRANSIENT = (
    "429",
    "rate_limit",
    "rate limited",
    "overloaded",
    "unavailable",
    "502",
    "503",
    "504",
    "timed out",
    "temporarily",
)
_DEFAULT_CONTEXT = {"strategy": "summarize", "max_tokens": 60_000, "keep_last_turns": 6}
_SUMMARY_PROMPT = (
    "Summarize this conversation so the assistant can carry on. Keep the goal, what it has "
    "tried and learned, decisions made, open questions, and anything still pending. Be "
    "concise and concrete."
)
_REFLECTION_PROMPT = (
    "This session is ending ({reason}). Write a short journal entry for your future self, "
    "in Markdown, under 300 words, with three headings: What I did, What worked, What to "
    "change. Be specific: name actions, numbers, and files. If you learned something worth "
    "keeping beyond the journal, you may update /memory/notes.md or /memory/README.md with "
    "the file tools first. Reply with the entry itself as plain text."
)


def _schema(properties: dict[str, Any], required: tuple[str, ...] = ()) -> dict[str, Any]:
    return {"type": "object", "properties": properties, "required": list(required)}


_STRING = {"type": "string"}
_TOOL_SPECS: dict[str, tuple[str, dict[str, Any]]] = {
    "read_file": (
        "Read a text file in the workspace or in /memory. Lines are numbered; use offset "
        "and limit to read part of a long file.",
        _schema(
            {
                "path": {**_STRING, "description": "A workspace path, or /memory/..."},
                "offset": {"type": "integer", "description": "First line, from 1."},
                "limit": {"type": "integer", "description": "How many lines."},
            },
            ("path",),
        ),
    ),
    "write_file": (
        "Write a whole text file in the workspace or in /memory, creating folders.",
        _schema({"path": _STRING, "content": _STRING}, ("path", "content")),
    ),
    "edit_file": (
        "Replace exact text in a file. old must appear exactly once unless replace_all.",
        _schema(
            {
                "path": _STRING,
                "old": {**_STRING, "description": "The exact text to replace."},
                "new": {**_STRING, "description": "What to put in its place."},
                "replace_all": {"type": "boolean"},
            },
            ("path", "old", "new"),
        ),
    ),
    "list_files": (
        "List the files under a folder in the workspace or in /memory.",
        _schema({"path": {**_STRING, "description": "Defaults to the workspace."}}),
    ),
    "run": (
        "Run a shell command in the workspace and see its output. It has no network "
        "credentials and stops after timeout_seconds.",
        _schema(
            {
                "command": _STRING,
                "timeout_seconds": {"type": "number", "description": "Default 120, at most 600."},
            },
            ("command",),
        ),
    ),
    "web_fetch": (
        "Fetch a web page or API over http(s) and read it as text. HTML is turned into "
        "its readable text. Use it to research; it can't reach hosts the run denies.",
        _schema(
            {
                "url": {**_STRING, "description": "An http:// or https:// address."},
                "max_chars": {"type": "integer", "description": "Default 20000."},
            },
            ("url",),
        ),
    ),
    "reload_harness": (
        "Check /memory/harness/harness.py and, if it loads, end this session so the next "
        "one starts in it. If it doesn't load, you get the error and this session goes on.",
        _schema({"reason": {**_STRING, "description": "What you changed and why."}}),
    ),
    "finish": (
        "End the episode when the task is complete or you cannot make further progress.",
        _schema({"summary": {**_STRING, "description": "A short description of the outcome."}}),
    ),
}
_FILE_TOOLS = ("read_file", "write_file", "edit_file", "list_files")


@dataclass(frozen=True)
class SeedTool:
    """A tool an Agent's own loop adds to the seed's, from ``SeedHarness.extra_tools``.

    ``run`` gets the call's arguments and returns the text the model reads. It runs
    in the loop's process, as the Agent, and each call is recorded like the seed's
    own tools. Raise :class:`ToolError` with a message the model can act on.
    """

    name: str
    description: str
    parameters: dict[str, Any]
    run: Callable[[dict[str, Any]], str]


class _Text(HTMLParser):
    """An HTML page's readable text: no scripts, styles, or markup."""

    _SKIP = {"script", "style", "noscript", "svg", "head"}
    _BREAK = {"p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "section"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.skipping = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in self._SKIP:
            self.skipping += 1
        elif tag in self._BREAK:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in self._SKIP and self.skipping:
            self.skipping -= 1

    def handle_data(self, data: str) -> None:
        if not self.skipping:
            self.parts.append(data)


def html_text(html: str) -> str:
    """The readable text of an HTML page, with blank runs collapsed.

    Returns:
        The text.
    """
    parser = _Text()
    with contextlib.suppress(Exception):
        parser.feed(html)
    text = "".join(parser.parts)
    lines = (re.sub(r"[ \t\r\f\v]+", " ", line).strip() for line in text.split("\n"))
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


class ToolError(Exception):
    """A tool call that failed in a way the model can fix; its message is shown to it."""


class _BudgetSpent(Exception):
    """The Agent's model budget is used up."""


def budget_exhausted(error: BaseException) -> bool:
    """Whether a model call failed because the Agent's budget is used up.

    Returns:
        True for ``BudgetExhausted``, which ``agent.complete`` raises for a gateway
        refusal and for a spent local budget alike.
    """
    return isinstance(error, BudgetExhausted)


def _transient(error: BaseException) -> bool:
    if isinstance(error, (urllib.error.URLError, ConnectionError, TimeoutError)):
        return True
    text = str(error).lower()
    return any(marker in text for marker in _TRANSIENT)


def _clip(text: str, limit: int = _OUTPUT_CHARS) -> str:
    if len(text) <= limit:
        return text
    head = limit * 3 // 4
    tail = limit - head
    return f"{text[:head]}\n[... {len(text) - limit} characters cut ...]\n{text[-tail:]}"


def _text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    try:
        return json.dumps(value, indent=1, sort_keys=True, default=str)
    except (TypeError, ValueError):
        return str(value)


def _tokens(messages: list[dict[str, Any]]) -> int:
    """A rough size of a context in tokens: four characters each."""
    return len(json.dumps(messages, default=str)) // 4


def _sandbox_path(path: str) -> Path:
    root = os.environ.get("PLURAL_SANDBOX_ROOT")
    if root and path.startswith("/"):
        return Path(root) / path.removeprefix("/")
    return Path(path)


def memory_root(environment: HarnessEnvironment) -> Path | None:
    """The folder mounted as ``/memory`` for this Agent, or ``None`` without a Volume.

    Returns:
        The resolved folder.
    """
    given = environment.raw.get("memory")
    return Path(str(given)).resolve() if given else None


@dataclass
class _Session:
    """One segment of the seed loop: its context, tools, and limits."""

    harness: SeedHarness
    task: HarnessTask
    agent: HarnessAgent
    environment: HarnessEnvironment
    messages: list[dict[str, Any]] = field(default_factory=list)
    logs: list[str] = field(default_factory=list)
    turns: int = 0
    tool_errors: int = 0
    budget_line: str | None = None
    budget_spent: bool = False
    stop_reason: str | None = None
    summary: str | None = None
    reload_reason: str | None = None
    started_at: datetime = field(
        default_factory=lambda: segment_started_at() or datetime.now(timezone.utc)
    )
    """When the segment started, on the run's clock in a live run."""

    def __post_init__(self) -> None:
        config = self.harness.config
        self.memory = memory_root(self.environment)
        workspace = str(self.environment.raw.get("workspace") or "/workspace/environment")
        self.workspace = _sandbox_path(workspace).resolve()
        self.deadline = episode_deadline(_limits(self.environment))
        given = config.get("_deadline")
        if isinstance(given, (int, float)):
            # Plural's self loop passes the episode's deadline to a loop it starts late.
            self.deadline = min(self.deadline, float(given))
        self.reflect_on = bool(config.get("reflection", True)) and self.memory is not None
        self.reserve = float(config.get("reflection_seconds", 60)) if self.reflect_on else 0.0
        limit = _limits(self.environment).get("max_turns") or config.get("max_turns")
        self.max_turns = int(limit) if limit else None
        self.actions = {
            str(item.get("name")): item
            for item in self.environment.actions
            if item.get("name") and item.get("name") not in {"reset", "step"}
        }
        self.autonomous = bool(self.environment.raw.get("autonomous")) and "wait" in self.actions
        self.finish_allowed = bool(self.environment.raw.get("allow_finish", True))
        self.policy = dict(self.agent.context or _DEFAULT_CONTEXT)
        tool_set = str(config.get("tools") or "full")
        self.tool_set = tool_set if tool_set in TOOL_SETS else "full"
        self.extra: dict[str, SeedTool] = {}
        for tool in self.harness.extra_tools(self.environment):
            if tool.name in _TOOL_SPECS or tool.name in self.actions or tool.name in self.extra:
                self.logs.append(f"extra tool {tool.name!r} skipped: the name is taken")
                continue
            self.extra[tool.name] = tool

    # The loop

    def run(self) -> HarnessResult:
        observation = self._start()
        self.messages = [
            {"role": "system", "content": self.system_prompt()},
            {"role": "user", "content": self.opening(observation)},
        ]
        final = ""
        while self.stop_reason is None:
            if self._should_stop():
                break
            self._compact()
            try:
                completion = self.complete(self.messages, self.tools())
            except _BudgetSpent:
                self._stop("budget")
                break
            self.turns += 1
            self._note_budget(completion)
            message: dict[str, Any] = {"role": "assistant", "content": completion.text or ""}
            if completion.tool_calls:
                message["tool_calls"] = list(completion.tool_calls)
            self.messages.append(message)
            if completion.text:
                final = completion.text
            if not completion.tool_calls:
                if self.autonomous:
                    self._wait()
                    continue
                self.stop_reason = "agent_response"
                break
            self._act(list(completion.tool_calls))
        self.reflect()
        return self._result(final)

    def _start(self) -> Any:
        resume = self.environment.resume
        if resume is not None:
            return resume.observation if resume.observation is not None else ""
        if self.environment.seated:
            return self.environment.observation
        return self.environment.reset()

    def _should_stop(self) -> bool:
        ending = segment_ending()
        if ending is not None:
            self.logs.append(f"The runner ended the segment: {ending.reason}.")
            self.stop_reason = "segment_ended"
            # Keep what the grace period allows for the journal.
            self.deadline = min(self.deadline, time.monotonic() + ending.grace_seconds)
            self.reserve = max(0.0, ending.grace_seconds - 5.0) if self.reflect_on else 0.0
            return True
        if self.max_turns is not None and self.turns >= self.max_turns:
            self.stop_reason = "max_turns"
            return True
        if self.deadline - time.monotonic() <= self.reserve + 1.0:
            self.stop_reason = "max_seconds"
            return True
        if self.environment.seated:
            view = self.environment.wait_for_turn(
                timeout_seconds=max(1.0, self.deadline - time.monotonic() - self.reserve)
            )
            if view.done:
                self._stop("environment")
                return True
            self.messages.append(
                {"role": "user", "content": f"Your turn.\n\n{_clip(_text(view.observation))}"}
            )
        return False

    def _stop(self, why: str) -> None:
        if why == "budget":
            self.budget_spent = True
            self.logs.append("The model budget is used up.")
            self.stop_reason = BUDGET_EXHAUSTED
        elif why == "environment":
            self.stop_reason = (
                "environment_terminated" if self.environment.terminated else "environment_truncated"
            )

    def _act(self, calls: list[dict[str, Any]]) -> None:
        for index, call in enumerate(calls):
            if self.stop_reason is not None:
                self._skip(calls[index:])
                return
            content = self.dispatch(call)
            self.messages.append(
                {"role": "tool", "tool_call_id": str(call.get("id") or ""), "content": content}
            )
        if self.tool_errors >= 3 and self.stop_reason is None:
            self.messages[-1]["content"] += (
                "\n\n(Several calls in a row failed. Re-read the tool descriptions, check the "
                "arguments, and try a different approach rather than repeating a call.)"
            )
        if self.tool_errors >= _MAX_TOOL_ERRORS_IN_A_ROW and self.stop_reason is None:
            self.logs.append(f"Stopped after {self.tool_errors} failed tool calls in a row.")
            self.stop_reason = "error"
        status = self._status()
        if status and self.messages[-1].get("role") == "tool":
            self.messages[-1]["content"] += f"\n\n{status}"

    def _skip(self, calls: list[dict[str, Any]]) -> None:
        for call in calls:
            self.messages.append(
                {
                    "role": "tool",
                    "tool_call_id": str(call.get("id") or ""),
                    "content": "Not run: the session ended first.",
                }
            )

    def _wait(self) -> None:
        try:
            step = self.environment.step("wait")
        except Exception as exc:  # noqa: BLE001 - shown to the model, never fatal
            self.messages.append({"role": "user", "content": f"(Waiting failed: {exc})"})
            return
        self.messages.append(
            {"role": "user", "content": f"(You waited.)\n{_clip(_text(step.observation))}"}
        )
        if step.done:
            self._stop("environment")

    def _result(self, final: str) -> HarnessResult:
        stop = self.stop_reason or "agent_response"
        cut_short = stop in {"max_turns", "max_seconds", "max_cost", "segment_ended"}
        return HarnessResult(
            response=self.summary if self.summary is not None else final,
            logs=tuple(self.logs),
            metadata={
                "stop_reason": stop,
                "turns": self.turns,
                "terminated": self.environment.terminated,
                "truncated": self.environment.truncated or cut_short or self.budget_spent,
                **({"reload_reason": self.reload_reason} if self.reload_reason else {}),
            },
        )

    # Prompts

    def system_prompt(self) -> str:
        """The system message: the Agent's instructions, then how this loop works.

        Returns:
            The text.
        """
        actions = ", ".join(sorted(self.actions)) or "none"
        ending = (
            (
                "You run for the whole session in real time and never need to end it. "
                "Replying without a tool call sleeps until something needs you: an event "
                "such as an order filling, your schedule, a wake_me you set, or the "
                "session's end. When you wake, you're told why."
            )
            if self.autonomous and self.environment.raw.get("wake")
            else "Replying without a tool call lets time pass until something happens."
            if self.autonomous
            else (
                "Call finish(summary) when the task is done."
                if self.finish_allowed
                else "Reply without a tool call when you are done."
            )
        )
        parts = [
            self.agent.instructions.strip(),
            "# How you work\n"
            "You act through tools, one or more per turn, and see their results next turn.\n"
            f"- Environment actions: {actions}. They act on the world; their results are "
            "what you observe.\n"
            "- read_file, write_file, edit_file, list_files work in your workspace and, "
            "with paths under /memory, in your memory. run runs a shell command in the "
            "workspace."
            + (" web_fetch reads a web page or API as text." if self.tool_set == "full" else "")
            + f"\n- {ending}\n"
            "A failed call comes back as its error. Read it, fix the call or try another "
            "way; don't repeat a failing call unchanged.",
        ]
        if self.memory is not None:
            parts.append(
                "# Memory\n"
                "/memory is yours and is still there next session; the workspace is not.\n"
                "- /memory/README.md: an index of what you keep. Keep it short and current.\n"
                "- /memory/notes.md: your running notes. Update them when you learn "
                "something worth keeping.\n"
                "- /memory/journal/: one entry per session, written when it ends. The "
                "latest are below.\n"
                "Keep files small and organized. Never store keys or passwords there."
            )
            parts.append(
                "# Your own loop\n"
                "You run in Plural's seed loop, and you may replace it. Write "
                "/memory/harness/harness.py defining one subclass of plural.Harness whose "
                "run(self, task, agent, environment) drives the episode: "
                "environment.reset() and environment.step(action, **arguments) act, and "
                "agent.complete(messages, tools=...) is the only way to call a model. "
                "Start from /memory/harness/seed_reference.py, this loop's own source: copy "
                "it and change it, or subclass plural.harness.seed.SeedHarness and override "
                "instructions(environment) to add to this prompt. A new loop "
                "takes effect next session, or now if you call reload_harness, which checks "
                "it first. If it fails to load or crashes early, Plural goes back to your "
                "last working loop or this seed."
            )
            parts.append(
                "# Building what you need\n"
                "If a tool would help, build it. In your loop, override "
                "extra_tools(environment) to return plural.harness.seed.SeedTool(name, "
                "description, parameters, run) entries; they are offered to you next to "
                "these tools, and every call is recorded. To use a Python package, install "
                "it into your memory with `pip install --target /memory/lib PACKAGE`; "
                "/memory/lib is on the path of your shell and your loop, and it is kept "
                "between sessions. You can't create accounts or get API keys: use services "
                "that need none, or the credentials you were given."
            )
        own = self.harness.instructions(self.environment).strip()
        if own:
            parts.append(own)
        parts.append(
            "# Limits\n"
            "The session ends when the environment ends it, you finish, or time or budget "
            "runs out. Each tool result shows what is left."
            + (" At the end you write a short journal entry." if self.reflect_on else "")
        )
        return "\n\n".join(part for part in parts if part)

    def opening(self, observation: Any) -> str:
        """The first user message: the Task, what the Agent sees, and what it kept.

        Returns:
            The text.
        """
        parts = [self.task.instructions.strip() or "Work on the task in this environment."]
        resume = self.environment.resume
        if resume is not None and resume.history == "transcript" and resume.transcript:
            parts.append(f"## What happened so far\n{_clip(resume.transcript, 30_000)}")
        if resume is not None and resume.gap:
            parts.append(resume.gap)
        parts.append(f"## What you see now\n{_clip(_text(observation)) or '(nothing yet)'}")
        if self.memory is not None:
            parts.append(self._memory_digest())
        notice = str(self.harness.config.get("notice") or "").strip()
        if notice:
            parts.append(f"## Note from Plural\n{notice}")
        status = self._status(initial=True)
        if status:
            parts.append(status)
        return "\n\n".join(parts)

    def _memory_digest(self) -> str:
        assert self.memory is not None
        lines = ["## Your memory (/memory)"]
        for name, limit in (("README.md", 4000), ("notes.md", 4000)):
            text = _read_text(self.memory / name)
            lines.append(
                f"### /memory/{name}\n{_clip(text, limit)}"
                if text
                else f"/memory/{name} does not exist yet."
            )
        entries = _journal_entries(self.memory)
        for entry in entries[-2:]:
            lines.append(
                f"### /memory/{JOURNAL_FOLDER}/{entry.name}\n{_clip(_read_text(entry), 2500)}"
            )
        if not entries:
            lines.append("No journal entries yet: this is your first session.")
        listing = _listing(self.memory, self.memory, limit=60)
        lines.append("### Files\n" + ("\n".join(listing) if listing else "(empty)"))
        return "\n\n".join(lines)

    def _status(self, *, initial: bool = False) -> str:
        left = max(0.0, self.deadline - time.monotonic() - self.reserve)
        pieces = [f"Time left: {_duration(left)}."]
        if self.budget_line:
            pieces.insert(0, self.budget_line)
        elif initial:
            line = self._budget_probe()
            if line:
                pieces.insert(0, line)
        return "[" + " ".join(pieces) + "]"

    def _budget_probe(self) -> str | None:
        probe = getattr(self.agent, "budget", None)
        if not callable(probe):
            return None
        with contextlib.suppress(Exception):
            budget = probe()
            line = getattr(budget, "line", None)
            if callable(line):
                return str(line())
        return None

    def _note_budget(self, completion: HarnessCompletion) -> None:
        budget = getattr(completion, "budget", None)
        line = getattr(budget, "line", None)
        if callable(line):
            with contextlib.suppress(Exception):
                self.budget_line = str(line())

    # Model calls and context

    def tools(self, names: tuple[str, ...] | None = None) -> list[dict[str, Any]]:
        """The tools offered to the model: the Environment's actions and the loop's own.

        Returns:
            OpenAI-style tool declarations.
        """
        if names is None:
            declared = self.environment.tools()
            own = [*_FILE_TOOLS, "run"]
            if self.tool_set == "full":
                own.append("web_fetch")
            if self.memory is not None:
                own.append("reload_harness")
            if self.finish_allowed and not self.autonomous and "finish" not in self.actions:
                own.append("finish")
            taken = {str(item["function"]["name"]) for item in declared}
            names = tuple(name for name in own if name not in taken)
            extra = [
                {
                    "type": "function",
                    "function": {
                        "name": tool.name,
                        "description": tool.description,
                        "parameters": tool.parameters,
                    },
                }
                for tool in self.extra.values()
                if tool.name not in taken
            ]
        else:
            declared = []
            extra = []
        return [
            *declared,
            *extra,
            *(
                {
                    "type": "function",
                    "function": {
                        "name": name,
                        "description": _TOOL_SPECS[name][0],
                        "parameters": _TOOL_SPECS[name][1],
                    },
                }
                for name in names
            ),
        ]

    def complete(
        self, messages: list[dict[str, Any]], tools: list[dict[str, Any]], **options: Any
    ) -> HarnessCompletion:
        """Call the model through ``agent.complete``, retrying a busy gateway.

        Returns:
            The completion.

        Raises:
            _BudgetSpent: When the budget is used up.
        """
        waits = iter(_RETRY_SECONDS)
        while True:
            try:
                return self.agent.complete(messages, tools=tools or None, **options)
            except Exception as exc:
                if budget_exhausted(exc):
                    raise _BudgetSpent(str(exc)) from exc
                wait = next(waits, None)
                if wait is None or not _transient(exc):
                    raise
                if self.deadline - time.monotonic() < wait + 5:
                    raise
                self.logs.append(f"Model call failed ({exc}); retrying in {wait:g}s.")
                time.sleep(wait)

    def _compact(self) -> None:
        strategy = str(self.policy.get("strategy") or "none")
        limit = self.policy.get("max_tokens")
        if strategy == "none" or not limit or _tokens(self.messages) <= int(limit):
            return
        keep = max(1, int(self.policy.get("keep_last_turns") or 4))
        starts = [i for i, item in enumerate(self.messages) if item.get("role") == "assistant"]
        if len(starts) <= keep:
            return
        cut = starts[-keep]
        head = self.messages[:2]
        older = self.messages[2:cut]
        if not older:
            return
        if strategy == "window":
            self.messages[:] = [*head, *self.messages[cut:]]
            self.logs.append(f"Dropped {len(older)} older messages from the context.")
            return
        transcript = "\n\n".join(
            f"{item.get('role')}: {_text(item.get('content'))}"
            + (f"\n{_text(item.get('tool_calls'))[:2000]}" if item.get("tool_calls") else "")
            for item in older
        )[-60_000:]
        try:
            completion = self.complete(
                [
                    {
                        "role": "system",
                        "content": str(self.policy.get("summary_instructions") or _SUMMARY_PROMPT),
                    },
                    {"role": "user", "content": transcript},
                ],
                [],
            )
        except _BudgetSpent:
            self.messages[:] = [*head, *self.messages[cut:]]
            return
        except Exception as exc:  # noqa: BLE001 - fall back to dropping, never fail the loop
            self.logs.append(f"Could not summarize the context ({exc}); dropped older turns.")
            self.messages[:] = [*head, *self.messages[cut:]]
            return
        self.messages[:] = [
            *head,
            {"role": "user", "content": f"Summary of the session so far:\n{completion.text}"},
            *self.messages[cut:],
        ]

    # Tools

    def dispatch(self, call: dict[str, Any], *, only: tuple[str, ...] | None = None) -> str:
        """Run one tool call and return what the model sees.

        Every failure comes back as text, so a bad call never ends the loop.

        Returns:
            The tool result.
        """
        given = call.get("function")
        function: dict[str, Any] = given if isinstance(given, dict) else {}
        name = str(function.get("name") or "")
        raw = function.get("arguments") or "{}"
        try:
            arguments = json.loads(raw) if isinstance(raw, str) else dict(raw)
            if not isinstance(arguments, dict):
                raise ToolError("arguments must be a JSON object")
        except (ValueError, TypeError, ToolError) as exc:
            self.tool_errors += 1
            return f"Error: could not read the arguments of {name}: {exc}. Got: {str(raw)[:500]}"
        try:
            if only is not None and name not in only:
                raise ToolError(f"{name} is not available now; use {', '.join(only)}")
            output = self._call(name, arguments, memory_only=only is not None)
        except ToolError as exc:
            self.tool_errors += 1
            self._record(name, arguments, None, str(exc))
            return f"Error: {exc}"
        except Exception as exc:  # noqa: BLE001 - shown to the model, never fatal
            self.tool_errors += 1
            self._record(name, arguments, None, str(exc))
            return f"Error: {type(exc).__name__}: {_clip(str(exc), 4000)}"
        self.tool_errors = 0
        return output

    def _call(self, name: str, arguments: dict[str, Any], *, memory_only: bool) -> str:
        if name in self.actions:
            step = self.environment.step(name, **arguments)
            if step.done:
                self._stop("environment")
            return _clip(_text(step.observation)) or "(no observation)"
        if name == "finish" and self.finish_allowed:
            self.summary = str(arguments.get("summary") or "")
            self.stop_reason = "agent_finished"
            return "Finished."
        if name == "reload_harness" and self.memory is not None:
            return self._reload(str(arguments.get("reason") or ""))
        if name in self.extra and not memory_only:
            output = str(self.extra[name].run(arguments))
            self._record(name, arguments, output, None)
            return _clip(output)
        handler = {
            "read_file": self._read_file,
            "write_file": self._write_file,
            "edit_file": self._edit_file,
            "list_files": self._list_files,
            "run": self._run,
            **({"web_fetch": self._web_fetch} if self.tool_set == "full" else {}),
        }.get(name)
        if handler is None:
            offered = ", ".join(str(item["function"]["name"]) for item in self.tools())
            raise ToolError(f"there is no tool {name!r}; the tools are {offered}")
        if memory_only:
            path = str(arguments.get("path") or "")
            if not path.startswith(MEMORY_MOUNT):
                raise ToolError("only paths under /memory can be used now")
        output = handler(arguments)
        self._record(name, arguments, output, None)
        return output

    def _record(self, name: str, arguments: dict[str, Any], output: Any, error: str | None) -> None:
        if name in self.actions:
            return
        with contextlib.suppress(Exception):
            self.environment.record_tool(name, arguments, _clip(_text(output), 4000), error=error)

    def path(self, given: str, *, default: str | None = None) -> Path:
        """Where a tool's path points: under /memory, or in the workspace.

        Returns:
            The resolved path.

        Raises:
            ToolError: When it points anywhere else.
        """
        text = (given or default or "").strip()
        if not text:
            raise ToolError("a path is required")
        if text == MEMORY_MOUNT or text.startswith(MEMORY_MOUNT + "/"):
            if self.memory is None:
                raise ToolError("this Agent has no /memory")
            relative = text[len(MEMORY_MOUNT) :].lstrip("/")
            target = (self.memory / relative).resolve()
            if target != self.memory and not target.is_relative_to(self.memory):
                raise ToolError(f"{text} leaves /memory")
            return target
        candidate = Path(text)
        target = (candidate if candidate.is_absolute() else self.workspace / candidate).resolve()
        root = _sandbox_path("/workspace").resolve()
        if not (target.is_relative_to(self.workspace) or target.is_relative_to(root)):
            raise ToolError(f"{text} is outside the workspace and /memory")
        return target

    def _read_file(self, arguments: dict[str, Any]) -> str:
        target = self.path(str(arguments.get("path") or ""))
        if not target.is_file():
            raise ToolError(f"{arguments.get('path')} is not a file")
        data = target.read_bytes()
        if b"\0" in data[:8192]:
            raise ToolError(f"{arguments.get('path')} is binary ({len(data)} bytes)")
        lines = data.decode("utf-8", errors="replace").splitlines()
        offset = max(1, int(arguments.get("offset") or 1))
        limit = int(arguments.get("limit") or 0) or len(lines)
        chosen = lines[offset - 1 : offset - 1 + limit]
        width = len(str(offset + len(chosen)))
        body = "\n".join(
            f"{number:>{width}}|{line}" for number, line in enumerate(chosen, start=offset)
        )
        more = len(lines) - (offset - 1 + len(chosen))
        suffix = (
            f"\n[{more} more lines; read on with offset {offset + len(chosen)}]" if more > 0 else ""
        )
        return _clip(body or "(empty file)") + suffix

    def _write_file(self, arguments: dict[str, Any]) -> str:
        target = self.path(str(arguments.get("path") or ""))
        content = arguments.get("content")
        if not isinstance(content, str):
            raise ToolError("content must be text")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        return f"Wrote {len(content.encode())} bytes to {arguments.get('path')}."

    def _edit_file(self, arguments: dict[str, Any]) -> str:
        target = self.path(str(arguments.get("path") or ""))
        if not target.is_file():
            raise ToolError(f"{arguments.get('path')} is not a file")
        old, new = arguments.get("old"), arguments.get("new")
        if not isinstance(old, str) or not old or not isinstance(new, str):
            raise ToolError("old must be non-empty text and new must be text")
        text = target.read_text(encoding="utf-8")
        count = text.count(old)
        if count == 0:
            raise ToolError("old was not found; read the file and copy the text exactly")
        if count > 1 and not arguments.get("replace_all"):
            raise ToolError(f"old appears {count} times; add context or set replace_all")
        target.write_text(text.replace(old, new), encoding="utf-8")
        return (
            f"Replaced {count if arguments.get('replace_all') else 1} in {arguments.get('path')}."
        )

    def _list_files(self, arguments: dict[str, Any]) -> str:
        given = str(arguments.get("path") or "")
        target = self.path(given, default=str(self.workspace))
        if not target.is_dir():
            raise ToolError(f"{given or 'the workspace'} is not a folder")
        in_memory = self.memory is not None and (
            target == self.memory or target.is_relative_to(self.memory)
        )
        base = self.memory if in_memory and self.memory is not None else target
        listing = _listing(target, base, limit=_LIST_LIMIT, memory=in_memory)
        return "\n".join(listing) if listing else "(empty)"

    def _run(self, arguments: dict[str, Any]) -> str:
        command = str(arguments.get("command") or "").strip()
        if not command:
            raise ToolError("command is required")
        left = self.deadline - time.monotonic() - self.reserve
        timeout = min(float(arguments.get("timeout_seconds") or _RUN_SECONDS), _RUN_MAX_SECONDS)
        timeout = max(1.0, min(timeout, left))
        cwd = self.workspace if self.workspace.is_dir() else (self.memory or Path.cwd())
        try:
            completed = subprocess.run(  # noqa: S603 - the model's own shell, as the Agent
                ["/bin/sh", "-c", command],
                cwd=cwd,
                env=_shell_environment(self.environment),
                capture_output=True,
                timeout=timeout,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            partial = _decoded(exc.stdout) + _decoded(exc.stderr)
            return _clip(partial) + f"\n[stopped after {timeout:g}s]"
        text = (completed.stdout + completed.stderr).decode(errors="replace")
        return _clip(text or "(no output)") + f"\n[exit code {completed.returncode}]"

    def _web_fetch(self, arguments: dict[str, Any]) -> str:
        url = str(arguments.get("url") or "").strip()
        if not re.match(r"^https?://", url, re.IGNORECASE):
            raise ToolError("url must start with http:// or https://")
        limit = int(arguments.get("max_chars") or _OUTPUT_CHARS)
        limit = max(500, min(limit, _OUTPUT_CHARS * 5))
        request = urllib.request.Request(  # noqa: S310 - the scheme is checked above
            url, headers={"User-Agent": _FETCH_USER_AGENT, "Accept": "*/*"}
        )
        left = self.deadline - time.monotonic() - self.reserve
        try:
            with urllib.request.urlopen(  # noqa: S310
                request, timeout=max(1.0, min(_FETCH_SECONDS, left))
            ) as response:
                status = getattr(response, "status", 200)
                kind = str(response.headers.get("Content-Type") or "")
                body = response.read(_FETCH_MAX_BYTES + 1)
        except urllib.error.HTTPError as exc:
            detail = _decoded(exc.read(4000))
            raise ToolError(f"{url} answered {exc.code} {exc.reason}: {detail[:1000]}") from exc
        except (urllib.error.URLError, OSError) as exc:
            reason = getattr(exc, "reason", exc)
            raise ToolError(f"couldn't fetch {url}: {reason}") from exc
        cut = len(body) > _FETCH_MAX_BYTES
        charset = "utf-8"
        found = re.search(r"charset=([\w-]+)", kind)
        if found:
            charset = found.group(1)
        text = body[:_FETCH_MAX_BYTES].decode(charset, errors="replace")
        if "html" in kind.lower() or text.lstrip()[:15].lower().startswith(("<!doctype", "<html")):
            text = html_text(text)
        header = f"[{status} {kind.split(';')[0] or 'unknown type'}, {len(body)} bytes"
        header += ", cut at 2 MB]" if cut else "]"
        return f"{header}\n{_clip(text, limit)}"

    def _reload(self, reason: str) -> str:
        from plural.harness.self_loop import check_harness

        assert self.memory is not None
        target = self.memory / HARNESS_FILE
        if not target.is_file():
            raise ToolError("write /memory/harness/harness.py first")
        timeout = float(self.harness.config.get("check_timeout_seconds", 30))
        problem = check_harness(target, config={}, timeout=timeout)
        if problem is not None:
            raise ToolError(f"harness.py did not pass the check, so nothing changed:\n{problem}")
        self.reload_reason = reason or "reloaded"
        self.stop_reason = "harness_reload"
        return "harness.py passed the check. This session ends now; the next starts in it."

    # The journal

    def _started_utc(self) -> datetime:
        return self.started_at.astimezone(timezone.utc)

    def journal_path(self) -> Path:
        """This segment's journal entry, named for when the segment started and the Task.

        An Agent's Trials share one Volume and start together at the open, so the
        Task keeps their entries apart.

        Returns:
            The path under ``/memory/journal/``.
        """
        assert self.memory is not None
        stamp = self._started_utc().strftime("%Y-%m-%dT%H%M%SZ")
        task = re.sub(r"[^A-Za-z0-9._-]+", "-", self.task.id).strip("-.")
        return self.memory / JOURNAL_FOLDER / (f"{stamp}-{task}.md" if task else f"{stamp}.md")

    def reflect(self) -> None:
        """Write this segment's journal entry, bounded in turns, tokens, and time.

        Skipped with a note when the budget is used up or no time is left.
        """
        if not self.reflect_on or self.memory is None:
            return
        reason = self.stop_reason or "agent_response"
        header = (
            f"# Session {self._started_utc():%Y-%m-%d %H:%M UTC}\n\n"
            f"Ended: {reason}. Turns: {self.turns}.\n\n"
        )
        if reason == "harness_reload":
            self._journal(header + f"Reloaded my own loop: {self.reload_reason}\n")
            return
        if self.budget_spent or self._budget_left() is False:
            self.logs.append("Reflection skipped: the budget is used up.")
            self._journal(header + "Reflection skipped: the model budget was used up.\n")
            return
        if self.deadline - time.monotonic() < 5.0:
            self.logs.append("Reflection skipped: no time left.")
            self._journal(header + "Reflection skipped: the session ran out of time.\n")
            return
        self.messages.append({"role": "user", "content": _REFLECTION_PROMPT.format(reason=reason)})
        entry = ""
        turns = max(1, int(self.harness.config.get("reflection_turns", 2)))
        tokens = int(self.harness.config.get("reflection_max_tokens", 600))
        for number in range(turns):
            last = number == turns - 1
            try:
                completion = self.complete(
                    self.messages,
                    self.tools(("read_file", "write_file", "edit_file")),
                    max_tokens=tokens,
                )
            except _BudgetSpent:
                self.budget_spent = True
                self.logs.append("Reflection stopped: the budget is used up.")
                entry = entry or "Reflection skipped: the model budget was used up."
                break
            except Exception as exc:  # noqa: BLE001 - a journal entry is never worth a failure
                self.logs.append(f"Reflection failed: {exc}")
                entry = entry or f"Reflection failed: {_clip(str(exc), 500)}"
                break
            message: dict[str, Any] = {"role": "assistant", "content": completion.text or ""}
            if completion.text:
                entry = completion.text
            if not completion.tool_calls:
                self.messages.append(message)
                break
            message["tool_calls"] = list(completion.tool_calls)
            self.messages.append(message)
            for call in completion.tool_calls:
                content = self.dispatch(call, only=("read_file", "write_file", "edit_file"))
                self.messages.append(
                    {"role": "tool", "tool_call_id": str(call.get("id") or ""), "content": content}
                )
            if last:
                break
        self._journal(header + (entry.strip() or "(No entry written.)") + "\n")

    def _budget_left(self) -> bool | None:
        probe = getattr(self.agent, "budget", None)
        if not callable(probe):
            return None
        with contextlib.suppress(Exception):
            budget = probe()
            remaining = getattr(budget, "remaining_usd", None)
            if remaining is not None:
                return float(remaining) > 0
        return None

    def _journal(self, text: str) -> None:
        with contextlib.suppress(OSError):
            target = self.journal_path()
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("a", encoding="utf-8") as handle:
                handle.write(text)


def _decoded(value: bytes | str | None) -> str:
    if value is None:
        return ""
    return value if isinstance(value, str) else value.decode(errors="replace")


def _limits(environment: HarnessEnvironment) -> dict[str, Any]:
    limits = environment.raw.get("limits")
    return dict(limits) if isinstance(limits, dict) else {}


def _duration(seconds: float) -> str:
    if seconds >= 3600:
        return f"{seconds / 3600:.1f} h"
    if seconds >= 120:
        return f"{round(seconds / 60)} min"
    return f"{round(seconds)} s"


def _read_text(path: Path) -> str:
    with contextlib.suppress(OSError, UnicodeDecodeError):
        if path.is_file() and not path.is_symlink():
            return path.read_text(encoding="utf-8")
    return ""


def _journal_entries(memory: Path) -> list[Path]:
    folder = memory / JOURNAL_FOLDER
    with contextlib.suppress(OSError):
        return sorted(item for item in folder.iterdir() if item.suffix == ".md" and item.is_file())
    return []


def _listing(folder: Path, base: Path, *, limit: int, memory: bool = True) -> list[str]:
    found: list[str] = []
    for root, folders, files in os.walk(folder):
        folders[:] = sorted(name for name in folders if name not in _HIDDEN)
        for name in sorted(files):
            path = Path(root) / name
            relative = path.relative_to(base).as_posix()
            shown = f"{MEMORY_MOUNT}/{relative}" if memory else relative
            with contextlib.suppress(OSError):
                found.append(f"{shown} ({path.lstat().st_size} bytes)")
            if len(found) >= limit:
                found.append("[more files not shown; list a subfolder]")
                return found
    return found


def _shell_environment(environment: HarnessEnvironment) -> dict[str, str]:
    """The variables a command the model runs gets: the basics, never Plural's own."""
    names = {"PATH", "LANG", "LC_ALL", "TMPDIR", "HOME", "SYSTEMROOT"}
    declared = environment.raw.get("variable_names")
    if isinstance(declared, list):
        names.update(str(item) for item in declared)
    variables = {
        key: value
        for key, value in os.environ.items()
        if key in names and not key.startswith("PLURAL_")
    }
    memory = memory_root(environment)
    library = memory / LIBRARY_FOLDER if memory is not None else None
    if library is not None and library.is_dir():
        current = os.environ.get("PYTHONPATH")
        variables["PYTHONPATH"] = f"{library}{os.pathsep}{current}" if current else str(library)
    return variables


class SeedHarness(Harness):
    """Plural's general agent loop, and the starting point for an Agent's own.

    ``config`` keys: ``reflection`` (default true), ``reflection_turns`` (2),
    ``reflection_max_tokens`` (600), ``reflection_seconds`` (60, kept back from
    the episode for the journal), ``check_timeout_seconds`` (30), ``max_turns``
    (none), ``notice``, a line Plural adds to the first message, and ``tools``:
    ``full`` (the default: file tools, ``run``, ``web_fetch`` and
    ``reload_harness``) or ``minimal`` (no ``web_fetch``), for an Agent that
    should build what it needs. An Agent's own loop adds tools with
    :meth:`extra_tools`.
    """

    name: ClassVar[str] = "seed"
    version: ClassVar[str] = "1.1.0"
    description: ClassVar[str] = "Plural's seed loop for harness: self."

    @classmethod
    def tools(cls) -> tuple[HarnessTool | str, ...]:
        """The loop's own tools.

        Returns:
            Their names.
        """
        return (
            "read_file",
            "write_file",
            "edit_file",
            "list_files",
            "run",
            "web_fetch",
            "reload_harness",
        )

    @classmethod
    def context_strategies(cls) -> tuple[ContextStrategy, ...]:
        """The context policies the loop carries out.

        Returns:
            ``window``, ``summarize``, and ``none``.
        """
        return ("window", "summarize", "none")

    def instructions(self, environment: HarnessEnvironment) -> str:
        """Lines a subclass adds to the system prompt, before its limits.

        Returns:
            The text; empty in the seed.
        """
        return ""

    def extra_tools(self, environment: HarnessEnvironment) -> list[SeedTool]:
        """Tools an Agent's own loop adds to the seed's. None in the seed.

        A name that clashes with a seed tool or an Environment action is skipped,
        with a line in the log.

        Returns:
            The tools.
        """
        del environment
        return []

    def run(
        self, task: HarnessTask, agent: HarnessAgent, environment: HarnessEnvironment
    ) -> HarnessResult:
        """Work one segment of the Task, then write a journal entry.

        Returns:
            The final reply or ``finish`` summary, with the stop reason in ``metadata``.
        """
        return _Session(self, task, agent, environment).run()


__all__ = [
    "LIBRARY_FOLDER",
    "MEMORY_MOUNT",
    "TOOL_SETS",
    "SeedHarness",
    "SeedTool",
    "ToolError",
    "budget_exhausted",
    "html_text",
    "memory_root",
]
