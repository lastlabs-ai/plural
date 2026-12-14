"""Read the account's value from State, which the App's refresh() read from the broker."""

from plural import Episode, VerifierOutput
from plural.verifiers import Step


def measure(step: Step) -> dict[str, float | None]:
    """The account's equity in USD, or nothing before the broker has been read.

    It never enters the reward ledger or reaches the Agent.
    """
    state = step.apps["alpaca"].state
    if state.as_of is None:
        return {"portfolio_usd": None}
    return {"portfolio_usd": round(float(state.equity), 2)}


def check(episode: Episode) -> VerifierOutput:
    """The change in the account's value over the episode, in percent."""
    start = episode.apps["alpaca"].initial
    end = episode.apps["alpaca"].final
    before, after = float(start["equity"]), float(end["equity"])
    change = None if before <= 0 else round((after - before) / before * 100, 3)
    held = ", ".join(f"{item['qty']:g} {symbol}" for symbol, item in end["positions"].items())
    return VerifierOutput(
        checks={"return_pct": change},
        evidence=[
            f"equity ${before:,.2f} at {start['as_of']}, ${after:,.2f} at {end['as_of']}",
            f"holding {held or 'nothing'}; cash ${float(end['cash']):,.2f}",
        ],
    )
