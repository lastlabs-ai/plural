"""Lint the documentation's prose against docs/STYLE.md.

The rules live in ``scripts/docs_lint.yml``. The lint reads prose only: it skips
frontmatter, code fences, inline code, link targets, and HTML comments. It reports:

- ``long-sentence``: a sentence over ``sentence.max`` words is an error, and one over
  ``sentence.target`` words is a warning.
- ``banned``: a banned word or phrase, with what to write instead.
- ``spelling``: a British spelling, with the American one.
- ``term-case``: a glossary term written in the wrong case, such as "task" for Task.
- ``synonym``: another word for a glossary term, such as "test case" for Task.
- ``glossary``: a term the rules name that the glossary doesn't define.

Problems on a ``report_only`` page are printed and counted but never fail the lint.

Usage::

    uv run python scripts/lint_docs.py            # errors; exit 1 if any
    uv run python scripts/lint_docs.py --counts   # a table of counts per page
    uv run python scripts/lint_docs.py --report   # print everything, always exit 0
    uv run python scripts/lint_docs.py docs/getting-started.md
"""

from __future__ import annotations

import argparse
import re
import sys
from collections import Counter
from dataclasses import dataclass, replace
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
DOCS = ROOT / "docs"
RULES = ROOT / "scripts" / "docs_lint.yml"
GLOSSARY = DOCS / "reference" / "glossary.md"
MKDOCS = ROOT / "mkdocs.yml"

FRONTMATTER = re.compile(r"\A---\n.*?\n---\n", re.DOTALL)
QUOTE = re.compile(r"^\s*>\s?")
FENCE_OPEN = re.compile(r"^\s*(```|~~~)")
COMMENT = re.compile(r"<!--.*?-->", re.DOTALL)
CODE_SPAN = re.compile(r"(`+)(.+?)\1")
IMAGE = re.compile(r"!\[[^\]]*\]\([^)]*\)")
LINK = re.compile(r"\[([^\]]+)\]\([^)]*\)")
REF_LINK = re.compile(r"\[([^\]]+)\]\[[^\]]*\]")
URL = re.compile(r"https?://\S+")
TAG = re.compile(r"</?[A-Za-z][^>]*>")
EMPHASIS = re.compile(r"(\*\*|__|\*|_)(?=\S)(.+?)(?<=\S)\1")
HEADING = re.compile(r"^(#{1,6})\s+(.*)$")
LIST_ITEM = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+(.*)$")
TABLE_RULE = re.compile(r"^\s*\|?\s*:?-{3,}")
DIRECTIVE = re.compile(r"^\s*:::(\w+)?\s*(.*)$")
GLOSSARY_ENTRY = re.compile(r"^\s*-\s+\*\*(.+?):\*\*", re.MULTILINE)
# Stands in for a code span, so it counts as one word and never matches a rule.
CODE = "Ƈ"
# A sentence ends at . ! or ? followed by space and something that can start one.
SENTENCE_END = re.compile(rf"(?<=[.!?])[\"')\]]*\s+(?=[A-Z0-9\"'(\[`$<{CODE}])")
WORD = re.compile(r"[A-Za-z0-9][A-Za-z0-9'’-]*")


@dataclass(frozen=True)
class Unit:
    """One run of prose: a paragraph, a list item, a table cell, or a heading."""

    line: int
    text: str
    heading: bool = False
    raw: tuple[str, ...] = ()

    def locate(self, fragment: str) -> int:
        """Find the source line that holds ``fragment``.

        Returns:
            That line's number, or the unit's first line when no line holds it.
        """
        needle = " ".join(fragment.split()[:3])
        for fold in (str, str.lower):
            for offset in range(len(self.raw)):
                head = fold(needle.split()[0]) if needle else ""
                if head and head in fold(self.raw[offset]):
                    rest = fold(" ".join(" ".join(self.raw[offset:]).split()))
                    if fold(needle) in rest:
                        return self.line + offset
        return self.line


@dataclass(frozen=True)
class Problem:
    """One thing on a page that breaks a rule."""

    path: str
    line: int
    rule: str
    severity: str
    message: str
    blocking: bool = True


def _plain(text: str) -> str:
    text = IMAGE.sub("", text)
    text = CODE_SPAN.sub(CODE, text)
    text = LINK.sub(r"\1", text)
    text = REF_LINK.sub(r"\1", text)
    text = URL.sub("", text)
    text = TAG.sub("", text)
    for _ in range(2):
        text = EMPHASIS.sub(r"\2", text)
    return re.sub(r"\s+", " ", text).strip()


def units(markdown: str) -> list[Unit]:
    """Split a page into prose units, each with the line it starts on.

    Returns:
        The paragraphs, list items, table cells, and headings, in page order.
    """
    body = FRONTMATTER.sub(lambda match: "\n" * match.group(0).count("\n"), markdown)
    body = COMMENT.sub(lambda match: "\n" * match.group(0).count("\n"), body)
    found: list[Unit] = []
    buffer: list[str] = []
    raw: list[str] = []
    start = 0
    fence: str | None = None

    def flush() -> None:
        nonlocal buffer, raw
        text = _plain(" ".join(buffer))
        if text:
            found.append(Unit(start, text, raw=tuple(raw)))
        buffer, raw = [], []

    for number, quoted in enumerate(body.splitlines(), start=1):
        line = QUOTE.sub("", quoted)
        opened = FENCE_OPEN.match(line)
        if fence is not None:
            if opened and opened.group(1) == fence:
                fence = None
            continue
        if opened:
            flush()
            fence = opened.group(1)
            continue
        stripped = line.strip()
        directive = DIRECTIVE.match(line)
        heading = HEADING.match(stripped)
        if not stripped or stripped.startswith("<!--"):
            flush()
        elif directive:
            flush()
            title = _plain(directive.group(2))
            if title:
                found.append(Unit(number, title, heading=True))
        elif heading:
            flush()
            found.append(Unit(number, _plain(heading.group(2)), heading=True))
        elif stripped.startswith("|"):
            flush()
            if not TABLE_RULE.match(stripped):
                for cell in stripped.strip("|").split("|"):
                    text = _plain(cell)
                    if text:
                        found.append(Unit(number, text, raw=(line,)))
        elif LIST_ITEM.match(line):
            flush()
            start = number
            buffer = [LIST_ITEM.match(line).group(1)]  # type: ignore[union-attr]
            raw = [line]
        else:
            if not buffer:
                start = number
            buffer.append(stripped)
            raw.append(line)
    flush()
    return found


def sentences(text: str) -> list[str]:
    """Split prose into sentences.

    Returns:
        The sentences, in order.
    """
    return [part for part in SENTENCE_END.split(text) if part.strip()]


def words(text: str) -> int:
    """Count words; a code span counts as one.

    Returns:
        The number of words.
    """
    return len(WORD.findall(text.replace(CODE, "x")))


def _phrase(phrase: str) -> re.Pattern[str]:
    escaped = r"\s+".join(re.escape(part) for part in phrase.split())
    return re.compile(rf"(?<![\w-]){escaped}(?![\w-])", re.IGNORECASE)


class Rules:
    """The rules from ``docs_lint.yml``, compiled once."""

    def __init__(self, raw: dict) -> None:  # type: ignore[type-arg]
        self.target = int(raw["sentence"]["target"])
        self.max = int(raw["sentence"]["max"])
        self.report_only = {f"docs/{page}" for page in raw.get("report_only", [])}
        self.banned = [(_phrase(key), key, value) for key, value in raw["banned"].items()]
        self.spelling = [(_phrase(key), key, value) for key, value in raw["spelling"].items()]
        terms = raw["terms"]
        self.capitalized: list[str] = list(terms["capitalized"])
        self.lowercase: list[str] = list(terms["lowercase"])
        self.allowed = [
            _phrase(phrase) for phrases in terms.get("allowed", {}).values() for phrase in phrases
        ]
        self.synonyms = [(_phrase(key), key, value) for key, value in terms["synonyms"].items()]
        self.wrong_case = [
            (
                re.compile(rf"(?<![\w`.-]){re.escape(term.lower())}(?:s|es)?(?![\w`-])"),
                term,
            )
            for term in self.capitalized
        ] + [
            (re.compile(rf"(?<=[a-z,;:] ){re.escape(term.title())}s?(?![\w-])"), term)
            for term in self.lowercase
        ]


def nav_pages() -> list[str]:
    """Read the pages in mkdocs.yml's nav.

    Returns:
        Their paths under ``docs/``, in reading order.
    """
    nav = yaml.safe_load("nav:\n" + MKDOCS.read_text(encoding="utf-8").split("\nnav:\n", 1)[1])

    def walk(node: object) -> list[str]:
        if isinstance(node, str):
            return [node]
        if isinstance(node, dict):
            return [page for value in node.values() for page in walk(value)]
        if isinstance(node, list):
            return [page for item in node for page in walk(item)]
        return []

    return walk(nav["nav"])


def _masked(text: str, rules: Rules) -> str:
    """Blank out allowed phrases, so their words don't trip the term rules.

    Returns:
        The text, the same length, with each allowed phrase replaced by spaces.
    """
    for pattern in rules.allowed:
        text = pattern.sub(lambda match: " " * len(match.group(0)), text)
    return text


def lint_page(path: Path, rules: Rules) -> list[Problem]:
    """Check one page's prose against the rules.

    Returns:
        Every problem on the page.
    """
    shown = path.relative_to(ROOT).as_posix()
    problems: list[Problem] = []

    def add(line: int, rule: str, severity: str, message: str) -> None:
        problems.append(Problem(shown, line, rule, severity, message))

    for unit in units(path.read_text(encoding="utf-8")):
        if not unit.heading:
            for sentence in sentences(unit.text):
                count = words(sentence)
                if count > rules.target:
                    severity = "error" if count > rules.max else "warning"
                    add(
                        unit.locate(sentence),
                        "long-sentence",
                        severity,
                        f"{count} words: {sentence.replace(CODE, '`…`')[:90]}",
                    )
        for pattern, phrase, advice in rules.banned:
            for match in pattern.finditer(unit.text):
                add(unit.locate(match.group(0)), "banned", "error", f'"{phrase}": {advice}')
        for pattern, _british, american in rules.spelling:
            for match in pattern.finditer(unit.text):
                add(
                    unit.locate(match.group(0)),
                    "spelling",
                    "error",
                    f'"{match.group(0)}": write "{american}"',
                )
        masked = _masked(unit.text, rules)
        for pattern, synonym, term in rules.synonyms:
            for match in pattern.finditer(masked):
                add(unit.locate(match.group(0)), "synonym", "error", f'"{synonym}": write "{term}"')
        for pattern, term in rules.wrong_case:
            for match in pattern.finditer(masked):
                add(
                    unit.locate(match.group(0)),
                    "term-case",
                    "error",
                    f'"{match.group(0)}": write "{term}"',
                )
    return problems


def lint_glossary(rules: Rules) -> list[Problem]:
    """Check that the glossary defines every term the rules name.

    Returns:
        One problem for each term without an entry.
    """
    defined = {entry.lower() for entry in GLOSSARY_ENTRY.findall(GLOSSARY.read_text())}
    shown = GLOSSARY.relative_to(ROOT).as_posix()
    return [
        Problem(shown, 1, "glossary", "error", f'"{term}" has no glossary entry')
        for term in [*rules.capitalized, *rules.lowercase]
        if term.lower() not in defined
    ]


def _counts(pages: list[str], problems: list[Problem], report_only: set[str]) -> str:
    by_page: dict[str, Counter[str]] = {page: Counter() for page in pages}
    for problem in problems:
        key = problem.rule if problem.rule != "long-sentence" else f"long-{problem.severity}"
        by_page.setdefault(problem.path, Counter())[key] += 1
    columns = ["long-error", "long-warning", "banned", "spelling", "term-case", "synonym"]
    header = ["page", "words", "errors", *columns]
    rows = [header]
    total: Counter[str] = Counter()
    for page, counter in by_page.items():
        path = ROOT / page
        size = sum(words(unit.text) for unit in units(path.read_text())) if path.exists() else 0
        errors = sum(counter.values()) - counter["long-warning"]
        if page not in report_only:
            total.update(counter)
            total["words"] += size
            total["errors"] += errors
        name = page.removeprefix("docs/")
        rows.append(
            [
                f"{name} (report only)" if page in report_only else name,
                str(size),
                str(errors),
                *(str(counter[c]) for c in columns),
            ]
        )
    rows.append(
        ["total", str(total["words"]), str(total["errors"]), *(str(total[c]) for c in columns)]
    )
    widths = [max(len(row[index]) for row in rows) for index in range(len(header))]
    lines = [
        " | ".join(cell.ljust(width) for cell, width in zip(row, widths, strict=True))
        for row in rows
    ]
    lines.insert(1, "-+-".join("-" * width for width in widths))
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    """Lint the pages and print the problems or a table of counts.

    Returns:
        One when an error is found and neither ``--report`` nor ``--counts`` is
        given, otherwise zero.
    """
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("paths", nargs="*", type=Path)
    parser.add_argument("--counts", action="store_true", help="print counts per page")
    parser.add_argument("--report", action="store_true", help="print all; always exit 0")
    parser.add_argument("--warnings", action="store_true", help="print warnings too")
    args = parser.parse_args(argv)
    rules = Rules(yaml.safe_load(RULES.read_text(encoding="utf-8")))
    pages = (
        [path.resolve().relative_to(ROOT).as_posix() for path in args.paths]
        if args.paths
        else [f"docs/{page}" for page in nav_pages()]
    )
    problems = [
        problem if page not in rules.report_only else replace(problem, blocking=False)
        for page in pages
        for problem in lint_page(ROOT / page, rules)
    ]
    if not args.paths:
        problems += lint_glossary(rules)
    errors = [item for item in problems if item.severity == "error" and item.blocking]
    if args.counts:
        print(_counts(pages, problems, rules.report_only))
        return 0
    for problem in problems:
        if problem in errors or args.warnings or args.report:
            where = f"{problem.path}:{problem.line}"
            severity = problem.severity if problem.blocking else f"{problem.severity} (report only)"
            print(f"{where}: {severity} {problem.rule}: {problem.message}")
    reported = sum(1 for item in problems if not item.blocking)
    print(
        f"{len(errors)} errors, {len(problems) - len(errors) - reported} warnings, and "
        f"{reported} report-only problems in {len(pages)} pages."
    )
    return 1 if errors and not args.report else 0


if __name__ == "__main__":
    sys.exit(main())
