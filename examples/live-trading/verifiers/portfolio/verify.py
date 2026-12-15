"""Read the Agent's share of the account from State, which the App's refresh() read
from the broker."""

from plural import Episode, VerifierOutput
from plural.verifiers import Step


def measure(step: Step) -> dict[str, float | None]:
    """What the Agent's share is worth in USD, or nothing before the broker has been read.

    It never enters the reward ledger or reaches the Agent.
    """
    state = step.apps["alpaca"].state
    if state.as_of is None:
        return {"portfolio_usd": None}
    return {"portfolio_usd": round(float(state.equity), 2)}


def check(episode: Episode) -> VerifierOutput:
    """Whether any of the Trial's own orders filled, counted by the broker's record."""
    start = episode.apps["alpaca"].initial
    end = episode.apps["alpaca"].final
    before, after = float(start["equity"]), float(end["equity"])
    held = ", ".join(f"{item['qty']:g} {symbol}" for symbol, item in end["positions"].items())
    fills = int(end["fills"])
    return VerifierOutput(
        checks={"traded": fills > 0},
        evidence=[
            f"{fills} of the Agent's orders filled",
            f"worth ${before:,.2f} at {start['as_of']}, ${after:,.2f} at {end['as_of']}",
            f"holding {held or 'nothing'}; cash ${float(end['cash']):,.2f}",
        ],
    )
