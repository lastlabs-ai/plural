"""What an Agent has spent against its budget, and the one line it reads.

On the Plural gateway, every completion carries ``usage.plural_budget`` and
``GET /v1/budget`` reports the same, from the key's own spend limit and its
parents'. With no gateway budget, such as offline or in tests, a
:class:`LocalBudget` counts the calls in this process, priced from what the
response reports or the model catalog, so the line and
:class:`BudgetExhausted` behave the same.

A budget is information about spend. It is never a reward or a score.
"""

from __future__ import annotations

import json
import os
import threading
import urllib.error
import urllib.request
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from plural.errors import PluralError

BUDGET_LIMIT_VARIABLE = "PLURAL_BUDGET_LIMIT_USD"
"""The spend limit, in USD, a run with no gateway budget counts against."""
BUDGET_SPENT_VARIABLE = "PLURAL_BUDGET_SPENT_USD"
"""What was already spent against that limit before this process started."""
BUDGET_PRICES_VARIABLE = "PLURAL_BUDGET_PRICES"
"""``{"prompt": usd_per_token, "completion": usd_per_token}`` for a call whose
response reports no cost. Without it, the bundled model catalog prices it."""
BUDGET_EXHAUSTED = "budget_exhausted"
"""The gateway's error type for a key whose budget, or a parent's, is spent."""


@dataclass(frozen=True)
class Budget:
    """What has been spent against the tightest limit that applies.

    Attributes:
        spent_usd: What was spent against ``limit_usd``, or, with no limit,
            today's spend.
        limit_usd: The limit with the least left, or ``None``.
        remaining_usd: What is left of it, never below zero; ``None`` with no
            limit.
    """

    spent_usd: float
    limit_usd: float | None = None
    remaining_usd: float | None = None

    @property
    def exhausted(self) -> bool:
        """Whether a limit applies and nothing is left of it."""
        return self.remaining_usd is not None and self.remaining_usd <= 0

    def line(self) -> str:
        """The one line an Agent reads about its spend.

        Returns:
            ``Budget: $SPENT of $LIMIT used today.``, or without a limit,
            ``Budget: $SPENT used today.``

        Examples:
            >>> Budget(spent_usd=1.82, limit_usd=5.0, remaining_usd=3.18).line()
            'Budget: $1.82 of $5.00 used today.'
        """
        if self.limit_usd is None:
            return f"Budget: ${self.spent_usd:.2f} used today."
        return f"Budget: ${self.spent_usd:.2f} of ${self.limit_usd:.2f} used today."

    def plus(self, cost_usd: float) -> Budget:
        """Add spend the gateway has not seen, such as a priced tool's call.

        Returns:
            This budget with ``cost_usd`` more spent.
        """
        if cost_usd <= 0:
            return self
        remaining = None if self.remaining_usd is None else max(self.remaining_usd - cost_usd, 0.0)
        return Budget(
            spent_usd=self.spent_usd + cost_usd,
            limit_usd=self.limit_usd,
            remaining_usd=remaining,
        )

    def as_dict(self) -> dict[str, float | None]:
        """Serialize the budget.

        Returns:
            ``{spent_usd, limit_usd, remaining_usd}``, as the gateway reports it.
        """
        return {
            "spent_usd": self.spent_usd,
            "limit_usd": self.limit_usd,
            "remaining_usd": self.remaining_usd,
        }

    @classmethod
    def from_payload(cls, value: Any) -> Budget | None:
        """Read a ``plural_budget`` block.

        Returns:
            The budget, or ``None`` when ``value`` is not one.
        """
        if not isinstance(value, Mapping):
            return None
        spent = _usd(value.get("spent_usd"))
        if spent is None:
            return None
        return cls(
            spent_usd=spent,
            limit_usd=_usd(value.get("limit_usd")),
            remaining_usd=_usd(value.get("remaining_usd")),
        )


class BudgetExhausted(PluralError):
    """A model call refused because the Agent's budget, or a parent's, is spent.

    The Agent's current action ends cleanly; the episode stops with
    ``budget_exhausted``, an infrastructure stop that is never the Agent's
    failure.
    """

    def __init__(self, message: str, *, budget: Budget | None = None, **kwargs: Any) -> None:
        super().__init__(message, status_code=kwargs.pop("status_code", 402), **kwargs)
        self.budget = budget


def _usd(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def exhausted_error(detail: str | Mapping[str, Any]) -> BudgetExhausted | None:
    """Read a gateway 402 body.

    Returns:
        The :class:`BudgetExhausted` it describes, or ``None`` for another 402.
    """
    try:
        body = json.loads(detail) if isinstance(detail, str) else detail
    except ValueError:
        return None
    error = body.get("error") if isinstance(body, Mapping) else None
    if not isinstance(error, Mapping):
        return None
    if BUDGET_EXHAUSTED not in (error.get("type"), error.get("code")):
        return None
    return BudgetExhausted(
        str(error.get("message") or "Budget exhausted"),
        budget=Budget.from_payload(error.get("plural_budget")),
    )


class LocalBudget:
    """Spend counted in this process, for a run with no gateway budget.

    A child's spend counts toward its parent and every budget above, as a
    child key's does on the gateway. Thread-safe.
    """

    def __init__(
        self,
        limit_usd: float | None,
        spent_usd: float = 0.0,
        *,
        parent: LocalBudget | None = None,
    ) -> None:
        self.limit_usd = limit_usd
        self._spent = float(spent_usd)
        self._parent = parent
        self._lock = threading.Lock()

    @classmethod
    def from_environment(cls, environ: Mapping[str, str] | None = None) -> LocalBudget | None:
        """Read :data:`BUDGET_LIMIT_VARIABLE` and :data:`BUDGET_SPENT_VARIABLE`.

        Returns:
            The budget they set, or ``None`` without a limit.
        """
        values = os.environ if environ is None else environ
        raw = values.get(BUDGET_LIMIT_VARIABLE)
        if not raw:
            return None
        try:
            limit = float(raw)
            spent = float(values.get(BUDGET_SPENT_VARIABLE) or 0)
        except ValueError:
            return None
        return cls(limit, spent)

    @property
    def spent_usd(self) -> float:
        """What this budget and its children have spent."""
        with self._lock:
            return self._spent

    def charge(self, cost_usd: float) -> None:
        """Count ``cost_usd`` against this budget and every one above it."""
        if cost_usd <= 0:
            return
        node: LocalBudget | None = self
        while node is not None:
            with node._lock:
                node._spent += cost_usd
            node = node._parent

    def child(self, limit_usd: float | None = None) -> LocalBudget:
        """Make a sub-agent's budget.

        Returns:
            A budget that draws on this one, with its own limit if given.
        """
        return LocalBudget(limit_usd, parent=self)

    def snapshot(self) -> Budget:
        """Read the budget now.

        Returns:
            The tightest limit among this budget and its parents, and its spend.
        """
        best: Budget | None = None
        node: LocalBudget | None = self
        while node is not None:
            if node.limit_usd is not None:
                spent = node.spent_usd
                remaining = max(node.limit_usd - spent, 0.0)
                if best is None or remaining < (best.remaining_usd or 0.0):
                    best = Budget(spent, node.limit_usd, remaining)
            node = node._parent
        return best or Budget(self.spent_usd)

    def check(self) -> None:
        """Raise :class:`BudgetExhausted` when nothing is left.

        Raises:
            BudgetExhausted: The tightest limit is spent.
        """
        budget = self.snapshot()
        if budget.exhausted:
            raise BudgetExhausted(
                f"Budget exhausted: ${budget.spent_usd:.2f} of ${budget.limit_usd or 0:.2f} spent.",
                budget=budget,
            )


def catalog_cost(model: str, usage: Mapping[str, Any] | None) -> float | None:
    """Price a call from :data:`BUDGET_PRICES_VARIABLE` or the model catalog.

    Returns:
        The cost in USD, or ``None`` when the call or the model is unpriced.
    """
    from plural.catalog.models import ModelCatalog, estimate_cost
    from plural.types import Usage
    from plural.usage import normalize_usage

    counts = normalize_usage(usage)
    if counts.input_tokens is None and counts.output_tokens is None:
        return None
    prompt, completion = counts.input_tokens or 0, counts.output_tokens or 0
    prices = _declared_prices()
    if prices is not None:
        return prompt * prices[0] + completion * prices[1]
    spec = _catalog(ModelCatalog).get(model)
    return estimate_cost(Usage.from_counts(prompt, completion), spec)


def catalog_prices(model: str) -> str | None:
    """The value of :data:`BUDGET_PRICES_VARIABLE` for ``model``, from the model catalog.

    A Harness that can't read the catalog, such as the native loop, prices a
    call whose response reports no cost from it.

    Returns:
        ``{"prompt": usd_per_token, "completion": usd_per_token}`` as JSON, or
        ``None`` when the catalog doesn't price the model.
    """
    from plural.catalog.models import ModelCatalog, estimate_cost
    from plural.types import Usage

    spec = _catalog(ModelCatalog).get(model)
    prompt = estimate_cost(Usage.from_counts(1_000_000, 0), spec)
    completion = estimate_cost(Usage.from_counts(0, 1_000_000), spec)
    if prompt is None or completion is None:
        return None
    return json.dumps({"prompt": prompt / 1_000_000, "completion": completion / 1_000_000})


_CATALOG: list[Any] = []


def _catalog(factory: Any) -> Any:
    if not _CATALOG:
        _CATALOG.append(factory())
    return _CATALOG[0]


def _declared_prices() -> tuple[float, float] | None:
    raw = os.environ.get(BUDGET_PRICES_VARIABLE)
    if not raw:
        return None
    try:
        prices = json.loads(raw)
        return float(prices["prompt"]), float(prices["completion"])
    except (ValueError, KeyError, TypeError):
        return None


def call_cost(response: Mapping[str, Any], model: str) -> float | None:
    """Read what one completion cost.

    Returns:
        The cost the response reports, else its catalog price, else ``None``.
    """
    usage = response.get("usage")
    usage = usage if isinstance(usage, Mapping) else {}
    for value in (usage.get("cost"), usage.get("cost_usd"), response.get("cost")):
        cost = _usd(value)
        if cost is not None:
            return cost
    return catalog_cost(model, usage)


def _request(
    url: str, key: str, *, body: dict[str, Any] | None = None, timeout: float = 10.0
) -> dict[str, Any]:
    request = urllib.request.Request(
        url,
        data=None if body is None else json.dumps(body).encode(),
        headers={
            "Authorization": f"Bearer {key}",
            **({"Content-Type": "application/json"} if body is not None else {}),
        },
        method="GET" if body is None else "POST",
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310
        payload = json.loads(response.read().decode("utf-8"))
    if not isinstance(payload, dict):
        raise PluralError("model gateway returned a non-object response")
    return payload


def gateway_budget(base_url: str, key: str, *, timeout: float = 10.0) -> Budget | None:
    """Ask the gateway for ``key``'s budget (``GET /v1/budget``).

    Returns:
        The budget, or ``None`` from a gateway without budgets.
    """
    try:
        payload = _request(f"{base_url.rstrip('/')}/budget", key, timeout=timeout)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return None
        raise
    return Budget.from_payload(payload)


def mint_child_key(
    base_url: str,
    key: str,
    name: str,
    *,
    ttl_seconds: int | None = None,
    timeout: float = 10.0,
) -> tuple[str, Budget | None]:
    """Mint a sub-agent's key, which draws on ``key``'s budget.

    Returns:
        The child key and the budget it draws on. The key is a secret: pass it
        to the sub-agent and nowhere else.
    """
    body: dict[str, Any] = {"name": name}
    if ttl_seconds is not None:
        body["ttl_seconds"] = ttl_seconds
    payload = _request(f"{base_url.rstrip('/')}/budget/child-keys", key, body=body, timeout=timeout)
    raw = payload.get("key")
    if not isinstance(raw, str) or not raw:
        raise PluralError("model gateway minted no child key")
    return raw, Budget.from_payload(payload.get("budget"))


__all__ = [
    "BUDGET_EXHAUSTED",
    "BUDGET_LIMIT_VARIABLE",
    "BUDGET_PRICES_VARIABLE",
    "BUDGET_SPENT_VARIABLE",
    "catalog_prices",
    "Budget",
    "BudgetExhausted",
    "LocalBudget",
    "call_cost",
    "catalog_cost",
    "exhausted_error",
    "gateway_budget",
    "mint_child_key",
]
