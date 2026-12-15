"""``harness: self``: run the Agent's own loop from its Volume, or Plural's seed.

At the start of each segment the loop picks what to run:

1. ``/memory/harness/harness.py``, when it exists, isn't marked bad, and passes
   the check: in a subprocess, with a timeout, it imports, defines exactly one
   :class:`~plural.Harness` subclass, instantiates, and has a callable ``run``.
2. Otherwise the last version that worked, kept in ``/memory/.plural/harness-good/``.
3. Otherwise the seed, :class:`~plural.harness.seed.SeedHarness`.

The chosen loop runs from a copy, in this process, with the same Task, Agent,
and Environment. If it raises before ``probation_turns`` model calls, it is
marked bad and the next one takes over the rest of the segment; if it raises
later, the next one takes over without marking it. Once a version passes
probation it becomes the last good version. Each fallback is reported in the
result's ``harness_fallback``, and the loop that ran last in ``harness_source``:
``seed`` or ``volume@<version>``. A broken loop can't wedge the Agent: the seed
is always last.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import importlib.util
import inspect
import json
import os
import shutil
import subprocess
import sys
import tempfile
import traceback
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from functools import partial
from pathlib import Path
from typing import Any, ClassVar
from uuid import uuid4

from plural.common import ContextStrategy, HarnessTool
from plural.harness.deadline import episode_deadline
from plural.harness.interface import (
    HarnessAgent,
    HarnessEnvironment,
    HarnessResult,
    HarnessTask,
)
from plural.harness.models import Harness
from plural.harness.seed import HARNESS_FILE, SeedHarness, memory_root
from plural.volumes import SEED_REFERENCE

GOOD_FOLDER = ".plural/harness-good"
"""The last version of ``/memory/harness/`` that passed probation."""
BAD_FILE = ".plural/harness-bad.json"
"""Versions of ``harness.py`` that failed, by SHA-256, with their errors."""
ERROR_CHARS = 2000
_CHECK_PROTOCOL = "plural-harness-check-v1"


def load_harness_class(path: Path) -> type[Harness]:
    """Import ``path`` and return the one :class:`~plural.Harness` subclass it defines.

    A class it imports, such as ``SeedHarness``, doesn't count, so a file may
    subclass one.

    Returns:
        The class.

    Raises:
        ValueError: When the file defines no Harness subclass, or more than one.
    """
    folder = str(path.parent)
    if folder not in sys.path:
        sys.path.insert(0, folder)
    # Packages the Agent installed with ``pip install --target /memory/lib``.
    library = path.parent.parent / "lib"
    if library.is_dir() and str(library) not in sys.path:
        sys.path.insert(1, str(library))
    spec = importlib.util.spec_from_file_location(f"_plural_self_{uuid4().hex}", path)
    if spec is None or spec.loader is None:
        raise ValueError(f"cannot load {path.name}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    found = [
        value
        for value in vars(module).values()
        if inspect.isclass(value)
        and issubclass(value, Harness)
        and value.__module__ == module.__name__
        and not inspect.isabstract(value)
    ]
    if len(found) != 1:
        names = ", ".join(sorted(item.__name__ for item in found)) or "none"
        raise ValueError(
            f"{path.name} must define exactly one concrete Harness subclass; found {names}"
        )
    return found[0]


def _dry_check(instance: Harness) -> None:
    """Check the parts of the class API Plural calls, without running an episode."""
    inspect.signature(instance.run).bind(object(), object(), object())
    for item in type(instance).tools():
        HarnessTool.model_validate(item)
    strategies = tuple(type(instance).context_strategies())
    unknown = set(strategies) - {"window", "summarize", "none"}
    if unknown:
        raise ValueError(f"unknown context strategies: {', '.join(sorted(unknown))}")


def check_harness(path: Path, *, config: dict[str, Any], timeout: float = 30.0) -> str | None:
    """Check a loop in a subprocess: import, instantiate, and a dry interface check.

    Args:
        path: The ``harness.py`` to check.
        config: What the loop is instantiated with.
        timeout: Seconds before the check counts as failed.

    Returns:
        ``None`` when it passes, else the error, at most 2,000 characters.
    """
    try:
        completed = subprocess.run(  # noqa: S603 - the Agent's own code, as the Agent
            [
                sys.executable,
                "-m",
                "plural.harness.self_loop",
                "check",
                str(path),
                json.dumps(config, default=str),
            ],
            cwd=path.parent,
            capture_output=True,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return f"the check took longer than {timeout:g} s (an import that never returns?)"
    for line in reversed(completed.stdout.decode(errors="replace").splitlines()):
        with contextlib.suppress(ValueError):
            report = json.loads(line)
            if isinstance(report, dict) and report.get("protocol") == _CHECK_PROTOCOL:
                return None if report.get("ok") else str(report.get("error"))[-ERROR_CHARS:]
    detail = (completed.stderr or completed.stdout).decode(errors="replace").strip()
    return (detail or f"the check exited with code {completed.returncode}")[-ERROR_CHARS:]


def _check_main(path: str, config: str) -> int:
    try:
        cls = load_harness_class(Path(path).resolve())
        options = json.loads(config) if config else {}
        _dry_check(cls(config=options if isinstance(options, dict) else {}))
        report: dict[str, Any] = {"ok": True, "class": cls.__name__}
    except BaseException as exc:  # noqa: BLE001 - the report is the result
        if isinstance(exc, KeyboardInterrupt):
            raise
        report = {
            "ok": False,
            "error": "".join(traceback.format_exception(exc, limit=6))[-ERROR_CHARS:],
        }
    print(json.dumps({"protocol": _CHECK_PROTOCOL, **report}), flush=True)
    return 0


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _copy_files(source: Path, destination: Path) -> None:
    """Copy the regular files under ``source``, never following a link."""
    for root, folders, files in os.walk(source):
        folders[:] = [name for name in folders if name != "__pycache__"]
        for name in files:
            path = Path(root) / name
            if path.is_symlink() or not path.is_file():
                continue
            target = destination / path.relative_to(source)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, target)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass
class _Candidate:
    label: str
    folder: Path
    sha256: str
    version: str | None

    @property
    def source(self) -> str:
        return f"volume@{self.version}" if self.version else "volume"


class _Memory:
    """What the self loop keeps under ``/memory``: the seed copy, the good and bad versions."""

    def __init__(self, root: Path, version: str | None) -> None:
        self.root = root
        self.version = version

    def write_seed_reference(self) -> None:
        import plural.harness.seed as seed

        data = Path(seed.__file__).read_bytes()
        target = self.root / SEED_REFERENCE
        with contextlib.suppress(OSError):
            if target.is_file() and not target.is_symlink() and target.read_bytes() == data:
                return
            target.parent.mkdir(parents=True, exist_ok=True)
            with contextlib.suppress(FileNotFoundError):
                target.unlink()
            target.write_bytes(data)
            target.chmod(0o644)

    def bad(self) -> dict[str, str]:
        with contextlib.suppress(OSError, ValueError):
            document = json.loads((self.root / BAD_FILE).read_text(encoding="utf-8"))
            if isinstance(document, dict):
                return {str(key): str(value) for key, value in document.items()}
        return {}

    def mark_bad(self, sha256: str, error: str) -> None:
        marked = self.bad()
        marked[sha256] = error[-ERROR_CHARS:]
        with contextlib.suppress(OSError):
            target = self.root / BAD_FILE
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(json.dumps(marked, indent=1, sort_keys=True), encoding="utf-8")

    def good(self) -> _Candidate | None:
        folder = self.root / GOOD_FOLDER
        with contextlib.suppress(OSError, ValueError):
            marker = json.loads((folder / "good.json").read_text(encoding="utf-8"))
            harness = folder / "harness" / "harness.py"
            if isinstance(marker, dict) and harness.is_file():
                version = marker.get("version")
                return _Candidate(
                    "your last working loop",
                    folder / "harness",
                    _sha256(harness),
                    str(version) if version else None,
                )
        return None

    def mark_good(self, candidate: _Candidate, ran: Path) -> None:
        """Keep ``ran``, the copy of ``candidate`` that ran, as the last good version."""
        if candidate.folder == self.root / GOOD_FOLDER / "harness":
            return
        folder = self.root / GOOD_FOLDER
        with contextlib.suppress(OSError):
            shutil.rmtree(folder, ignore_errors=True)
            _copy_files(ran, folder / "harness")
            (folder / "good.json").write_text(
                json.dumps(
                    {"version": candidate.version, "sha256": candidate.sha256, "at": _now()},
                    sort_keys=True,
                ),
                encoding="utf-8",
            )

    def current(self) -> _Candidate | None:
        harness = self.root / HARNESS_FILE
        if harness.is_symlink() or not harness.is_file():
            return None
        return _Candidate("your loop", harness.parent, _sha256(harness), self.version)


class SelfLoop(Harness):
    """The ``harness: self`` loop: the Agent's own loop from its Volume, or the seed."""

    name: ClassVar[str] = "self"
    version: ClassVar[str] = SeedHarness.version
    description: ClassVar[str] = (
        "The Agent's own loop from its Volume, starting from Plural's seed."
    )

    @classmethod
    def tools(cls) -> tuple[HarnessTool | str, ...]:
        """The seed's own tools.

        Returns:
            Their names.
        """
        return SeedHarness.tools()

    @classmethod
    def context_strategies(cls) -> tuple[ContextStrategy, ...]:
        """The seed's context policies.

        Returns:
            ``window``, ``summarize``, and ``none``.
        """
        return SeedHarness.context_strategies()

    def run(
        self, task: HarnessTask, agent: HarnessAgent, environment: HarnessEnvironment
    ) -> HarnessResult:
        """Run the Agent's loop, falling back as needed, and report which ran.

        Returns:
            The loop's result, with ``harness_source`` and ``harness_fallback`` in ``metadata``.

        Raises:
            RuntimeError: When the Agent has no Volume.
        """
        root = memory_root(environment)
        if root is None:
            raise RuntimeError("harness: self keeps its loop in /memory; set volume: true")
        version = environment.raw.get("volume_version")
        memory = _Memory(root, str(version) if version else None)
        memory.write_seed_reference()
        deadline = episode_deadline(_limits(environment))
        config = {**self.config, "_deadline": deadline}
        timeout = float(self.config.get("check_timeout_seconds", 30))
        probation = max(1, int(self.config.get("probation_turns", 3)))
        _reset_once(environment)
        fallbacks: list[dict[str, Any]] = []
        notice = ""
        failed: set[str] = set()
        bad = memory.bad()
        for candidate in (memory.current(), memory.good()):
            if candidate is None or candidate.sha256 in failed:
                continue
            problem = bad.get(candidate.sha256)
            if problem is None:
                problem = check_harness(
                    candidate.folder / "harness.py", config=self.config, timeout=timeout
                )
                if problem is not None:
                    memory.mark_bad(candidate.sha256, problem)
            else:
                problem = f"marked bad earlier: {problem}"
            if problem is not None:
                failed.add(candidate.sha256)
                fallbacks.append(_fallback(candidate, problem))
                notice = _notice(candidate, problem, checked=False)
                continue
            _using(fallbacks, candidate.source)
            outcome = _run_candidate(
                candidate,
                task,
                agent,
                environment,
                config={**config, **({"notice": notice} if notice else {})},
                probation=probation,
                on_good=partial(memory.mark_good, candidate),
            )
            if isinstance(outcome, HarnessResult):
                return _reported(outcome, candidate.source, fallbacks)
            error, early = outcome
            failed.add(candidate.sha256)
            if early:
                memory.mark_bad(candidate.sha256, error)
            fallbacks.append(_fallback(candidate, error))
            notice = _notice(candidate, error, checked=True)
            if environment.terminated or environment.truncated:
                return _reported(
                    HarnessResult(response="", metadata={"stop_reason": _ended(environment)}),
                    candidate.source,
                    fallbacks,
                )
        _using(fallbacks, "seed")
        seeded = {**config, **({"notice": notice} if notice else {})}
        return _reported(
            SeedHarness(config=seeded).run(task, agent, environment), "seed", fallbacks
        )


def _run_candidate(
    candidate: _Candidate,
    task: HarnessTask,
    agent: HarnessAgent,
    environment: HarnessEnvironment,
    *,
    config: dict[str, Any],
    probation: int,
    on_good: Callable[[Path], None],
) -> HarnessResult | tuple[str, bool]:
    """Run one loop from a copy of its folder.

    Returns:
        Its result, or ``(error, early)`` when it raised; ``early`` before probation passed.
    """
    calls = 0
    original = agent.complete

    def counted(*args: Any, **kwargs: Any) -> Any:
        nonlocal calls
        value = original(*args, **kwargs)
        calls += 1
        if calls == probation:
            on_good(copy)
        return value

    with tempfile.TemporaryDirectory(prefix="plural-self-") as scratch:
        copy = Path(scratch) / "harness"
        _copy_files(candidate.folder, copy)
        agent.complete = counted  # type: ignore[method-assign]
        try:
            instance = load_harness_class(copy / "harness.py")(config=config)
            value = instance.run(task, agent, environment)
            if inspect.isawaitable(value):
                value = asyncio.run(_awaited(value))
        except Exception as exc:  # noqa: BLE001 - any failure falls back
            detail = "".join(traceback.format_exception(exc, limit=6))
            return detail[-ERROR_CHARS:], calls < probation
        finally:
            agent.complete = original  # type: ignore[method-assign]
        if calls < probation:
            on_good(copy)
    if isinstance(value, HarnessResult):
        return value
    if isinstance(value, (str, dict, list)):
        return HarnessResult(response=value)
    return (f"run returned {type(value).__name__}, not a HarnessResult", False)


async def _awaited(value: Any) -> Any:
    return await value


def _reset_once(environment: HarnessEnvironment) -> None:
    """Make ``reset`` start the episode once; a loop that takes over sees where it stands."""
    original = environment.reset
    started = False

    def reset() -> Any:
        nonlocal started
        if started:
            return environment.observation
        started = True
        return original()

    environment.reset = reset  # type: ignore[method-assign]


def _limits(environment: HarnessEnvironment) -> dict[str, Any]:
    limits = environment.raw.get("limits")
    return dict(limits) if isinstance(limits, dict) else {}


def _ended(environment: HarnessEnvironment) -> str:
    return "environment_terminated" if environment.terminated else "environment_truncated"


def _fallback(candidate: _Candidate, error: str) -> dict[str, Any]:
    return {
        "failed_version": candidate.version,
        "error": error[-ERROR_CHARS:],
        "using": None,
        "at": _now(),
    }


def _using(fallbacks: list[dict[str, Any]], source: str) -> None:
    for item in fallbacks:
        if item["using"] is None:
            item["using"] = source


def _notice(candidate: _Candidate, error: str, *, checked: bool) -> str:
    last = error.strip().splitlines()[-1] if error.strip() else "unknown error"
    when = "failed while running" if checked else "did not pass the check"
    return (
        f"{candidate.label.capitalize()} ({candidate.source}) {when}: {last[:500]} "
        "This session continues in another loop. Fix /memory/harness/harness.py, then call "
        "reload_harness to check it."
    )


def _reported(result: HarnessResult, source: str, fallbacks: list[dict[str, Any]]) -> HarnessResult:
    for item in fallbacks:
        if item["using"] is None:
            item["using"] = source
    return result.model_copy(
        update={
            "metadata": {
                **result.metadata,
                "harness_source": source,
                "harness_fallback": fallbacks,
            }
        }
    )


def main(argv: list[str] | None = None) -> int:
    """``python -m plural.harness.self_loop check PATH [CONFIG]``: check one loop.

    Returns:
        The exit code.
    """
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) not in {2, 3} or args[0] != "check":
        print("usage: python -m plural.harness.self_loop check harness.py [CONFIG_JSON]")
        return 2
    return _check_main(args[1], args[2] if len(args) == 3 else "")


__all__ = [
    "BAD_FILE",
    "GOOD_FOLDER",
    "SEED_REFERENCE",
    "SelfLoop",
    "check_harness",
    "load_harness_class",
]


if __name__ == "__main__":
    raise SystemExit(main())
