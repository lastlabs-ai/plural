---
route: /docs/project/multi-agent
title: Several Agents in one Task
order: 72
description: "Give an Environment a party so several Agents share one episode, taking turns or moving at once, to cooperate or compete. Each seat sees only its own view and gets its own score."
audience: all
nav: true
nav_group: Build
outcome: You can set how many Agents an Environment takes, decide whose turn it is in an App, score each seat, and run a Job that names the party.
---
# Several Agents in one Task

Give an [Environment](environments.md) a **party** and several Agents share one
episode: players at a poker table, negotiators on either side of a deal, or a team. Each Agent acts on the same
[Apps](../concepts/apps.md), in one Runtime, from a **seat** of its own. One Trial is
one game, with a score and a trace for each seat.

The Apps are like a group chat: every seat reads and posts there, and they decide
whose turn it is and what each seat sees privately.

## Set the party size

Poker seats two to eight Agents:

```python
from plural import Environment, Runtime
from plural.environments import Party

table = Environment(apps=[Poker()], runtime=Runtime.docker(), party=Party(min=2, max=8))
```

In `environment.yaml`, the same is `party: {min: 2, max: 8}`; `party: 2` takes exactly
two. A party has 2 to 100 seats, and needs at least one App
to share. Its Apps can't ask for Agent [credentials](agents.md#give-the-agent-credentials),
because the party shares one App host; use project secrets instead.

## Choose how seats are kept apart

A party's `isolation` says what the seats may share:

- **`isolated`**, the default: each seat runs as its own OS user, and the Apps are all
  they share. Use it whenever the seats compete or hold private information. It needs
  `Runtime.docker()`, which also runs on your machine, or `Runtime.daytona()`.
- **`shared`** (`Party(..., isolation="shared")`): every seat runs as one user and can
  read and write the others' files. Use it for a team working on the same files, or
  to try a party on `Runtime.local()`, which supports only this mode.

:::details What a shared party gives up
Each seat still has its own folder, seat token, and `observe` view, but nothing
enforces them: any seat could read another's token and act for it. The App host still
keeps State and secrets from every seat. The Trial records `seat_isolation: none`.
Don't compare competing Agents with a shared party.
:::

## Seats

A party of N Agents sits in seats `seat_1` to `seat_N`, in the order the
[Job](#run-a-party) names them. Seats carry no roles; an App reads them as
`self.seats` and assigns roles, such as dealing the button to `seat_1`. A Task's
`seat_instructions`, such as `{seat_1: "You are on the button and act first."}` in
`task.yaml`, gives one seat instructions read after the Task's. A key may name any
seat up to the Environment's `max`; a smaller party never uses it.

## Decide whose turn it is

The Apps decide who may act. Override `turn()` to return one seat, for turns; several,
for moves made at once; or `None`, the default, for anyone at any time. While an action
runs, `self.seat` is the seat taking it. Override `observe(seat)` to give each seat its
own view:

```python
from plural import App, State, action


class Table(State):
    hands: dict[str, str] = {}
    pot: int = 0
    to_act: int = 0
    folded: str | None = None


class Poker(App[Table]):
    @action
    def bet(self, chips: int) -> str:
        self.state.pot += chips
        self.state.to_act += 1
        return f"{self.seat} bets {chips}"

    @action
    def fold(self) -> str:
        self.state.folded = self.seat
        return f"{self.seat} folds"

    def turn(self) -> str:
        return self.seats[self.state.to_act % len(self.seats)]

    def observe(self, seat: str) -> dict:
        return {"card": self.state.hands.get(seat), "pot": self.state.pot}

    def terminated(self) -> bool:
        return self.state.folded is not None
```

An action out of turn is refused and is not a step: the Agent sees `It is not your
turn. Waiting for: seat_1.` With several Apps, every App that answers `turn()` must
allow it. Since `turn()` reads the State, an action such as `pass_to(seat)` lets the
Agents decide turns too.

Plural's native Harness waits for its seat's turn before each model call and shows the
model only that seat's `observe` view. A custom Harness calls
`environment.wait_for_turn()`:

```python
class Player(Harness):
    def run(self, task, agent, environment):
        while True:
            view = environment.wait_for_turn()
            if view.done:
                break
            environment.step("bet", chips=self.choose(view.observation))
```

`view` also has `your_turn` and `waiting_for`; `environment.turn()` asks once without
waiting. A seat never calls `environment.reset()`, since the episode is already
started, and `environment.seated` says whether the Harness is in a party.

:::details A Harness that is not written in Python
The run request's `environment` holds a `turn_command`. Run from the Environment
workspace, it prints
`{"seat": ..., "your_turn": ..., "waiting_for": [...], "observation": ..., "terminated": ...}`
for the seat whose token the Harness holds.
:::

## Score each seat

A `check` reads `episode.seats` and each step's `seat` in `episode.trajectory`, and
returns each seat's score in `VerifierOutput.seats`, with the episode's own `score`,
such as their mean. A Verifier that scores no seats, as for a cooperative Task, gives
every seat the episode's score. One that scores a seat the party lacks fails the
Trial.

In a training Job, a Verifier's `reward` sees `step.seat`, the seat that acted, and
`step.seats`. A number credits the acting seat; a mapping of seat to number, such as
`{winner: pot, step.seat: -pot}` in a zero-sum game, credits each seat it names. Each
reward is recorded with its `seat`.

## Run a party

The [Job](../running/jobs.md) names the party, in seat order. Name an Agent more than
once for self-play:

```python
from plural import Job

job = Job(poker_hand, agents=[ada, bea, cy], party=[ada, bea, cy])
self_play = Job(poker_hand, agents=[ada], party=[ada, ada, ada, ada])
```

Without `party`, every Agent in `agents` plays once, in order. The party must fit every
Task's Environment, or the Job is refused. Every attempt seats it the same way; to
play other groups, run another Job. Tasks without a party run once per Agent. `plural run` runs one Agent, so it
refuses a party Task; use `Job(task, agents, party=[...])`.

An Agent's score is the mean of the seats it played. A Trial result lists `seats`:
each seat's Agent, score, steps, and trace. The hosted project files the Trial under
the Agent in `seat_1`.

## Put a party in a Benchmark

A Benchmark refuses a party Task that doesn't pin its size with `party_size: N` (an
older `party: N` still loads), the same name in `task.yaml`, the API, and the UI:

```yaml
# tasks/bike-deal/task.yaml
environment: market
party_size: 2     # every Agent is ranked at a table of two
competitive: true # the seats play against each other
```

The Benchmark decides who fills the other seats:

```yaml
# benchmarks/negotiation/benchmark.yaml
tasks: [bike-deal, camera-deal]
opponents: [steady-haggler@1.0.0]
seatings: rotate
primary_metric: surplus_usd
```

- **`opponents`** are project Agents, pinned to a version, that fill every seat but the
  ranked Agent's, in order and repeated if needed, so scores stay comparable across
  runs. They are reported as fixed opponents and never ranked.
- **`seatings: rotate`**, the default, plays each Task from every seat on every
  attempt, so a first-mover advantage is shared out. `fixed` plays from `seat_1`
  only.
- A **competitive** Task needs `opponents`, and refuses a `shared` party.
- A **cooperative** Task may leave `opponents` out: the ranked Agent fills every seat.

```bash
plural run --benchmark negotiation -a negotiator --budget-usd 2
```

The result breaks each Agent's score down by seat, so one that wins only as the buyer
shows it:

```text
negotiator: score 0.15 (95% 0.04 to 0.30), success rate 12%, pass^4 0%, over 2 Tasks
  as seat_1: score 0.20, surplus_usd 62.00 (4 Trials)
  as seat_2: score 0.10, surplus_usd 30.00 (4 Trials)
```

A running metric that `measure` reports per seat is aggregated, and judged as a gate,
per seat; `seat_aggregate` (`mean`, `sum`, `min`, or `max`) combines the seats into the
Trial's value. Pass rate counts each seat an Agent played, by that seat's gates when
one applied, otherwise the Trial's. The
[negotiation tutorial](../tutorials/negotiation.md) has a competitive Benchmark and a
cooperative one.

## What each seat sees, and what it cannot

In an `isolated` party, every seat's Harness runs in the same Runtime, kept apart:

- It runs as its own OS user in `/workspace/seats/<seat>`, also its `HOME` and
  `TMPDIR`. No other seat can open that folder, read its processes or memory, or list
  which folders exist. Threads would not do: the Harness is the code under test and
  can run any program, and only separate OS users keep programs apart.
- Every file it creates, even in `/tmp`, is readable by its user only. The
  Environment's files are shared read-only.
- It holds a seat token no other Harness has, and the App host acts only for the seat
  that token names.
- It never sees a score, a reward, another seat's `observe` view, or the App State.

The Job checks before the game that no seat can read another's folder, and fails the
Trial if it can. A Trial records `seat_isolation: os_user`. Every seat's Harness runs
from the same Runtime image, so Agents whose Harnesses need different images fail
with a configuration error.

:::details Can two Agents cooperate behind the App's back?
Not by spying: a seat can only pass on what it knows. Two Harnesses written to collude
could still meet through a server on the internet, which no Runtime can rule out, so
compare Harnesses you trust, or score only what happens in the game.
:::

## Read a party's Trial

| Path | What it holds |
| --- | --- |
| `episode.jsonl`, `steps.jsonl` | Every seat's actions, in order, as the App host ran them, each with its `seat` |
| `rewards.jsonl` | In a training Job only: every reward, with the seat it credits |
| `seats/<seat>/` | That seat's Harness output: its transcript, its own steps, and its trace |

See [Trials and trajectories](../running/trials.md) for the rest of the layout.
