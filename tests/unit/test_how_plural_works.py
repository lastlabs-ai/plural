"""Every command, field, and name that "How Plural works" mentions exists in Plural."""

from __future__ import annotations

import importlib
import importlib.util
import re
import shlex
import sys
from functools import cache
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from typer.main import get_command

import plural
from plural.cli import app

ROOT = Path(__file__).resolve().parents[2]
PAGE = ROOT / "docs" / "how-plural-works.md"
SOURCE = ROOT / "src" / "plural"
FENCE = re.compile(r"^```(\w*)\n(.*?)^```", re.MULTILINE | re.DOTALL)
SPAN = re.compile(r"(?<!`)`([^`\n]+)`(?!`)")
DOTTED = re.compile(r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)+")
FILE = re.compile(r"\.(?:py|jsonl?|ya?ml|md|txt|lock)$")
PLAIN = re.compile(r"[\d\s.,%/^-]*")


def _examples() -> ModuleType:
    sys.path.insert(0, str(ROOT / "scripts"))
    spec = importlib.util.spec_from_file_location(
        "check_doc_examples", ROOT / "scripts" / "check_doc_examples.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["check_doc_examples"] = module
    spec.loader.exec_module(module)
    return module


def _mentions() -> list[str]:
    text = PAGE.read_text(encoding="utf-8")
    found: list[str] = []
    for language, body in FENCE.findall(text):
        if language in ("bash", "sh"):
            found += [line.strip() for line in body.splitlines() if line.startswith("plural ")]
    found += SPAN.findall(FENCE.sub("", text))
    return list(dict.fromkeys(item.strip() for item in found if not PLAIN.fullmatch(item)))


@cache
def _source() -> str:
    suffixes = (".py", ".json", ".yaml", ".yml", ".md", ".txt")
    return "\n".join(
        path.read_text(encoding="utf-8")
        for path in sorted(SOURCE.rglob("*"))
        if path.suffix in suffixes and path.is_file()
    )


def _defined(name: str) -> Any:
    if name == "plural":
        return plural
    if hasattr(plural, name):
        return getattr(plural, name)
    pattern = re.compile(rf"^(?:class|def) {re.escape(name)}\b|^{re.escape(name)}\s*[:=]", re.M)
    for path in sorted(SOURCE.rglob("*.py")):
        if pattern.search(path.read_text(encoding="utf-8")):
            module = ".".join(path.relative_to(SOURCE.parent).with_suffix("").parts)
            return getattr(importlib.import_module(module.removesuffix(".__init__")), name)
    return None


def _attribute(owner: Any, name: str) -> Any:
    if isinstance(owner, ModuleType):
        if hasattr(owner, name):
            return getattr(owner, name)
        try:
            return importlib.import_module(f"{owner.__name__}.{name}")
        except ImportError:
            return None
    if hasattr(owner, name):
        return getattr(owner, name)
    fields = {**getattr(owner, "model_fields", {}), **getattr(owner, "__dataclass_fields__", {})}
    for klass in getattr(owner, "__mro__", ()):
        fields.update(getattr(klass, "__annotations__", {}))
    return fields.get(name)


def _missing(mention: str, cli: Any, examples: ModuleType) -> str | None:
    if mention.startswith("plural "):
        return examples._check_plural_command(shlex.split(mention), cli)
    if DOTTED.fullmatch(mention) and not FILE.search(mention):
        head, *rest = mention.split(".")
        owner = _defined(head)
        if owner is None and head.islower():
            fields = [re.compile(rf"^\s+(?:def )?{re.escape(name)}\b", re.M) for name in rest]
            missing = [
                name
                for name, field in zip(rest, fields, strict=True)
                if not field.search(_source())
            ]
            return f"{mention}: no field {missing}" if missing else None
        if owner is None:
            return f"{head} is not defined in plural"
        for name in rest:
            owner = _attribute(owner, name)
            if owner is None:
                return f"{mention}: no {name!r}"
        return None
    key = mention.split(": ", 1)[0] if ": " in mention else mention
    return None if key in _source() else f"{key!r} appears nowhere in src/plural"


def test_the_guide_mentions_only_what_exists() -> None:
    if not PAGE.exists():
        pytest.fail(f"{PAGE} is missing")
    examples, cli = _examples(), get_command(app)
    mentions = _mentions()
    assert len(mentions) > 50
    problems = [
        f"`{mention}`: {problem}"
        for mention in mentions
        if (problem := _missing(mention, cli, examples))
    ]
    assert problems == []
