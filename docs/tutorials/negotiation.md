---
route: /docs/tutorials/negotiation
title: Negotiation
order: 119
description: Rank an Agent at a game for two, haggling against a fixed opponent from both sides of the table, with each seat's surplus charted, then run a cooperative Task where it plays with itself.
audience: all
nav: true
nav_group: Tutorials
outcome: You can run a Benchmark whose Tasks several Agents share, with rotated seats, a fixed opponent, and per-seat running metrics, and a cooperative party Task in a Benchmark.
---
<!-- examples: negotiation -->

# Negotiation

Two Agents haggle over a used bike or a camera. They take turns to
offer a price until one accepts, one walks away, or the offers run out. Each knows only
its own number: the item's worth to the buyer, or its cost to the seller.

To measure the Agent, not its opponent, rank it against one fixed opponent from both
seats. Then it plays with itself in a cooperative Task.

## Before you start

Install Plural with the [Quickstart](../getting-started.md), and Docker: the market
seats each player as its own OS user. The project is
`examples/negotiation` in the [Plural repository](https://github.com/lastlabs-ai/plural):

```bash
git clone https://github.com/lastlabs-ai/plural.git
cp -R plural/examples/negotiation negotiation
cd negotiation
```

In the `market` Environment, a buyer (`seat_1`) and a seller (`seat_2`) share one App,
and in `vault`, two partners do. You rank `negotiator-luna`. The fixed opponent is
`steady-haggler`, an Agent whose Harness calls no model.

## A game for two

The market seats exactly two, isolated so neither reads the other's number:

```yaml
# part of environments/market/environment.yaml
party:
  min: 2
  max: 2
  isolation: isolated
```

Each Task pins `party_size: 2`, so a Benchmark ranks every Agent at the same game. A
haggling Task sets `competitive: true`, because its seats compete.

## Each seat's surplus, and a gate per seat

After each offer, the `deal-books` Verifier's `measure` hook returns each metric per
seat. The buyer's surplus is
its value less the price, and the seller's is the price less its cost. Each Agent gets
its own seat's surplus. With `seat_aggregate: sum`, the episode's value is the total
the deal created. `share` scores each seat's part of the surplus a deal could make. The `fair_deal`
gate says whether each seat did its work:

```yaml
# part of verifiers/deal-books/verifier.yaml
checks:
  - name: share
    scale: [0, 1]
  - name: surplus_usd
    number: USD
    over_time: final
    seat_aggregate: sum
  - name: fair_deal
    number: true
    over_time: final
    seat_aggregate: min
    gate: true
    target: ">= 1"
```

A seat passes once a deal closes inside its own limit. With `seat_aggregate: min`, the Trial passes only when both sides pass.

## Rank against a fixed opponent

The `negotiation` Benchmark names an opponent, and rotates seats:

```yaml
# part of benchmarks/negotiation/benchmark.yaml
opponents:
  - steady-haggler@1.0.0
seatings: rotate
primary_metric: surplus_usd
```

The opponent fills each seat the ranked Agent doesn't, and is never ranked. With
`seatings: rotate`, each Task plays once from each seat. A Benchmark refuses a
competitive Task with no opponents, since the ranked Agents would only play each other.

```bash
plural run -b negotiation -a negotiator-luna --budget-usd 0.5
```

The summary gives the Agent's score and `surplus_usd` overall, `as seat_1`, and
`as seat_2`.

## Play together

In the cooperative `two-keys` Task, each partner knows two digits of a four-digit code.
They open the vault by sharing them on a board both read. The Task isn't competitive,
so the `teamwork` Benchmark, with no opponents, seats the ranked Agent in both seats:

```bash
plural run -b teamwork -a negotiator-luna --budget-usd 0.5
```

The vault's party is `isolation: shared`: the partners run as one OS user, which the
`local` Runtime can give. A Benchmark refuses a competitive Task whose seats are
shared, since each seat could act for its rival.

## Next

- [Several Agents in one Task](../project/multi-agent.md): parties, seats, and
  isolation.
- [Measure while the episode runs](../project/verifiers.md#measure-while-the-episode-runs).
- [Vending machine for a year](vending-sim.md): a long episode with simulated time.
