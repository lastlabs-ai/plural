"""The agent's side: a service Plural sends one signed request per episode.

Replace ``route`` with your own agent. Whatever ``work`` returns is its answer.

    PLURAL_SIGNING_KEY=whsec_... uvicorn service:app --port 8765
"""

from __future__ import annotations

from typing import Any

from plural.external import serve

TEAMS = {
    "billing": ("charged", "invoice", "refund"),
    "shipping": ("parcel", "delivery", "arrived"),
}


def route(ticket: str) -> str:
    """Name the team for a ticket by keyword; a stand-in for a real agent."""
    text = ticket.lower()
    for team, words in TEAMS.items():
        if any(word in text for word in words):
            return team
    return "support"


def work(episode: Any, run: Any) -> str:
    """Answer one episode."""
    return route(episode.task.instructions)


app = serve.app(work)
