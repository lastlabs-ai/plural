"""Runs started at once in one project share each staged package without tripping on each other."""

from __future__ import annotations

import shutil
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from plural.harness.retrieval import build_archive, install_tree, retrieve_archive
from plural.project import Project
from plural.project.resources import Workspace
from plural.project.runs import RunRequest, plan_run, planned_job_id

ROOT = Path(__file__).resolve().parents[2]
EXAMPLE = ROOT / "examples" / "first-project"
RACERS = 8

PLAN = """
import sys
from pathlib import Path

from plural.project import Project
from plural.project.resources import Workspace
from plural.project.runs import RunRequest, plan_run, planned_job_id

workspace = Workspace(Project.at(Path(sys.argv[1])))
plan = plan_run(
    workspace,
    RunRequest(benchmark="support-triage", agent="careful", attempts=1),
    environ={},
)
go = Path(sys.argv[2])
while not go.exists():
    pass
print(planned_job_id(workspace, plan))
"""


@pytest.fixture
def project(tmp_path: Path) -> Path:
    root = tmp_path / "first-project"
    shutil.copytree(EXAMPLE, root, ignore=shutil.ignore_patterns(".plural", "__pycache__"))
    return root


def _packages(project: Path) -> list[str]:
    return sorted(path.name for path in (project / ".plural" / "packages").iterdir())


def _shared_once(project: Path) -> None:
    packages = _packages(project)
    assert not [name for name in packages if name.startswith(".")], packages
    environments = [name for name in packages if name.startswith("environment-support-queue-")]
    assert len(environments) == 1, packages


def _plan(project: Path) -> tuple[Workspace, object]:
    workspace = Workspace(Project.at(project))
    request = RunRequest(benchmark="support-triage", agent="careful", attempts=1)
    return workspace, plan_run(workspace, request, environ={})


def test_runs_in_threads_stage_the_same_environment_at_once(project: Path) -> None:
    plans = [_plan(project) for _ in range(RACERS)]
    start = threading.Barrier(RACERS)

    def snapshot(index: int) -> str:
        workspace, plan = plans[index]
        start.wait()
        return planned_job_id(workspace, plan)  # type: ignore[arg-type]

    with ThreadPoolExecutor(RACERS) as pool:
        ids = list(pool.map(snapshot, range(RACERS)))
    assert len(ids) == RACERS and all(item.startswith("job_") for item in ids)
    _shared_once(project)


def test_runs_in_separate_processes_stage_the_same_environment_at_once(
    project: Path, tmp_path: Path
) -> None:
    go = tmp_path / "go"
    racers = [
        subprocess.Popen(
            [sys.executable, "-c", PLAN, str(project), str(go)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        for _ in range(RACERS)
    ]
    go.touch()
    results = [racer.communicate(timeout=120) for racer in racers]
    for racer, (_out, err) in zip(racers, results, strict=True):
        assert racer.returncode == 0, err
    assert all(out.strip().startswith("job_") for out, _err in results)
    _shared_once(project)


def test_a_stale_package_is_replaced_and_a_valid_one_wins(tmp_path: Path) -> None:
    target = tmp_path / "package"
    target.mkdir()
    (target / "file.txt").write_text("stale")
    staged = tmp_path / ".package.new"
    staged.mkdir()
    (staged / "file.txt").write_text("fresh")

    def fresh(path: Path) -> bool:
        return (path / "file.txt").read_text() == "fresh"

    assert install_tree(staged, target, valid=fresh) == target
    assert (target / "file.txt").read_text() == "fresh"
    again = tmp_path / ".package.again"
    again.mkdir()
    (again / "file.txt").write_text("fresh")
    assert install_tree(again, target, valid=fresh) == target
    assert sorted(path.name for path in tmp_path.iterdir()) == ["package"]


def test_archived_packages_are_retrieved_at_once_by_threads(tmp_path: Path) -> None:
    package = tmp_path / "package"
    package.mkdir()
    (package / "harness.yaml").write_text(
        "name: archived\nversion: 1.0.0\ncommand: [python, harness.py]\n"
    )
    (package / "harness.py").write_text("print('ok')\n")
    archive = tmp_path / "package.tar.gz"
    digest = build_archive(package, archive)
    cache = tmp_path / "cache"
    start = threading.Barrier(RACERS)

    def retrieve(_index: int) -> Path:
        start.wait()
        return retrieve_archive(str(archive), digest, cache_root=cache)

    with ThreadPoolExecutor(RACERS) as pool:
        paths = set(pool.map(retrieve, range(RACERS)))
    assert paths == {cache / digest[7:] / "package"}
    assert (cache / digest[7:] / "package" / "harness.py").read_text() == "print('ok')\n"
    assert sorted(path.name for path in cache.iterdir()) == [digest[7:]]
