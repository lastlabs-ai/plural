# Bring your own agent

An agent that runs as its own service, benchmarked without moving it. Plural sends it
one signed request per episode, and a Verifier scores its answer against an answer key
it never sees. The walkthrough is [Bring your own agent](https://pluralintel.com/docs/guides/connect-external-agent).

There are two sides:

- `service/` is the agent's side: `plural-agent.yaml` and `service.py`, a stand-in
  agent that routes support tickets by keyword. Replace `route` with your own.
- Everything else is the project's side: an Environment with no Apps, three Tasks
  with answer keys, the `right-team` Verifier, the `triage` Benchmark, and the
  `support-bot` Agent, which points at the service.

```bash
pip install "plural[external]" uvicorn
plural agent key                                   # prints a signing key
export PLURAL_SIGNING_KEY=whsec_... SUPPORT_BOT_SIGNING_KEY=whsec_...
(cd service && uvicorn service:app --port 8765) &
plural agent test support-bot
plural run --benchmark triage --agent support-bot --attempts 3
plural job report JOB_ID                           # pass^3 by category
```

In a recorded run, the service asks a small model through Plural's gateway, with the
key each episode carries (`episode.gateway`), so the run can be Verified. Unrecorded,
it routes by keyword.
