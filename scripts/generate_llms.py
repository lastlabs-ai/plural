"""Write docs/llms.txt and docs/llms-full.txt from the pages in mkdocs.yml's nav.

``llms.txt`` follows https://llmstxt.org: the title, a summary, and one link per page,
grouped as the nav groups them. ``llms-full.txt`` is every nav page in reading order,
as plain markdown without frontmatter, comments, or tab and details markers.

Run with ``--check`` to fail when either file is out of date.
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
DOCS = ROOT / "docs"
MKDOCS = ROOT / "mkdocs.yml"
SITE = "https://pluralintel.com"
INDEX = DOCS / "llms.txt"
FULL = DOCS / "llms-full.txt"

FRONTMATTER = re.compile(r"\A---\n(.*?)\n---\n", re.DOTALL)
COMMENT = re.compile(r"<!--.*?-->\n?", re.DOTALL)
TITLE = re.compile(r"\A\s*# [^\n]*\n+")
DIRECTIVE = re.compile(r"^:::(\w+)?[ \t]*(.*)$", re.MULTILINE)
BLANKS = re.compile(r"\n{3,}")
LINK = re.compile(r"\]\((?!https?:|#)([^)#\s]+\.md)(#[^)\s]*)?\)")


def _nav() -> list[tuple[str, list[str]]]:
    nav = yaml.safe_load("nav:\n" + MKDOCS.read_text(encoding="utf-8").split("\nnav:\n", 1)[1])
    groups: list[tuple[str, list[str]]] = []
    for group in nav["nav"]:
        ((name, items),) = group.items()
        groups.append((name, [page for item in items for page in item.values()]))
    return groups


def _page(path: str) -> tuple[dict[str, str], str]:
    text = (DOCS / path).read_text(encoding="utf-8")
    match = FRONTMATTER.match(text)
    meta = yaml.safe_load(match.group(1)) if match else {}
    return meta, text[match.end() :] if match else text


def _directive(match: re.Match[str]) -> str:
    kind, title = match.group(1), match.group(2).strip()
    if kind in ("tab", "details") and title:
        return f"**{title}**"
    return ""


def _routes() -> dict[str, str]:
    routes = {}
    for path in DOCS.rglob("*.md"):
        meta, _ = _page(path.relative_to(DOCS).as_posix())
        if meta and meta.get("route"):
            routes[path.relative_to(DOCS).as_posix()] = meta["route"]
    return routes


def _plain(body: str, path: str, routes: dict[str, str]) -> str:
    def absolute(match: re.Match[str]) -> str:
        target = (Path(path).parent / match.group(1)).as_posix()
        parts: list[str] = []
        for part in target.split("/"):
            if part == "..":
                parts.pop()
            elif part != ".":
                parts.append(part)
        route = routes.get("/".join(parts))
        return f"]({SITE}{route}{match.group(2) or ''})" if route else match.group(0)

    body = LINK.sub(absolute, body)
    body = COMMENT.sub("", body)
    body = TITLE.sub("", body, count=1)
    body = DIRECTIVE.sub(_directive, body)
    return BLANKS.sub("\n\n", body).strip()


def render() -> tuple[str, str]:
    """Build both files from the nav.

    Returns:
        The text of ``llms.txt`` and of ``llms-full.txt``.
    """
    summary = (
        "Plural evaluates AI Agents on your own work: it runs them against Tasks you "
        "describe, scores them with Verifiers you trust, and finds out why they fail."
    )
    index = [
        "# Plural",
        "",
        f"> {summary}",
        "",
        f"The complete documentation as one file: {SITE}/llms-full.txt",
    ]
    full = ["# Plural documentation", "", f"> {summary}", ""]
    routes = _routes()
    for group, pages in _nav():
        index += ["", f"## {group}", ""]
        for path in pages:
            meta, body = _page(path)
            url = f"{SITE}{meta['route']}"
            index.append(f"- [{meta['title']}]({url}): {meta.get('description', '').strip()}")
            full += [
                "",
                f"# {meta['title']}",
                "",
                f"Source: {url}",
                "",
                _plain(body, path, routes),
                "",
            ]
    return "\n".join(index) + "\n", "\n".join(full).rstrip() + "\n"


def main(argv: list[str] | None = None) -> int:
    """Write the files, or check that they are current.

    Returns:
        One when ``--check`` finds a file out of date, otherwise zero.
    """
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true", help="fail if a file is out of date")
    args = parser.parse_args(argv)
    stale = []
    for path, text in zip((INDEX, FULL), render(), strict=True):
        current = path.read_text(encoding="utf-8") if path.exists() else None
        if current == text:
            continue
        if args.check:
            stale.append(path.relative_to(ROOT).as_posix())
        else:
            path.write_text(text, encoding="utf-8")
            print(f"Wrote {path.relative_to(ROOT).as_posix()}.")
    if stale:
        print(f"Out of date: {', '.join(stale)}. Run: uv run python scripts/generate_llms.py")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
