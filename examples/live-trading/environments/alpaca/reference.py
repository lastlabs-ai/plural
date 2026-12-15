"""The arena's reference policy: buy a small slice of the market and hold it.

`plural validate` plays it on every Task through the normal engine, to show the
portfolio Verifier's `traded` gate can pass: one small order, filled. It reads only
what an Agent reads. A paper Task needs the running Agent's ALPACA_KEY, which a
reference never has, so only the simulated Tasks can play it.
"""


def solve(task, environment):
    """Buy one share of the simulated index fund, then wait for the last close."""
    environment.reset()
    environment.step("place_order", symbol="INDX", side="buy", qty=1)
    for _ in range(100):
        if environment.step("wait", minutes=390).done:
            break
    return "Bought one INDX and held it to the close."
