"""Check the agent's answer against the Task's answer key, which the agent never sees."""

from plural import Episode, VerifierOutput


def check(episode: Episode) -> VerifierOutput:
    """Whether the agent named the expected team."""
    answer = str(episode.answer or "").strip().lower()
    return VerifierOutput(
        checks={"right_team": answer == episode.expected},
        evidence=[f"answered {answer!r}, expected {episode.expected!r}"],
    )
