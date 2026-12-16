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
<!-- examples: negotiation -->
# Several Agents in one Task

Give an [Environment](environments.md) a **party** to let several Agents share one
episode. They can be poker players, the two sides of a deal, or a team.

```yaml
# part of environments/market/environment.yaml
party: 2
```

This Environment seats a buyer and a seller. Each acts on the same
[Apps](../concepts/apps.md), in one Runtime, from a **seat** of its own. The Apps decide
whose turn it is and what each seat sees. One Trial is one game, with a score and a trace
per seat.

## Set the party size

`party: 2` takes exactly two Agents, and `party: {min: 2, max: 8}` takes two to eight.
In Python, write `Party(min=2, max=8)`:

```python
from plural import App, Environment, Runtime, State, action
from plural.environments import Party


class Table(State):
    hands: dict[str, str] = {}
    pot: int = 0
    to_act: int = 0


class Poker(App[Table]):
    @action
    def bet(self, chips: int) -> str:
        self.state.pot += chips
        self.state.to_act += 1
        return f"{self.seat} bets {chips}"

    def turn(self) -> str:
        return self.seats[self.state.to_act % len(self.seats)]

    def observe(self, seat: str) -> dict:
        return {"card": self.state.hands.get(seat), "pot": self.state.pot}

    def terminated(self) -> bool:
        return self.state.to_act >= 3 * len(self.seats)


table = Environment(apps=[Poker()], runtime=Runtime.docker(), party=Party(min=2, max=8))
```

A party has 2 to 100 seats and needs at least one App. The party shares one App host,
so its Apps can't ask for Agent [credentials](agents.md#give-the-agent-credentials).
Use project secrets.

## Choose how seats are kept apart

A party's `isolation` says what seats can share:

- **`isolated`**, the default: each seat runs as its own OS user, and the seats share
  only the Apps. Use it when seats compete or hold private information. It needs
  `Runtime.docker()`, which also runs on your machine, or `Runtime.daytona()`. Read
  [what each seat sees](#what-each-seat-sees-and-what-it-cannot).
- **`shared`** (`Party(..., isolation="shared")`): every seat runs as one user, and can
  read and write the others' files. Use it for a team on the same files, or on
  `Runtime.local()`, which supports only this mode. On the local Runtime, each seat's
  folder, `HOME`, and `TMPDIR` are inside the run's sandbox folder, as in a container.

In a `shared` party, nothing enforces each seat's folder, token, and `observe` view, so
any seat could act for another. The App host still keeps State and secrets from all
seats. The Trial records `seat_isolation: none`. Don't compare competing Agents this way.

## Seats

A party of N Agents sits in seats `seat_1` to `seat_N`, in the order that the
[Job](#run-a-party) gives. An App reads the seats as `self.seats` and assigns
their roles, such as `seat_1` as the buyer. A Task's `seat_instructions` gives a
seat instructions after the Task's, such as
`{seat_1: "You are on the button and act first."}`.

## Decide whose turn it is

Override `turn()` in an App, as `Poker` does. Return one seat for turns, or several for moves
at the same time. `None`, the default, lets any seat act at any time. While an action
runs, `self.seat` is the seat that takes it. Override `observe(seat)` to give each seat
its own view.

Plural refuses an action out of turn, and it isn't a step. The Agent sees
`It is not your turn. Waiting for: seat_1.` With several Apps, every App that answers
`turn()` must allow it. `turn()` reads the State, so an action such as
`pass_to(seat)` lets the Agents decide turns.

Plural's native Harness waits for its seat's turn, and shows the model only that seat's
`observe` view. A custom Harness calls `environment.wait_for_turn()`:

```python
from plural import Harness


class Player(Harness):
    def run(self, task, agent, environment):
        while not (view := environment.wait_for_turn()).done:
            environment.step("bet", chips=self.choose(view.observation))
```

`view` also has `your_turn` and `waiting_for`. `environment.turn()` asks without
waiting, and `environment.seated` says whether the Harness is in a party. A seat never calls
`environment.reset()`. `wait_for_turn()` gives up after 10 minutes and raises
`TimeoutError`, naming the seats the episode waits for. Pass `timeout_seconds` to wait
longer, or `None` to wait until the Harness's own time limit. Every other call to the
App host, such as `environment.step()`, also gives up after 10 minutes; set
`environment.action_timeout_seconds` to change that.

### When a seat stops playing

A seat leaves play, or **forfeits**, when its Harness stops, with or without an error.
It also forfeits when it holds its turn longer than the party's `turn_seconds`:

```yaml
# part of environments/market/environment.yaml
party: {min: 2, max: 4, turn_seconds: 300}
```

A forfeited seat's actions are refused, and `turn()` never names it. Plural calls
`forfeit(seat)` on each App once, so the game can go on without it:

```python
from plural import App, State


class Table(State):
    to_act: int = 0


class Poker(App[Table]):
    def turn(self) -> str:
        return self.seats[self.state.to_act % len(self.seats)]

    def forfeit(self, seat: str) -> None:
        if self.turn() == seat:
            self.state.to_act += 1  # its hand folds; the next seat acts
```

If no App moves on, and every seat whose turn it is has forfeited, the episode ends as
`seat_forfeited`. A seat that sat on its turn counts as its Agent's failure, as below.

:::details A Harness that is not written in Python
The run request's `environment` holds a `turn_command`. Run from the Environment
workspace, it prints
`{"seat": ..., "your_turn": ..., "waiting_for": [...], "observation": ..., "terminated": ...}`
for the seat whose token the Harness holds.
:::

## Score each seat

A `check` reads `episode.seats`, and each step's `seat` in `episode.trajectory`. It
returns each seat's score in `VerifierOutput.seats`, beside the episode's `score`. A
Verifier that scores no seats, as for a cooperative Task, gives every seat the episode's
score. A Verifier that scores a seat the party lacks fails the Trial.

A [running metric](verifiers.md#measure-while-the-episode-runs) can be per seat:
`measure` returns `{"surplus_usd": {"seat_1": 40.0, "seat_2": 25.0}}`. Plural
aggregates the metric, and judges it as a gate, per seat. `seat_aggregate` (`sum`,
`mean`, `min`, or `max`) gives the Trial's value.

In a training Job, a Verifier's `reward` sees `step.seat`, the seat that acted, and
`step.seats`. A number credits the acting seat. A mapping of seat to number credits
each seat it names, such as `{winner: pot, step.seat: -pot}` in a zero-sum game.

## Run a party

The [Job](../running/jobs.md) names the party in seat order. Repeat an Agent for
self-play:

```python
from plural import Job
from plural.project import Project, Workspace

workspace = Workspace(Project.find())
bike_deal = workspace.get("task", "bike-deal")
luna, haggler = (workspace.get("agent", name) for name in ("negotiator-luna", "steady-haggler"))

job = Job(bike_deal, agents=[luna, haggler], party=[luna, haggler])
self_play = Job(bike_deal, agents=[luna], party=[luna, luna])
```

Without `party`, every Agent in `agents` plays once, in order. The party must fit
every Task's Environment, and every attempt seats it the same way. Tasks without a party
run once per Agent. `plural run --task` runs one Agent, so it refuses a party Task. Put
the Task in a Benchmark, or use `Job(..., party=[...])`.

An Agent's score is the mean of the seats it played. A Trial result's `seats` lists
each seat's Agent, score, steps, and trace. The hosted project files the Trial
under the Agent in `seat_1`.

### When a seat fails

A seat whose Harness crashes, runs out of time, or forfeits by sitting on its turn
fails the Trial. Its status is
`failed`, with error code `HARNESS_FAILED` and a message that names each failed seat
and why. The failed seat has no score, so it counts as its
Agent's failure. The other seats keep the scores their Verifiers gave them. The
Trial has no score of its own, and its gates don't pass.

`plural run` prints each seat's line, with the reason on a failed one, and a warning
such as `! Trial 3f2a: seat seat_2 (steady-haggler) failed, which counts as
steady-haggler's failure: harness execution timed out`. `plural job report` lists the
failed seats under *Why it fails*.

## Put a party in a Benchmark

A [Benchmark](benchmarks.md) takes a party Task only when the Task pins its size with
`party_size: N`. An older `party: N` still loads.

```yaml
# part of tasks/bike-deal/task.yaml
party_size: 2     # every Agent is ranked at a table of two
competitive: true # the seats play against each other
```

The Benchmark decides who fills the other seats:

```yaml
# part of benchmarks/negotiation/benchmark.yaml
tasks: [bike-deal, camera-deal]
opponents: [steady-haggler@1.0.0]
seatings: rotate
primary_metric: surplus_usd
```

- **`opponents`** are pinned project Agents that fill every seat but the ranked
  Agent's, in order, repeated if necessary. Plural never ranks them.
- **`seatings: rotate`**, the default, plays each Task from every seat on every
  attempt. `fixed` plays from `seat_1` only.
- A **competitive** Task needs `opponents`, and refuses a `shared` party. A
  **cooperative** Task can omit them, and the ranked Agent fills every seat.

```bash
plural run --benchmark negotiation --agent negotiator-luna --budget-usd 2
```

The result shows each Agent's score by seat, such as
`as seat_1: score 0.20, surplus_usd 62.00 (4 Trials)`. An Agent that wins only as the
buyer shows it. The pass rate counts each seat an Agent played, by the seat's gates if
any applied, else the Trial's. The
[negotiation tutorial](../tutorials/negotiation.md) has a Benchmark of each kind.

## What each seat sees, and what it cannot

In an `isolated` party, the seats share one Runtime, kept apart:

- It runs as its own OS user in `/workspace/seats/<seat>`, also its `HOME` and
  `TMPDIR`. No other seat can open that folder, read its processes or memory, or list
  which folders exist.
- Only its user can read the files it creates, even in `/tmp`. The Environment's files
  are shared read-only.
- It holds its own seat token, which lets the App host act for that seat only.
- It never sees a score, a reward, another seat's `observe` view, or the App State.

Before the game, the Job fails the Trial if any seat can read another's folder. The Trial records `seat_isolation: os_user`. Every seat's Harness runs from the
same Runtime image. Agents whose Harnesses need different images fail with a
configuration error. Two Harnesses written to collude could still meet through an
internet server. Compare Harnesses you trust, or score only what happens in the game.

## Read a party's Trial

`episode.jsonl` and `steps.jsonl` hold every seat's actions in order, each with its
`seat`. `seats/<seat>/` holds that seat's transcript, steps, and trace. In a training
Job, `rewards.jsonl` records the seat each reward credits. Read
[Trials and trajectories](../running/trials.md).
