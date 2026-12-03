"""Images reach every adapter, and a failure inside a stream raises."""

from __future__ import annotations

import json

import httpx
import pytest

from plural.errors import InvalidRequestError, ProviderUnavailable, RateLimitError
from plural.providers.anthropic import AnthropicProvider
from plural.providers.bedrock import BedrockProvider
from plural.providers.google import GoogleProvider
from plural.providers.openai_compatible import OpenAIProvider
from plural.types import ChatRequest, ImageContent, Message

PNG = "data:image/png;base64,iVBORw0KGgo="
OPENAI_SHAPE = {
    "role": "user",
    "content": [
        {"type": "text", "text": "What is this?"},
        {"type": "image_url", "image_url": {"url": PNG, "detail": "low"}},
    ],
}


def request(model: str, message: dict | None = None) -> ChatRequest:
    return ChatRequest(model=model, messages=[Message.model_validate(message or OPENAI_SHAPE)])


def test_an_openai_image_part_validates_as_is() -> None:
    part = Message.model_validate(OPENAI_SHAPE).content[1]

    assert isinstance(part, ImageContent)
    assert (part.url, part.detail) == (PNG, "low")
    assert part.inline() == ("image/png", "iVBORw0KGgo=")


def test_openai_compatible_hosts_get_the_url_nested() -> None:
    provider = OpenAIProvider("key")
    payload = provider._encode_request(request("openai/gpt-5.6-luna"), stream=False)

    assert payload["messages"][0]["content"][1] == {
        "type": "image_url",
        "image_url": {"url": PNG, "detail": "low"},
    }
    provider.close()


def test_anthropic_gets_inline_and_linked_images_in_order() -> None:
    provider = AnthropicProvider("key")
    linked = {
        "role": "user",
        "content": [
            {"type": "image_url", "url": "https://example.com/a.png"},
            {"type": "text", "text": "and"},
            {"type": "image_url", "url": PNG},
        ],
    }
    payload = provider._encode_request(request("anthropic/claude-haiku-4-5", linked), stream=False)

    assert payload["messages"][0]["content"] == [
        {"type": "image", "source": {"type": "url", "url": "https://example.com/a.png"}},
        {"type": "text", "text": "and"},
        {
            "type": "image",
            "source": {"type": "base64", "media_type": "image/png", "data": "iVBORw0KGgo="},
        },
    ]
    provider.close()


def test_gemini_gets_inline_data_and_refuses_a_link() -> None:
    provider = GoogleProvider("key")
    parts = provider._encode_request(request("google/gemini-3.7-flash"))["contents"][0]["parts"]

    assert parts == [
        {"text": "What is this?"},
        {"inlineData": {"mimeType": "image/png", "data": "iVBORw0KGgo="}},
    ]
    linked = {"role": "user", "content": [{"type": "image_url", "url": "https://x/a.png"}]}
    with pytest.raises(InvalidRequestError) as caught:
        provider._encode_request(request("google/gemini-3.7-flash", linked))
    assert caught.value.status_code == 400
    provider.close()


def test_bedrock_gets_image_bytes_and_refuses_a_link() -> None:
    provider = BedrockProvider("key")
    content = provider._encode_request(request("openai/gpt-5.6-luna"))["messages"][0]["content"]

    assert content == [
        {"text": "What is this?"},
        {"image": {"format": "png", "source": {"bytes": "iVBORw0KGgo="}}},
    ]
    linked = {"role": "user", "content": [{"type": "image_url", "url": "https://x/a.png"}]}
    with pytest.raises(InvalidRequestError):
        provider._encode_request(request("openai/gpt-5.6-luna", linked))
    provider.close()


def _streaming(body: str) -> OpenAIProvider:
    provider = OpenAIProvider("key", transport="chat")
    transport = httpx.MockTransport(lambda _req: httpx.Response(200, text=body))
    provider._client = httpx.Client(base_url=provider.config.base_url, transport=transport)
    return provider


@pytest.mark.parametrize(
    ("code", "error"),
    [("502", ProviderUnavailable), ("429", RateLimitError), (None, ProviderUnavailable)],
)
def test_an_error_inside_a_stream_raises(code: str | None, error: type) -> None:
    failure = {"error": {"message": "upstream went away", "type": "upstream_error", "code": code}}
    body = (
        'data: {"id":"c","model":"m","choices":[{"delta":{"content":"Hel"}}]}\n\n'
        f"data: {json.dumps(failure)}\n\n"
        "data: [DONE]\n\n"
    )
    provider = _streaming(body)

    chunks = provider.stream(request("openai/gpt-5.6-luna"))
    assert next(chunks).delta.content == "Hel"
    with pytest.raises(error):
        next(chunks)
    provider.close()
