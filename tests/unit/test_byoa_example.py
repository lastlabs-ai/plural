"""The bring-your-own-agent example, end to end through the CLI.

`plural agent init --external` points an Agent at the running service, `plural
run` scores it on the Benchmark, and `plural job report` reports pass^k by Task
category.
"""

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
    shutil.rmtree(project / "agents/support-bot")
    project.joinpath(".port").write_text(str(port))
    try:
        yield project
    finally:
        server.should_exit = True


def test_the_served_agent_is_scored_and_reported(project: Path) -> None:
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("PLURAL_", "OPENAI_", "ANTHROPIC_"))
    }
    env.update(PLURAL_CONFIG_HOME=str(project.parent / "config"), SUPPORT_BOT_SIGNING_KEY=KEY)

    def plural(*args: str) -> str:
        done = subprocess.run(
            [str(CLI), *args], cwd=project, env=env, text=True, capture_output=True, check=False
        )
        assert done.returncode == 0, done.stdout + done.stderr
        return done.stdout

    url = f"http://127.0.0.1:{project.joinpath('.port').read_text()}/plural"
    plural("agent", "init", "support-bot", "--external", url)
    manifest = yaml.safe_load((project / "agents/support-bot/agent.yaml").read_text())
    assert manifest["external"]["signing_key"] == "SUPPORT_BOT_SIGNING_KEY"

    job = json.loads(
        plural("run", "-b", "triage", "-a", "support-bot", "--attempts", "2", "--yes", "--json")
    )
    assert job["status"] == "succeeded"
    scores = {(trial["task"], trial["score"]) for trial in job["trials"]}
    assert scores == {("duplicate-charge", 1.0), ("lost-parcel", 1.0), ("password-reset", 1.0)}

    report = json.loads(plural("job", "report", job["job_id"], "--json"))
    facts = {fact["fact_id"]: fact["display"] for fact in report["facts"]}
    (row,) = report["performance"]
    assert row["k"] == 2
    assert facts[row["pass_k"]] == "100% (3 of 3 Tasks)"
    assert {name: facts[fact] for name, fact in row["categories"].items()} == {
        "Billing": "100% (1 of 1 Task)",
        "Accounts and orders": "100% (2 of 2 Tasks)",
    }


def test_the_service_calls_models_through_the_gateway_it_is_given(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    from plural.external.protocol import EpisodeGateway

    seen: list[tuple[str, str, dict[str, object]]] = []

    class Gateway(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            seen.append((self.path, self.headers["Authorization"], body))
            reply = json.dumps({"choices": [{"message": {"content": "Billing."}}]}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(reply)))
            self.end_headers()
            self.wfile.write(reply)

        def log_message(self, *args: object) -> None:
            return None

    monkeypatch.setenv("PLURAL_SIGNING_KEY", KEY)
    monkeypatch.chdir(EXAMPLE / "service")
    spec = importlib.util.spec_from_file_location("byoa_gateway", EXAMPLE / "service/service.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    server = ThreadingHTTPServer(("127.0.0.1", 0), Gateway)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        gateway = EpisodeGateway(
            url=f"http://127.0.0.1:{server.server_address[1]}/v1", key="plural_trial-key"
        )
        assert gateway.env() == {
            "PLURAL_GATEWAY_URL": gateway.url,
            "PLURAL_GATEWAY_KEY": "plural_trial-key",
        }

        class Episode:
            task = type("Task", (), {"instructions": "I was charged twice."})()

        recorded, unrecorded = Episode(), Episode()
        recorded.gateway, unrecorded.gateway = gateway, None  # type: ignore[attr-defined]

        assert module.work(recorded, None) == "billing"
        assert module.work(unrecorded, None) == "billing"
    finally:
        server.shutdown()
    ((path, bearer, body),) = seen
    assert (path, bearer) == ("/v1/chat/completions", "Bearer plural_trial-key")
    assert body["model"] == module.MODEL
