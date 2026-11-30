"""A Trial's model usage, as the gateway metered it and as the Harness reported it.

On a recorded run every model call goes through the gateway on the Trial's own
key, and the gateway logs each one with its tokens and its price. That log is the
Trial's usage and cost. A Harness's own report (Claude Code's result event,
Codex's ``turn.completed`` usage) is kept only as a cross-check: where the two
disagree, the Trial carries an integrity finding, never a different number.
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from plural.jobs import IntegrityFinding
from plural.sandbox import DownloadedFile

USAGE_TOLERANCE = 0.01
"""How far the Harness's token total may sit from the gateway's before it is a finding."""


@dataclass(frozen=True)
class GatewayUsage:
    """What the gateway served on one Trial execution's own key."""

    calls: int
    prompt_tokens: int
    completion_tokens: int
    cost_usd: float | None

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens

    @classmethod
    def from_json(cls, value: Any) -> GatewayUsage | None:
        """Read the gateway's per-execution totals; None when they are malformed."""
        if not isinstance(value, Mapping):
            return None
        counts = [_count(value.get(key)) for key in ("calls", "prompt_tokens", "completion_tokens")]
        if any(item is None for item in counts):
            return None
        calls, prompt, completion = (int(item or 0) for item in counts)
        cost = value.get("cost_usd")
        amount = (
            float(cost)
            if isinstance(cost, (int, float))
            and not isinstance(cost, bool)
            and math.isfinite(cost)
            and cost >= 0
            else None
        )
        return cls(calls, prompt, completion, amount)


def reported_usage(artifacts: Sequence[DownloadedFile]) -> Mapping[str, Any] | None:
    """The usage a vendor Harness reported in its ``result.json``, or None."""
    data = next((item.data for item in artifacts if item.path == "result.json"), None)
    if data is None:
        return None
    try:
        result = json.loads(data)
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None
    usage = result.get("usage") if isinstance(result, Mapping) else None
    return usage if isinstance(usage, Mapping) else None


def usage_findings(
    reported: Mapping[str, Any] | None, metered: GatewayUsage | None
) -> tuple[IntegrityFinding, ...]:
    """Where the Harness's own usage report departs from the gateway's log.

    Returns:
        A ``usage_differs`` finding when the token totals disagree by more than
        ``USAGE_TOLERANCE``; empty when either side is missing or they agree.
    """
    if reported is None or metered is None:
        return ()
    tokens = [_count(reported.get(key)) for key in ("input_tokens", "output_tokens")]
    if any(item is None for item in tokens):
        return ()
    claimed = sum(int(item or 0) for item in tokens)
    if abs(claimed - metered.total_tokens) <= USAGE_TOLERANCE * max(metered.total_tokens, 1):
        return ()
    return (
        IntegrityFinding(
            code="usage_differs",
            message=f"The Harness reported {claimed:,} tokens; the gateway metered "
            f"{metered.total_tokens:,} over {metered.calls} call(s) on this Trial's key.",
        ),
    )


def _count(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if not math.isfinite(value) or value < 0:
        return None
    return int(value)


__all__ = ["USAGE_TOLERANCE", "GatewayUsage", "reported_usage", "usage_findings"]
