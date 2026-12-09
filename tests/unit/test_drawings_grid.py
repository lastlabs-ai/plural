"""examples/drawings: two models by two Harnesses, played back from a recorded run."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]
EXAMPLE = ROOT / "examples" / "drawings"
REPLAY = json.loads((ROOT / "tests/fixtures/drawings/replay.json").read_text("utf-8"))["cells"]
CLI = Path(sys.executable).with_name("plural")
MODELS = ("openai/gpt-5.6-luna", "anthropic/claude-haiku-4-5")
REQUESTS: list[tuple[str, dict[str, Any]]] = []


class _Replay(BaseHTTPRequestHandler):
    """Plays each cell's recorded turns, chosen by model and by the tools offered."""

    def do_POST(self) -> None:  # noqa: N802 - http.server's name
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        tools = {tool["function"]["name"] for tool in body.get("tools") or []}
        cell = f"{body['model']} {'viewer' if 'pdf_viewer_open' in tools else 'pages'}"
        REQUESTS.append((cell, body))
        turns = REPLAY[cell]
        turn = turns[min(sum(m["role"] == "assistant" for m in body["messages"]), len(turns) - 1)]
        message: dict[str, Any] = {"role": "assistant", "content": turn.get("content", "")}
        if "tool" in turn:
            message["tool_calls"] = [
                {
                    "id": f"call_{len(REQUESTS)}",
                    "type": "function",
                    "function": {"name": turn["tool"], "arguments": json.dumps(turn["arguments"])},
                }
            ]
        self._send(
            {
                "choices": [{"message": message}],
                "usage": {"prompt_tokens": 1200, "completion_tokens": 40, "cost_usd": 0.0003},
            }
        )

    def do_GET(self) -> None:  # noqa: N802 - http.server's name
        self._send({"valid": True})

    def _send(self, payload: dict[str, Any]) -> None:
        data = json.dumps(payload).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *_args: object) -> None:
        return


@pytest.fixture
def replay() -> Iterator[str]:
    REQUESTS.clear()
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Replay)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}/v1"
    finally:
        server.shutdown()


def _plural(project: Path, env: dict[str, str], *args: str) -> dict[str, Any]:
    run = subprocess.run(
        [str(CLI), *args, "--json"],
        cwd=project,
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )
    assert run.returncode == 0, run.stdout + run.stderr
    return dict(json.loads(run.stdout))


def _images(message: dict[str, Any]) -> list[str]:
    content = message.get("content")
    if not isinstance(content, list):
        return []
    return [part["image_url"]["url"] for part in content if part.get("type") == "image_url"]


def test_the_drawings_grid_runs_and_its_report_pairs_every_row_and_column(
    tmp_path: Path, replay: str
) -> None:
    project = tmp_path / "drawings"
    shutil.copytree(EXAMPLE, project, ignore=shutil.ignore_patterns(".plural", "__pycache__"))
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("PLURAL_", "OPENAI_", "ANTHROPIC_", "DAYTONA_"))
    }
    env.update(
        PLURAL_CONFIG_HOME=str(tmp_path / "config"),
        PLURAL_GATEWAY_URL=replay,
        PLURAL_API_KEY="pk_test_replay",
    )
    grid = [
        *(arg for model in MODELS for arg in ("--model", model)),
        *("--harness", "pages", "--harness", "viewer"),
    ]
    ran = _plural(project, env, "run", "-b", "drawings", *grid, "--yes")
    trials = {trial["agent"]: trial for trial in ran["trials"]}
    assert set(trials) == {
        "gpt-5.6-luna-pages",
        "gpt-5.6-luna-viewer",
        "claude-haiku-4-5-pages",
        "claude-haiku-4-5-viewer",
    }
    right = {name: trial["metrics"]["doors_right"] for name, trial in trials.items()}
    assert right == pytest.approx(
        {
            "gpt-5.6-luna-pages": 3 / 6,
            "gpt-5.6-luna-viewer": 1.0,
            "claude-haiku-4-5-pages": 1 / 6,
            "claude-haiku-4-5-viewer": 5 / 6,
        }
    )
    assert trials["gpt-5.6-luna-viewer"]["passed"] is True

    # Raw pages: the sheet is a page image in the first message, and there is no viewer.
    first = {cell: body for cell, body in reversed(REQUESTS)}
    for model in MODELS:
        opening = first[f"{model} pages"]["messages"][1]
        assert [url[:22] for url in _images(opening)] == ["data:image/png;base64,"]
    # The viewer: its screenshot reaches the model as an image after the tool result.
    for model in MODELS:
        last = [body for cell, body in REQUESTS if cell == f"{model} viewer"][-1]
        roles = [message["role"] for message in last["messages"]]
        shown = [i for i, message in enumerate(last["messages"]) if _images(message)]
        assert shown and roles[shown[0] - 1] == "tool"

    # The trace keeps the screenshot by hash, its bytes beside it, the same for both models.
    shots = []
    for name in ("gpt-5.6-luna-viewer", "claude-haiku-4-5-viewer"):
        artifacts = next(
            project.glob(f".plural/jobs/*/trials/{trials[name]['trial_id']}/executions/0/artifacts")
        )
        steps = [json.loads(line) for line in (artifacts / "steps.jsonl").read_text().splitlines()]
        (shot,) = [step for step in steps if step["action"] == "pdf_viewer_screenshot"]
        (part,) = shot["observation"]["parts"]
        assert "data" not in part and part["media_type"] == "image/png"
        assert (artifacts / "blobs" / part["sha256"]).is_file()
        shots.append(part["sha256"])
    assert shots[0] == shots[1]

    report = _plural(project, env, "job", "report", ran["job_id"])
    facts = {fact["fact_id"]: fact for fact in report["facts"]}
    section = report["grid"]
    assert (section["models"], section["harnesses"]) == (list(MODELS), ["pages", "viewer"])
    cells = {(cell["model"], cell["harness"]): cell for cell in section["cells"]}
    assert len(cells) == 4
    viewer = cells[(MODELS[0], "viewer")]
    assert facts[viewer["turns"]]["value"] == 5
    assert facts[viewer["cost"]]["value"] > 0
    # One Task can't settle a comparison, so every verdict says so.
    pairs = [(item["within"], item["candidate"], item["baseline"]) for item in section["rows"]]
    assert pairs == [(model, "viewer", "pages") for model in MODELS]
    pairs = [(item["within"], item["candidate"], item["baseline"]) for item in section["columns"]]
    assert pairs == [(harness, MODELS[1], MODELS[0]) for harness in ("pages", "viewer")]
    assert {item["verdict"] for item in section["rows"] + section["columns"]} == {"not_enough_data"}
    markdown = (project / ".plural/jobs" / ran["job_id"] / "report.md").read_text()
    assert "## The grid" in markdown and "| Model | pages | viewer |" in markdown
