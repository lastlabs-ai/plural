from __future__ import annotations

import json

from plural.execution.metering import GatewayUsage, reported_usage, usage_findings
from plural.harness.vendor_adapter import _reported_usage
from plural.sandbox import DownloadedFile


def test_gateway_totals_read_from_the_api() -> None:
    usage = GatewayUsage.from_json(
        {"calls": 3, "prompt_tokens": 900, "completion_tokens": 100, "cost_usd": 0.002}
    )
    assert usage == GatewayUsage(3, 900, 100, 0.002)
    assert usage.total_tokens == 1_000
    assert GatewayUsage.from_json({"calls": 3, "prompt_tokens": 9}) is None
    assert GatewayUsage.from_json({"calls": 1, "prompt_tokens": 1, "completion_tokens": 1}) == (
        GatewayUsage(1, 1, 1, None)
    )


def test_a_harness_report_that_departs_from_the_gateway_is_a_finding() -> None:
    metered = GatewayUsage(calls=2, prompt_tokens=1_000, completion_tokens=200, cost_usd=0.01)
    assert usage_findings({"input_tokens": 1_000, "output_tokens": 205}, metered) == ()
    (finding,) = usage_findings({"input_tokens": 400, "output_tokens": 50}, metered)
    assert finding.code == "usage_differs"
    assert "450" in finding.message and "1,200" in finding.message
    assert usage_findings(None, metered) == ()
    assert usage_findings({"input_tokens": 1}, None) == ()


def test_the_reported_usage_is_read_from_result_json() -> None:
    result = {"response": "ok", "usage": {"input_tokens": 5, "output_tokens": 1}}
    files = [DownloadedFile(path="result.json", data=json.dumps(result).encode())]
    assert reported_usage(files) == {"input_tokens": 5, "output_tokens": 1}
    assert reported_usage([]) is None


def test_claude_code_reports_every_model_it_called() -> None:
    stdout = "\n".join(
        json.dumps(event)
        for event in (
            {"type": "assistant", "message": {"usage": {"input_tokens": 3}}},
            {
                "type": "result",
                "result": "done",
                "total_cost_usd": 0.0188,
                "usage": {"input_tokens": 10, "output_tokens": 5},
                "modelUsage": {
                    "claude-haiku-4-5": {
                        "inputTokens": 100,
                        "outputTokens": 40,
                        "cacheReadInputTokens": 900,
                        "cacheCreationInputTokens": 50,
                    },
                    "claude-haiku-4-5-side": {"inputTokens": 20, "outputTokens": 2},
                },
            },
        )
    )
    assert _reported_usage("claude-code", stdout) == {
        "input_tokens": 1_070,
        "output_tokens": 42,
        "cost_usd": 0.0188,
    }
    without_models = stdout.replace('"modelUsage"', '"other"')
    assert _reported_usage("claude-code", without_models) == {
        "input_tokens": 10,
        "output_tokens": 5,
        "cost_usd": 0.0188,
    }


def test_codex_reports_each_turns_usage() -> None:
    stdout = "\n".join(
        json.dumps(event)
        for event in (
            {"type": "turn.completed", "usage": {"input_tokens": 300, "output_tokens": 20}},
            {"type": "item.completed", "item": {"text": "ok"}},
            {"type": "turn.completed", "usage": {"input_tokens": 500, "output_tokens": 30}},
        )
    )
    assert _reported_usage("codex", stdout) == {"input_tokens": 800, "output_tokens": 50}
    assert _reported_usage("codex", "not json") is None
    assert _reported_usage("claude-code", "not json") is None
