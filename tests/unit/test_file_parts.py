"""File parts reach every adapter natively, as converted text, or not at all."""

from __future__ import annotations

import base64
import hashlib
import json
from collections.abc import Callable
from typing import Any

import httpx
import pytest

from plural.errors import InvalidRequestError
from plural.files import (
    MAX_BYTES,
    MAX_PDF_PAGES,
    MAX_SHEETS,
    FileRefused,
    fit_files,
    preflight,
)
from plural.providers.anthropic import AnthropicProvider
from plural.providers.azure import AzureOpenAIProvider
from plural.providers.bedrock import BedrockProvider
from plural.providers.google import GoogleProvider
from plural.providers.openai_compatible import FireworksProvider, OpenAIProvider
from plural.providers.openai_responses import OpenAIResponsesProvider
from plural.routing.router import Router
from plural.testing import sample_files
from plural.types import ChatRequest, FileContent, Message, TextContent

SAMPLES = sample_files()


def _openai(provider: Any, request: ChatRequest) -> Any:
    return provider._encode_request(request, stream=False)["messages"][0]["content"]


def _responses(provider: Any, request: ChatRequest) -> Any:
    return provider._encode_request(request, stream=False)["input"][0]["content"]


def _anthropic(provider: Any, request: ChatRequest) -> Any:
    return provider._encode_request(request, stream=False)["messages"][0]["content"]


def _parts(provider: Any, request: ChatRequest) -> Any:
    return provider._encode_request(request)["contents"][0]["parts"]


def _bedrock(provider: Any, request: ChatRequest) -> Any:
    return provider._encode_request(request)["messages"][0]["content"]


ADAPTERS: dict[str, tuple[Callable[[], Any], Callable[[Any, ChatRequest], Any]]] = {
    "openai": (lambda: OpenAIProvider("key", transport="chat"), _openai),
    "openai-responses": (lambda: OpenAIResponsesProvider("key"), _responses),
    "anthropic": (lambda: AnthropicProvider("key"), _anthropic),
    "google": (lambda: GoogleProvider("key"), _parts),
    "bedrock": (lambda: BedrockProvider("key"), _bedrock),
    "fireworks": (lambda: FireworksProvider("key"), _openai),
    "azure": (
        lambda: AzureOpenAIProvider("key", endpoint="https://a.openai.azure.com"),
        _openai,
    ),
}
NATIVE_PDF = {"openai", "openai-responses", "anthropic", "google", "bedrock"}
NATIVE_MEDIA = {"google"}


def expected(adapter: str, sample: str) -> str:
    if sample in ("png", "jpeg"):
        return "native"
    if sample == "pdf":
        return "native" if adapter in NATIVE_PDF else "converted"
    if sample in ("mp4", "mp3"):
        return "native" if adapter in NATIVE_MEDIA else "refused"
    return "converted"


def file_part(sample: str) -> FileContent:
    name, media, data = SAMPLES[sample]
    return FileContent(name=name, media_type=media, data=base64.b64encode(data).decode())


def request(*parts: Any, model: str = "openai/gpt-5.6-luna") -> ChatRequest:
    content = [TextContent(text="Summarize this."), *parts]
    return ChatRequest(model=model, messages=[Message(role="user", content=content)])


def _native_block(adapter: str, encoded: Any, sample: str) -> Any:
    name, media, data = SAMPLES[sample]
    b64 = base64.b64encode(data).decode()
    if adapter == "google":
        return {"inlineData": {"mimeType": media, "data": b64}}
    if sample in ("png", "jpeg"):
        return {
            "openai": {"type": "image_url", "image_url": {"url": f"data:{media};base64,{b64}"}},
            "fireworks": {
                "type": "image_url",
                "image_url": {"url": f"data:{media};base64,{b64}"},
            },
            "azure": {"type": "image_url", "image_url": {"url": f"data:{media};base64,{b64}"}},
            "openai-responses": {
                "type": "input_image",
                "image_url": f"data:{media};base64,{b64}",
            },
            "anthropic": {
                "type": "image",
                "source": {"type": "base64", "media_type": media, "data": b64},
            },
            "bedrock": {
                "image": {"format": media.removeprefix("image/"), "source": {"bytes": b64}}
            },
        }[adapter]
    return {
        "openai": {
            "type": "file",
            "file": {"filename": name, "file_data": f"data:{media};base64,{b64}"},
        },
        "openai-responses": {
            "type": "input_file",
            "filename": name,
            "file_data": f"data:{media};base64,{b64}",
        },
        "anthropic": {
            "type": "document",
            "source": {"type": "base64", "media_type": media, "data": b64},
            "title": name,
        },
        "bedrock": {"document": {"format": "pdf", "name": "report", "source": {"bytes": b64}}},
    }[adapter]


CASES = [(adapter, sample) for adapter in ADAPTERS for sample in SAMPLES]


@pytest.mark.parametrize(("adapter", "sample"), CASES, ids=[f"{a}-{s}" for a, s in CASES])
def test_every_sample_through_every_adapter(adapter: str, sample: str) -> None:
    build, encode = ADAPTERS[adapter]
    provider = build()
    outcome = expected(adapter, sample)
    original = SAMPLES[sample][2]

    if outcome == "refused":
        with pytest.raises(FileRefused) as caught:
            fit_files(request(file_part(sample)), provider.file_kinds)
        assert caught.value.status_code == 415
        provider.close()
        return

    fitted, records = fit_files(request(file_part(sample)), provider.file_kinds)
    (record,) = records
    assert record.handling == outcome
    assert record.sha256 == hashlib.sha256(original).hexdigest()
    assert record.bytes == len(original)
    encoded = encode(provider, fitted)
    flat = json.dumps(encoded)
    if outcome == "native":
        assert record.converted_sha256 is None
        assert _native_block(adapter, encoded, sample) in encoded
    else:
        text = fitted.messages[0].content[1].text
        assert record.converted_sha256 == hashlib.sha256(text.encode()).hexdigest()
        assert record.converter.startswith("plural.files/1")
        assert text.startswith(f'<file name="{SAMPLES[sample][0]}"')
        assert base64.b64encode(original).decode() not in flat
    provider.close()


@pytest.mark.parametrize(
    ("sample", "needles", "pages"),
    [
        ("pdf", ["## Page 3", "Third page"], 3),
        ("docx", ["# Quarterly report", "| North | 120 | 135 |"], None),
        ("xlsx", ["## Sheet: Prices", "pear,2.5", "## Sheet: Notes", "TRUE"], 2),
        ("csv", ["order,qty", "A-2,5"], None),
        ("pptx", ["## Slide 2", "Supplier delays"], 2),
    ],
)
def test_conversion_is_readable_and_deterministic(
    sample: str, needles: list[str], pages: int | None
) -> None:
    first, (record,) = fit_files(request(file_part(sample)), frozenset())
    again, (repeat,) = fit_files(request(file_part(sample)), frozenset())

    text = first.messages[0].content[1].text
    assert all(needle in text for needle in needles)
    assert record.pages == pages
    assert text == again.messages[0].content[1].text
    assert record == repeat


def test_a_native_pdf_records_its_page_count() -> None:
    _, (record,) = fit_files(request(file_part("pdf")), frozenset({"pdf"}))

    assert (record.handling, record.pages, record.kind) == ("native", 3, "pdf")


def test_an_openai_file_part_validates_as_is() -> None:
    name, media, data = SAMPLES["pdf"]
    url = f"data:{media};base64,{base64.b64encode(data).decode()}"
    message = Message.model_validate(
        {
            "role": "user",
            "content": [{"type": "file", "file": {"filename": name, "file_data": url}}],
        }
    )

    part = message.content[0]
    assert isinstance(part, FileContent)
    assert (part.name, part.media_type, part.url) == (name, media, url)


def test_a_file_part_needs_its_bytes_once() -> None:
    with pytest.raises(ValueError):
        FileContent(name="a.pdf", media_type="application/pdf")
    with pytest.raises(ValueError):
        FileContent(data="eA==", url="data:text/plain;base64,eA==")


def test_an_unknown_kind_is_refused_before_any_host() -> None:
    blob = FileContent(name="model.dwg", media_type="image/vnd.dwg", data="eA==")

    with pytest.raises(FileRefused) as caught:
        preflight(request(blob).messages)
    assert caught.value.status_code == 415
    assert isinstance(caught.value, InvalidRequestError)


def test_a_file_over_its_size_cap_is_refused() -> None:
    big = b"a" * (MAX_BYTES["csv"] + 1)
    part = FileContent(name="big.csv", media_type="text/csv", data=base64.b64encode(big).decode())

    with pytest.raises(FileRefused) as caught:
        preflight(request(part).messages)
    assert caught.value.status_code == 413


def test_a_pdf_over_the_page_cap_is_refused() -> None:
    from plural.testing import _pdf

    long = _pdf([f"Page {n}" for n in range(MAX_PDF_PAGES + 1)])
    part = FileContent(
        name="long.pdf", media_type="application/pdf", data=base64.b64encode(long).decode()
    )

    for native in (frozenset({"pdf"}), frozenset()):
        with pytest.raises(FileRefused) as caught:
            fit_files(request(part), native)
        assert caught.value.status_code == 413


def test_a_workbook_over_the_sheet_cap_is_refused() -> None:
    from plural.testing import _rels, _zip

    sheets = "".join(
        f'<sheet name="S{n}" sheetId="{n}" r:id="rId{n}"/>' for n in range(MAX_SHEETS + 1)
    )
    workbook = _zip(
        {
            "xl/workbook.xml": (
                '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
                'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
                f"<sheets>{sheets}</sheets></workbook>"
            ),
            "xl/_rels/workbook.xml.rels": _rels({}),
        }
    )
    part = FileContent(name="wide.xlsx", data=base64.b64encode(workbook).decode())

    with pytest.raises(FileRefused) as caught:
        fit_files(request(part), frozenset())
    assert caught.value.status_code == 413


def test_text_that_is_not_utf8_is_refused() -> None:
    part = FileContent(name="notes.txt", data=base64.b64encode(b"\xff\xfe\x00").decode())

    with pytest.raises(FileRefused) as caught:
        fit_files(request(part), frozenset())
    assert caught.value.status_code == 415


def test_code_is_read_by_its_name() -> None:
    source = b"def add(a, b):\n    return a + b\n"
    part = FileContent(name="add.py", data=base64.b64encode(source).decode())

    fitted, (record,) = fit_files(request(part), frozenset())
    assert record.kind == "text"
    assert "def add(a, b):" in fitted.messages[0].content[1].text


def test_a_blob_reference_needs_the_gateway() -> None:
    part = FileContent(name="a.pdf", url="plural-blob:sha256:" + "0" * 64)

    with pytest.raises(FileRefused) as caught:
        fit_files(request(part), frozenset({"pdf"}))
    assert caught.value.status_code == 400


def test_the_gateway_provider_forwards_file_parts_as_sent() -> None:
    from plural import Client

    client = Client(api_key="pk-test")
    provider = client.router.providers["plural"]
    part = FileContent(name="a.pdf", url="plural-blob:sha256:" + "0" * 64)

    routed, files = client.router._route_request(
        request(part), client.router._routes(request(part))[0], provider, stream=False
    )
    content = provider._encode_request(routed, stream=False)["messages"][0]["content"]
    assert files == []
    assert content[1] == {"type": "file", "name": "a.pdf", "url": part.url}


def _recording_router(provider: Any, seen: list[dict[str, Any]], reply: dict[str, Any]) -> Router:
    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(json.loads(req.content))
        return httpx.Response(200, json=reply)

    transport = httpx.MockTransport(handler)
    provider._client = httpx.Client(base_url=provider.config.base_url, transport=transport)
    return Router({"fireworks": provider}, retry_backoff_s=0)


def test_the_router_records_conversions_on_the_response() -> None:
    seen: list[dict[str, Any]] = []
    reply = {
        "id": "c",
        "model": "deepseek-v4-flash",
        "choices": [{"message": {"role": "assistant", "content": "ok"}}],
        "usage": {"prompt_tokens": 9, "completion_tokens": 1},
    }
    router = _recording_router(FireworksProvider("key"), seen, reply)

    response, _ = router.chat(request(file_part("docx"), model="deepseek/deepseek-v4-flash"))

    (record,) = response.files
    assert (record.kind, record.handling) == ("docx", "converted")
    sent = seen[0]["messages"][0]["content"][1]
    assert sent["type"] == "text" and "| North | 120 | 135 |" in sent["text"]


def test_the_router_refuses_a_file_no_route_can_take() -> None:
    seen: list[dict[str, Any]] = []
    router = _recording_router(FireworksProvider("key"), seen, {})

    with pytest.raises(FileRefused) as caught:
        router.chat(request(file_part("mp3"), model="deepseek/deepseek-v4-flash"))
    assert caught.value.status_code == 415
    assert seen == []
