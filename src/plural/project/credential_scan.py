"""Find credential values and bindings written into a project's files.

A credential's value is saved with ``plural secret set NAME --for agent`` and a
live run binds it with ``--credential AGENT:NAME=HOSTED_NAME`` when it starts.
Neither belongs in a file that is pushed, published, or read by an Agent.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from pathlib import Path

from plural.project.layout import BENCHMARK, ENVIRONMENT, ResourceRef
from plural.project.resources import Workspace

_SKIPPED = frozenset({".git", ".plural", "__pycache__", ".venv", "venv", "node_modules"})
_MAX_BYTES = 1_000_000
_PLACEHOLDERS = frozenset({"null", "none", "true", "false", "required", "optional", "''", '""'})


def credential_names(workspace: Workspace) -> set[str]:
    """Every credential the project's Apps declare, and every one a live Benchmark lists.

    Returns:
        The names; a resource that does not load adds none.
    """
    names: set[str] = set()
    for name in workspace.project.names(ENVIRONMENT):
        try:
            loaded = workspace.load(ResourceRef(ENVIRONMENT.name, name)).value
            definition = loaded.definition() if hasattr(loaded, "definition") else loaded
            for app in definition.apps:
                names.update(item.name for item in app.credentials)
        except Exception:  # noqa: BLE001, S112 - validate reports the load failure itself
            continue
    for name in workspace.project.names(BENCHMARK):
        try:
            live = getattr(workspace.load(ResourceRef(BENCHMARK.name, name)).value, "live", None)
        except Exception:  # noqa: BLE001, S112
            continue
        if live is not None:
            names.update(live.credentials)
    return names


def _patterns(names: Iterable[str]) -> tuple[re.Pattern[str], re.Pattern[str]] | None:
    alternatives = "|".join(sorted((re.escape(name) for name in names), key=len, reverse=True))
    if not alternatives:
        return None
    binding = re.compile(rf"(?<![\w-])[a-z0-9][\w.-]*:(?P<name>{alternatives})=[A-Za-z]\w*")
    value = re.compile(
        rf"(?<![\w$])(?P<name>{alternatives})(?![\w])[\"']?[ \t]*[:=][ \t]*"
        r"(?P<quote>[\"']?)(?P<value>[^\s\"'#,}\]]+)(?P=quote)"
    )
    return binding, value


def _is_value(name: str, text: str) -> bool:
    if text.lower() in _PLACEHOLDERS or text == name or len(text) < 6:
        return False
    return not text.startswith(("$", "{", "[", "<", "os.", "env", "secret", "!"))


def credential_problems(workspace: Workspace, names: Iterable[str] | None = None) -> list[str]:
    """Each place a project file writes a credential's value or a live binding.

    Values are never repeated in the message, only the file, line, and name.

    Returns:
        One line per finding, as ``path:line: what``; empty when there are none.
    """
    patterns = _patterns(credential_names(workspace) if names is None else names)
    if patterns is None:
        return []
    binding, value = patterns
    root = workspace.project.root
    problems: list[str] = []
    for path in sorted(root.rglob("*")):
        relative = path.relative_to(root)
        if _SKIPPED.intersection(relative.parts) or not path.is_file() or path.is_symlink():
            continue
        text = _text(path)
        if text is None:
            continue
        for number, line in enumerate(text.splitlines(), start=1):
            where = f"{relative}:{number}"
            spans = [match.span() for match in binding.finditer(line)]
            for match in binding.finditer(line):
                problems.append(
                    f"{where}: a binding of credential {match['name']} is written here. Bind "
                    "credentials when you start the live run, with --credential, never in a file."
                )
            for match in value.finditer(line):
                inside = any(start <= match.start() < end for start, end in spans)
                if not inside and _is_value(match["name"], match["value"]):
                    problems.append(
                        f"{where}: a value for credential {match['name']} is written here. Save "
                        f"it with `plural secret set {match['name']} --for agent` instead, and "
                        "remove it from the file."
                    )
    return problems


def _text(path: Path) -> str | None:
    try:
        if path.stat().st_size > _MAX_BYTES:
            return None
        data = path.read_bytes()
    except OSError:
        return None
    if b"\0" in data[:4096]:
        return None
    return data.decode("utf-8", errors="replace")


__all__ = ["credential_names", "credential_problems"]
