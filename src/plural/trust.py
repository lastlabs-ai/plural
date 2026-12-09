"""Three labels that describe how a Trial ran, from what Plural observed.

None of them is a penalty, and none comes from what the Harness or the user
reported:

- **Isolation**, could the Agent cheat during the run (read the answer key,
  the State, the Verifier)? ``sandbox``: a conformant provider, with the App
  host as its own OS user and the network enforced. ``os_user``: separate
  users, but the network wasn't enforced or the provider isn't conformant.
  ``none``: the ``local`` Runtime, or an App host that shared the Agent's user.
- **Model calls**, who saw them? ``witnessed``: Plural's gateway logged every
  call this Trial made. ``reported``: the Agent's own keys or endpoint, a local
  model, an External Agent, or a run that wasn't recorded.
- **Record**, could anyone have changed it? ``attested`` only when the hosted
  platform registered the Trial up front, matched its calls against the
  gateway's log, and re-scored its code Verifiers; until then, ``unattested``.

Each label below its top value carries one-line reasons a person can act on.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Literal

from plural.common import FrozenModel

Isolation = Literal["sandbox", "os_user", "none"]
ModelCalls = Literal["witnessed", "reported"]
Record = Literal["attested", "unattested"]
ConformanceStatus = Literal["passed", "failed", "missing"]
LABELS = ("isolation", "model_calls", "record")


class TrustFacts(FrozenModel):
    """What the engine observed about where and how a Trial ran.

    Attributes:
        provider: Sandbox provider name, such as ``"daytona"``.
        app_isolation: ``"os_user"`` or ``"none"``; ``None`` when the App
            host never started.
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
            key of its own, as it does for a recorded run.
        own_endpoint: Whether the Agent called its own endpoint: the user's
            provider keys, or a local or self-hosted model.
        external: Whether the Agent is an External Agent, whose own model calls
            Plural can't see.
        custom_harness: Whether the Agent ran a project's own Harness code,
            which could call a model directly where the network was open.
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


class TrustLabels(FrozenModel):
    """A Trial's three labels, and why each is below its top value.

    Attributes:
        isolation: ``sandbox``, ``os_user`` or ``none``.
        model_calls: ``witnessed`` or ``reported``.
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


def _isolation(facts: TrustFacts) -> tuple[Isolation, list[str]]:
    shared: list[str] = []
    if facts.provider == "local":
        shared.append("local Runtime: the Agent ran as you, on this machine")
    if facts.app_isolation == "none":
        shared.append("the App host shared an OS user with the Agent")
    elif facts.app_isolation is None:
        shared.append("the App host never started, so its isolation was not observed")
    if shared:
        return "none", shared
    open_: list[str] = []
    if facts.network == "public":
        open_.append("open internet during the episode")
    elif facts.network not in {"no-network", "allowlist"}:
        open_.append(f"network {facts.network!r} is not enforced by the provider")
    if facts.conformance == "missing":
        open_.append(
            f"no conformance report for {facts.provider}; run plural runtime doctor --conformance"
        )
    elif facts.conformance == "failed":
        failed = ", ".join(facts.conformance_failures) or "some checks"
        open_.append(f"{facts.provider} failed conformance: {failed}")
    return ("os_user", open_) if open_ else ("sandbox", [])


def _model_calls(facts: TrustFacts) -> tuple[ModelCalls, list[str]]:
    reasons: list[str] = []
    if facts.external:
        reasons.append("an External Agent can call models Plural doesn't see")
    if facts.own_endpoint:
        reasons.append("the Agent called its own endpoint: your keys or a local model")
    if facts.custom_harness and facts.network not in {"no-network", "allowlist"}:
        reasons.append("the network was open, so the Harness's own code could call any model")
    if not facts.gateway_log and not reasons:
        reasons.append("not recorded, so Plural's gateway kept no log of this Trial's calls")
    return ("reported", reasons) if reasons else ("witnessed", [])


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
        ('sandbox', 'witnessed', 'unattested')
        >>> trust_labels(TrustFacts(provider="local", app_isolation="none")).isolation
        'none'
    """
    isolation, isolated_because = _isolation(facts)
    calls, calls_because = _model_calls(facts)
    unattested = list(record)
    if facts.host_report_signed is False:
        unattested.append("the App host's report was not signed")
    elif facts.host_report_signed is None:
        unattested.append("the App host did not finish its report")
    if not unattested:
        unattested.append("only the hosted platform attests a record")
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


def counts_text(counts: Mapping[str, Mapping[str, int]]) -> str:
    """Label counts in one line, such as ``isolation 3 sandbox; model calls 3 witnessed``.

    Returns:
        The line, empty with no Trials.
    """
    return "; ".join(
        f"{label.replace('_', ' ')} "
        + ", ".join(f"{count} {value}" for value, count in sorted(values.items()))
        for label, values in counts.items()
        if values
    )


def publishable(labels: TrustLabels | None) -> bool:
    """Whether a Trial may count toward a public result: sandbox, witnessed, attested.

    Returns:
        True only with all three top labels.
    """
    return labels is not None and (
        labels.isolation,
        labels.model_calls,
        labels.record,
    ) == ("sandbox", "witnessed", "attested")


__all__ = [
    "LABELS",
    "ConformanceStatus",
    "Isolation",
    "ModelCalls",
    "Record",
    "TrustFacts",
    "TrustLabels",
    "attested",
    "counts_text",
    "label_counts",
    "publishable",
    "trust_labels",
]
