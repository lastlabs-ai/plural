"""The agent's side: a service Plural sends one signed request per episode.

Replace ``route`` with your own agent. Whatever ``work`` returns is its answer.

    PLURAL_SIGNING_KEY=whsec_... uvicorn service:app --port 8765

In a recorded run, each episode carries Plural's model gateway and a key for that
Trial alone (``episode.gateway``). Model calls made through it let the Trial be
Verified; the stand-in asks a small model through it, and routes by keyword when
the run isn't recorded.
"""

from __future__ import annotations

from typing import Any

import httpx

from plural.external import serve
from plural.external.protocol import EpisodeGateway

MODEL = "openai/gpt-5.6-luna"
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


def ask(gateway: EpisodeGateway, ticket: str) -> str:
    """Name the team for a ticket with a model, through Plural's gateway."""
    reply = httpx.post(
        f"{gateway.url.rstrip('/')}/chat/completions",
        headers={"Authorization": f"Bearer {gateway.key}"},
        json={
            "model": MODEL,
            "messages": [{"role": "user", "content": f"{ticket}\nAnswer with one word."}],
        },
        timeout=60,
    )
    reply.raise_for_status()
    answer = str(reply.json()["choices"][0]["message"]["content"])
    return answer.strip().strip(".").lower()


def work(episode: Any, run: Any) -> str:
    """Answer one episode."""
    if episode.gateway is not None:
        return ask(episode.gateway, episode.task.instructions)
    return route(episode.task.instructions)


app = serve.app(work)
