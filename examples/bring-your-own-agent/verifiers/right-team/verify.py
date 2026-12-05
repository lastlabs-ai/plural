"""Score the agent's answer against the Task's answer key, which the agent never sees."""

from plural import Episode, VerifierOutput


def check(episode: Episode) -> VerifierOutput:
    """Return 1 when the agent named the expected team, else 0."""
    answer = str(episode.answer or "").strip().lower()
    return VerifierOutput(
        score=float(answer == episode.expected),
        evidence=[f"answered {answer!r}, expected {episode.expected!r}"],
    )
