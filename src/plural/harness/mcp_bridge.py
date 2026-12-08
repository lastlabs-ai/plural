"""Stdio MCP server that exposes Plural Environment actions as tools."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

# This module runs as a standalone stdio server. Keep in sync with
# plural.apps.host.STEP_PROTOCOL.
STEP_PROTOCOL = "plural-step-v1"
# Keep in sync with plural.harness.native_runner.MAX_UNKNOWN_NAME.
MAX_UNKNOWN_NAME = 128


def main() -> None:
    """Serve Environment actions over MCP stdio."""
    environment = _load_environment()
    tools = _tools(environment)
    reset = environment.get("reset_command") or []
    if isinstance(reset, list) and reset:
        _run_command(tuple(str(item) for item in reset), cwd=_workspace(environment))
    for raw in sys.stdin:
        line = raw.strip()
        if not line:
            continue
        message = json.loads(line)
        response = _handle(message, environment, tools)
        if response is not None:
            print(json.dumps(response, separators=(",", ":")), flush=True)


def _handle(
    message: dict[str, Any],
    environment: dict[str, Any],
    tools: list[dict[str, Any]],
) -> dict[str, Any] | None:
    method = message.get("method")
    ident = message.get("id")
    if method == "initialize":
        return _result(
            ident,
            {
                "protocolVersion": "2024-11-05",
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "environment", "version": "1"},
            },
        )
    if method == "notifications/initialized":
        return None
    if method == "tools/list":
        return _result(ident, {"tools": tools})
    if method == "tools/call":
        params = message.get("params") or {}
        name = str(params.get("name") or "")
        arguments = params.get("arguments") or {}
        if not isinstance(arguments, dict):
            return _error(ident, f"tool arguments must be an object for {name!r}")
        try:
            observation = _call_action(environment, name, arguments)
        except Exception as exc:  # noqa: BLE001 - surface tool failures to the vendor CLI
            return _result(
                ident,
                {
                    "content": [{"type": "text", "text": str(exc)}],
                    "isError": True,
                },
            )
        return _result(ident, {"content": _content(observation)})
    if ident is not None:
        return _error(ident, f"unknown MCP method {method!r}")
    return None


_IMAGE_TYPES = frozenset({"image/png", "image/jpeg", "image/gif", "image/webp"})


def _content(observation: Any) -> list[dict[str, Any]]:
    """MCP content for an observation: its fields as JSON, then each image or file.

    An image is an MCP image; any other file is an embedded resource.
    """
    raw = observation.get("parts") if isinstance(observation, dict) else None
    parts = [
        item
        for item in (raw if isinstance(raw, list) else [])
        if isinstance(item, dict) and isinstance(item.get("data"), str)
    ]
    visible = (
        {key: value for key, value in observation.items() if key != "parts"}
        if isinstance(observation, dict)
        else observation
    )
    content: list[dict[str, Any]] = [{"type": "text", "text": json.dumps(visible, sort_keys=True)}]
    for part in parts:
        media_type = str(part.get("media_type") or "application/octet-stream")
        if media_type in _IMAGE_TYPES:
            content.append({"type": "image", "data": part["data"], "mimeType": media_type})
        else:
            uri = f"file:///{part.get('name') or part.get('sha256') or 'file'}"
            content.append(
                {
                    "type": "resource",
                    "resource": {"uri": uri, "mimeType": media_type, "blob": part["data"]},
                }
            )
    return content


def _call_action(
    environment: dict[str, Any],
    name: str,
    arguments: dict[str, Any],
) -> Any:
    actions = {
        str(item.get("name")): item
        for item in environment.get("actions") or []
        if isinstance(item, dict)
    }
    action = actions.get(name)
    reset = environment.get("reset_command") or []
    if action is None and isinstance(reset, list) and reset and 0 < len(name) <= MAX_UNKNOWN_NAME:
        # The App host records the call as an unknown_action step, and answers it.
        action = {"command": [*reset[:-1], "unknown", name]}
    if action is None:
        raise ValueError(f"unknown Environment action {name!r}")
    command = action.get("command") or []
    if not isinstance(command, list) or not command:
        raise ValueError(f"Environment action {name!r} has no command")
    completed = _run_command(
        tuple(str(item) for item in command),
        cwd=_workspace(environment),
        stdin=json.dumps(arguments),
    )
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout).decode("utf-8", errors="replace")
        raise RuntimeError(detail.strip() or f"action {name!r} failed")
    text = completed.stdout.decode("utf-8", errors="replace").strip()
    if not text:
        return {"ok": True}
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        return {"output": text}
    if not isinstance(parsed, dict) or parsed.get("protocol") != STEP_PROTOCOL:
        return parsed
    # Show the Agent the observation and its own errors. Reward stays out of
    # context so it cannot be used to infer the expected outcome.
    observation = parsed.get("observation")
    visible = dict(observation) if isinstance(observation, dict) else {"observation": observation}
    info = parsed.get("info")
    error = info.get("error") if isinstance(info, dict) else None
    if error:
        visible["error"] = error
    return visible


def _tools(environment: dict[str, Any]) -> list[dict[str, Any]]:
    tools = []
    for item in environment.get("actions") or []:
        if not isinstance(item, dict) or not item.get("name"):
            continue
        schema = item.get("parameters") or {"type": "object", "additionalProperties": True}
        tools.append(
            {
                "name": item["name"],
                "description": item.get("description")
                or f"Call Environment action {item['name']}.",
                "inputSchema": schema,
            }
        )
    return tools


def _load_environment() -> dict[str, Any]:
    path = Path(os.environ.get("PLURAL_ENVIRONMENT_FILE", ".plural/environment.json"))
    if not path.is_file():
        return {"actions": [], "workspace": os.environ.get("PLURAL_ENVIRONMENT_WORKSPACE", ".")}
    payload = json.loads(path.read_text(encoding="utf-8"))
    return payload if isinstance(payload, dict) else {}


def _workspace(environment: dict[str, Any]) -> str:
    path = str(
        environment.get("workspace")
        or os.environ.get("PLURAL_ENVIRONMENT_WORKSPACE")
        or "/workspace/environment"
    )
    # The local Runtime keeps /workspace under its own folder.
    root = os.environ.get("PLURAL_SANDBOX_ROOT")
    if root and path.startswith("/") and not path.startswith(root.rstrip("/") + "/"):
        return os.path.join(root, path.removeprefix("/"))
    return path


def _local_command(command: tuple[str, ...]) -> list[str]:
    """Resolve ``python`` to this interpreter when the name is not on PATH."""
    resolved = [str(item) for item in command]
    if resolved and resolved[0] == "python" and shutil.which("python") is None:
        resolved[0] = sys.executable
    return resolved


def _run_command(
    command: tuple[str, ...],
    *,
    cwd: str,
    stdin: str | None = None,
) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        _local_command(command),
        cwd=cwd,
        input=None if stdin is None else stdin.encode(),
        capture_output=True,
        check=False,
    )


def _result(ident: Any, result: dict[str, Any]) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": ident, "result": result}


def _error(ident: Any, message: str) -> dict[str, Any]:
    return {
        "jsonrpc": "2.0",
        "id": ident,
        "error": {"code": -32601, "message": message},
    }


if __name__ == "__main__":
    main()
