"""The docs lint reads prose only, and flags what docs/STYLE.md forbids."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

import yaml

ROOT = Path(__file__).resolve().parents[2]


def _lint() -> ModuleType:
    spec = importlib.util.spec_from_file_location("lint_docs", ROOT / "scripts" / "lint_docs.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["lint_docs"] = module
    spec.loader.exec_module(module)
    return module


lint = _lint()
RULES = lint.Rules(yaml.safe_load((ROOT / "scripts" / "docs_lint.yml").read_text()))


def _problems(tmp_path: Path, markdown: str) -> list[tuple[int, str, str]]:
    page = tmp_path / "page.md"
    page.write_text(markdown)
    lint.ROOT = tmp_path
    try:
        return [(item.line, item.rule, item.severity) for item in lint.lint_page(page, RULES)]
    finally:
        lint.ROOT = ROOT


def test_code_links_and_frontmatter_are_not_prose(tmp_path: Path) -> None:
    markdown = """---
title: a task, simply
---
# Run a Job

```bash
plural run --task ticket-1  # the task, e.g. a test case
```

Run `plural task show` to see the [Task](tasks.md). Set the environment variable.

> ```bash
> plural run
> ```
"""
    assert _problems(tmp_path, markdown) == []


def test_each_rule_names_the_line(tmp_path: Path) -> None:
    long = " ".join(["Word"] * 22) + ". " + " ".join(["Word"] * 26) + "."
    markdown = f"""# A page

{long}

Simply pick the
task. The Verifier labelled it.

| Field | Meaning |
| --- | --- |
| `expected` | the grader's answer key, i.e. the truth |

- The Agent sees the Score.
"""
    assert sorted(_problems(tmp_path, markdown)) == [
        (3, "long-sentence", "error"),
        (3, "long-sentence", "warning"),
        (5, "banned", "error"),
        (6, "spelling", "error"),
        (6, "term-case", "error"),
        (10, "banned", "error"),
        (10, "synonym", "error"),
        (12, "term-case", "error"),
    ]


def test_a_sentence_starting_with_a_lowercase_term_is_fine(tmp_path: Path) -> None:
    assert _problems(tmp_path, "Score is the mean of the checks. Reward is credit.\n") == []


def test_a_sentence_can_start_with_code() -> None:
    assert lint.sentences(lint._plain("It ends here. `initial()` starts the next.")) == [
        "It ends here.",
        "Ƈ starts the next.",
    ]


def test_named_exceptions_keep_their_case(tmp_path: Path) -> None:
    markdown = "Bring your own agent. Their agent opens the web app.\n\nThe agent runs.\n"
    assert _problems(tmp_path, markdown) == [(3, "term-case", "error")]


def test_a_report_only_page_never_fails(tmp_path: Path, capsys) -> None:
    page = tmp_path / "docs" / "reference" / "api.md"
    page.parent.mkdir(parents=True)
    page.write_text("The agent runs.\n")
    lint.ROOT = tmp_path
    try:
        assert lint.main([str(page)]) == 0
    finally:
        lint.ROOT = ROOT
    assert "0 errors, 0 warnings, and 1 report-only problems" in capsys.readouterr().out


def test_a_term_without_a_glossary_entry_is_reported(tmp_path: Path) -> None:
    glossary = tmp_path / "glossary.md"
    entries = [*RULES.capitalized, *RULES.lowercase]
    glossary.write_text("".join(f"- **{term}:** defined.\n" for term in entries[1:]))
    lint.GLOSSARY, lint.ROOT = glossary, tmp_path
    try:
        found = [problem.message for problem in lint.lint_glossary(RULES)]
    finally:
        lint.GLOSSARY, lint.ROOT = ROOT / "docs" / "reference" / "glossary.md", ROOT
    assert found == [f'"{entries[0]}" has no glossary entry']
