# Roadmap

The aim is one declarative language for data and reactions, and a runtime with replaceable engines. This page shows how far that is: what works today, each with a small example that runs, and what is planned, with a sketch of how it might look.

Code under "Built" runs as it stands. Code under "Planned" is a proposal. It doesn't work yet, and its names may change.

## The data on this page

```python
import relq as rq
from relq import F64, I64, STR, col

MIN = 60                                           # int: times are in seconds
TRADES = [                                         # list of dicts: trades in two bonds
    {"id": 1, "sym": "10Y", "ts": 10,  "qty": 5,  "px": 99.5},
    {"id": 2, "sym": "10Y", "ts": 50,  "qty": 20, "px": 99.75},
    {"id": 3, "sym": "2Y",  "ts": 70,  "qty": 8,  "px": 100.25},
    {"id": 4, "sym": "10Y", "ts": 100, "qty": 10, "px": 99.625},
    {"id": 5, "sym": "10Y", "ts": 190, "qty": 2,  "px": 99.5},
]
trades = rq.dataset("trades", {"id": I64, "sym": STR, "ts": I64, "qty": I64, "px": F64}, time="ts", late=2)
volume = trades.group_by("sym").agg(qty=col.qty.sum())                       # Rel: sym, qty


def show(relation):
    """Run a relation over TRADES and print its rows in order. relation: Rel"""
    for row in sorted(rq.run(relation, trades=TRADES).to_pylist(), key=lambda r: tuple(r.values())):
        print(row)
```

## Overview

| Step | It counts as done when | State |
|---|---|---|
| 1. Deephaven drives relational apps | an ordinary dashboard runs without relq stepping it | Built |
| 2. Datasets and bindings | one program runs on history and live data from two sources, and a gap is refused | Built |
| 3. Event manager | a replay gives the same record, whatever the engine | Built, in Python |
| 4. Subscriptions, sessions, facts that take effect | a change after hours survives a restart overnight | Built |
| 5. State and recovery | a program cut off at any line of its log ends where it would have | Built, first version |
| 6. Trading library | no position passes its limit while orders are in flight | Built, with a simulated market |
| 7. Client interface | a client can describe, read, follow and request | Built |
| 8. More engines and hosts | each agrees with the reference or refuses | csp built, Flink compared |
| 9. [A trial with real tables](#a-trial-with-real-tables) | a dashboard runs on Deephaven Enterprise | Next |
| 10. [Bounded memory](#bounded-memory) | a program with components runs for a month without growing | Planned |
| 11. [Changing a running program](#changing-a-running-program) | a query is added without a restart | Planned |
| 12. [Sorting, running totals and windows](#sorting-running-totals-and-windows) | each has a meaning on snapshots, and all engines agree | Planned |
| 13. [More of what brokers say](#more-of-what-brokers-say) | refused cancels, corrections and busts are rows | Planned |
| 14. [Settled updates only](#settled-updates-only) | an app can ask for fewer updates and never see an unfinished one | Planned |

The order of the first eight was chosen so that each is useful alone. Datasets and dashboards help everybody, with no event handler in sight.

## Built

### One query, several engines

```python
for engine in ("pandas", "polars", "live"):
    print(engine, rq.run(volume, engine, trades=TRADES).sort_by("sym").to_pylist())
```

```text
pandas [{'sym': '10Y', 'qty': 37}, {'sym': '2Y', 'qty': 8}]
polars [{'sym': '10Y', 'qty': 37}, {'sym': '2Y', 'qty': 8}]
live [{'sym': '10Y', 'qty': 37}, {'sym': '2Y', 'qty': 8}]
```

### One dataset, several sources, and no silent gaps

```python
catalog = rq.Catalog()
catalog.bind(trades, TRADES[:2], "archive", until=60)
catalog.bind(trades, TRADES[3:], "today", since=90)
try:
    catalog.run(volume)
except rq.Gap as gap:
    print("Gap:", gap)
```

```text
Gap: trades: nothing covers it from 60 until 90. Bindings: archive (before 60), today (from 90 on). Limit the query, bind more, or accept it with allow_partial=True
```

### Live results, and results that are final

```python
bars = trades.select("sym", "qty", minute=col.ts.bucket(MIN)).group_by("sym", "minute").agg(qty=col.qty.sum())
app = rq.App(volume=volume, bars=bars.final()).start("python", "live")
for trade in TRADES:
    app.stage(trades=[trade])
    app.cycle()
    print(trade["ts"], "volume:", app.read("volume").num_rows, "bonds | finished bars:", app.read("bars").num_rows)
```

```text
10 volume: 1 bonds | finished bars: 0
50 volume: 1 bonds | finished bars: 0
70 volume: 2 bonds | finished bars: 1
100 volume: 2 bonds | finished bars: 1
190 volume: 2 bonds | finished bars: 3
```

### Reactions, recorded and replayed

```python
alerts = rq.dataset("alerts", {"sym": STR, "at": I64}, key=("sym", "at"))


@rq.component(reads={"big": trades.filter(col.qty >= 10)}, emits=[alerts])
def notice(change, me):
    for trade in change.big.added:
        me.emit(alerts, sym=trade["sym"], at=me.now)


program = rq.Program(components=[notice], alerts=alerts)
run = program.simulate({trades: TRADES})
print(run.rows("alerts"))
print("the same again:", rq.replay(program, run.record).rows("alerts") == run.rows("alerts"))
```

```text
[{'sym': '10Y', 'at': 50}, {'sym': '10Y', 'at': 100}]
the same again: True
```

Subscriptions and restarts are in [Tutorial 5](tutorial-5-subscriptions-and-recovery.md), trading in [Tutorial 6](tutorial-6-trading.md), Deephaven in [its own page](deephaven.md).

## Planned

### A trial with real tables

Everything so far ran on the open-source version of Deephaven, with made-up data. The next step is a dashboard on Deephaven Enterprise, over live partitioned tables. It needs no new language, only a binding:

```python proposed
from relq.backends.deephaven_server import DeephavenServer

# db: the object for reading tables that every worker of Deephaven Enterprise has
here = DeephavenServer()                           # the worker this runs in
columns = {"id": "TradeId", "sym": "Symbol", "ts": "Timestamp", "qty": "Size", "px": "Price"}      # dict: our column -> theirs
live = rq.Catalog().bind(trades, here.table(db.live_table("Market", "Trades"), columns), "plant")
live.start(rq.App(volume=volume), to={"volume": here.sink("volume", scope=globals())})
```

What we expect to learn is whether those tables say that they are append-only, how fast an app starts on a full day, and which columns people want to see in what order.

The recovery design should be compared with others at the same time. Where another one is better, this one changes.

### Bounded memory

An app without components already forgets rows that nothing can need any more. A program with components keeps every row of its datasets, and so does each checkpoint. The plan is to let a dataset say how long its rows matter:

```python proposed
ticks = rq.dataset("ticks", {"sym": STR, "ts": I64, "px": F64}, time="ts", late=2, keep=60 * MIN)
```

A query that needs more than that would be refused when the program starts, the same way a gap is. Until then, use a key: a dataset with a key keeps one row for each.

### Changing a running program

Outputs of an app can be added while it runs. Those of a program can't yet, and neither can components. A new query means a checkpoint and a restart.

```python proposed
running = program.start(trades=TRADES)             # EventManager
running.add(largest=trades.group_by("sym").agg(qty=col.qty.max()))
running.remove("largest")
```

A new output starts from the current data. A new component is harder. It is not obvious whether it should see what happened before it was there, so it will have to say.

### Sorting, running totals and windows

These are missing for a reason. A relation has no order, and an engine that follows changes would have to redo much of a sorted result when a row comes in the middle. So each needs a meaning on snapshots first, and then a cheap way to keep it up to date.

Some of it can be said today. This is the volume of the last two minutes at each trade, as a join of the trades with themselves:

```python
before = trades.select("sym", then=col.ts, amount=col.qty)
rolling = (trades.select("id", "sym", "ts").join(before, on="sym")
           .filter((col.then <= col.ts) & (col.then > col.ts - 2 * MIN))
           .group_by("id", "sym", "ts").agg(volume=col.amount.sum()))
show(rolling)
```

```text
{'id': 1, 'sym': '10Y', 'ts': 10, 'volume': 5}
{'id': 2, 'sym': '10Y', 'ts': 50, 'volume': 25}
{'id': 3, 'sym': '2Y', 'ts': 70, 'volume': 8}
{'id': 4, 'sym': '10Y', 'ts': 100, 'volume': 35}
{'id': 5, 'sym': '10Y', 'ts': 190, 'volume': 12}
```

It is right, and it pairs every trade with every other one in the same bond. For a few thousand trades that is fine, and for a day of quotes it isn't. The proposal says the same thing in a way that an engine can do well:

```python proposed
rolling = trades.window(by="sym", over="ts", last=2 * MIN).agg(volume=col.qty.sum())
running_total = trades.window(by="sym", over="ts").agg(volume=col.qty.sum())
largest = trades.top(2, by="sym", order=-col.qty)
```

The largest two for each bond can be written today as well, by counting how many are larger:

```python
others = trades.select("sym", more=col.qty)
larger = (trades.join(others, on="sym").filter(col.more > col.qty)
          .group_by("id").agg(n=rq.count()))
show(trades.join(larger, on="id", how="left").with_columns(n=col.n.fill_null(0)).filter(col.n < 2).select("sym", "qty", "id"))
```

```text
{'sym': '10Y', 'qty': 10, 'id': 4}
{'sym': '10Y', 'qty': 20, 'id': 2}
{'sym': '2Y', 'qty': 8, 'id': 3}
```

Two smaller gaps belong here. There is no integer division, so milliseconds can't be turned into whole seconds:

```python proposed
seconds = trades.with_columns(ts=col.ts // 1000)
```

And there are no functions of your own inside a query. That may stay so. A function that only Python knows can't run on a server, can't be pushed down to a database, and can't be compared between engines.

### More of what brokers say

A real broker may refuse a cancel because the order has just traded. It may correct the price of a fill, or take a fill back. `relq_trading` has no words for that. They would become rows like the rest, and position and profit would follow from them, since both are relations over fills:

```python proposed
from relq_trading import Flow

flow = Flow("orders")
corrected = flow.fills.join(flow.corrections, on="fill", how="left")         # corrections: fill, px, qty (0 takes it back)
```

### Settled updates only

A dashboard may show a number that changes twice within a second because one table arrived before another. Some would rather see the settled one a little later:

```python proposed
quiet = rq.App(volume=volume, consistency="when_final")
```

`final()` does that today for single outputs. The setting would do it for a whole app.

### More connections

Live data comes in through any object with `subscribe` and `unsubscribe`, as in [Extending relq](extending.md#a-live-feed). Ready-made ones for common message buses would save everybody the same work. They belong in packages of their own, so that relq doesn't depend on any bus.

## Not planned, and why

- **An event manager in Rust.** The engine is in Rust already. Most of what is left is Python code around the handlers. Rewriting it pays off only for components that are themselves in Rust.
- **Components on Deephaven's update graph.** It puts events together, so it can't keep the order that components rely on. It still computes and publishes.
- **An adapter for hgraph.** Its feedback uses up time on its own clock, so it would need the same treatment as csp. No program has asked for it.
- **A central registry of datasets.** Definitions live in packages, which already have owners, versions and reviews.

## How something gets onto this list

A feature or setting exists only if the Python reference has it, if it has a meaning on snapshots, and if a test can tell it from its absence. Each entry above begins with that, and engines come after. If you miss something, the most useful thing to bring is a query you can't write.
