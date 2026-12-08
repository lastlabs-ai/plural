from __future__ import annotations

import asyncio
import email.message
import gzip
import io
import json
import tarfile
import urllib.error
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from pydantic import ValidationError

from plural.common import FileDeclaration, HarnessProtocol
from plural.harness import native_runner, vendor_adapter
from plural.harness.protocol import HarnessRunRequest
from plural.harness.retrieval import (
    archive_bytes,
    build_archive,
    package_from_archive,
    retrieve_archive,
    validate_archive,
)
from plural.harness.runner import HarnessRunner
from plural.sandbox import LocalProvider, NetworkMode, SandboxRequirements


def _request() -> HarnessRunRequest:
    return HarnessRunRequest(
        request_id="test",
        task={"task_id": "one", "input": "hello", "metadata": {}},
        agent={"name": "agent", "model": "test/model", "routing": {}},
        environment={
            "name": "test",
            "instructions": "Solve the task.",
            "context": {"public": True},
            "actions": [],
            "limits": {"max_turns": 2, "max_seconds": 10},
            "guardrails": [],
            "workspace": "/workspace",
        },
    )


def test_raw_acp_manifest_is_rejected() -> None:
    try:
        HarnessProtocol(name="acp", protocol="acp", command=("agent",))
    except ValidationError as exc:
        assert "protocol_adapter='acp-client-v1'" in str(exc)
    else:
        raise AssertionError("raw ACP support was advertised")


async def test_acp_adapter_runs_json_rpc_lifecycle(tmp_path: Path) -> None:
    source = tmp_path / "source"
    source.mkdir()
    agent = source / "agent.py"
    agent.write_text(
        """
import json, sys
for line in sys.stdin:
    message = json.loads(line)
    method = message.get("method")
    if method == "initialize":
        result = {"protocolVersion": 1}
    elif method == "session/new":
        result = {"sessionId": "session-1"}
    elif method == "session/prompt":
        update = {"jsonrpc":"2.0","method":"session/update",
                  "params":{"update":{"type":"text","text":"finished"}}}
        print(json.dumps(update), flush=True)
        result = {"stopReason": "end_turn"}
    else:
        continue
    print(json.dumps({"jsonrpc":"2.0","id":message["id"],"result":result}), flush=True)
""".lstrip(),
        encoding="utf-8",
    )
    manifest = HarnessProtocol(
        name="acp",
        protocol="acp",
        protocol_adapter="acp-client-v1",
        command=("python", "agent.py"),
        outputs=(FileDeclaration(path="result.json"),),
        artifacts=(FileDeclaration(path="trajectory.jsonl"),),
    )
    provider = LocalProvider(base_dir=tmp_path / "sandboxes")
    (tmp_path / "sandboxes").mkdir()
    handle = await provider.create(SandboxRequirements(network=NetworkMode.FULL))
    try:
        await provider.upload_bundle(handle, source, root="/workspace")
        execution = await HarnessRunner(provider).run(handle, manifest, _request())
        files = await provider.download_files(handle, ("result.json",))
        result = json.loads(files[0].data)
        assert execution.status == "succeeded"
        assert result["response"] == "finished"
        assert result["session_id"] == "session-1"
    finally:
        await provider.destroy(handle)


def test_archive_is_deterministic_verified_and_cached(tmp_path: Path) -> None:
    package = tmp_path / "package"
    package.mkdir()
    (package / "harness.yaml").write_text(
        """
definition:
  schema_version: "2"
  name: archived
  revision: "0.1.0"
  implementation: runnable
  command: [python, harness.py]
source:
  kind: local
  uri: .
  trusted: true
""".lstrip(),
        encoding="utf-8",
    )
    (package / "harness.py").write_text("print('ok')\n", encoding="utf-8")
    first = tmp_path / "first.tar.gz"
    second = tmp_path / "second.tar.gz"
    digest = build_archive(package, first)
    assert build_archive(package, second) == digest
    assert first.read_bytes() == second.read_bytes()

    cache = tmp_path / "cache"
    loaded = package_from_archive(str(first), digest, cache_root=cache)
    assert loaded.definition.name == "archived"
    assert loaded.source.kind == "archive"
    cached = cache / digest[7:] / "package"
    assert retrieve_archive(str(first), digest, cache_root=cache) == cached

    (cached / "harness.py").write_text("tampered\n", encoding="utf-8")
    assert retrieve_archive(str(first), digest, cache_root=cache) == cached
    assert (cached / "harness.py").read_text(encoding="utf-8") == "print('ok')\n"

    (cache / digest[7:] / "archive.tar.gz").write_bytes(b"corrupt")
    assert retrieve_archive(str(first), digest, cache_root=cache) == cached
    assert (cached / "harness.py").read_text(encoding="utf-8") == "print('ok')\n"


def test_archive_rejects_traversal(tmp_path: Path) -> None:
    payload = io.BytesIO()
    with tarfile.open(fileobj=payload, mode="w:gz") as archive:
        info = tarfile.TarInfo("../escape")
        info.size = 1
        archive.addfile(info, io.BytesIO(b"x"))
    archive_path = tmp_path / "bad.tar.gz"
    archive_path.write_bytes(payload.getvalue())
    import hashlib

    digest = f"sha256:{hashlib.sha256(payload.getvalue()).hexdigest()}"
    try:
        retrieve_archive(str(archive_path), digest, cache_root=tmp_path / "cache")
    except ValueError as exc:
        assert "unsafe archive path" in str(exc)
    else:
        raise AssertionError("archive traversal was extracted")


def _tar(*members: tuple[str, bytes], link: str | None = None) -> bytes:
    """A gzipped tarball, the same bytes every time, so that every xdist worker
    collects the tests it parametrizes under the same ids."""
    payload = io.BytesIO()
    with tarfile.open(fileobj=payload, mode="w") as archive:
        for name, data in members:
            info = tarfile.TarInfo(name)
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
        if link:
            info = tarfile.TarInfo(link)
            info.type = tarfile.SYMTYPE
            info.linkname = "/etc/passwd"
            archive.addfile(info)
    return gzip.compress(payload.getvalue(), mtime=0)


def test_validate_archive_lists_files_without_extracting(tmp_path: Path) -> None:
    (tmp_path / "pkg" / "resources").mkdir(parents=True)
    (tmp_path / "pkg" / "environment.yaml").write_text("name: x\n", encoding="utf-8")
    (tmp_path / "pkg" / "resources" / "policy.md").write_text("p\n", encoding="utf-8")
    assert validate_archive(archive_bytes(tmp_path / "pkg")) == (
        "environment.yaml",
        "resources/policy.md",
    )


@pytest.mark.parametrize(
    ("payload", "message"),
    [
        (_tar(("../escape", b"x")), "unsafe archive path"),
        (_tar(("/abs", b"x")), "unsafe archive path"),
        (_tar(("ok.txt", b"x"), link="link"), "unsupported archive member"),
        (_tar(("a.txt", b"x"), ("a.txt", b"y")), "duplicate archive member"),
        (_tar(("config/.env", b"KEY=1")), "likely credential"),
        (_tar(("keys/server.pem", b"-----")), "likely credential"),
        (b"not a tarball", "invalid package archive"),
    ],
)
def test_validate_archive_rejects_unsafe_packages(payload: bytes, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        validate_archive(payload)


def test_validate_archive_allows_env_example() -> None:
    assert validate_archive(_tar((".env.example", b"KEY="))) == (".env.example",)


def test_trajectory_path_must_be_declared_as_artifact() -> None:
    with pytest.raises(ValidationError, match="trajectory_path must be declared"):
        HarnessProtocol(
            name="bad-trajectory",
            command=("python", "harness.py"),
            trajectory_path="trajectory.jsonl",
        )


def test_native_actions_executes_only_declared_actions(
    tmp_path: Path,
    monkeypatch: object,
) -> None:
    tool = tmp_path / "tool.py"
    tool.write_text(
        "import json,sys; print(json.dumps({'seen': json.load(sys.stdin)['value']}))\n",
        encoding="utf-8",
    )
    responses = iter(
        (
            {
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": None,
                            "tool_calls": [
                                {
                                    "id": "call-1",
                                    "function": {
                                        "name": "inspect",
                                        "arguments": '{"value": 7}',
                                    },
                                }
                            ],
                        }
                    }
                ],
                "usage": {"cost_usd": 0.01},
            },
            {
                "choices": [{"message": {"role": "assistant", "content": "complete"}}],
                "usage": {"cost_usd": 0.01},
            },
        )
    )
    monkeypatch.setattr(native_runner, "_model_call", lambda **_kwargs: (next(responses), 0.0))
    request = _request().model_dump(mode="json")
    request["environment"]["actions"] = [
        {
            "name": "inspect",
            "description": "Inspect a value",
            "command": ["python", "tool.py"],
            "parameters": {"type": "object"},
            "timeout_seconds": 2,
        }
    ]
    request["environment"]["workspace"] = str(tmp_path)
    request["environment"]["limits"]["max_cost_usd"] = 1

    result, episode, _trace_id = native_runner._run("native.actions.v1", request)

    assert result["response"] == "complete"
    assert result["turns"] == 2
    assert result["cost_usd"] == 0.02
    assert result["stop_reason"] == "agent_response"
    tool = next(item for item in episode.messages if item.get("role") == "tool")
    # A command that does not speak the step protocol still reaches the Agent.
    assert '"seen": 7' in tool["content"]


def test_native_runner_calls_the_gateway_with_the_catalog_model(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("PLURAL_GATEWAY_URL", "https://gateway.example/v1")
    expected = "catalog/model"
    seen: list[str] = []

    def model_call(**kwargs: object) -> tuple[dict[str, object], float]:
        seen.append(str(kwargs["model"]))
        return {"choices": [{"message": {"role": "assistant", "content": "complete"}}]}, 0.0

    monkeypatch.setattr(native_runner, "_model_call", model_call)
    request = _request().model_copy(
        update={
            "agent": {"name": "agent", "model": "catalog/model", "routing": {}},
            "environment": {
                **_request().environment,
                "workspace": str(tmp_path),
            },
            "model_resolution": {
                "catalog_model_id": "catalog/model",
                "provider": "direct",
                "region": "us",
                "upstream_id": "upstream-model",
            },
        }
    )

    result, _episode, _trace_id = native_runner._run(
        "native.chat.v1",
        request.model_dump(mode="json"),
    )

    assert seen == [expected]
    assert result["model"] == expected
    assert result["catalog_model"] == "catalog/model"


def test_vendor_adapter_invokes_installed_cli_and_translates(
    tmp_path: Path,
    monkeypatch: object,
    capsys: object,
) -> None:
    request = _request().model_dump_json() + "\n"
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PLURAL_ALLOW_NO_AUTH", "1")
    monkeypatch.setenv("PLURAL_GATEWAY_URL", "http://127.0.0.1:9")
    monkeypatch.setattr(vendor_adapter.sys, "argv", ["vendor_adapter.py", "claude-code"])
    monkeypatch.setattr(vendor_adapter.sys, "stdin", io.StringIO(request))
    monkeypatch.setattr(vendor_adapter.shutil, "which", lambda _name: "/usr/bin/claude")
    monkeypatch.setattr(
        vendor_adapter.subprocess,
        "run",
        lambda *_args, **_kwargs: SimpleNamespace(
            returncode=0,
            stdout='{"result":"vendor answer"}',
            stderr="",
        ),
    )

    vendor_adapter.main()

    assert json.loads((tmp_path / "result.json").read_text())["response"] == "vendor answer"
    event = json.loads(capsys.readouterr().out)
    assert event["status"] == "succeeded"


def test_a_model_call_cut_off_by_the_deadline_ends_the_episode_at_max_seconds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PLURAL_GATEWAY_URL", "https://gateway.example/v1")
    monkeypatch.setenv(native_runner.STOP_VARIABLE, "5")
    clock = [1000.0]
    monkeypatch.setattr(native_runner.time, "monotonic", lambda: clock[0])
    budgets: list[float] = []

    def model_call(**kwargs: Any) -> tuple[dict[str, object], float]:
        budgets.append(float(kwargs["timeout"]))
        clock[0] += 6
        raise TimeoutError("timed out")

    monkeypatch.setattr(native_runner, "_model_call", model_call)
    request = _request().model_copy(
        update={"environment": {**_request().environment, "workspace": str(tmp_path)}}
    )

    result, _episode, _trace_id = native_runner._run(
        "native.chat.v1", request.model_dump(mode="json")
    )

    assert budgets == [5.0]
    assert result["stop_reason"] == "max_seconds"


def test_every_harness_is_told_when_it_will_be_killed() -> None:
    from plural.execution.engine import STOP_GRACE_SECONDS, _harness_timeout, _stop_env

    native = HarnessProtocol(
        name="h", revision="1.0.0", command=("python", "native_runner.py", "native.chat.v1")
    )
    vendor = HarnessProtocol(name="v", revision="1.0.0", command=("codex", "exec"))

    def task(max_seconds: float, timeout: float) -> Any:
        return SimpleNamespace(
            environment=SimpleNamespace(
                limits=SimpleNamespace(max_seconds=max_seconds),
                runtime=SimpleNamespace(timeout_seconds=timeout),
            )
        )

    short = task(120, 300)
    assert _harness_timeout(short, native, {}) == 120 + STOP_GRACE_SECONDS
    assert _stop_env(short, native, {})[native_runner.STOP_VARIABLE] == "120"
    assert _harness_timeout(short, vendor, {}) == 120
    assert _stop_env(short, vendor, {})[native_runner.STOP_VARIABLE] == "120"

    # The Runtime's timeout_seconds governs other commands, never the episode.
    long = task(1800, 300)
    assert _harness_timeout(long, native, {}) == 1800 + STOP_GRACE_SECONDS
    assert _harness_timeout(long, vendor, {}) == 1800
    assert _stop_env(long, native, {})[native_runner.STOP_VARIABLE] == "1800"
    assert _stop_env(long, vendor, {})[native_runner.STOP_VARIABLE] == "1800"


def _gateway(monkeypatch: pytest.MonkeyPatch, responses: list[object]) -> list[float]:
    monkeypatch.setenv("PLURAL_GATEWAY_URL", "https://gateway.example/v1")
    monkeypatch.setenv("PLURAL_ALLOW_NO_AUTH", "1")
    sleeps: list[float] = []
    monkeypatch.setattr(native_runner.time, "sleep", sleeps.append)

    def urlopen(request: object, timeout: float) -> object:
        outcome = responses.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    monkeypatch.setattr(native_runner.urllib.request, "urlopen", urlopen)
    return sleeps


def _http_error(code: int, retry_after: str | None = None) -> urllib.error.HTTPError:
    headers = email.message.Message()
    if retry_after is not None:
        headers["Retry-After"] = retry_after
    return urllib.error.HTTPError(
        "https://gateway.example/v1", code, "error", headers, io.BytesIO(b"{}")
    )


class _Response(io.BytesIO):
    def __enter__(self) -> _Response:
        return self

    def __exit__(self, *_: object) -> None:
        return None


def _call() -> tuple[dict[str, Any], float]:
    return native_runner._model_call(model="m", routing={}, messages=[], tools=[], timeout=30.0)


def test_the_native_runner_retries_a_busy_gateway_without_spending_the_clock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sleeps = _gateway(
        monkeypatch,
        [
            _http_error(429, retry_after="9"),
            urllib.error.URLError(ConnectionRefusedError()),
            _http_error(503),
            _Response(b'{"choices": []}'),
        ],
    )

    payload, paused = _call()

    assert payload == {"choices": []}
    assert sleeps == [9.0, 5.0, 15.0]
    assert paused == 29.0


@pytest.mark.parametrize(
    ("failure", "code"),
    [
        (_http_error(429), "rate_limited"),
        (_http_error(502), "provider_unavailable"),
        (urllib.error.URLError(ConnectionRefusedError()), "provider_unavailable"),
    ],
)
def test_a_gateway_that_stays_down_is_reported_as_the_providers_failure(
    monkeypatch: pytest.MonkeyPatch, failure: BaseException, code: str
) -> None:
    _gateway(monkeypatch, [failure] * 4)

    with pytest.raises(native_runner.GatewayError) as raised:
        _call()

    assert raised.value.code == code


def test_a_rejected_key_fails_at_once_as_a_setup_error(monkeypatch: pytest.MonkeyPatch) -> None:
    sleeps = _gateway(monkeypatch, [_http_error(401)])

    with pytest.raises(native_runner.GatewayError) as raised:
        _call()

    assert raised.value.code == "authentication"
    assert sleeps == []


def test_only_the_built_in_runner_may_blame_the_gateway() -> None:
    from plural.common import ErrorCode
    from plural.execution.engine import _classify
    from plural.harness.protocol import HarnessEvent
    from plural.harness.runner import HarnessExecutionError, failure_code

    native = HarnessProtocol(
        name="h", revision="1.0.0", command=("python", "native_runner.py", "native.chat.v1")
    )
    vendor = HarnessProtocol(name="v", revision="1.0.0", command=("codex", "exec"))
    busy = HarnessEvent(type="error", message="busy", kind="rate_limited")

    assert failure_code(native, busy) == "rate_limited"
    assert failure_code(vendor, busy) is None
    assert failure_code(native, busy.model_copy(update={"kind": "cancelled"})) is None
    assert _classify(HarnessExecutionError("busy", code="rate_limited")) is ErrorCode.RATE_LIMITED
    assert _classify(HarnessExecutionError("crashed")) is ErrorCode.PROTOCOL_FAILED


def test_a_gateway_failure_survives_the_runner_exiting_nonzero() -> None:
    from plural.harness.runner import _exit_failure_code

    native = HarnessProtocol(
        name="h", revision="1.0.0", command=("python", "native_runner.py", "native.chat.v1")
    )
    vendor = HarnessProtocol(name="v", revision="1.0.0", command=("codex", "exec"))
    error = {"protocol": "plural-harness-v1", "type": "error", "message": "down"}
    stdout = (json.dumps({**error, "kind": "provider_unavailable"}) + "\n").encode()

    assert _exit_failure_code(native, stdout) == "provider_unavailable"
    assert _exit_failure_code(vendor, stdout) is None
    assert _exit_failure_code(native, (json.dumps(error) + "\n").encode()) is None
    assert _exit_failure_code(native, b"not json\n") is None


def _converter_error(code: int) -> urllib.error.HTTPError:
    body = {
        "error": {
            "type": "converter_error" if code >= 500 else "invalid_request",
            "message": "file 'q.docx': the converter failed (it stopped with signal 6).",
        }
    }
    return urllib.error.HTTPError(
        "https://gateway.example/v1",
        code,
        "error",
        email.message.Message(),
        io.BytesIO(json.dumps(body).encode()),
    )


def _trial_outcome(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    failure: urllib.error.HTTPError,
) -> str:
    """Run the built-in runner against a gateway that fails, and classify the attempt."""
    from plural.benchmarks.results import AttemptEvidence, classify_attempt
    from plural.execution.engine import _classify
    from plural.harness.runner import HarnessExecutionError, _exit_failure_code

    _gateway(monkeypatch, [failure] * 4)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(native_runner.sys, "argv", ["native_runner.py", "native.chat.v1"])
    monkeypatch.setattr(native_runner.sys, "stdin", io.StringIO("{}\n"))
    monkeypatch.setattr(native_runner, "_run", lambda *_args: _call())

    with pytest.raises(SystemExit):
        native_runner.main()

    native = HarnessProtocol(
        name="h", revision="1.0.0", command=("python", "native_runner.py", "native.chat.v1")
    )
    code = _exit_failure_code(native, capsys.readouterr().out.encode())
    error_code = _classify(HarnessExecutionError("runner exited 1", code=code))
    attempt = AttemptEvidence(task="t", status="failed", error_code=error_code.value)
    return classify_attempt(attempt)


def test_a_crashed_conversion_in_a_trial_is_an_infrastructure_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    outcome = _trial_outcome(monkeypatch, tmp_path, capsys, _converter_error(500))

    assert outcome == "infrastructure_error"


def test_a_refused_file_the_agent_sent_is_the_agents_failure(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    outcome = _trial_outcome(monkeypatch, tmp_path, capsys, _converter_error(413))

    assert outcome == "agent_failure"


def test_a_refused_task_file_is_the_tasks_error_and_the_agent_never_runs() -> None:
    from types import SimpleNamespace

    from plural.benchmarks.results import AttemptEvidence, classify_attempt
    from plural.common import ErrorCode
    from plural.environments import Resource
    from plural.environments.definition import EnvironmentDefinition
    from plural.execution.engine import TrialRunner
    from plural.execution.engine.errors import ExecutionFailure

    staged: list[str] = []

    class Provider:
        async def upload_files(self, handle: object, files: object, *, root: str) -> None:
            staged.append(root)

    def task(*files: Resource) -> SimpleNamespace:
        return SimpleNamespace(
            environment=EnvironmentDefinition(name="desk"),
            resources=files,
            state=None,
            task_id="scan",
        )

    def stage(files: tuple[Resource, ...]) -> None:
        runner = SimpleNamespace(task=task(*files), resource_resolvers={})
        asyncio.run(TrialRunner._stage_environment(runner, Provider(), None))

    readable = Resource(
        kind="file", name="notes.md", path="notes.md", delivery="inline", content="# Notes"
    )
    data = Resource(
        kind="file", name="till.sqlite", path="till.sqlite", delivery="inline", content="SQLite"
    )
    stage((readable, data))
    assert staged == ["/workspace/resources"]

    staged.clear()
    # Its converted text is over the gateway's cap, so no model can be shown it.
    refused = Resource(
        kind="file", name="log.txt", path="log.txt", delivery="inline", content="a" * 1_000_000
    )
    with pytest.raises(ExecutionFailure) as failure:
        stage((readable, refused))
    assert failure.value.code is ErrorCode.TASK_ERROR
    assert "log.txt" in str(failure.value) and "Task's error" in str(failure.value)
    assert staged == []

    attempt = AttemptEvidence(task="scan", status="failed", error_code="task_error")
    assert classify_attempt(attempt) != "agent_failure"
