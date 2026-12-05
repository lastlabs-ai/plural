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
# Negotiation

In this tutorial two Agents haggle. A buyer and a seller take turns offering a price for
a used bike or a camera, until one accepts, one walks away, or the offers run out. Each
knows only its own number: what the item is worth to the buyer, or what it cost the
seller.

Play such a game against a different opponent each time and you measure the opponent;
play it from one side only and you measure the side. So you will rank an Agent against
one fixed opponent from both seats, then run a cooperative Task where it plays with a
copy of itself.

## Before you start

You need Plural installed (see the [Quickstart](../getting-started.md)) and Docker,
because the market seats each player as its own OS user. The project is
`examples/negotiation` in the [Plural repository](https://github.com/lastlabs-ai/plural):

```bash
git clone https://github.com/lastlabs-ai/plural.git
cp -R plural/examples/negotiation negotiation
cd negotiation
```

It has two Environments: `market`, one App a buyer (`seat_1`) and a seller (`seat_2`)
share, and `vault`, one App two partners share. `negotiator-luna` is the Agent being
ranked, on a small model, and `steady-haggler` is the fixed opponent, a Harness that
calls no model.

## A game for two

The market Environment has a party of exactly two, seated in isolation so neither can
read the other's private number. Each Task pins its party size, so a Benchmark ranks
every Agent at the same game, and a haggling Task says its seats compete:

```yaml
# environments/market/environment.yaml
party:
  min: 2
  max: 2
  isolation: isolated
# tasks/bike-deal/task.yaml
party_size: 2
competitive: true
```

## Each seat's surplus, and a gate per seat

After every offer, the `deal-books` Verifier's `measure` hook returns each metric per
seat, such as `{"surplus_usd": {"seat_1": ..., "seat_2": ...}}`: the buyer's value less
the price, and the price less the seller's cost. The Trial page charts one series per
seat, and each Agent is credited with its own seat's surplus. `seat_aggregate: sum`
makes the episode's value both together, what the deal created.

Surplus says how well a seat did; the `fair_deal` gate says whether it did its job:

```yaml
- name: fair_deal
  kind: running
  aggregate: final
  seat_aggregate: min
  gate: true
  target: ">= 1"
```

A seat passes once a deal closes inside its own limit: the buyer at or under its value,
the seller at or over its cost. A walk-away or running out of offers fails both.
`seat_aggregate: min` passes the Trial only when both sides did.

## Rank against a fixed opponent

The `negotiation` Benchmark names an opponent and rotates the seats:

```yaml
tasks:
  - bike-deal
  - camera-deal
opponents:
  - steady-haggler@1.0.0
seatings: rotate
primary_metric: surplus_usd
```

The opponent fills every seat the ranked Agent doesn't, and is never ranked itself.
`seatings: rotate` plays each Task once from each seat, so every Agent buys and sells
against the same haggler. A Benchmark refuses a competitive Task with no opponents,
since the ranked Agents would only be playing each other.

```bash
plural run -b negotiation -a negotiator-luna --budget-usd 0.5
```

The summary gives each Agent's score and `surplus_usd` overall and `as seat_1` and
`as seat_2`, and lists `steady-haggler` as the fixed opponent.

## Play together

The vault Task, `two-keys`, is cooperative. Each partner knows two digits of a
four-digit code, and they open the vault by sharing what they know on a board they both
read. The Task pins two players and isn't competitive, so the `teamwork` Benchmark,
which has no opponents, seats the ranked Agent in both seats:

```bash
plural run -b teamwork -a negotiator-luna --budget-usd 0.5
```

The vault's party is `isolation: shared`: the partners run as one OS user, which the
`local` Runtime can give. A Benchmark refuses a competitive Task whose seats are shared,
since each seat could read and act for its rival.

## Next

- [Several agents](../project/multi-agent.md), in full: parties, seats, and isolation.
- [Measure while the episode runs](../project/verifiers.md#measure-while-the-episode-runs).
- [Vending machine for a year](vending-sim.md): a long episode with simulated time.
