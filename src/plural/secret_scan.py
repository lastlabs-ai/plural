"""Finding credentials in files before Plural keeps them.

Plural already redacts the secret values it knows, such as an Agent's
credentials and the project's secrets, wherever it records them. A file an
Agent writes can't be redacted in place without changing what the Agent
wrote, so a file is checked instead, and a file that holds a secret is left
out. The check matches both the values Plural knows and the shapes of common
credentials. It never returns what it matched, only what kind of secret it
looked like.
"""

from __future__ import annotations

import re
from collections.abc import Iterable

_MIN_KNOWN_LENGTH = 8
"""Known values shorter than this are too likely to occur by chance to match on."""

_PATTERNS: tuple[tuple[str, re.Pattern[bytes]], ...] = (
    ("a private key", re.compile(rb"-----BEGIN (?:[A-Z]+ )?PRIVATE KEY(?: BLOCK)?-----")),
    ("an AWS access key", re.compile(rb"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("a model provider API key", re.compile(rb"\bsk-(?:ant-|proj-)?[A-Za-z0-9_-]{32,}")),
    ("a Plural API key", re.compile(rb"\bplural_[A-Za-z0-9_-]{24,}")),
    (
        "a GitHub token",
        re.compile(rb"\b(?:gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{40,})"),
    ),
    ("a Slack token", re.compile(rb"\bxox[abprs]-[A-Za-z0-9-]{10,}")),
    ("a Google API key", re.compile(rb"\bAIza[0-9A-Za-z_-]{35}\b")),
    ("a Stripe key", re.compile(rb"\b[sr]k_(?:live|test)_[A-Za-z0-9]{16,}")),
)


def find_secrets(data: bytes, known: Iterable[str] = ()) -> list[str]:
    """What kinds of secret ``data`` holds.

    Args:
        data: The file's bytes.
        known: Secret values Plural holds, such as credential values; a file
            that contains one of them holds a secret.

    Returns:
        One plain description per kind found, such as ``"a GitHub token"``;
        empty when none was found. Never the matched text.
    """
    found: list[str] = []
    for value in known:
        if len(value) >= _MIN_KNOWN_LENGTH and value.encode() in data:
            found.append("a credential or secret value of this run")
            break
    found.extend(name for name, pattern in _PATTERNS if pattern.search(data))
    return found


__all__ = ["find_secrets"]
