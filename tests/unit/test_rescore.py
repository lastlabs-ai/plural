"""A stored Trial scored again from its Verifiers' packages, as attestation does."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from project_fixtures import write_project

from plural.execution.rescore import rescore
from plural.harness.retrieval import archive_bytes


def _bundle(tmp_path: Path, answer: str) -> Path:
    project = tmp_path / "project"
    write_project(project)
    bundle = tmp_path / f"bundle-{answer}"
    (bundle / "verifiers").mkdir(parents=True)
    (bundle / "verifiers/resolved.pkg").write_bytes(archive_bytes(project / "verifiers/resolved"))
    (bundle / "artifacts").mkdir()
    apps = {"queue": {"final": {"refundable": True, "answer": answer}}}
    (bundle / "artifacts/apps.json").write_text(json.dumps(apps))
    (bundle / "task.json").write_text(json.dumps({"name": "refund", "expected": None}))
    return bundle


def test_a_stored_trial_scores_again_from_its_verifier_package(tmp_path: Path) -> None:
    assert rescore(_bundle(tmp_path, "refunded")) == {
        "verifiers": {"resolved": {"checks": {"correct": True}, "score": 1.0, "problems": []}}
    }
    wrong = rescore(_bundle(tmp_path, "denied"))["verifiers"]["resolved"]
    assert (wrong["checks"], wrong["score"]) == ({"correct": False}, 0.0)


def test_it_runs_as_a_module_and_writes_its_result_beside_the_bundle(
    tmp_path: Path,
) -> None:
    bundle = _bundle(tmp_path, "refunded")
    subprocess.run(
        [sys.executable, "-m", "plural.execution.rescore", str(bundle)],
        check=True,
        capture_output=True,
    )
    written = json.loads((bundle / "rescored.json").read_text())
    assert written["verifiers"]["resolved"]["score"] == 1.0
