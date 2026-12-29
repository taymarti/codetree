# Tutorial 6: trading

`relq_trading` is a small library on top of relq. relq doesn't know it exists: everything in it is made from the datasets, relations, components and services of the earlier tutorials. This page builds a strategy with it that holds "the 10-year bond", whatever bond that is today. When a new bond takes over, the strategy sells the old one and buys the new one. The change happens after hours, which is what makes it interesting.

All prices and names are made up.

## The data on this page

```python
import relq as rq
from relq import F64, I64, STR, col
from relq_trading import Flow, Paper, gate, pursue
from relq_trading.parts import asks, refusals

HOUR, DAY = 60, 24 * 60                            # int: time is in minutes on this page

quotes = rq.dataset("quotes", {"sym": STR, "ts": I64, "bid": F64, "ask": F64}, key="sym", time="ts", doc="The latest price of each bond.")
alias = rq.dataset("alias", {"alias": STR, "since": I64, "sym": STR}, key=("alias", "since"), doc="What a name stands for, and from when.")
wish = rq.dataset("wish", {"alias": STR, "qty": I64}, key="alias", doc="How much we want of each name.")
limits = rq.dataset("limits", {"sym": STR, "most": I64, "largest": I64}, key="sym", doc="The largest position, and the largest single order.")

QUOTES = [                                         # list of dicts: a quote for both bonds every half hour, 08:00 to 17:00, for two days
    {"sym": sym, "ts": day * DAY + minute, "bid": mid + day * 0.25 - 0.0625, "ask": mid + day * 0.25 + 0.0625}
    for day in (0, 1) for minute in range(8 * HOUR, 17 * HOUR + 1, 30) for sym, mid in (("OLD", 99.5), ("NEW", 100.25))
]
FACTS = {                                          # dict: dataset name -> list of dicts
    "alias": [{"alias": "10Y", "since": 0, "sym": "OLD"}, {"alias": "10Y", "since": 18 * HOUR, "sym": "NEW"}],
    "wish": [{"alias": "10Y", "qty": 5}],
    "limits": [{"sym": "OLD", "most": 10, "largest": 10}, {"sym": "NEW", "most": 10, "largest": 10}],
    "hours": [{"calendar": "NY", "session": f"day {day + 1}", "opens": day * DAY + 8 * HOUR, "closes": day * DAY + 17 * HOUR} for day in (0, 1)],
}


def clock(t):
    """Minutes since the start, as text. t: int"""
    return f"day {t // DAY + 1} {t % DAY // HOUR:02d}:{t % HOUR:02d}"
```

## Orders are rows

A `Flow` is the datasets of one stream of orders, and relations over them:

```python
flow = Flow("orders")
print(list(flow.orders.schema))
print(list(flow.reports.schema))
print(list(flow.fills.schema))
```

```text
['id', 'sym', 'qty', 'px', 'group', 'live']
['id', 'n', 'state', 'why', 'at']
['fill', 'id', 'sym', 'qty', 'px', 'fee', 'at']
```

An order is a row with a key. To send one, write the row. To change it, write it again with another price or quantity. To cancel it, write it with `live=False`. What the other side says comes back as reports and fills.

There is no order object with a state that somebody must keep up to date. How far an order got is a relation over orders, reports and fills, and so is everything that follows from it. Here is one moment in the life of three orders, as plain data:

```python
SENT = [                                           # list of dicts: three orders for one bond
    {"id": "a", "sym": "OLD", "qty": 5,  "px": None,  "group": None, "live": True},
    {"id": "b", "sym": "OLD", "qty": 4,  "px": 99.25, "group": None, "live": True},
    {"id": "c", "sym": "OLD", "qty": -2, "px": 99.75, "group": None, "live": True},
]
DONE = [{"fill": "f1", "id": "a", "sym": "OLD", "qty": 5, "px": 99.5, "fee": 0.0, "at": 1},      # list of dicts: a is filled, b in part
        {"fill": "f2", "id": "b", "sym": "OLD", "qty": 1, "px": 99.25, "fee": 0.0, "at": 2}]
moment = {"orders": SENT, "orders_fills": DONE, "orders_reports": []}                            # dict: dataset name -> rows

print(rq.run(flow.position.select("sym", "qty"), **{n: moment[n] for n in ["orders_fills"]}).to_pylist())
print(rq.run(flow.open.select("id", "left"), **moment).to_pylist())
print(rq.run(flow.exposure, **moment).to_pylist())
```

```text
[{'sym': 'OLD', 'qty': 6}]
[{'id': 'b', 'left': 3}, {'id': 'c', 'left': -2}]
[{'sym': 'OLD', 'pos': 6, 'most': 9, 'least': 4}]
```

The last line is the one that limits are about. We hold 6. If everything open fills, it could become 9 or 4, and nobody knows which. A limit that only looks at the 6 would be passed sooner or later.

## What we want

The current bond is the one the alias stands for, and `rq.effective` finds it. The rest is joins and sums:

```python
today = rq.effective("alias_today", alias, "alias", "since")
targets = wish.join(today, on="alias").group_by("sym").agg(qty=col.qty.sum())
print(today)
print(targets)
```

```text
Rel(alias: str, since: i64, sym: str)
Rel(sym: str, qty: i64)
```

Now for the part that is easy to get wrong: which prices do we need? At 18:00 the alias moves to the new bond. The old one isn't a target any more, but we still hold it, and can't sell it until the market opens. If its prices went away with the alias, the strategy would be blind to its own position the whole night.

So we need prices for what we want, what we hold, and what has an open order, as a union:

```python
prices = rq.feed("prices", topics={"sym": STR}, gives=[quotes])
wanted = (targets.select("sym")
          .union(flow.position.filter(col.qty != 0).select("sym"), flow.open.select("sym")).distinct())

hours = rq.Sessions("hours")
tradable = (prices.ready.with_columns(calendar="NY")
            .join(hours.open.select("calendar"), on="calendar").select("sym"))                   # prices are there, and the market is open
```

## Two components

`pursue` writes orders that bring positions to their targets. `gate` lets an order through if no limit can be passed even if everything open fills. Between them is a dataset of requests, so there is a row for everything that was asked, also for what was refused:

```python
requests = asks("requests", flow)                  # Dataset with the columns of an order
refused = refusals("refused")                      # Dataset: id, n, why, at

roll = pursue("roll", targets, flow, requests, allowed=tradable, together=True)
risk = gate("risk", requests, flow, limits, refused)
```

`together=True` puts orders that are written at the same time into one group, and the gate passes a group whole or not at all. Selling the old bond without buying the new one would be a position nobody asked for.

Both components wait for confirmation in the right places. While a cancel is on its way, nobody knows how much of the order is left, so `pursue` writes nothing new for that bond. When an order is rejected it tries again later, and gives up after three times.

## The program

```python
pnl = flow.pnl(quotes.select("sym", mid=(col.bid + col.ask) / 2))

program = rq.Program(
    components=[roll, risk],
    services=[prices, flow.service("broker")],
    needs={prices: wanted},
    position=flow.position, pnl=pnl, orders=flow.orders, fills=flow.fills, refused=refused, topics=prices.status,
)
```

`Paper` is a simulated market. It is told of orders and answers with reports and fills. Orders take a minute to get there here, and answers a minute to come back:

```python
def services():
    """What fills the program's services in a simulation. Returns a dict: name -> service"""
    return {"prices": rq.Playback({quotes: (QUOTES, "ts")}, delay=2), "broker": Paper(flow, quotes, out=1, back=1)}


run = program.simulate(FACTS, services())
for event in run.record:                           # event: dict, one line of the record
    if event.get("to") == "prices":
        for sign, part in (("+", "add"), ("-", "gone")):
            for topic in event[part].get("topics", []):
                print(clock(event["at"]), "prices", sign, topic["sym"])
    for fill in event.get("up", {}).get("orders_fills", []):
        print(clock(event["at"]), f"filled {fill['qty']:+d} {fill['sym']} at {fill['px']}")
```

```text
day 1 00:00 prices + OLD
day 1 08:02 filled +5 OLD at 99.5625
day 1 18:00 prices + NEW
day 2 08:02 filled +5 NEW at 100.5625
day 2 08:02 filled -5 OLD at 99.6875
day 2 08:02 prices - OLD
```

Read it as a story. The first bond is bought when the market opens. At 18:00 the alias moves. The prices of the new bond are subscribed, and those of the old one stay. Nothing is traded, since the market is closed. In the morning both legs go out together. Only when the old bond is sold are its prices dropped.

No line of the strategy says "overnight" or "roll". It follows from what is wanted, what is held, and when the market is open.

```python
print({r["sym"]: r["qty"] for r in run.rows("position")})
print({r["sym"]: r["pnl"] for r in run.rows("pnl")})
```

```text
{'NEW': 5, 'OLD': 0}
{'NEW': -0.3125, 'OLD': 0.625}
```

## A limit that stops it

Lower the limit of the new bond and run it again:

```python
tight = FACTS | {"limits": [{"sym": "OLD", "most": 10, "largest": 10}, {"sym": "NEW", "most": 3, "largest": 10}]}
stopped = program.simulate(tight, services())
print({r["sym"]: r["qty"] for r in stopped.rows("position")})
print([(clock(r["at"]), r["id"], r["why"]) for r in stopped.rows("refused")])
```

```text
{'OLD': 5}
[('day 2 08:00', 'roll-2', 'NEW: could reach 5, the limit is 3'), ('day 2 08:00', 'roll-3', 'NEW: could reach 5, the limit is 3')]
```

The new bond can't be bought, so the old one isn't sold either. The reason is a row in a dataset. It can go to a screen, a log or an alert like every other relation.

## Research from the record

The record of a run has every outside event. `rq.contents` gets the datasets back out of it, and then any relation can be run on them, on any engine, without the program:

```python
kept = rq.contents(run.record)                     # dict: dataset name -> table
print(sorted(kept))

needed = [s.name for s in pnl.plan().sources]      # list of str: the datasets that pnl reads
print(rq.run(pnl.select("sym", "pnl"), "polars", **{n: kept[n] for n in needed}).sort_by("sym").to_pylist())
```

```text
['alias', 'alias_today', 'hours', 'hours_closed', 'hours_opened', 'limits', 'orders', 'orders_fills', 'orders_reports', 'prices_topics', 'quotes', 'requests', 'wish']
[{'sym': 'NEW', 'pnl': -0.3125}, {'sym': 'OLD', 'pnl': 0.625}]
```

It is the same `pnl` object that ran in the program. There is no second version of the formula in a notebook that may have drifted away from the first.

Questions that nobody thought of beforehand work the same way. How much did each trade pay compared with the middle of the market at that moment?

```python
ticks = rq.dataset("ticks", {"sym": STR, "ts": I64, "bid": F64, "ask": F64}, time="ts", doc="Every quote, not only the latest.")
middle = ticks.select("sym", "ts", mid=(col.bid + col.ask) / 2)
paid = (flow.fills.asof_join(middle, on=(col.at, "ts"), by="sym", take={"mid": "mid"})            # the last quote up to the time of the fill
        .select("sym", "at", "qty", cost=(col.px - col.mid) * col.qty))
print(rq.run(paid, orders_fills=kept["orders_fills"], ticks=QUOTES).to_pylist())
```

```text
[{'sym': 'OLD', 'at': 481, 'qty': 5, 'cost': 0.3125}, {'sym': 'NEW', 'at': 1921, 'qty': 5, 'cost': 0.3125}, {'sym': 'OLD', 'at': 1921, 'qty': -5, 'cost': 0.3125}]
```

Every trade paid half the spread, 0.0625 on each of 5 bonds. That is what an order at the market costs here.

## From simulation to the real thing

The program doesn't change. `start` gets real services instead of simulated ones, a catalog for the data, and a store:

```python proposed
# bus: the client of your price feed, with subscribe(topic, push) and unsubscribe(topic)
# look_up: a function (topic, after) that returns the history of a topic. Both are explained in Tutorial 5
# Gateway: a service class of yours that speaks to the venue
# here: the Catalog that says where alias, wish, limits and hours come from
live = program.start(
    services={"prices": rq.Subscriptions(bus, look_up), "broker": Gateway()},
    catalog=here,
    store=rq.Store("/var/lib/roll"),
)
live.run_live()
```

`Gateway` is the part this library can't have, since it speaks the protocol of one venue. It gets rows in `receive` and answers with reports and fills. Its `resume` matters most. After a restart it compares the orders that were sent with what the venue has, as in [Tutorial 5](tutorial-5-subscriptions-and-recovery.md#being-stopped).

## What the simulation doesn't tell you

- `Paper` has no queue. An order that rests at a price trades as soon as the other side reaches it, while in reality others may be ahead of it. Results for resting orders are too good.
- The market doesn't react to being traded with. Results for large orders are too good as well.
- The library was tested with simulated markets only. The tests check after every fill that no limit is passed, whatever the delays, rejections and partial fills. They don't replace a trial with a real venue's test system.
- A real broker can refuse a cancel, correct a fill or take one back. `Flow` has no words for that yet. It is on the [roadmap](roadmap.md).

## What to take from it

- An order's state is a relation. So are positions, exposure and profit.
- Limits are about what could happen, not about what has.
- Need is a union of what is wanted, held and open.
- Put a dataset between asking and doing. That is where a gate fits, and where the reasons are kept.

Next: [Deephaven](deephaven.md), or the [reference](reference.md).
