"""Check the Agent's door list against the Task's answer key."""

from __future__ import annotations

import re

from plural import Episode, VerifierOutput

_LINE = re.compile(r"\b(D\d{3})\s*[:\-]\s*(\d+\s*MIN|NONE)\b", re.IGNORECASE)


def check(episode: Episode) -> VerifierOutput:
    """The share of doors with the right rating, and whether the list is exactly right."""
    expected = {tag: str(rating) for tag, rating in (episode.expected or {})["doors"].items()}
    listed = {
        tag.upper(): " ".join(rating.upper().split())
        for tag, rating in _LINE.findall(str(episode.answer or ""))
    }
    right = [tag for tag, rating in expected.items() if listed.get(tag) == rating]
    wrong = sorted(tag for tag in listed if listed[tag] != expected.get(tag))
    missing = sorted(set(expected) - set(listed))
    return VerifierOutput(
        checks={
            "doors_right": len(right) / len(expected),
            "every_door": len(right) == len(expected) and not wrong,
        },
        evidence=[f"listed {', '.join(f'{t} {r}' for t, r in sorted(listed.items())) or 'none'}"],
        feedback=f"{len(right)} of {len(expected)} right"
        + (f"; wrong: {', '.join(wrong)}" if wrong else "")
        + (f"; missing: {', '.join(missing)}" if missing else ""),
    )
