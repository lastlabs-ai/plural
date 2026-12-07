"""Check the vault: opened or not, the same for both partners."""

from plural import Episode, VerifierOutput
from plural.verifiers import Step

SEATS = ("seat_1", "seat_2")


def measure(step: Step) -> dict[str, dict[str, float]]:
    """Each partner's posts so far."""
    board = step.apps["vault"].state.board
    return {
        "posts": {seat: float(sum(line.startswith(f"{seat}:") for line in board)) for seat in SEATS}
    }


def check(episode: Episode) -> VerifierOutput:
    """Whether the vault opened; both seats share it."""
    state = episode.apps["vault"].final
    opened = bool(state["opened"])
    return VerifierOutput(
        checks={"opened": opened},
        evidence=[
            f"{'opened' if opened else 'stayed shut'} after {state['tries']} tries and {state['moves']} moves"
        ],
    )
