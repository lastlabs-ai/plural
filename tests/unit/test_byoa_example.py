"""The bring-your-own-agent example: its service answers a Benchmark run by the CLI."""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import socket
import subprocess
import threading
import time
from collections.abc import Iterator
from pathlib import Path

import pytest
import uvicorn
import yaml

from plural.external import new_signing_key

ROOT = Path(__file__).resolve().parents[2]
EXAMPLE = ROOT / "examples" / "bring-your-own-agent"
CLI = ROOT / ".venv" / "bin" / "plural"
KEY = new_signing_key()


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    project = tmp_path / "bring-your-own-agent"
    shutil.copytree(EXAMPLE, project, ignore=shutil.ignore_patterns(".plural", "__pycache__"))
    monkeypatch.chdir(project / "service")
    monkeypatch.setenv("PLURAL_SIGNING_KEY", KEY)
    spec = importlib.util.spec_from_file_location("byoa_service", project / "service/service.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(module.app, port=port, log_level="warning"))
    threading.Thread(target=server.run, daemon=True).start()
    while not server.started:
        time.sleep(0.05)
    agent = project / "agents/support-bot/agent.yaml"
    manifest = yaml.safe_load(agent.read_text())
    manifest["external"]["url"] = f"http://127.0.0.1:{port}/plural"
    agent.write_text(yaml.safe_dump(manifest, sort_keys=False))
    try:
        yield project
    finally:
        server.should_exit = True


def test_the_served_agent_is_scored_against_answer_keys_it_never_sees(project: Path) -> None:
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("PLURAL_", "OPENAI_", "ANTHROPIC_"))
    }
    env.update(PLURAL_CONFIG_HOME=str(project.parent / "config"), SUPPORT_BOT_SIGNING_KEY=KEY)
    run = subprocess.run(
        [str(CLI), "run", "-b", "triage", "-a", "support-bot", "--yes", "--json"],
        cwd=project,
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )
    assert run.returncode == 0, run.stdout + run.stderr
    job = json.loads(run.stdout)
    assert job["status"] == "succeeded"
    scores = {trial["task"]: trial["score"] for trial in job["trials"]}
    assert scores == {"duplicate-charge": 1.0, "lost-parcel": 1.0, "password-reset": 1.0}
