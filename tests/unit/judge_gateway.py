"""A stand-in Plural gateway for judge Verifiers, so tests that run a judge stay offline."""

from __future__ import annotations

import json
import re
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

_RANGE = re.compile(r"from (-?[\d.]+) to (-?[\d.]+)")


def judged(prompt: dict[str, Any]) -> dict[str, Any]:
    """The top answer to every question a judge asks: pass, or a scale's highest level.

    Returns:
        The judge's output.
    """
    checks: dict[str, Any] = {}
    for question in prompt["questions"]:
        found = _RANGE.search(str(question["answer"]))
        checks[question["name"]] = float(found.group(2)) if found else True
    return {"checks": checks, "evidence": ["graded by the test gateway"], "feedback": ""}


class _Gateway(BaseHTTPRequestHandler):
    def do_POST(self) -> None:  # noqa: N802 - http.server's name
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if not self.path.endswith("/chat/completions"):
            self._send({"valid": True})
            return
        answer = judged(json.loads(body["messages"][0]["content"]))
        self._send({"choices": [{"message": {"role": "assistant", "content": json.dumps(answer)}}]})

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


@contextmanager
def judge_gateway() -> Iterator[dict[str, str]]:
    """Serve the stand-in gateway.

    Yields:
        The environment a Job needs to reach it.
    """
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Gateway)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield {
            "PLURAL_GATEWAY_URL": f"http://127.0.0.1:{server.server_address[1]}/v1",
            "PLURAL_API_KEY": "pk_test_judge",
        }
    finally:
        server.shutdown()
