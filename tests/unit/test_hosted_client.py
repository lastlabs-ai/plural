from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
import respx

from plural import Agent, Client, Environment, Runtime, Task
from plural.agents import AgentBinding, AgentDefinition
from plural.environments.definition import EnvironmentDefinition
from plural.errors import ConfigurationError
from plural.hosted.api import UPLOAD_TIMEOUT, api_root_for
from plural.jobs import BenchmarkJobSource, JobSpec
from plural.tasks import BenchmarkDefinition, TaskDefinition
from plural.verifiers import Check, CodeVerifier

BASE = "https://api.example.com/api/v1"


def _client(tmp_path: Path) -> Client:
    return Client(
        api_key="plural_test",
        base_url="https://api.example.com/v1",
        project="project_1",
        trace_dir=tmp_path,
    )


def test_api_root_for() -> None:
    assert api_root_for("https://api.example.com/v1") == BASE
    assert api_root_for("https://api.example.com") == BASE


def test_a_hosted_only_client_opens_no_provider_and_writes_no_trace(tmp_path: Path) -> None:
    client = _client(tmp_path)
    client.close()
    assert client._providers is None and client._writer is None
    assert list(tmp_path.iterdir()) == []


def test_connect_reads_nothing_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PLURAL_PROJECT", "from-env")
    monkeypatch.setenv("PLURAL_API_KEY", "env-key")
    monkeypatch.setenv("PLURAL_GATEWAY_URL", "https://elsewhere.example.com/v1")
    client = Client.connect(api_url="https://api.example.com", api_key="given")
    assert (client.api_key, client.project) == ("given", None)
    assert (client.base_url, client.api_root) == ("https://api.example.com/v1", BASE)


@respx.mock
def test_with_project_addresses_another_project_with_the_same_credential(
    tmp_path: Path,
) -> None:
    route = respx.get(f"{BASE}/jobs/job_1").mock(
        return_value=httpx.Response(200, json={"id": "job_1"})
    )
    client = _client(tmp_path)
    other = client.with_project("project_2")
    other.jobs.get("job_1")
    assert route.calls.last.request.headers["x-project-id"] == "project_2"
    assert client.project == "project_1" and client.jobs._client is client
    assert other._http_client() is client._http_client()


def test_calling_a_model_without_any_key_fails_on_first_use(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    client = Client.connect(api_url="https://api.example.com", api_key=None)
    for name in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "AWS_ACCESS_KEY_ID"):
        monkeypatch.delenv(name, raising=False)
    with pytest.raises(ConfigurationError, match="Cannot call models"):
        client.chat(model="openai/gpt-5.6-luna", messages=[{"role": "user", "content": "hi"}])


@respx.mock
def test_stamp_harness_posts_compatible_evidence(tmp_path: Path) -> None:
    route = respx.post(f"{BASE}/environments/env_1/revisions/env_rev_1/harness-evidence").mock(
        return_value=httpx.Response(200, json={"id": "stamp_1", "compatible": True})
    )

    result = _client(tmp_path).environments.stamp_harness(
        environment_id="env_1",
        revision_id="env_rev_1",
        harness_revision_id="harness_rev_1",
        evidence={"kind": "context_truncation"},
    )

    assert result["id"] == "stamp_1"
    assert json.loads(route.calls.last.request.content) == {
        "harness_revision_id": "harness_rev_1",
        "compatible": True,
        "evidence": {"kind": "context_truncation"},
    }


@respx.mock
def test_upload_trace_tito_uses_canonical_binary_route(tmp_path: Path) -> None:
    route = respx.post(f"{BASE}/traces/trace%2Fid/artifacts/tito").mock(
        return_value=httpx.Response(
            200,
            json={
                "id": "stored_trace_1",
                "tito_metadata": {"digest": "sha256:test"},
            },
        )
    )
    raw = b'{"schema_version":"1"}\n'

    result = _client(tmp_path).traces.upload_tito("trace/id", raw)

    assert result["id"] == "stored_trace_1"
    assert route.calls.last.request.content == raw
    assert route.calls.last.request.headers["content-type"] == (
        "application/x-ndjson; profile=tito-v1"
    )
    assert route.calls.last.request.headers["x-project-id"] == "project_1"
    assert route.calls.last.request.headers["authorization"] == "Bearer plural_test"


@respx.mock
def test_upload_trace_tito_streams_a_file_with_a_long_timeout(tmp_path: Path) -> None:
    route = respx.post(f"{BASE}/traces/trace/artifacts/tito").mock(
        side_effect=[httpx.Response(401), httpx.Response(200, json={"id": "t"})]
    )
    source = tmp_path / "tito.ndjson"
    source.write_bytes(b'{"schema_version":"1"}\n' * 5000)
    client = Client.connect(
        api_url="https://api.example.com",
        api_key="old",
        project="project_1",
        refresh=lambda: "fresh",
    )

    assert client.traces.upload_tito("trace", source) == {"id": "t"}

    assert route.call_count == 2
    request = route.calls.last.request
    assert request.headers["authorization"] == "Bearer fresh"
    assert request.headers["content-length"] == str(source.stat().st_size)
    assert "transfer-encoding" not in request.headers
    assert request.content == source.read_bytes()
    assert request.extensions["timeout"] == UPLOAD_TIMEOUT.as_dict()


@respx.mock
def test_push_environment_parent_and_revision(tmp_path: Path) -> None:
    respx.get(f"{BASE}/environments/world").mock(
        return_value=httpx.Response(404, json={"detail": "Not found"})
    )
    parent = respx.post(f"{BASE}/environments").mock(
        return_value=httpx.Response(200, json={"id": "env_1", "slug": "world", "name": "World"})
    )
    revision = respx.post(f"{BASE}/environments/env_1/revisions").mock(
        return_value=httpx.Response(200, json={"id": "env_rev_1"})
    )
    result = _client(tmp_path).environments.push(
        EnvironmentDefinition(name="World", overview="Runtime world")
    )
    assert result["id"] == "env_rev_1"
    assert json.loads(parent.calls.last.request.content)["slug"] == "world"
    payload = json.loads(revision.calls.last.request.content)
    assert payload["overview"] == "Runtime world"
    assert "instructions" not in payload
    assert "tasks" not in payload


@respx.mock
def test_push_task_and_agent_revision_references(tmp_path: Path) -> None:
    client = _client(tmp_path)
    task = Task(
        name="case-1",
        instructions="Solve it.",
        environment=Environment(name="World", runtime=Runtime.docker()),
        verifiers=[
            CodeVerifier(
                name="correct",
                run="python verify.py",
                checks=(Check(name="correct", pass_fail=True),),
            )
        ],
    )
    for collection, slug, parent_id in (
        ("tasks", "case-1", "task_1"),
        ("agents", "candidate", "agent_1"),
    ):
        respx.get(f"{BASE}/{collection}/{slug}").mock(
            return_value=httpx.Response(200, json={"id": parent_id, "slug": slug})
        )
    task_route = respx.post(f"{BASE}/tasks/task_1/revisions").mock(
        return_value=httpx.Response(200, json={"id": "task_rev_1"})
    )
    agent_route = respx.post(f"{BASE}/agents/agent_1/revisions").mock(
        return_value=httpx.Response(200, json={"id": "agent_rev_1"})
    )
    client.tasks.push(
        task,
        environment_revision_id="env_rev_1",
        verifier_revision_ids=["verifier_rev_1"],
    )
    client.agents.push(Agent(name="candidate", model="openai/gpt-5.6-luna"))
    task_payload = json.loads(task_route.calls.last.request.content)
    assert task_payload["environment_revision_id"] == "env_rev_1"
    assert task_payload["verifier_revision_ids"] == ["verifier_rev_1"]
    assert task_payload["instructions"] == "Solve it."
    assert "environment" not in task_payload and "verifiers" not in task_payload
    agent_payload = json.loads(agent_route.calls.last.request.content)
    assert agent_payload["model"] == "openai/gpt-5.6-luna"
    assert "environment" not in agent_payload
    assert all(
        "/agents/" in str(call.request.url)
        for call in respx.calls
        if call.request.method == "POST" and "agent" in str(call.request.url)
    )
    assert not hasattr(client.agents, "publish_revision")


@respx.mock
def test_submit_job_and_transition_cancel(tmp_path: Path) -> None:
    task = TaskDefinition(
        task_id="case-1",
        instructions="Solve it.",
        environment=EnvironmentDefinition(name="World"),
        verifiers=(
            CodeVerifier(
                name="correct",
                run=("python", "verify.py"),
                checks=(Check(name="correct", pass_fail=True),),
            ),
        ),
    )
    benchmark = BenchmarkDefinition(name="suite", tasks=(task,))
    spec = JobSpec(
        source=BenchmarkJobSource(benchmark=benchmark),
        agents=(AgentBinding(agent=AgentDefinition(name="candidate", model="test/model")),),
        mode="train",
        attempts=2,
    )
    create = respx.post(f"{BASE}/jobs").mock(return_value=httpx.Response(200, json={"id": "job_1"}))
    transition = respx.post(f"{BASE}/jobs/job_1/transition").mock(
        return_value=httpx.Response(200, json={"id": "job_1", "status": "cancelled"})
    )
    client = _client(tmp_path)
    client.jobs.submit(
        spec,
        source_revision_id="benchmark_rev_1",
        agent_revision_ids=["agent_rev_1"],
        idempotency_key="submit-1",
        client_job_id="local_job_1",
    )
    client.jobs.cancel("job_1")
    payload = json.loads(create.calls.last.request.content)
    assert (payload["executor"], payload["client_job_id"]) == ("client", "local_job_1")
    assert payload["source"] == {
        "type": "benchmark",
        "revision_id": "benchmark_rev_1",
    }
    assert payload["agent_revision_ids"] == ["agent_rev_1"]
    assert payload["mode"] == "train"
    assert json.loads(transition.calls.last.request.content) == {"status": "cancelled"}


@respx.mock
def test_watch_events_and_submit_human_review(tmp_path: Path) -> None:
    respx.get(f"{BASE}/jobs/job_1/events").mock(
        return_value=httpx.Response(
            200,
            text=(
                "id: 1\n"
                "event: queued\n"
                'data: {"sequence":1,"kind":"queued"}\n\n'
                "id: 2\n"
                "event: awaiting_review\n"
                'data: {"sequence":2,"kind":"awaiting_review"}\n\n'
            ),
            headers={"content-type": "text/event-stream"},
        )
    )
    submission = respx.post(f"{BASE}/reviews/review_1/submissions").mock(
        return_value=httpx.Response(200, json={"id": "submission_1"})
    )
    client = _client(tmp_path)
    assert [event["sequence"] for event in client.jobs.watch("job_1")] == [1, 2]
    client.reviews.submit(
        "review_1",
        checks={"correct": 1},
        feedback="approved",
        idempotency_key="review-submit-1",
    )
    payload = json.loads(submission.calls.last.request.content)
    assert payload["checks"] == {"correct": 1}
    assert payload["idempotency_key"] == "review-submit-1"


def test_a_pushed_environment_keeps_a_null_that_means_no_time_limit(tmp_path: Path) -> None:
    # max_seconds defaults to 600; null means no limit, for a live Benchmark. Dropping
    # the null would make the server store 600 and refuse the push's content hash.
    unlimited = EnvironmentDefinition(
        name="market", overview="A market", limits={"max_turns": 400, "max_seconds": None}
    )
    body = _client(tmp_path).environments.batch_item(unlimited, ref="environment/market", slug="m")
    limits = body["revision"]["limits"]
    assert limits["max_seconds"] is None and limits["max_turns"] == 400
    assert "max_cost_usd" not in limits  # a null that is the default stays out
    rebuilt = EnvironmentDefinition(name="market", overview="A market", limits=limits)
    assert rebuilt.content_hash == unlimited.content_hash

    ordinary = EnvironmentDefinition(name="world", overview="A world")
    plain = _client(tmp_path).environments.batch_item(ordinary, ref="environment/world", slug="w")
    assert "max_seconds" not in plain["revision"].get("limits", {}) or (
        plain["revision"]["limits"]["max_seconds"] == 600
    )
