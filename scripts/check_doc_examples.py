"""Test every example in the docs against the installed Plural.

Each nav page's examples run in order inside a scratch copy of one project: the one
the page names with ``<!-- examples: NAME -->`` (from ``examples/`` or
``tests/fixtures/``), or an empty project. A page that builds its project from nothing
says ``<!-- examples: walkthrough -->``: its shell blocks then run as written, in one
scratch folder, and its file blocks are written where the shell stands. Shims stand in
for what needs the network or would change this install: ``plural`` commands other
than scaffolding, validation, and ``--dry-run``, and ``pip``, ``uv``, ``npx``,
``curl``, ``docker`` and ``uvicorn``. docs/STYLE.md describes the conventions.

- ``yaml``: the first line names the file, as ``# tasks/ticket-1/task.yaml``, or
  ``# part of tasks/ticket-1/task.yaml`` for a fragment merged into the project's
  file. The file is written, and the resource it belongs to is loaded and validated
  by Plural itself. A file Plural doesn't read is only parsed.
- ``python``: a block whose first line names a file, as ``# verify.py``, is written
  there. Every block is compiled, and every name it imports must exist. Then each
  block runs in page order, sharing one namespace, unless the line before it says
  ``<!-- example: not run, REASON -->``; such blocks are listed in the output.
- ``bash``: every ``plural`` command must name real commands and options, with valid
  choices and a valid number of arguments. ``uv add`` and ``pip install`` lines must
  name extras that Plural has. ``plural run ... --dry-run``, and ``validate``,
  ``show`` and ``list`` on a resource, also run in the page's project, unless they
  name a placeholder (``TRIAL_ID``), a recorded id, or a hosted version.
- ``json`` and ``toml`` blocks must parse. ``text`` blocks are output and are not run.

Run it with the Plural you want to test installed::

    uv run python scripts/check_doc_examples.py
    uv run python scripts/check_doc_examples.py docs/project/tasks.md
"""

from __future__ import annotations

import argparse
import ast
import enum
import importlib
import importlib.util
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import typing
from dataclasses import dataclass, field
from importlib.metadata import metadata
from pathlib import Path
from typing import Any

import yaml

if sys.version_info >= (3, 11):
    import tomllib
else:
    import tomli as tomllib

ROOT = Path(__file__).resolve().parents[1]
DOCS = ROOT / "docs"
sys.path.insert(0, str(ROOT / "scripts"))

from lint_docs import nav_pages  # noqa: E402

FENCE = re.compile(
    r"^(?P<indent>[ \t>]*)```(?P<info>[^\n`]*)\n(?P<body>.*?)^[ \t>]*```[ \t]*$", re.M | re.S
)
PAGE_PROJECT = re.compile(r"<!--\s*examples:\s*(?P<name>[\w.-]+)\s*-->")
NOT_RUN = re.compile(r"<!--\s*example:\s*not run,?\s*(?P<reason>[^>]*?)\s*-->\s*$")
NAMED_FILE = re.compile(r"^#\s*(?P<part>part of\s+)?(?P<path>[\w./-]+\.(?:ya?ml|py|toml|json))\b")
EXTRAS = re.compile(r"\bplural\[(?P<extras>[\w,\s-]+)\]")
# Generated pages; their fences are signatures and help text, not examples.
GENERATED = frozenset({"reference/api.md", "reference/fields.md", "cli/evaluation.md"})
# Commands that read only the scratch project, so they run there.
RUNNABLE = re.compile(
    r"^plural (?:(?:env|task|verifier|harness|agent|benchmark) (?:validate|show|list)\b"
    r"|run\b.*--dry-run\b)"
)
# A placeholder, a recorded id, or a hosted version: the command can only be parsed.
PLACEHOLDER = re.compile(r"<[a-z][a-z-]*>")
UNRUNNABLE = re.compile(r"\b[A-Z][A-Z_]{2,}\b|\b(?:trl|job|run)_[0-9a-f]{6,}|@|<")
TIMEOUT = 180


@dataclass
class Block:
    """One fenced example."""

    page: str
    line: int
    language: str
    body: str
    reason: str | None = None

    @property
    def where(self) -> str:
        """``docs/PAGE:LINE`` of the block's opening fence."""
        return f"docs/{self.page}:{self.line}"

    @property
    def named(self) -> re.Match[str] | None:
        """The file the block's first line names, if it names one."""
        first = self.body.lstrip().splitlines()[0] if self.body.strip() else ""
        return NAMED_FILE.match(first)


@dataclass
class Page:
    """A page's examples and the project they run in."""

    name: str
    project: str | None
    blocks: list[Block] = field(default_factory=list)


def read_page(name: str) -> Page:
    """Find a page's project and fenced examples.

    Returns:
        The page, with its blocks in order.
    """
    text = (DOCS / name).read_text(encoding="utf-8")
    project = PAGE_PROJECT.search(text)
    page = Page(name, project.group("name") if project else None)
    for match in FENCE.finditer(text):
        indent = match.group("indent")
        body = "\n".join(
            line[len(indent) :] if line.startswith(indent) else line.lstrip(" >")
            for line in match.group("body").splitlines()
        )
        language = (match.group("info").strip().split() or ["none"])[0]
        before = text[: match.start()].rstrip("\n").rsplit("\n", 1)[-1]
        reason = NOT_RUN.search(before)
        page.blocks.append(
            Block(
                name,
                text[: match.start()].count("\n") + 1,
                language,
                body + "\n",
                reason.group("reason") or "no reason given" if reason else None,
            )
        )
    return page


WALKTHROUGH = "walkthrough"
SAFE_PLURAL = re.compile(
    r"^(?:init(?!.*--(?:push|connect))|(?:env|task|verifier|harness|agent|benchmark) "
    r"(?:init|validate|show|list)|task cases|benchmark add|run\b.*--dry-run)\b"
)
PLURAL_SHIM = """#!{python}
import os, re, shlex, sys
command = " ".join(shlex.quote(item) for item in sys.argv[1:])
if re.search({safe!r}, command):
    # The real CLI sees the real docker and python, not these shims.
    shims = os.path.dirname(os.path.abspath(__file__))
    path = os.pathsep.join(
        item for item in os.environ.get("PATH", "").split(os.pathsep) if item != shims
    )
    os.execve({plural!r}, [{plural!r}, *sys.argv[1:]], {{**os.environ, "PATH": path}})
print(f"(docs check: not run: plural {{command}})")
"""
PYTHON_SHIM = """#!{python}
import os, sys
if sys.argv[1:3] == ["-m", "pip"]:
    print("(docs check: not run: pip)")
    sys.exit(0)
os.execv({python!r}, [{python!r}, *sys.argv[1:]])
"""
SKIPPED_TOOLS = ("uv", "pip", "pip3", "npx", "curl", "docker", "uvicorn")


def _shims(scratch: Path) -> Path:
    shims = scratch / "shims"
    shims.mkdir()
    plural = str(Path(sys.executable).with_name("plural"))
    scripts = {
        "plural": PLURAL_SHIM.format(
            python=sys.executable, safe=SAFE_PLURAL.pattern, plural=plural
        ),
        "python": PYTHON_SHIM.format(python=sys.executable),
        "python3": PYTHON_SHIM.format(python=sys.executable),
        **{tool: f"#!/bin/sh\necho '(docs check: not run: {tool})'\n" for tool in SKIPPED_TOOLS},
    }
    for name, text in scripts.items():
        (shims / name).write_text(text, encoding="utf-8")
        (shims / name).chmod(0o755)
    return shims


def _root(directory: Path) -> Path:
    for candidate in (directory, *directory.parents):
        if (candidate / "project.yaml").is_file():
            return candidate
    return directory


def _run_shell(block: Block, cwd: Path, shims: Path) -> tuple[Path, str | None]:
    """Run a walkthrough's shell block as written, from ``cwd``.

    Returns:
        The folder the block ends in, and what went wrong, if anything.
    """
    where = cwd.parent / ".cwd"
    script = f"set -e\ncd {shlex.quote(str(cwd))}\n{block.body}\npwd > {shlex.quote(str(where))}\n"
    env = {key: value for key, value in os.environ.items() if not key.startswith("PLURAL_")}
    env["PLURAL_CONFIG_HOME"] = str(cwd.parent / "config")
    env["PATH"] = f"{shims}{os.pathsep}{env.get('PATH', '')}"
    result = subprocess.run(
        ["bash", "-c", script],
        env=env,
        capture_output=True,
        text=True,
        timeout=TIMEOUT,
        check=False,
    )
    if result.returncode:
        output = (result.stderr or result.stdout).strip().splitlines()[-3:]
        return cwd, "the block failed: " + " / ".join(output)
    return Path(where.read_text(encoding="utf-8").strip()), None


def _project(name: str | None, scratch: Path) -> Path:
    target = scratch / "project"
    if name == WALKTHROUGH:
        target.mkdir()
        return target
    if name is None:
        target.mkdir()
        (target / "project.yaml").write_text("schema_version: 1\nname: docs\n", encoding="utf-8")
        return target
    for base in (ROOT / "examples" / name, ROOT / "tests" / "fixtures" / name):
        if base.is_dir():
            shutil.copytree(base, target, ignore=shutil.ignore_patterns(".plural", ".venv"))
            return target
    raise SystemExit(f"<!-- examples: {name} --> names no project in examples/ or tests/fixtures/")


def _merge(base: Any, part: Any) -> Any:
    if isinstance(base, dict) and isinstance(part, dict):
        return {**base, **{key: _merge(base.get(key), value) for key, value in part.items()}}
    return part


def _validate_yaml(block: Block, project: Path) -> str | None:
    named = block.named
    try:
        data = yaml.safe_load(block.body)
    except yaml.YAMLError as exc:
        return f"invalid YAML ({exc})"
    if named is None:
        return "name the file on the first line, as `# tasks/ticket-1/task.yaml`"
    path = project / named.group("path")
    if named.group("part"):
        if not path.is_file():
            return f"`part of {named.group('path')}`: the page's project has no such file"
        data = _merge(yaml.safe_load(path.read_text(encoding="utf-8")) or {}, data)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    return _validate_file(path, project)


def _validate_file(path: Path, project: Path) -> str | None:
    from plural.external.config import AgentConfig
    from plural.project import Project, Workspace
    from plural.project.layout import KINDS, ProjectError

    relative = path.relative_to(project)
    try:
        if relative.name == "plural-agent.yaml":
            AgentConfig.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))
            return None
        if relative.as_posix() == "project.yaml":
            Project.find(project)
            return None
        for kind in KINDS:
            parts = relative.parts
            if len(parts) == 3 and parts[0] == kind.directory and parts[2] == kind.manifest:
                Workspace(Project.find(project)).get(kind.name, parts[1])
                return None
    except (ProjectError, ValueError) as exc:
        return f"{relative} doesn't load: {exc}"
    return None


def _missing_imports(tree: ast.AST) -> list[str]:
    missing: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules = [alias.name for alias in node.names]
            names: list[tuple[str, str]] = []
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            modules = [node.module]
            names = [(node.module, alias.name) for alias in node.names]
        else:
            continue
        for module in modules:
            if module.split(".")[0] == "__future__":
                continue
            try:
                found = importlib.util.find_spec(module) is not None
            except ModuleNotFoundError:
                found = False
            if not found:
                missing.append(f"module {module}")
        for module, name in names:
            if module.split(".")[0] != "plural" or name == "*":
                continue
            try:
                imported = importlib.import_module(module)
            except ImportError as exc:
                missing.append(f"{module} ({exc})")
                continue
            if not hasattr(imported, name) and importlib.util.find_spec(f"{module}.{name}") is None:
                missing.append(f"{module}.{name}")
    return missing


def _check_python(block: Block, project: Path) -> str | None:
    try:
        tree = ast.parse(block.body)
    except SyntaxError as exc:
        return f"invalid Python ({exc.msg}, line {exc.lineno})"
    missing = _missing_imports(tree)
    if missing:
        return "imports names that don't exist: " + ", ".join(missing)
    named = block.named
    if named is not None:
        path = project / named.group("path")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(block.body, encoding="utf-8")
    return None


def _run_python(blocks: list[Block], project: Path) -> list[str]:
    """Run a page's Python blocks in order as one script, the way a reader would.

    Returns:
        The failure, at the block and line that raised it; empty when it ran.
    """
    if not blocks:
        return []
    lines: list[str] = []
    starts: list[tuple[int, Block]] = []
    for block in blocks:
        starts.append((len(lines) + 1, block))
        lines.extend(block.body.rstrip("\n").splitlines())
    script = project / "docs_example.py"
    script.write_text("\n".join(lines) + "\n", encoding="utf-8")
    env = {key: value for key, value in os.environ.items() if not key.startswith("PLURAL_")}
    env["PLURAL_CONFIG_HOME"] = str(project.parent / "config")
    try:
        result = subprocess.run(
            [sys.executable, script.name],
            cwd=project,
            env=env,
            capture_output=True,
            text=True,
            timeout=TIMEOUT,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return [f"{blocks[0].where}: the page's Python didn't finish in {TIMEOUT} seconds"]
    if result.returncode == 0:
        return []
    frames = [
        int(line) for line in re.findall(r'File ".*docs_example\.py", line (\d+)', result.stderr)
    ]
    where = blocks[0].where
    if frames:
        first, block = max(
            (item for item in starts if item[0] <= frames[-1]), key=lambda item: item[0]
        )
        where = f"docs/{block.page}:{block.line + 1 + frames[-1] - first}"
    error = result.stderr.strip().splitlines()[-1:] or [f"exit {result.returncode}"]
    return [f"{where}: raised {error[0]}"]


def _commands(body: str) -> list[str]:
    joined = re.sub(r"\\\n\s*", " ", body)
    commands = []
    for line in joined.splitlines():
        line = line.split(" #", 1)[0].strip()
        for part in re.split(r"\s*(?:&&|\|\||;)\s*", line):
            if part:
                commands.append(part)
    return commands


def _check_plural_command(tokens: list[str], root: Any) -> str | None:
    """Check a command against the CLI the way Typer would parse it, without running it.

    Typer ships its own click, so commands and parameters are matched by shape.

    Returns:
        What is wrong with the command, or ``None`` when it parses.
    """
    command = root
    path = ["plural"]
    index = 1
    while hasattr(command, "commands") and index < len(tokens):
        token = tokens[index]
        if token.startswith("-"):
            break
        found = command.commands.get(token)
        if found is None:
            return f"`{' '.join(path)}` has no command {token!r}"
        command, index = found, index + 1
        path.append(token)
    if hasattr(command, "commands"):
        return None
    options = {
        name: param
        for param in command.params
        if param.param_type_name == "option"
        for name in [*param.opts, *param.secondary_opts]
    }
    arguments = [param for param in command.params if param.param_type_name == "argument"]
    positional: list[str] = []
    rest = tokens[index:]
    position = 0
    while position < len(rest):
        token = rest[position]
        position += 1
        if token == "--":
            positional.extend(rest[position:])
            break
        if token.startswith("-") and token != "-":
            name, _, inline = token.partition("=")
            if name in ("--help", "-h"):
                continue
            param = options.get(name)
            if param is None:
                return f"`{' '.join(path)}` has no option {name}"
            if getattr(param, "is_flag", False) or getattr(param, "count", False):
                continue
            value = inline or (rest[position] if position < len(rest) else None)
            if not inline:
                position += 1
            if value is None:
                return f"`{' '.join(path)} {name}` needs a value"
            choices_allowed = _choices(param)
            if choices_allowed and value not in choices_allowed and "<" not in value:
                choices = ", ".join(map(str, choices_allowed))
                return f"`{' '.join(path)} {name} {value}`: choose one of {choices}"
            continue
        positional.append(token)
    allowed = sum(param.nargs if param.nargs > 0 else 10_000 for param in arguments)
    if len(positional) > allowed:
        return f"`{' '.join(path)}` takes at most {allowed} arguments, got {positional}"
    return None


def _choices(param: Any) -> list[Any] | None:
    kind = getattr(param, "type", None)
    if kind is not None:
        return getattr(kind, "choices", None)
    annotation = getattr(getattr(param, "type_descriptor", None), "annotation", None)
    if isinstance(annotation, type) and issubclass(annotation, enum.Enum):
        return [member.value for member in annotation]
    if typing.get_origin(annotation) is typing.Literal:
        return list(typing.get_args(annotation))
    return None


def _check_install(tokens: list[str]) -> str | None:
    known = set(metadata("plural").get_all("Provides-Extra") or [])
    for token in tokens:
        match = EXTRAS.search(token)
        if match:
            extras = {item.strip() for item in match.group("extras").split(",")}
            unknown = sorted(extras - known)
            if unknown:
                return (
                    f"Plural has no extra {', '.join(unknown)} (it has {', '.join(sorted(known))})"
                )
    return None


def _check_bash(block: Block, project: Path, root: Any, *, run: bool) -> list[str]:
    failures = []
    for command in _commands(block.body):
        try:
            tokens = shlex.split(command)
        except ValueError as exc:
            failures.append(f"{block.where}: can't split {command!r} ({exc})")
            continue
        if tokens[:1] == ["plural"]:
            problem = _check_plural_command(tokens, root)
            runnable = RUNNABLE.search(command) and not UNRUNNABLE.search(command)
            if problem is None and run and runnable:
                problem = _run_cli(tokens, project)
        elif tokens[:2] in (["uv", "add"], ["pip", "install"]) or tokens[:3] == [
            "uv",
            "pip",
            "install",
        ]:
            problem = _check_install(tokens)
        else:
            problem = None
        if problem:
            failures.append(f"{block.where}: {problem}")
    return failures


def _run_cli(tokens: list[str], project: Path) -> str | None:
    env = {key: value for key, value in os.environ.items() if not key.startswith("PLURAL_")}
    env["PLURAL_CONFIG_HOME"] = str(project.parent / "config")
    plural = Path(sys.executable).with_name("plural")
    result = subprocess.run(
        [str(plural), *tokens[1:]],
        cwd=project,
        env=env,
        capture_output=True,
        text=True,
        timeout=TIMEOUT,
        check=False,
    )
    if result.returncode:
        output = (result.stderr or result.stdout).strip().splitlines()[-3:]
        return f"`{' '.join(tokens)}` failed: " + " / ".join(output)
    return None


def check_page(page: Page, root: Any) -> tuple[list[str], list[str]]:
    """Run one page's examples in a scratch copy of its project.

    Returns:
        The failures, and the blocks that weren't run with the reason each gives.
    """
    failures: list[str] = []
    skipped: list[str] = []
    with tempfile.TemporaryDirectory(prefix="plural-docs-") as scratch:
        walkthrough = page.project == WALKTHROUGH
        cwd = _project(page.project, Path(scratch))
        shims = _shims(Path(scratch)) if walkthrough else None
        runnable: list[Block] = []
        for block in page.blocks:
            problem: str | None = None
            project = _root(cwd) if walkthrough else cwd
            if block.language in ("yaml", "yml") and block.reason is not None:
                try:
                    yaml.safe_load(block.body)
                except yaml.YAMLError as exc:
                    problem = f"invalid YAML ({exc})"
                skipped.append(f"{block.where}: {block.reason}")
            elif block.language in ("yaml", "yml"):
                problem = _validate_yaml(block, project)
            elif block.language == "python":
                problem = _check_python(block, project)
                if problem is None and block.named is None:
                    if block.reason is None:
                        runnable.append(block)
                    else:
                        skipped.append(f"{block.where}: {block.reason}")
            elif block.language == "json":
                try:
                    json.loads(block.body)
                except ValueError as exc:
                    problem = f"invalid JSON ({exc})"
            elif block.language == "toml":
                try:
                    tomllib.loads(block.body)
                except tomllib.TOMLDecodeError as exc:
                    problem = f"invalid TOML ({exc})"
            elif block.language in ("bash", "sh", "shell", "console"):
                if block.reason is not None:
                    failures.extend(_check_bash(block, project, root, run=False))
                    skipped.append(f"{block.where}: {block.reason}")
                elif shims is None:
                    failures.extend(_check_bash(block, project, root, run=True))
                else:
                    failures.extend(_check_bash(block, project, root, run=False))
                    if PLACEHOLDER.search(block.body):
                        skipped.append(f"{block.where}: it has placeholders")
                    else:
                        cwd, problem = _run_shell(block, cwd, shims)
            if problem:
                failures.append(f"{block.where}: {problem}")
        failures.extend(_run_python(runnable, _root(cwd) if walkthrough else cwd))
    return failures, skipped


def main(argv: list[str] | None = None) -> int:
    """Test the examples on every nav page, or on the pages given.

    Returns:
        One when an example fails, otherwise zero.
    """
    from typer.main import get_command

    from plural.cli.main import app

    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("pages", nargs="*", type=Path)
    args = parser.parse_args(argv)
    names = (
        [path.resolve().relative_to(DOCS).as_posix() for path in args.pages]
        if args.pages
        else [name for name in nav_pages() if name not in GENERATED]
    )
    root = get_command(app)
    failures: list[str] = []
    skipped: list[str] = []
    blocks = 0
    for name in names:
        page = read_page(name)
        blocks += len(page.blocks)
        page_failures, page_skipped = check_page(page, root)
        failures += page_failures
        skipped += page_skipped
    for item in skipped:
        print(f"not run: {item}")
    for item in failures:
        print(f"FAIL {item}")
    version = metadata("plural")["Version"]
    print(
        f"{blocks} examples on {len(names)} pages against plural {version}: "
        f"{len(failures)} failures, {len(skipped)} blocks not run."
    )
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
