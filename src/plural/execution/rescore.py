"""Score a stored Trial again with its code Verifiers, so a record can be attested.

pluralintel.com runs this in a sandbox of its own, with no network and no secrets,
before it attests a Trial's record::

    python -m plural.execution.rescore BUNDLE

``BUNDLE`` holds ``task.json`` (the Task's ``name``, ``info``, ``metadata``, and
``expected``), ``artifacts/`` (the execution's stored files), and
``verifiers/<name>.pkg`` (each code Verifier's source package, as it was pushed).
It writes ``BUNDLE/rescored.json``: per Verifier, the checks and score its
``check`` gives on the stored episode, and any problem that kept it from running.
A file, rather than standard output, so nothing a Verifier prints can change it.
"""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path
from typing import Any

from plural.execution.replay import replay_verifier
from plural.harness.retrieval import extract_archive
from plural.project import Project, Workspace
from plural.verifiers import CodeVerifier, StepTask

__all__ = ["rescore"]


def rescore(bundle: Path) -> dict[str, Any]:
    """Run each packaged code Verifier's ``check`` on the bundle's artifacts.

    Returns:
        ``{"verifiers": {name: {"checks", "score", "problems"}}}``.
    """
    stated = json.loads((bundle / "task.json").read_text("utf-8"))
    task = StepTask(
        name=str(stated.get("name") or ""),
        info=stated.get("info"),
        metadata=dict(stated.get("metadata") or {}),
        expected=stated.get("expected"),
    )
    results: dict[str, Any] = {}
    with tempfile.TemporaryDirectory(prefix="plural-rescore-") as scratch:
        root = Path(scratch)
        (root / "project.yaml").write_text("schema_version: 1\nname: rescore\n", "utf-8")
        (root / "plural.lock").write_text("lock_version: 1\n", "utf-8")
        packages = sorted((bundle / "verifiers").glob("*.pkg"))
        for package in packages:
            extract_archive(package.read_bytes(), root / "verifiers" / package.stem)
        space = Workspace(Project.at(root))
        for package in packages:
            name = package.stem
            try:
                verifier = space.get("verifier", name)
            except Exception as exc:  # noqa: BLE001 - reported, the others still run
                results[name] = {"checks": None, "score": None, "problems": [str(exc)]}
                continue
            if not isinstance(verifier, CodeVerifier) or verifier.run is None:
                continue
            replay = replay_verifier(verifier, bundle / "artifacts", task=task)
            checks = dict(replay.output.checks) if replay.output is not None else None
            results[name] = {
                "checks": checks,
                "score": verifier.score(checks) if checks is not None else None,
                "problems": replay.problems,
            }
    return {"verifiers": results}


if __name__ == "__main__":
    folder = Path(sys.argv[1])
    (folder / "rescored.json").write_text(json.dumps(rescore(folder), default=str), "utf-8")
