"""Images and files that actions and Harness tools return, on every path to the model."""

from __future__ import annotations

import base64
import hashlib
import json
from pathlib import Path
from typing import Any

import pytest

from plural.apps.base import observation_payload
from plural.atif import episode_to_atif
from plural.checkpoints import messages_from_steps
from plural.environments.types import Observation
from plural.execution.engine.collect import _with_blobs
from plural.harness import mcp_bridge, messages_bridge, native_runner, responses_bridge
from plural.parts import restored_messages, stored, stored_messages
from plural.sandbox import DownloadedFile
from plural.types import FileContent

PNG = b"\x89PNG\r\n\x1a\nfake"
DIGEST = hashlib.sha256(PNG).hexdigest()
DATA = base64.b64encode(PNG).decode()


@pytest.fixture(autouse=True)
def _cache(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PLURAL_BLOB_CACHE", str(tmp_path / "blobs"))


def test_an_action_returns_text_and_an_image() -> None:
    payload, text = observation_payload(["Sheet A-201", FileContent.from_bytes(PNG, name="a.png")])
    assert text == "Sheet A-201"
    (part,) = payload["parts"]
    assert part == {
        "type": "file",
        "name": "a.png",
        "media_type": "image/png",
        "sha256": DIGEST,
        "data": DATA,
    }
    observed, _ = observation_payload(
        Observation(text="page 1", parts=[FileContent.from_bytes(PNG, name="a.png")])
    )
    assert observed["parts"][0]["sha256"] == DIGEST
    # An observation without parts keeps its old shape.
    assert "parts" not in observation_payload(Observation(text="t"))[0]


def test_a_part_must_carry_its_bytes() -> None:
    with pytest.raises(ValueError, match="inline"):
        observation_payload(FileContent(url="plural-blob:sha256:" + "0" * 64))


def test_the_host_rehashes_what_a_harness_tool_reports() -> None:
    from plural import Environment, Runtime
    from plural.apps.host import AppHost

    host = AppHost(Environment(name="none", runtime=Runtime.local()))
    reported = {
        "text": "page 1",
        "parts": [{"media_type": "image/png", "data": DATA, "sha256": "x"}],
    }
    host.tool("screenshot", {}, output=reported)
    (step,) = host.report()["steps"]
    assert step["observation"]["parts"][0]["sha256"] == DIGEST
    host.tool("screenshot", {}, output={"text": "", "parts": [{"url": "https://x"}]})
    assert "inline" in host.report()["steps"][1]["info"]["error"]


def test_records_keep_parts_by_hash_and_forks_get_the_bytes_back() -> None:
    observation = {
        "text": "t",
        "parts": [{"sha256": DIGEST, "media_type": "image/png", "data": DATA}],
    }
    kept, found = stored(observation)
    assert kept["parts"] == [{"sha256": DIGEST, "media_type": "image/png"}]
    assert found == {DIGEST: PNG}
    message = {
        "role": "user",
        "content": [{"type": "image_url", "image_url": {"url": f"data:image/png;base64,{DATA}"}}],
    }
    artifacts = _with_blobs(
        [
            DownloadedFile(
                path="steps.jsonl", data=(json.dumps({"observation": observation}) + "\n").encode()
            ),
            DownloadedFile(
                path="episode.jsonl",
                data=(json.dumps({"kind": "model.call", "messages": [message]}) + "\n").encode(),
            ),
        ]
    )
    files = {item.path: item.data for item in artifacts}
    assert files[f"blobs/{DIGEST}"] == PNG
    assert DATA not in files["steps.jsonl"].decode() + files["episode.jsonl"].decode()
    (record,) = [json.loads(line) for line in files["episode.jsonl"].decode().splitlines()]
    assert record["messages"][0]["content"][0]["image_url"]["url"] == f"plural-blob:sha256:{DIGEST}"
    # A Fork's history gets the bytes back from the blob cache.
    assert restored_messages(record["messages"]) == [message]
    assert stored_messages([message])[0] == record["messages"]


def test_a_checkpoint_context_and_the_trace_show_the_image_by_hash() -> None:
    step = {
        "step": 1,
        "action": "screenshot",
        "arguments": {},
        "rendered": "page 1",
        "observation": {"text": "page 1", "parts": [{"sha256": DIGEST, "media_type": "image/png"}]},
    }
    messages = messages_from_steps("Read the sheet.", [step])
    assert messages[-1]["role"] == "user"
    assert messages[-1]["content"][1]["image_url"]["url"] == f"plural-blob:sha256:{DIGEST}"
    atif = episode_to_atif(
        [
            {
                "kind": "model.call",
                "sequence": 1,
                "messages": messages,
                "message_count": len(messages),
            },
            {
                "kind": "environment.step",
                "sequence": 2,
                "observation": step["observation"],
                "content": "page 1",
            },
        ],
        agent_name="a",
    )
    shown = json.dumps(atif)
    assert f'"path": "blobs/{DIGEST}"' in shown
    assert '"type": "image"' in shown


def test_the_native_loop_shows_returned_images_after_the_turns_tool_results() -> None:
    outcomes = [
        ("screenshot", [{"media_type": "image/png", "data": DATA, "name": "p.png"}]),
        ("search", []),
    ]
    message = native_runner._returned_files(outcomes)
    assert message == {
        "role": "user",
        "content": [
            {"type": "text", "text": "screenshot returned:"},
            {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{DATA}"}},
        ],
    }
    pdf = native_runner._content_parts(
        [{"media_type": "application/pdf", "data": "JVBE", "name": "a.pdf"}]
    )
    assert pdf == [
        {
            "type": "file",
            "file": {"filename": "a.pdf", "file_data": "data:application/pdf;base64,JVBE"},
        }
    ]
    assert native_runner._returned_files([("search", [])]) is None


def test_the_native_read_file_returns_an_image(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PLURAL_SANDBOX_ROOT", str(tmp_path))
    (tmp_path / "workspace/environment").mkdir(parents=True)
    (tmp_path / "workspace/environment/sheet.png").write_bytes(PNG)
    tools = native_runner._WorkspaceTools({"workspace": "/workspace/environment"}, [])
    call = {
        "id": "c",
        "function": {"name": "read_file", "arguments": json.dumps({"path": "sheet.png"})},
    }
    outcome = tools.dispatch(call, deadline=1e12, turn=1)
    assert outcome.message["content"].startswith("sheet.png (image/png")
    assert outcome.parts[0]["sha256"] == DIGEST


def test_the_mcp_bridge_returns_an_mcp_image() -> None:
    content = mcp_bridge._content(
        {"text": "t", "parts": [{"media_type": "image/png", "data": DATA, "sha256": DIGEST}]}
    )
    assert content == [
        {"type": "text", "text": '{"text": "t"}'},
        {"type": "image", "data": DATA, "mimeType": "image/png"},
    ]


def test_vendor_bridges_pass_tool_result_images_to_the_gateway() -> None:
    claude = messages_bridge._message(
        {
            "role": "user",
            "content": [
                {
                    "type": "tool_result",
                    "tool_use_id": "t1",
                    "content": [
                        {"type": "text", "text": "page 1"},
                        {
                            "type": "image",
                            "source": {"type": "base64", "media_type": "image/png", "data": DATA},
                        },
                    ],
                }
            ],
        }
    )
    assert claude[0] == {"role": "tool", "tool_call_id": "t1", "content": "page 1"}
    assert claude[1]["content"] == [
        {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{DATA}"}}
    ]
    request, _ = responses_bridge.to_chat(
        {
            "input": [
                {"type": "function_call", "call_id": "a", "name": "shot", "arguments": "{}"},
                {"type": "function_call", "call_id": "b", "name": "shot", "arguments": "{}"},
                {
                    "type": "function_call_output",
                    "call_id": "a",
                    "output": [
                        {"type": "input_image", "image_url": f"data:image/png;base64,{DATA}"}
                    ],
                },
                {"type": "function_call_output", "call_id": "b", "output": "ok"},
            ]
        }
    )
    roles = [message["role"] for message in request["messages"]]
    # Both results follow the calls; the image comes after them.
    assert roles == ["assistant", "tool", "tool", "user"]
    assert request["messages"][-1]["content"][0]["type"] == "image_url"


def _envelope(observation: dict[str, Any]) -> str:
    return json.dumps({"protocol": "plural-step-v1", "observation": observation, "info": {}})


def test_the_native_loop_parses_an_envelope_with_parts() -> None:
    envelope = native_runner._parse_envelope(
        _envelope(
            {"text": "", "parts": [{"media_type": "image/png", "data": DATA, "sha256": DIGEST}]}
        )
    )
    assert envelope is not None
    assert native_runner._observation_parts(envelope["observation"])[0]["sha256"] == DIGEST
    # The fallback text never dumps a part's bytes.
    assert DATA not in native_runner._observation_text(envelope["observation"])
