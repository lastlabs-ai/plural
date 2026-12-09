from __future__ import annotations

import json
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any

import pytest
from fakes import FakeProvider

from plural.agents import AgentBinding, AgentDefinition
from plural.apps.definition import AppAction, AppDefinition, SecretReference
from plural.atif import episode_records, episode_to_atif, validate_atif
from plural.common import (
    ErrorCode,
    ExecutionTarget,
    FileDeclaration,
    HarnessBinding,
    HarnessPackage,
    HarnessProtocol,
    PackageSource,
)
from plural.credentials import CredentialValue, fingerprint
from plural.environments.definition import EnvironmentDefinition, EnvironmentRuntime
from plural.execution import JobRunner, JobStore
from plural.execution.engine import (
    _JUDGE_SCRIPT,
    ExecutionFailure,
    _bounded_artifact_evidence,
)
from plural.jobs import BenchmarkJobSource, JobMode, JobSpec, RetryPolicy, TaskJobSource
from plural.sandbox import (
    DownloadedFile,
    ExecRequest,
    ExecResult,
    NetworkMode,
    SandboxHandle,
)
from plural.tasks import BenchmarkDefinition, TaskDefinition
from plural.transcript import episode_to_messages
from plural.verifiers import (
    Check,
    CodeVerifier,
    Episode,
    HumanVerifier,
    JudgeVerifier,
    VerifierOutput,
    VerifierRuntime,
    resolve_checks,
)


class JudgeProvider(FakeProvider):
    """No-network provider that emulates a JudgeVerifier model response."""

    def __init__(self) -> None:
        super().__init__("docker")
        self.judge_input: dict[str, Any] | None = None

    async def exec(self, handle: SandboxHandle, request: ExecRequest) -> ExecResult:
        files = self.files[handle.sandbox_id]
        if request.stdin is not None or ".plural/verifier-input.json" not in files:
            return await super().exec(handle, request)
        payload = json.loads(files[".plural/verifier-input.json"])
        verifier = payload["judge"]
        self.judge_input = payload["judge_input"]
        assert verifier["checks"] == [
            {
                "name": "quality",
                "description": "The answer is correct and concise.",
                "scale": [0.0, 1.0],
            }
        ]
        assert self.judge_input["observation"] == {"text": "board"}
        assert self.judge_input["state"] == {"step": 1}
        assert "expected" not in self.judge_input
        assert payload["episode"]["apps"]["game"]["final"] == {"step": 1}
        shown = {item["name"]: item for item in self.judge_input["artifacts"]}
        assert json.loads(shown["result.json"]["content"]) == {"answer": 42}
        assert self.judge_input["final"]["name"] == "result.json"
        self.files[handle.sandbox_id]["judge-result.json"] = json.dumps(
            {
                "checks": {"quality": 0.8},
                "evidence": ["result.json answer=42", "observation.text=done"],
                "feedback": "Correct and concise.",
            }
        ).encode()
        return ExecResult(
            exit_code=0,
            stdout=b"judge used judge-secret",
            duration_seconds=0.001,
        )


GAME_APP = AppDefinition(
    name="game",
    kind="python",
    python="game.py:Game",
    actions=(AppAction(name="move", description="Make a move."),),
)


def exact_verifier(provider: str) -> CodeVerifier:
    return CodeVerifier(
        name=f"exact-{provider}",
        run=("python", "verify.py"),
        checks=(Check(name="correct", pass_fail=True),),
        runtime=VerifierRuntime(provider=provider),
    )


def test_judge_artifact_evidence_is_requested_readable_and_bounded() -> None:
    evidence = _bounded_artifact_evidence(
        (
            DownloadedFile(path="requested.txt", data=b"x" * 40_000),
            DownloadedFile(path="unrequested.txt", data=b"do not disclose"),
            DownloadedFile(path="binary.bin", data=b"\xff\xfe"),
        ),
        ("requested.txt", "binary.bin", "missing.txt"),
    )

    assert [item["name"] for item in evidence] == [
        "requested.txt",
        "binary.bin",
        "missing.txt",
    ]
    assert len(evidence[0]["content"]) == 32_000
    assert evidence[0]["truncated"] is True
    assert evidence[1]["readable"] is False
    assert evidence[2] == {"name": "missing.txt", "available": False}


def make_task(name: str, provider: str) -> TaskDefinition:
    target = ExecutionTarget.REMOTE if provider == "remote" else ExecutionTarget.DOCKER
    environment = EnvironmentDefinition(
        name=f"env-{name}",
        runtime=EnvironmentRuntime(provider=provider, targets=frozenset({target})),
    )
    return TaskDefinition(
        task_id=name,
        instructions=f"Solve {name}",
        environment=environment,
        verifiers=(exact_verifier(provider),),
        info={"question": name},
    )


async def test_judge_verifier_grades_its_checks_with_contracted_evidence(
    tmp_path: Path,
) -> None:
    provider = JudgeProvider()
    environment = EnvironmentDefinition(
        name="judge-world",
        apps=(GAME_APP,),
        runtime=EnvironmentRuntime(
            provider="docker",
            targets=frozenset({ExecutionTarget.DOCKER}),
        ),
    )
    verifier = JudgeVerifier(
        name="quality-judge",
        model="openai/gpt-5.6-luna",
        instructions="Judge only the supplied evidence.",
        checks=(
            Check(
                name="quality",
                description="The answer is correct and concise.",
                scale=(0, 1),
            ),
        ),
        runtime=VerifierRuntime(provider="docker", network=NetworkMode.PUBLIC),
    )
    task = TaskDefinition(
        task_id="judge-me",
        instructions="Return the answer.",
        environment=environment,
        verifiers=(verifier,),
    )
    spec = JobSpec(
        source=TaskJobSource(task=task),
        agents=(AgentBinding(agent=AgentDefinition(name="agent", model="test/model")),),
    )
    store = JobStore(tmp_path / "jobs")
    result = await JobRunner(
        spec,
        provider=provider,
        store=store,
        environ={"PLURAL_API_KEY": "judge-secret", "PLURAL_GATEWAY_URL": "https://gateway.test/v1"},
    ).run()

    assert result.status == "succeeded"
    judged = result.trials[0].verifier_results[0]
    assert judged.score == pytest.approx(0.8)
    assert judged.checks == {"quality": 0.8}
    assert judged.evidence == ("result.json answer=42", "observation.text=done")
    execution = store.trial_path(spec.plan().trials[0]) / "executions/0"
    assert "judge-secret" not in (execution / "logs/verifier.stdout.log").read_text()
    assert "***" in (execution / "logs/verifier.stdout.log").read_text()


def _strict_schema_errors(schema: dict[str, Any], path: str = "$") -> list[str]:
    errors: list[str] = []
    if schema.get("type") == "object":
        properties = schema.get("properties", {})
        if not properties or set(schema.get("required", ())) != set(properties):
            errors.append(f"{path} must list every property as required")
        if schema.get("additionalProperties") is not False:
            errors.append(f"{path} must set additionalProperties to false")
        for name, child in properties.items():
            errors.extend(_strict_schema_errors(child, f"{path}.{name}"))
    if schema.get("type") == "array":
        errors.extend(_strict_schema_errors(schema["items"], f"{path}[]"))
    return errors


def test_judge_script_sends_a_strict_schema_and_writes_its_output(
    tmp_path: Path,
) -> None:
    requests: list[dict[str, Any]] = []

    class Gateway(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            requests.append(body)
            errors = _strict_schema_errors(body["response_format"]["json_schema"]["schema"])
            if errors:
                payload, status = {"error": {"message": "; ".join(errors)}}, 400
            else:
                asked = body["response_format"]["json_schema"]["schema"]["properties"]
                answers = dict.fromkeys(asked["checks"]["properties"], True)
                output = {"checks": answers, "evidence": ["ok"], "feedback": ""}
                payload = {"choices": [{"message": {"content": json.dumps(output)}}]}
                status = 200
            data = json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args: Any) -> None:
            pass

    server = HTTPServer(("127.0.0.1", 0), Gateway)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    verifier = JudgeVerifier(
        name="judge",
        model="openai/gpt-5.6-luna",
        instructions="Judge the episode.",
        checks=(
            Check(name="resolved", description="Was it resolved?", pass_fail=True),
            Check(
                name="right", description="Is it the answer?", pass_fail=True, uses_expected=True
            ),
        ),
    )
    (tmp_path / ".plural").mkdir()
    (tmp_path / ".plural/verifier-input.json").write_text(
        json.dumps(
            {
                "judge": verifier.model_dump(mode="json"),
                "judge_input": {"answer": "42"},
                "judge_expected": {"answer": "42"},
            }
        )
    )
    try:
        completed = subprocess.run(
            [sys.executable, "-c", _JUDGE_SCRIPT],
            cwd=tmp_path,
            env={"PLURAL_GATEWAY_URL": f"http://127.0.0.1:{server.server_port}"},
            capture_output=True,
            text=True,
            check=False,
        )
    finally:
        server.shutdown()

    assert completed.returncode == 0, completed.stderr
    # The check that uses the answer key is asked in a call of its own.
    assert len(requests) == 2
    shown = [json.loads(item["messages"][0]["content"])["evidence"] for item in requests]
    assert shown == [{"answer": "42"}, {"answer": "42", "expected": {"answer": "42"}}]
    written = json.loads((tmp_path / "judge-result.json").read_text())
    assert written["checks"] == {"resolved": True, "right": True}
    assert written["evidence"] == ["ok", "ok"]
    assert "score" not in written
    schema = requests[0]["response_format"]["json_schema"]["schema"]
    assert "score" not in schema["properties"]
    assert schema["properties"]["checks"]["properties"] == {"resolved": {"type": "boolean"}}


def test_a_judge_score_is_the_mean_of_its_checks_each_scale_mapped_to_one() -> None:
    judge = JudgeVerifier(
        name="judge",
        model="openai/gpt-5.6-luna",
        checks=(
            Check(name="resolved", description="Resolved?", pass_fail=True),
            Check(name="tone", description="1 to 5.", scale=(1, 5)),
        ),
    )
    assert judge.score({"resolved": True, "tone": 3}) == pytest.approx((1 + 0.5) / 2)
    with pytest.raises(ValueError, match="tone"):
        resolve_checks(VerifierOutput(checks={"resolved": True, "tone": 6}), judge)
    with pytest.raises(ValueError, match="returned no value for 'tone'"):
        resolve_checks(VerifierOutput(checks={"resolved": True}), judge)


async def test_cross_environment_scheduler_uses_each_runtime_and_bounds_concurrency(
    tmp_path: Path,
) -> None:
    docker = FakeProvider("docker", delay=0.01)
    remote = FakeProvider("remote", delay=0.01)
    tasks = (make_task("one", "docker"), make_task("two", "remote"))
    spec = JobSpec(
        source=BenchmarkJobSource(benchmark=BenchmarkDefinition(name="mixed", tasks=tasks)),
        agents=(AgentBinding(agent=AgentDefinition(name="agent", model="test/model")),),
        attempts=2,
        concurrency=4,
        per_runtime_concurrency=1,
    )
    store = JobStore(tmp_path / "jobs")
    result = await JobRunner(
        spec,
        providers={"docker": docker, "remote": remote},
        store=store,
    ).run()
    assert result.status == "succeeded"
    assert docker.harness_runs == remote.harness_runs == 2
    assert docker.max_active == remote.max_active == 1
    events = tuple(store.events(spec.job_id))
    assert [item.sequence for item in events] == list(range(1, len(events) + 1))
    assert events[-1].type == "completed"
    assert result.benchmark is not None
    assert result.benchmark.name == "mixed"
    assert result.aggregates[0].count == 4
    assert result.aggregates[0].successes == 4
    assert result.aggregates[0].mean_score == 1
    assert result.aggregates[0].total_cost == pytest.approx(0.04)
    assert result.aggregates[0].mean_latency_seconds is not None


async def test_human_verifier_yields_awaiting_review(tmp_path: Path) -> None:
    environment = EnvironmentDefinition(name="review")
    task = TaskDefinition(
        task_id="review-me",
        instructions="Write an answer",
        environment=environment,
        verifiers=(
            HumanVerifier(
                name="human",
                checks=(Check(name="quality", description="Answer quality", pass_fail=True),),
            ),
        ),
    )
    spec = JobSpec(
        source=TaskJobSource(task=task),
        agents=(AgentBinding(agent=AgentDefinition(name="agent", model="test/model")),),
    )
    job = JobRunner(
        spec,
        provider=FakeProvider("docker"),
        store=JobStore(tmp_path / "jobs"),
    )
    result = await job.run()
    assert result.status == "awaiting_review"
    assert result.trials[0].status == "awaiting_review"
    assert result.trials[0].verifier_results[0].type == "human"
    trial = spec.plan().trials[0]
    execution = job.store.trial_path(trial) / "executions/0"
    immutable_before = {
        relative: (execution / relative).read_bytes()
        for relative in (
            "receipt.json",
            "logs/stdout.log",
            "logs/stderr.log",
            "artifacts/manifest.json",
            "artifacts/result.json",
        )
    }
    pending_projection = (execution / "result.json").read_bytes()
    resolved = job.submit_review(
        result.trials[0].receipt.trial_id,
        "human",
        {"quality": True},
        feedback="approved",
    )
    assert resolved.status == "succeeded"
    assert resolved.trials[0].score == 1
    assert job.store.successful_result(trial) == resolved.trials[0]
    assert pending_projection != (execution / "result.json").read_bytes()
    for relative, content in immutable_before.items():
        assert (execution / relative).read_bytes() == content
    with pytest.raises(ValueError, match="already submitted"):
        job.submit_review(
            result.trials[0].receipt.trial_id,
            "human",
            {"quality": True},
        )


async def test_train_preflight_fails_when_exact_tito_is_unsupported(
    tmp_path: Path,
) -> None:
    task = make_task("one", "docker")
    spec = JobSpec(
        source=TaskJobSource(task=task),
        agents=(AgentBinding(agent=AgentDefinition(name="agent", model="test/model")),),
        mode=JobMode.TRAIN,
    )
    store = JobStore(tmp_path / "jobs")
    with pytest.raises(Exception, match="exact TITO capture"):
        await JobRunner(spec, provider=FakeProvider("docker"), store=store).run()
    assert not tuple(store.events(spec.job_id, after=1))


async def test_train_persists_validated_tito_as_hashed_artifact(
    tmp_path: Path,
) -> None:
    source = tmp_path / "harness"
    source.mkdir()
    (source / "run.py").write_text("pass\n", encoding="utf-8")
    package = HarnessPackage(
        definition=HarnessProtocol(
            name="tito",
            implementation="runnable",
            command=("python", "run.py"),
            outputs=(FileDeclaration(path="result.json"),),
            artifacts=(FileDeclaration(path="tito.jsonl"),),
            supports_tito=True,
            tito_path="tito.jsonl",
        ),
        source=PackageSource(kind="local", uri=str(source), unsafe_local=True),
    )
    agent = AgentDefinition(
        name="agent",
        model="test/model",
        harness=HarnessBinding.from_package(package),
        harness_package=package,
    )
    task = make_task("one", "docker")
    spec = JobSpec(
        source=TaskJobSource(task=task),
        agents=(AgentBinding(agent=agent),),
        mode=JobMode.TRAIN,
    )
    store = JobStore(tmp_path / "jobs")
    result = await JobRunner(
        spec,
        provider=FakeProvider("docker"),
        store=store,
    ).run()
    reference = result.trials[0].receipt.tito_artifact
    assert reference is not None
    assert reference.digest.startswith("sha256:")
    assert reference.size_bytes > 0
    trial = spec.plan().trials[0]
    assert (store.trial_path(trial) / "executions/0/artifacts/tito.jsonl").exists()


async def test_agent_secret_grants_must_be_declared_by_selected_harness(
    tmp_path: Path,
) -> None:
    source = tmp_path / "harness"
    source.mkdir()
    (source / "run.py").write_text("pass\n", encoding="utf-8")
    package = HarnessPackage(
        definition=HarnessProtocol(
            name="restricted",
            implementation="runnable",
            command=("python", "run.py"),
            secret_names=("ALLOWED_API_KEY",),
            outputs=(FileDeclaration(path="result.json"),),
            artifacts=(FileDeclaration(path="trajectory.jsonl"),),
        ),
        source=PackageSource(kind="local", uri=str(source), unsafe_local=True),
    )
    agent = AgentDefinition(
        name="agent",
        model="test/model",
        secrets=("UNDECLARED_API_KEY",),
        harness=HarnessBinding.from_package(package),
        harness_package=package,
    )
    spec = JobSpec(
        source=TaskJobSource(task=make_task("one", "docker")),
        agents=(AgentBinding(agent=agent),),
    )
    provider = FakeProvider("docker")
    result = await JobRunner(
        spec,
        provider=provider,
        store=JobStore(tmp_path / "jobs"),
        environ={"UNDECLARED_API_KEY": "must-not-forward"},
    ).run()

    assert result.status == "failed"
    assert result.trials[0].error_code == ErrorCode.CONFIGURATION
    assert "not declared by Harness" in result.trials[0].error_message
    assert provider.created == []


async def test_retries_append_trial_executions_without_new_trial_identity(
    tmp_path: Path,
) -> None:
    provider = FakeProvider("docker", fail_first=True)
    task = make_task("one", "docker")
    spec = JobSpec(
        source=TaskJobSource(task=task),
        agents=(AgentBinding(agent=AgentDefinition(name="agent", model="test/model")),),
        retry=RetryPolicy(
            max_retries=1,
            initial_backoff_seconds=0,
            retryable_codes=(ErrorCode.PROTOCOL_FAILED,),
        ),
    )
    store = JobStore(tmp_path / "jobs")
    result = await JobRunner(spec, provider=provider, store=store).run()
    trial = spec.plan().trials[0]
    assert result.status == "succeeded"
    assert result.trials[0].receipt.execution_id == 1
    assert (store.trial_path(trial) / "executions/0/result.json").exists()
    assert (store.trial_path(trial) / "executions/1/result.json").exists()
    selected = json.loads((store.trial_path(trial) / "selected.json").read_text())
    assert selected == {
        "execution_id": 1,
        "receipt_hash": result.trials[0].receipt.receipt_hash,
    }
    execution = store.trial_path(trial) / "executions/1"
    manifest = json.loads((execution / "artifacts/manifest.json").read_text())
    entries = {item["path"]: item for item in manifest["artifacts"]}
    assert entries["episode.jsonl"]["role"] == "episode"
    assert entries["result.json"]["role"] == "result"
    assert entries["observation.json"]["role"] == "observation"
    assert entries["view.json"]["role"] == "rendering"
    # The episode is the record; every trajectory is a view built when it is read.
    for view in ("trajectory.json", "atif-trajectory.json", "trajectory.normalized.json"):
        assert view not in entries
    assert "verifier-results.json" not in entries
    records = episode_records((execution / "artifacts/episode.jsonl").read_bytes())
    assert "user" in [message["role"] for message in episode_to_messages(records)["messages"]]
    atif = episode_to_atif(records, agent_name="agent")
    assert validate_atif(atif) == []
    assert atif["final_metrics"]["total_cost_usd"] == 0.01
    assert result.trials[0].receipt.cost_usd == 0.01
    assert entries["result.json"]["sha256"].startswith("sha256:")
    assert entries["result.json"]["size"] > 0
    assert (execution / "receipt.json").exists()
    assert (execution / "logs/stdout.log").exists()
    assert store.successful_result(trial) == result.trials[0]
    assert store.next_execution_id(trial) == 2
    harness_runs = provider.harness_runs
    resumed = await JobRunner(spec, provider=provider, store=store).run(resume=True)
    assert resumed.trials == result.trials
    assert provider.harness_runs == harness_runs
    retry_events = [item for item in store.events(spec.job_id) if item.type == "retrying"]
    assert retry_events[0].trial_id == trial.trial_id


def test_event_store_redacts_hidden_state_and_secrets(tmp_path: Path) -> None:
    store = JobStore(tmp_path)
    event = store.emit(
        "job_1",
        "log",
        "running",
        message="token=secret-value",
        data={"hidden_state": {"answer": 42}, "text": "secret-value"},
        secret_values=("secret-value",),
    )
    assert "secret-value" not in event.model_dump_json()
    assert event.data["hidden_state"] == "[redacted]"


def _app_task(verifier: CodeVerifier) -> TaskDefinition:
    crm = AppDefinition(
        name="crm",
        kind="mcp",
        config={"url": "https://crm.example/mcp"},
        actions=(
            AppAction(name="get_record", description="Read.", mutates_state=False),
            AppAction(name="create_record", description="Write."),
        ),
        secrets=("CRM_TOKEN",),
        has_reset=True,
        control="sandboxed",
    )
    environment = EnvironmentDefinition(
        name="desk",
        apps=(GAME_APP, crm),
        runtime=EnvironmentRuntime(provider="docker", targets=frozenset({ExecutionTarget.DOCKER})),
    )
    return TaskDefinition(
        task_id="desk-task",
        instructions="Do the work.",
        environment=environment,
        verifiers=(verifier,),
        state={"game": {"step": 0}},
    )


async def test_app_host_holds_secrets_and_verifiers_query_it_before_teardown(
    tmp_path: Path,
) -> None:
    seen: dict[str, Any] = {}

    def check(episode: Episode) -> VerifierOutput:
        seen["record"] = episode.apps["crm"].query("get_record", id="7")
        seen["state"] = episode.state
        return VerifierOutput(checks={"queried": True}, evidence=("queried",))

    task = _app_task(
        CodeVerifier(name="queried", run=check, checks=(Check(name="queried", pass_fail=True),))
    )
    spec = JobSpec(
        source=TaskJobSource(task=task),
        agents=(AgentBinding(agent=AgentDefinition(name="agent", model="test/model")),),
    )
    provider = FakeProvider("docker")
    store = JobStore(tmp_path / "jobs")
    result = await JobRunner(
        spec, provider=provider, store=store, environ={"CRM_TOKEN": "token-in-host-only"}
    ).run()

    assert result.status == "succeeded", result.trials[0].error_message
    assert [item.command[3] for item in provider.host_calls] == ["start"] + ["control"] * 4
    assert [item["op"] for item in provider.control_requests] == [
        "hello",
        "finish",
        "query",
        "stop",
    ]
    start = provider.host_calls[0]
    # Never the workspace, where Python would import what the Harness left.
    assert {item.cwd for item in provider.host_calls} == {"/"}
    started = json.loads(start.stdin or b"{}")
    assert started["secrets"] == {"CRM_TOKEN": "token-in-host-only"}
    control = started["token"]
    assert len(control) >= 32
    assert "CRM_TOKEN" not in start.env
    for call in provider.host_calls[1:]:
        # Control requests carry a signature, never the token itself.
        assert control.encode() not in (call.stdin or b"")
        assert control not in json.dumps(call.env)
    assert all(item["auth"] and item["nonce"] for item in provider.control_requests)
    harness = provider.harness_requests[0]
    assert harness.env["PLURAL_APPS_MANAGED"] == "1"
    assert "CRM_TOKEN" not in harness.env
    assert b"token-in-host-only" not in (harness.stdin or b"")
    assert control.encode() not in (harness.stdin or b"")
    assert control not in json.dumps(harness.env)
    payload = json.loads(harness.stdin or b"{}")["environment"]
    commands = {item["name"]: item["command"] for item in payload["actions"]}
    assert commands["get_record"] == [
        "python",
        "-m",
        "plural.apps.daemon",
        "step",
        "get_record",
    ]
    assert payload["reset_command"][-1] == "reset"
    assert seen["record"] == {"app": "crm", "action": "get_record", "id": "7"}
    assert seen["state"]["game"] == {"step": 1}
    execution = store.trial_path(spec.plan().trials[0]) / "executions/0/artifacts"
    assert json.loads((execution / "apps.json").read_text())["game"]["final"] == {"step": 1}
    # The hidden initial State never lands in the shared workspace; it rides the start stdin.
    task_file = json.loads(provider.uploads[".plural/apps/task.json"])
    assert "initial_state" not in task_file
    assert started["inputs"]["initial_state"] == {"game": {"step": 0}}
    assert b'"step": 0' not in provider.uploads[".plural/apps/task.json"]
    # What was staged for the host is gone before the Harness runs.
    remaining = provider.files["docker-0"]
    assert not any(path.startswith((".plural/apps/", ".plural/verifiers/")) for path in remaining)
    receipt = json.loads((execution.parent / "result.json").read_text())
    assert receipt["app_isolation"] == "os_user"


async def test_missing_app_secrets_fail_before_a_runtime_starts(tmp_path: Path) -> None:
    task = _app_task(exact_verifier("docker"))
    spec = JobSpec(
        source=TaskJobSource(task=task),
        agents=(AgentBinding(agent=AgentDefinition(name="agent", model="test/model")),),
    )
    provider = FakeProvider("docker")
    runner = JobRunner(spec, provider=provider, store=JobStore(tmp_path / "jobs"))
    with pytest.raises(ExecutionFailure, match="App 'crm' needs CRM_TOKEN") as caught:
        await runner.run()

    assert caught.value.code == ErrorCode.AUTHENTICATION
    assert provider.created == []


def _credential_task() -> TaskDefinition:
    task = _app_task(exact_verifier("docker"))
    crm = task.environment.app("crm").model_copy(
        update={"secrets": (), "credentials": (SecretReference(name="CRM_TOKEN"),)}
    )
    environment = task.environment.model_copy(update={"apps": (GAME_APP, crm)})
    return task.model_copy(update={"environment": environment})


async def test_each_agent_supplies_its_own_credential_and_the_trial_records_it(
    tmp_path: Path,
) -> None:
    sales = AgentDefinition(
        name="sales-bot",
        model="test/model",
        credentials={"CRM_TOKEN": {"scopes": ["read:accounts"]}},
    )
    admin = AgentDefinition(name="admin-bot", model="test/model", credentials=["CRM_TOKEN"])
    spec = JobSpec(
        source=TaskJobSource(task=_credential_task()),
        agents=(AgentBinding(agent=sales), AgentBinding(agent=admin)),
    )
    provider = FakeProvider("docker")
    result = await JobRunner(
        spec,
        provider=provider,
        store=JobStore(tmp_path / "jobs"),
        environ={"CRM_TOKEN": "admin-token-from-shell"},
        credentials={"sales-bot": {"CRM_TOKEN": CredentialValue("sales-token", source="hosted")}},
    ).run()

    assert result.status == "succeeded", [item.error_message for item in result.trials]
    started = [
        json.loads(item.stdin or b"{}")
        for item in provider.host_calls
        if item.command[3] == "start"
    ]
    assert sorted(item["secrets"]["CRM_TOKEN"] for item in started) == [
        "admin-token-from-shell",
        "sales-token",
    ]
    for request in provider.harness_requests:
        assert "CRM_TOKEN" not in request.env
        assert b"sales-token" not in (request.stdin or b"")
        assert b"admin-token-from-shell" not in (request.stdin or b"")
    audits = {item.credentials[0].agent: item.credentials[0] for item in result.trials}
    assert audits["sales-bot"].app == "crm"
    assert audits["sales-bot"].scopes == ("read:accounts",)
    assert audits["sales-bot"].source == "hosted"
    assert audits["sales-bot"].fingerprint == fingerprint("sales-token")
    assert audits["admin-bot"].source == "environment"
    assert audits["admin-bot"].scopes == ()
    stored = (tmp_path / "jobs").rglob("result.json")
    for path in stored:
        text = path.read_text()
        assert "sales-token" not in text
        assert "admin-token-from-shell" not in text


async def test_an_agent_without_the_credential_cannot_run_before_a_runtime_starts(
    tmp_path: Path,
) -> None:
    spec = JobSpec(
        source=TaskJobSource(task=_credential_task()),
        agents=(AgentBinding(agent=AgentDefinition(name="gpt", model="test/model")),),
    )
    provider = FakeProvider("docker")
    runner = JobRunner(
        spec,
        provider=provider,
        store=JobStore(tmp_path / "jobs"),
        environ={"CRM_TOKEN": "exported-but-not-carried"},
    )
    with pytest.raises(ExecutionFailure, match="Agent 'gpt' does not carry") as caught:
        await runner.run()

    assert caught.value.code == ErrorCode.AUTHENTICATION
    assert "CRM_TOKEN, for App crm" in str(caught.value)
    assert provider.created == []


async def test_an_agent_that_declares_a_credential_needs_its_value(tmp_path: Path) -> None:
    agent = AgentDefinition(name="sales-bot", model="test/model", credentials=["CRM_TOKEN"])
    spec = JobSpec(
        source=TaskJobSource(task=_credential_task()),
        agents=(AgentBinding(agent=agent),),
    )
    runner = JobRunner(spec, provider=FakeProvider("docker"), store=JobStore(tmp_path / "jobs"))
    with pytest.raises(ExecutionFailure, match="plural secret set NAME --for agent"):
        await runner.run()


async def test_verifiers_see_the_cost_the_trial_spent(tmp_path: Path) -> None:
    seen: dict[str, Any] = {}

    def check(episode: Episode) -> VerifierOutput:
        seen["cost"] = episode.usage.cost_usd
        return VerifierOutput(checks={"costed": True}, evidence=("costed",))

    verifier = CodeVerifier(name="c", run=check, checks=(Check(name="costed", pass_fail=True),))
    task = make_task("one", "docker").model_copy(update={"verifiers": (verifier,)})
    spec = JobSpec(
        source=TaskJobSource(task=task),
        agents=(AgentBinding(agent=AgentDefinition(name="agent", model="test/model")),),
    )
    result = await JobRunner(
        spec, provider=FakeProvider("docker"), store=JobStore(tmp_path / "jobs")
    ).run()

    assert result.status == "succeeded", result.trials[0].error_message
    assert seen["cost"] == pytest.approx(result.trials[0].receipt.cost_usd)
    assert seen["cost"] == pytest.approx(0.01)
