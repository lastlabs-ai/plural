"""Grade a support episode's outcome, and reward each step that moves the ticket on."""

from plural import Episode, VerifierOutput
from plural.verifiers import Step

ORDER = ("open", "triaged", "drafted", "resolved")


def check(episode: Episode) -> VerifierOutput:
    """Whether the ticket was resolved with the expected category, and a reply drafted."""
    state = episode.state
    drafted = bool(str(state.get("draft_reply") or "").strip())
    correct = bool(state.get("done") and state.get("category") == state.get("expected"))
    return VerifierOutput(
        checks={"correct_category": correct, "response_drafted": drafted},
        evidence=[
            f"status={state.get('status')}",
            f"category={state.get('category')}",
            f"correct={correct}",
            f"drafted={drafted}",
        ],
        feedback=(
            "Correct category and a response was drafted."
            if correct and drafted
            else "The ticket was not resolved with the correct category and a response."
        ),
    )


def reward(step: Step) -> float:
    """Credit each action that moves the ticket forward."""
    if step.error:
        return 0.0
    before = ORDER.index(step.previous_state["status"])
    after = ORDER.index(step.current_state["status"])
    return 0.25 * max(after - before, 0)
