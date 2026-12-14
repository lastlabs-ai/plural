"""Whether a Trial is Verified, and the three facts underneath.

People see one word: **Verified** or **Not verified**, and Not verified always
says why in plain words and how to fix it. Underneath are three facts, all
from what Plural observed, never from what the Harness or the user reported:

- **Isolation**, could the Agent have cheated during the run (read the answer
  key, the State, the Verifier)? ``sandbox``: a conformant provider, with the
  App host as its own OS user and the network enforced. ``os_user``: separate
  users, but the network wasn't enforced or the provider isn't conformant.
  ``external``: an External Agent, which runs as its own service; the answer
  key, the State and the Verifiers never leave Plural's side.
  ``none``: the ``local`` Runtime, or an App host that shared the Agent's user.
- **Model calls**, does Plural have its own copy of every call?
  ``plural_gateway``: the calls went through Plural's gateway on a key of this
  Trial's own. ``direct``: the user's own keys or endpoint, a local model, an
  External Agent that called its provider itself, or a run that wasn't recorded.
- **Record**, could anyone have changed the results afterwards? ``attested``
  only when pluralintel.com registered the Trial up front, matched its calls
  against the gateway's log, and re-scored its code Verifiers; until then,
  ``unattested``.

A Trial is Verified with ``sandbox``, ``os_user`` or ``external``,
``plural_gateway`` and ``attested``. Publishing needs ``sandbox`` itself. Every
fact below its top value carries a reason, worded as what happened and, in
brackets, the fix.

**Verified (open network).** On an ``open`` network with a ``deny`` list, a
Trial gets ``sandbox`` only when the deny list was enforced in its sandbox, the
provider passed the suite and its open-network checks (NET-4, NET-5), and the
App host signed its report; and ``plural_gateway`` only when the deny list
includes ``model_providers``, it was enforced, no provider key was in the
Agent's environment, and the gateway logged the calls. Everything else
Verified needs still applies. Its badge reads ``Verified (open network)``.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any, Literal

from plural.common import FrozenModel

Isolation = Literal["sandbox", "os_user", "external", "none"]
ModelCalls = Literal["plural_gateway", "direct"]
Record = Literal["attested", "unattested"]
ConformanceStatus = Literal["passed", "failed", "missing"]
LABELS = ("isolation", "model_calls", "record")
ISOLATED: frozenset[str] = frozenset({"sandbox", "os_user", "external"})
"""The isolation values that count toward Verified."""
FALLBACK_PLACEMENT = "fallback_from"
"""The ``placement`` key a Runtime carries when a run moved it to ``local``."""
OPEN_NETWORK = "open"
MODEL_PROVIDERS = "model_providers"
VERIFIED = "Verified"
VERIFIED_OPEN = "Verified (open network)"


class TrustFacts(FrozenModel):
    """What the engine observed about where and how a Trial ran.

    Attributes:
        provider: Sandbox provider name, such as ``"daytona"``.
        app_isolation: ``"os_user"`` or ``"none"``; ``None`` when the App
            host never started, or never runs: an External Agent in an
            Environment with no Apps.
        network: The network mode the sandbox was created with.
        image_identity: The image or snapshot the sandbox started from, as the
            provider reported it.
        image_pinned: Whether that identity names exactly one image, such as a
            digest or an immutable snapshot.
        snapshot: The snapshot name, when one was used.
        conformance: Whether the provider passed the conformance suite at this
            provider version: ``"passed"``, ``"failed"``, or ``"missing"``.
        conformance_failures: Check ids that failed, such as ``("NET-2",)``.
        host_report_signed: Whether the App host's report carried this
            Trial's signature; ``None`` when it never finished one.
        gateway_log: Whether Plural's gateway logged this Trial's calls on a
            key of its own, as it does for a recorded run. For an External
            Agent, only when the gateway logged at least one call on it.
        own_endpoint: Whether the Agent called its own endpoint: the user's
            provider keys, or a local or self-hosted model.
        external: Whether the Agent is an External Agent, which runs as its
            own service and calls models itself.
        custom_harness: Whether the Agent ran a project's own Harness code,
            which could call a model directly where the network was open.
        docker_missing: Whether the run asked for Docker but fell back to the
            ``local`` Runtime because Docker wasn't running.
        own_credentials: ``"key"`` when the model calls used the user's own
            provider key, ``"account"`` when a Harness signed in to the user's
            own provider account; ``None`` otherwise.
        model_vendor: The model's vendor, such as ``"openai"``, for naming
            the user's own key.
        denied_hosts: An ``open`` network's deny list as the Runtime wrote
            it, groups such as ``model_providers`` unexpanded.
        egress_enforced: Whether the deny list was enforced in this Trial's
            sandbox; ``None`` when there was none to enforce.
        open_network_conformance: Whether the provider passed the suite and
            the open-network checks (NET-4, NET-5) at this provider version.
        provider_key_exposed: Whether a model provider's key was in the
            Agent's environment.
    """

    provider: str
    app_isolation: Literal["os_user", "none"] | None = None
    network: str = "public"
    image_identity: str | None = None
    image_pinned: bool = False
    snapshot: str | None = None
    conformance: ConformanceStatus = "missing"
    conformance_failures: tuple[str, ...] = ()
    host_report_signed: bool | None = None
    gateway_log: bool = False
    own_endpoint: bool = False
    external: bool = False
    custom_harness: bool = False
    docker_missing: bool = False
    own_credentials: Literal["key", "account"] | None = None
    model_vendor: str | None = None
    denied_hosts: tuple[str, ...] = ()
    egress_enforced: bool | None = None
    open_network_conformance: ConformanceStatus = "missing"
    provider_key_exposed: bool = False


class TrustLabels(FrozenModel):
    """A Trial's three facts, and why each is below its top value.

    Attributes:
        isolation: ``sandbox``, ``os_user``, ``external`` or ``none``.
        model_calls: ``plural_gateway`` or ``direct``.
        record: ``attested`` or ``unattested``.
        reasons: Per label (``isolation``, ``model_calls``, ``record``), one
            line per fact that kept it below its top value.
        facts: The facts the labels were computed from.
    """

    isolation: Isolation
    model_calls: ModelCalls
    record: Record = "unattested"
    reasons: dict[str, tuple[str, ...]]
    facts: TrustFacts

    @property
    def open_network(self) -> bool:
        """Whether the Trial ran on an ``open`` network, which its Verified badge says."""
        return self.facts.network == OPEN_NETWORK


def _isolation(facts: TrustFacts) -> tuple[Isolation, list[str]]:
    if facts.external:
        return "external", []
    shared: list[str] = []
    if facts.docker_missing:
        shared.append("Docker isn't running (start Docker to verify)")
    elif facts.provider == "local":
        shared.append(
            "ran on the local Runtime, under your own user account with no sandbox "
            "(use Docker to verify)"
        )
    if facts.app_isolation == "none" and facts.provider != "local":
        shared.append(
            "the Agent shared an OS user with the Apps and Verifiers "
            "(remove isolation: best_effort to verify)"
        )
    elif facts.app_isolation is None:
        shared.append("the Apps never started, so Plural couldn't check isolation")
    if shared:
        return "none", shared
    open_: list[str] = []
    if facts.network == "public":
        open_.append("the internet was open during the episode (set network: allowlist to publish)")
    elif facts.network == OPEN_NETWORK:
        open_.extend(_open_network_isolation(facts))
    elif facts.network not in {"no-network", "allowlist"}:
        open_.append(
            f"{facts.provider} doesn't enforce network {facts.network!r} "
            "(use allowlist or no-network to publish)"
        )
    if facts.conformance == "missing":
        open_.append(
            f"{facts.provider} has no conformance report "
            "(run plural runtime doctor --conformance to publish)"
        )
    elif facts.conformance == "failed":
        failed = ", ".join(facts.conformance_failures) or "some checks"
        open_.append(f"{facts.provider} failed conformance: {failed} (fix it to publish)")
    return ("os_user", open_) if open_ else ("sandbox", [])


def _open_network_isolation(facts: TrustFacts) -> list[str]:
    reasons: list[str] = []
    if not facts.denied_hosts:
        reasons.append(
            "the network was open with nothing denied (deny model_providers, or use allowlist)"
        )
    elif facts.egress_enforced is not True:
        reasons.append(
            f"{facts.provider} didn't enforce the deny list in the sandbox "
            "(use a Runtime that can, or use allowlist)"
        )
    if facts.open_network_conformance == "missing":
        reasons.append(
            f"{facts.provider} has no open-network conformance checks "
            "(run plural runtime doctor --conformance to verify)"
        )
    elif facts.open_network_conformance == "failed":
        reasons.append(
            f"{facts.provider} failed the open-network conformance checks (fix them to verify)"
        )
    if facts.host_report_signed is not True:
        reasons.append("the App host's report wasn't signed, so an open network can't be verified")
    return reasons


def _open_network_calls(facts: TrustFacts) -> list[str]:
    reasons: list[str] = []
    if MODEL_PROVIDERS not in facts.denied_hosts:
        reasons.append(
            "the open network didn't deny model_providers, so the Agent could call a "
            "provider directly (add model_providers to deny to verify)"
        )
    elif facts.egress_enforced is not True:
        reasons.append(
            "the deny list wasn't enforced, so the Agent could call a provider directly "
            "(use a Runtime that enforces it to verify)"
        )
    if facts.provider_key_exposed:
        reasons.append(
            "a model provider's key was in the Agent's environment "
            "(remove it from the Agent's secrets to verify)"
        )
    return reasons


VENDOR_NAMES = {
    "openai": "OpenAI",
    "anthropic": "Anthropic",
    "google": "Google",
    "xai": "xAI",
    "deepseek": "DeepSeek",
    "mistral": "Mistral",
    "meta": "Meta",
    "moonshot": "Moonshot",
    "qwen": "Qwen",
    "zhipu": "Zhipu",
    "groq": "Groq",
    "together": "Together",
    "fireworks": "Fireworks",
    "azure": "Azure",
    "bedrock": "Bedrock",
}
NOT_RECORDED = (
    "not recorded (run plural auth login in a project bound to pluralintel.com to verify)"
)
OWN_PROVIDER = (
    "model calls went directly to your provider (route them through Plural's gateway to verify)"
)


def _model_calls(facts: TrustFacts) -> tuple[ModelCalls, list[str]]:
    reasons: list[str] = []
    vendor = VENDOR_NAMES.get(facts.model_vendor or "", facts.model_vendor or "provider")
    if facts.external and not facts.gateway_log:
        reasons.append(OWN_PROVIDER)
    if facts.own_endpoint:
        reasons.append("ran with your own model endpoint (use a catalog model to verify)")
    if facts.own_credentials == "key":
        reasons.append(f"ran with your own {vendor} key (sign in with plural auth login to verify)")
    elif facts.own_credentials == "account":
        reasons.append(
            f"ran signed in to your own {vendor} account (use auth: environment to verify)"
        )
    if facts.network == OPEN_NETWORK:
        reasons.extend(_open_network_calls(facts))
    elif facts.provider_key_exposed and facts.network == "public":
        reasons.append(
            "a model provider's key was in the Agent's environment on an open internet "
            "(remove it from the Agent's secrets to verify)"
        )
    if facts.custom_harness and facts.network not in {"no-network", "allowlist", OPEN_NETWORK}:
        reasons.append(
            "your Harness could call models directly over the open internet "
            "(set network: allowlist to verify)"
        )
    if not facts.gateway_log and not reasons:
        reasons.append(NOT_RECORDED)
    return ("direct", reasons) if reasons else ("plural_gateway", [])


def trust_labels(facts: TrustFacts, *, record: tuple[str, ...] = ()) -> TrustLabels:
    """Compute a Trial's labels from what the engine observed.

    Args:
        facts: What the engine observed about the Trial.
        record: Why the record isn't attested yet. The hosted platform decides
            ``attested``; the SDK alone never does.

    Returns:
        The labels, with a reason for each fact that kept one below its top value.

    Examples:
        >>> facts = TrustFacts(
        ...     provider="daytona",
        ...     app_isolation="os_user",
        ...     network="allowlist",
        ...     conformance="passed",
        ...     host_report_signed=True,
        ...     gateway_log=True,
        ... )
        >>> labels = trust_labels(facts)
        >>> (labels.isolation, labels.model_calls, labels.record)
        ('sandbox', 'plural_gateway', 'unattested')
        >>> trust_labels(TrustFacts(provider="local", app_isolation="none")).isolation
        'none'
    """
    isolation, isolated_because = _isolation(facts)
    calls, calls_because = _model_calls(facts)
    unattested = list(record)
    if facts.host_report_signed is False:
        unattested.append("the App host's report wasn't signed, so the results could be edited")
    elif facts.host_report_signed is None and not (facts.external and facts.app_isolation is None):
        unattested.append("the App host didn't finish its report")
    if not unattested:
        unattested.append(AWAITING if facts.gateway_log else NOT_RECORDED)
    return TrustLabels(
        isolation=isolation,
        model_calls=calls,
        record="unattested",
        reasons={
            "isolation": tuple(isolated_because),
            "model_calls": tuple(calls_because),
            "record": tuple(unattested),
        },
        facts=facts,
    )


AWAITING = "waiting for Plural's checks"


def attested(labels: TrustLabels) -> TrustLabels:
    """The labels with the record attested, once every hosted check passed.

    Returns:
        A copy whose ``record`` is ``attested`` and has no reasons.
    """
    return labels.model_copy(
        update={"record": "attested", "reasons": {**labels.reasons, "record": ()}}
    )


def label_counts(items: Iterable[TrustLabels | None]) -> dict[str, dict[str, int]]:
    """How many Trials carry each value of each label; ``unknown`` without labels.

    Returns:
        Per label, a count per value.
    """
    counts: dict[str, dict[str, int]] = {label: {} for label in LABELS}
    for item in items:
        for label in LABELS:
            value = str(getattr(item, label)) if item is not None else "unknown"
            counts[label][value] = counts[label].get(value, 0) + 1
    return counts


def verified(labels: TrustLabels | None) -> bool:
    """Whether a Trial is Verified: isolated, through Plural's gateway, and attested.

    Returns:
        True with ``sandbox``, ``os_user`` or ``external``, ``plural_gateway``
        and ``attested``. On an open network only ``sandbox`` counts: below it,
        some open-network condition failed.
    """
    return (
        labels is not None
        and _isolated(labels.isolation, open_network=labels.open_network)
        and labels.model_calls == "plural_gateway"
        and labels.record == "attested"
    )


def _isolated(isolation: str | None, *, open_network: bool) -> bool:
    return isolation == "sandbox" if open_network else isolation in ISOLATED


def reasons_against(
    isolation: str | None,
    model_calls: str | None,
    record: str | None,
    reasons: Mapping[str, Iterable[str]],
    *,
    open_network: bool = False,
) -> tuple[str, ...]:
    """Why three facts don't make a Trial Verified; empty when they do.

    Only facts below what Verified needs contribute: an ``os_user`` Trial's
    isolation reasons matter for publishing, not here. On an open network
    Verified needs ``sandbox``, so its isolation reasons always count.

    Returns:
        One line per reason, without repeats.
    """
    lines: list[str] = []
    if not _isolated(isolation, open_network=open_network):
        lines.extend(
            reasons.get("isolation", ()) or ["Plural didn't observe the Trial's isolation"]
        )
    if model_calls != "plural_gateway":
        lines.extend(reasons.get("model_calls", ()) or ["Plural has no copy of the model calls"])
    if record != "attested":
        lines.extend(reasons.get("record", ()) or [AWAITING])
    return tuple(dict.fromkeys(lines))


def why_not_verified(labels: TrustLabels | None) -> tuple[str, ...]:
    """Why a Trial isn't Verified, in plain words with the fix; empty when it is.

    Returns:
        One line per reason, without repeats.
    """
    if labels is None:
        return ("the Trial stopped before it started, so Plural observed nothing",)
    return reasons_against(
        labels.isolation,
        labels.model_calls,
        labels.record,
        labels.reasons,
        open_network=labels.open_network,
    )


def badge(labels: TrustLabels | None) -> str:
    """The one-word answer: ``Verified``, or ``Not verified: <why>``.

    Returns:
        The badge text.
    """
    reasons = why_not_verified(labels)
    if reasons:
        return "Not verified: " + "; ".join(reasons)
    return VERIFIED_OPEN if labels is not None and labels.open_network else VERIFIED


def verification_counts(items: Iterable[TrustLabels | None]) -> dict[str, Any]:
    """How many Trials are Verified, and how often each reason kept one from it.

    Returns:
        ``{"verified": n, "not_verified": n, "open_network": n, "reasons": {reason: n}}``,
        where ``open_network`` counts the Verified Trials that ran on an open network.
    """
    counts: dict[str, Any] = {"verified": 0, "not_verified": 0, "open_network": 0, "reasons": {}}
    for item in items:
        reasons = why_not_verified(item)
        counts["not_verified" if reasons else "verified"] += 1
        if not reasons and item is not None and item.open_network:
            counts["open_network"] += 1
        for reason in reasons:
            counts["reasons"][reason] = counts["reasons"].get(reason, 0) + 1
    return counts


def verification_text(counts: Mapping[str, Any]) -> str:
    """A Job's badge in one line, such as ``Verified`` or ``Not verified: 1 of 3 ...``.

    Returns:
        The line, empty with no Trials.
    """
    verified_, missing = int(counts.get("verified") or 0), int(counts.get("not_verified") or 0)
    if not verified_ + missing:
        return ""
    if not missing:
        return VERIFIED_OPEN if counts.get("open_network") else VERIFIED
    reasons = counts.get("reasons") or {}
    why = "; ".join(
        reason if missing == count else f"{reason} ({count} of {missing})"
        for reason, count in sorted(reasons.items(), key=lambda item: -item[1])
    )
    total = verified_ + missing
    head = "Not verified" if not verified_ else f"Not verified: {missing} of {total} Trials"
    return f"{head}{': ' if not verified_ else ', '}{why}"


def publishable(labels: TrustLabels | None) -> bool:
    """Whether a Trial may count toward a public result: sandbox, plural_gateway, attested.

    A Trial Verified on an open network qualifies: its ``sandbox`` and
    ``plural_gateway`` already needed every open-network condition.

    Returns:
        True only with all three top facts.
    """
    return labels is not None and (
        labels.isolation,
        labels.model_calls,
        labels.record,
    ) == ("sandbox", "plural_gateway", "attested")


__all__ = [
    "AWAITING",
    "FALLBACK_PLACEMENT",
    "ISOLATED",
    "LABELS",
    "MODEL_PROVIDERS",
    "NOT_RECORDED",
    "OPEN_NETWORK",
    "OWN_PROVIDER",
    "VENDOR_NAMES",
    "VERIFIED",
    "VERIFIED_OPEN",
    "ConformanceStatus",
    "Isolation",
    "ModelCalls",
    "Record",
    "TrustFacts",
    "TrustLabels",
    "attested",
    "badge",
    "label_counts",
    "publishable",
    "reasons_against",
    "trust_labels",
    "verification_counts",
    "verification_text",
    "verified",
    "why_not_verified",
]
