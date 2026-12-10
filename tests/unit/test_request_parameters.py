"""Which hosts honour ``seed`` and ``response_format``, as each adapter sends them.

Every adapter carries ``response_format``: OpenAI-compatible hosts and Gemini
natively, Anthropic and Bedrock as a forced tool. ``seed`` reaches OpenAI
(over chat completions), every OpenAI-compatible host, and Gemini; Anthropic
and Bedrock Converse have no seed, so they never send it.
"""

from __future__ import annotations

import json
from typing import Any

from plural.providers.anthropic import AnthropicProvider
from plural.providers.bedrock import BedrockProvider
from plural.providers.google import GoogleProvider
from plural.providers.openai_compatible import OpenAIProvider
from plural.providers.openai_responses import OpenAIResponsesProvider
from plural.types import ChatRequest, Message, ResponseFormat

SCHEMA = {
    "name": "quote",
    "schema": {
        "type": "object",
        "properties": {"quote_total": {"type": "number"}},
        "required": ["quote_total"],
    },
}


def _request(model: str) -> ChatRequest:
    return ChatRequest(
        model=model,
        messages=[Message(role="user", content="Quote it.")],
        seed=7,
        response_format=ResponseFormat(type="json_schema", json_schema=SCHEMA),
    )


def _encoded() -> dict[str, dict[str, Any]]:
    openai = OpenAIProvider("key", transport="chat")
    anthropic = AnthropicProvider("key")
    google = GoogleProvider("key")
    bedrock = BedrockProvider("key")
    try:
        return {
            "openai": openai._encode_request(_request("openai/gpt-5.6-luna"), stream=False),
            "anthropic": anthropic._encode_request(
                _request("anthropic/claude-haiku-4-5"), stream=False
            ),
            "google": google._encode_request(_request("google/gemini-3.7-flash")),
            "bedrock": bedrock._encode_request(_request("openai/gpt-5.6-luna")),
        }
    finally:
        for provider in (openai, anthropic, google, bedrock):
            provider.close()


def test_response_format_reaches_every_adapter() -> None:
    for host, payload in _encoded().items():
        assert "quote_total" in json.dumps(payload), host


def test_seed_reaches_the_hosts_that_take_one_and_no_other() -> None:
    payloads = _encoded()
    assert payloads["openai"]["seed"] == 7
    assert payloads["google"]["generationConfig"]["seed"] == 7
    for host in ("anthropic", "bedrock"):
        assert '"seed"' not in json.dumps(payloads[host]), host
    # OpenAI's Responses endpoint has no seed, so a seeded request goes to chat completions.
    assert not OpenAIResponsesProvider.serves_exactly(_request("openai/gpt-5.6-luna"))
