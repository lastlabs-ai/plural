"""Named host groups for a Runtime's ``deny`` list, and checking deny entries.

``model_providers`` is every model provider's API host: the hosts of the
provider adapters Plural ships, plus the regional hosts of the providers
whose adapters take an endpoint (Azure, Bedrock) and the price-only ones
(Vertex), and OpenRouter. Denying it on an open network keeps the Agent's
model calls on Plural's gateway.
"""

from __future__ import annotations

import ipaddress
from collections.abc import Iterable, Mapping
from urllib.parse import urlsplit

from plural.sandbox.egress_proxy import DenyList, Malformed, normalize_host

MODEL_PROVIDERS = "model_providers"
"""The group of model providers' API hosts."""

REGIONAL_PROVIDER_HOSTS: dict[str, tuple[str, ...]] = {
    "azure": (
        "*.openai.azure.com",
        "*.cognitiveservices.azure.com",
        "*.services.ai.azure.com",
    ),
    "bedrock": (
        "bedrock-runtime.*.amazonaws.com",
        "bedrock-runtime-fips.*.amazonaws.com",
        "bedrock.*.amazonaws.com",
    ),
    "vertex": ("aiplatform.googleapis.com", "*-aiplatform.googleapis.com"),
}
"""Providers whose API host depends on the account or region."""
AGGREGATOR_HOSTS = ("openrouter.ai",)


def _adapter_hosts() -> dict[str, str]:
    from plural.hosted.client import _PROVIDER_CTORS

    hosts: dict[str, str] = {}
    for name, adapter in _PROVIDER_CTORS.items():
        host = urlsplit(str(getattr(adapter, "default_base_url", "") or "")).hostname
        if host:
            hosts[name] = host
    return hosts


def provider_hosts() -> dict[str, tuple[str, ...]]:
    """Each model provider's API hosts, by the catalog's host name.

    Returns:
        Provider name to its host names and patterns.
    """
    found: dict[str, tuple[str, ...]] = {name: (host,) for name, host in _adapter_hosts().items()}
    found.update(REGIONAL_PROVIDER_HOSTS)
    return found


def model_provider_hosts() -> tuple[str, ...]:
    """The ``model_providers`` group.

    Returns:
        Host names and patterns, sorted, without duplicates.
    """
    hosts = {host for group in provider_hosts().values() for host in group}
    return tuple(sorted(hosts | set(AGGREGATOR_HOSTS)))


EXTRA_PROVIDER_KEYS = (
    "AWS_ACCESS_KEY_ID",
    "AWS_SECRET_ACCESS_KEY",
    "AWS_SESSION_TOKEN",
    "GEMINI_API_KEY",
    "OPENROUTER_API_KEY",
)
"""Provider credentials beyond each adapter's own key variable."""


def provider_key_names(
    env: Mapping[str, str], *, plural_keys: Iterable[str] = ()
) -> tuple[str, ...]:
    """The model provider keys set in ``env``, by name.

    A variable holding one of ``plural_keys`` (the Trial's gateway key, set
    under a provider's name for a vendor CLI) is Plural's key, not the provider's.

    Returns:
        The names, sorted.
    """
    from plural.hosted.client import PROVIDER_ENV_KEYS

    names = {*PROVIDER_ENV_KEYS.values(), *EXTRA_PROVIDER_KEYS}
    ours = {item for item in plural_keys if item}
    return tuple(sorted(name for name in names if env.get(name) and env[name] not in ours))


GROUPS = {MODEL_PROVIDERS: model_provider_hosts}
"""Named groups a ``deny`` list may use."""


def check_host_entry(entry: str) -> str:
    """Validate one ``deny`` entry: a group, host, wildcard, IP address, or CIDR range.

    Returns:
        The entry, normalized.

    Raises:
        ValueError: When it is none of those.
    """
    text = entry.strip()
    if text in GROUPS:
        return text
    if not text:
        raise ValueError("a deny entry is empty")
    try:
        return str(ipaddress.ip_network(text, strict=False))
    except ValueError:
        pass
    if "*" in text:
        try:
            DenyList([text])
        except (ValueError, Malformed) as exc:
            raise ValueError(f"{entry!r} is not a host pattern") from exc
        return text.lower().rstrip(".")
    try:
        if ":" in text or "/" in text:
            raise Malformed(text)
        return normalize_host(text)
    except Malformed as exc:
        raise ValueError(
            f"{entry!r} is not a host name, wildcard, IP address, CIDR range, or a group "
            f"({', '.join(sorted(GROUPS))})"
        ) from exc


def expand_hosts(entries: Iterable[str]) -> tuple[str, ...]:
    """A ``deny`` list with its groups replaced by their hosts.

    Returns:
        Host names and patterns, in order, without duplicates.
    """
    hosts: list[str] = []
    for entry in entries:
        group = GROUPS.get(entry)
        hosts.extend(group() if group is not None else (entry,))
    return tuple(dict.fromkeys(hosts))


__all__ = [
    "AGGREGATOR_HOSTS",
    "GROUPS",
    "MODEL_PROVIDERS",
    "REGIONAL_PROVIDER_HOSTS",
    "EXTRA_PROVIDER_KEYS",
    "check_host_entry",
    "expand_hosts",
    "model_provider_hosts",
    "provider_hosts",
    "provider_key_names",
]
