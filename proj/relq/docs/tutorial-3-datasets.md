# Tutorial 3: one dataset, many sources

This tutorial follows one dataset as it grows: from a file on somebody's laptop to a mix of history, several live sources and stored results. The queries on it never change. [Extending relq](extending.md) explains the individual steps; here they are put together. The example is the prices of energy at a few hubs.

## The data on this page

```python
import csv
import json
import sqlite3
from pathlib import Path

import relq as rq
from relq import F64, I64, STR, col, count

HOUR = 3_600                                       # int: seconds
DAY = 24 * HOUR
HUBS = ["NORTH", "SOUTH", "WEST"]                  # list of str


def price(hub, ts):
    """Made-up prices, the same whenever they are asked for. float"""
    return 40.0 + 5 * HUBS.index(hub) + (ts // HOUR) % 7


def rows(start, end, hubs=HUBS):
    """One price per hub and hour from start until before end. list of dicts"""
    return [{"hub": h, "ts": t, "price": price(h, t)} for t in range(start, end, HOUR) for h in hubs]


def show(table):
    """Print a pyarrow.Table, sorted, because the rows of a result have no order."""
    print(table.sort_by([(c, "ascending") for c in table.column_names]).to_pandas().to_string(index=False))
```

## Day one: a file

Somebody has a file with two days of prices and a question. The dataset is declared first, although there is only one source:

```python
prices = rq.dataset("prices", {"hub": STR, "ts": I64, "price": F64}, time="ts", late=60,
                    units={"ts": "seconds", "price": "EUR per MWh"}, owner="energy data", doc="One row per hub and hour.")

with open("prices.csv", "w", newline="") as file:                            # the file somebody has
    writer = csv.writer(file)
    writer.writerow(["hub", "ts", "price"])
    writer.writerows(r.values() for r in rows(0, 2 * DAY))


def from_file():
    """The rows of the file. list of dicts"""
    with open("prices.csv", newline="") as file:
        return [{"hub": r["hub"], "ts": int(r["ts"]), "price": float(r["price"])} for r in csv.DictReader(file)]


laptop = rq.Catalog().bind(prices, from_file, "file", until=2 * DAY)

daily = (prices.select("hub", "price", day=col.ts.bucket(DAY))
         .group_by("hub", "day").agg(average=col.price.mean(), hours=count()))
show(laptop.run(daily.filter(col.day < 2 * DAY)))
```

```text
  hub   day  average  hours
NORTH     0    42.75     24
NORTH 86400   43.125     24
SOUTH     0    47.75     24
SOUTH 86400   48.125     24
 WEST     0    52.75     24
 WEST 86400   53.125     24
```

`from_file` is passed and not called: a function is called each time a query needs the rows, and not at all if none does.

The query says which days it wants. Asked for everything, relq would point out that the file ends:

```python
try:
    laptop.run(daily)
except rq.Gap as gap:
    print(gap)
```

```text
prices: nothing covers it from 172800 on. Bindings: file (before 172800). Limit the query, bind more, or accept it with allow_partial=True
```

## Week two: a database

The history turns out to be in a database, with a year of prices, other names, and one hub that was called something else. The laptop's catalog stays as it is. The new deployment has its own:

```python
db = sqlite3.connect(":memory:")                                             # stands for the real database
db.execute("create table SPOT(LOC text, HOUR_NO integer, PX_CENTS integer)")
db.executemany("insert into SPOT values (?, ?, ?)",
               [({"WEST": "W-OLD"}.get(r["hub"], r["hub"]), r["ts"] // HOUR, round(r["price"] * 100)) for r in rows(0, 30 * DAY)])

spot = rq.source("spot", {"LOC": STR, "HOUR_NO": I64, "PX_CENTS": I64})      # the table as it is
as_prices = spot.select(hub=rq.if_else(col.LOC == "W-OLD", "WEST", col.LOC), ts=col.HOUR_NO * HOUR, price=col.PX_CENTS / 100)

server = rq.Catalog().bind(prices, {"spot": rq.Sql(db, "SPOT")}, "database", via=as_prices, until=30 * DAY)

first_days = daily.filter(col.day < 2 * DAY)
same = sorted(map(str, server.run(first_days).to_pylist())) == sorted(map(str, laptop.run(first_days).to_pylist()))
print("the database agrees with the file:", same)
```

```text
the database agrees with the file: True
```

The comparison at the end takes one line, because the question is a value that both catalogs can answer. Do it whenever a source is replaced.

## Month two: live prices

Two live feeds come in. One has the hubs in the north and south, the other the one in the west. Neither knows anything before today, and the database is filled each night.

```python
TODAY = 30 * DAY                                                             # int: when today began

desk = rq.Catalog()
desk.bind(prices, {"spot": rq.Sql(db, "SPOT")}, "database", via=as_prices, until=lambda: TODAY)
desk.bind(prices, [], "feed A", since=lambda: TODAY, only={"hub": ["NORTH", "SOUTH"]}, live=True)
desk.bind(prices, [], "feed B", since=lambda: TODAY, only={"hub": ["WEST"]}, live=True)

board = rq.App(daily=daily, last=prices.group_by("hub").agg(ts=col.ts.max()))
try:
    desk.explain(board, live=True)
except rq.Gap as gap:
    print(gap)
```

```text
prices: nothing covers it from 2592000 on, hub other than 'NORTH', 'SOUTH', 'WEST'. Bindings: database (before 2592000), feed A (from 2592000 on), feed B (from 2592000 on). Bind something live, bind more, or accept it with allow_partial=True
```

relq has a point. Between them the feeds cover three hubs. Is there a fourth? If there is, it is missing. If there isn't, somebody who knows has to say so, and that is a claim like any other: an empty binding for everything else.

```python
desk.bind(prices, [], "there are no other hubs", since=lambda: TODAY, live=True)
print(desk.explain(board, live=True))
```

```text
prices: database, where (ts < 2592000)
prices: feed A, where (hub in ["NORTH", "SOUTH"] & (ts >= 2592000))
prices: feed B, where (hub in ["WEST"] & (ts >= 2592000))
prices: there are no other hubs, where ((hub is null | not hub in ["NORTH", "SOUTH", "WEST"]) & (ts >= 2592000))
```

`until` and `since` are functions here, so the same catalog is right tomorrow. An empty list with `live=True` stands for a source whose rows are staged by hand. In a real deployment, that would be a table that ticks, or a [subscription](tutorial-5-subscriptions-and-recovery.md).

```python
running = desk.start(board, "python", "live")
running.cycle()                                                              # the history
print("history:", running.read("daily").num_rows, "rows")

running.stage(**{"prices/feed A": rows(TODAY, TODAY + 3 * HOUR, ["NORTH", "SOUTH"]),       # sources are called dataset/binding
                 "prices/feed B": rows(TODAY, TODAY + 2 * HOUR, ["WEST"])})
changes = running.cycle()
for row in sorted(changes["daily"].added, key=str):
    print(row)
running.close()
```

```text
history: 90 rows
{'hub': 'NORTH', 'day': 2592000, 'average': 42.333333333333336, 'hours': 3}
{'hub': 'SOUTH', 'day': 2592000, 'average': 47.333333333333336, 'hours': 3}
{'hub': 'WEST', 'day': 2592000, 'average': 53.0, 'hours': 2}
```

What if a feed sends something that isn't its business? The binding of feed A claims two hubs from today on. Rows outside that are ignored, so overlapping feeds don't count anything twice.

If half an answer is better than none, say so where it is asked, and it will be in the log:

```python
partial = rq.Catalog()
partial.bind(prices, rows(0, DAY, ["NORTH"]), "one hub", only={"hub": ["NORTH"]})
print(partial.run(daily.filter(col.hub == "NORTH")).num_rows, "row for a question that it covers")

notes = []                                                                   # list of str
print(partial.run(daily, allow_partial=True, log=notes.append).num_rows, "row for one that it doesn't")
print(next(n for n in notes if n.startswith("PARTIAL"))[:55], "...")
```

```text
1 row for a question that it covers
1 row for one that it doesn't
PARTIAL prices: nothing covers it at any time, hub othe ...
```

## Month three: stored results

The daily averages have become popular. Computing them from all prices for every reader is a waste, so they get a name and are stored each night.

```python
averages = rq.dataset("averages", define=daily, key=("hub", "day"), time="day", owner="energy data", doc="Average price per hub and day.")

db.execute("create table AVERAGES(hub text, day integer, average real, hours integer, primary key (hub, day))")
db.execute("create table PUBLISHED(name text primary key, record text)")


def publish_until(end):
    """The nightly job: store the averages of all days before `end`, with a record of what they mean. end: int"""
    server.run(averages.filter(col.day < end), to=rq.SqlTable(db, "AVERAGES", mode="replace"))
    db.execute("insert or replace into PUBLISHED values ('averages', ?)", [json.dumps(server.record(averages, until=end))])
    db.commit()


publish_until(TODAY)
print(db.execute("select count(*) from AVERAGES").fetchone()[0], "rows stored")
```

```text
90 rows stored
```

Readers bind the table with its record, and let relq compute what it doesn't reach:

```python
record = json.loads(db.execute("select record from PUBLISHED where name = 'averages'").fetchone()[0])        # dict
reader = rq.Catalog()
reader.bindings["prices"] = desk.bindings["prices"]                          # the prices as the desk has them
reader.bind(averages, rq.Sql(db, "AVERAGES"), "stored", record=record).compute(averages)

print(reader.explain(averages.filter(col.day < TODAY)))                      # old days only: the prices aren't touched
print("--")
print(reader.explain(averages, live=True))
```

```text
averages: stored, where (day < 2592000)
--
averages: stored, where (day < 2592000)
averages: computed, where (day >= 2592000)
prices: feed A, where (hub in ["NORTH", "SOUTH"] & (ts >= 2592000))
prices: feed B, where (hub in ["WEST"] & (ts >= 2592000))
prices: there are no other hubs, where ((hub is null | not hub in ["NORTH", "SOUTH", "WEST"]) & (ts >= 2592000))
```

A dashboard over `averages` now reads 90 small rows and computes today's from the live feeds, and its author wrote `averages` and nothing else.

## Later: does it still agree?

Stored tables drift. A price is corrected after the nightly job, or somebody repairs a row by hand. `compare` computes the definition again and shows the differences:

```python
db.execute("update AVERAGES set average = 99.0 where hub = 'WEST' and day = ?", [3 * DAY])         # somebody repairs a row
wrong, missing = reader.compare(averages, "stored")                          # two Counters of row tuples
print("only in the table:     ", dict(wrong))
print("only in the definition:", dict(missing))
```

```text
only in the table:      {('WEST', 259200, 99.0, 24): 1}
only in the definition: {('WEST', 259200, 53.0, 24): 1}
```

And if the definition itself changes, old tables stop being accepted. From one day to the next, that is an error at the start of a program and not a wrong number at the end of it:

```python
better = prices.filter(col.price > 0).select("hub", "price", day=col.ts.bucket(DAY)).group_by("hub", "day").agg(average=col.price.mean(), hours=count())
averages = rq.dataset("averages", define=better, key=("hub", "day"), time="day")                    # leaves out prices of 0
try:
    rq.Catalog().bind(averages, rq.Sql(db, "AVERAGES"), "stored", record=record)
except ValueError as error:
    print(str(error)[:62], "...")
```

```text
averages: this table was published with another definition (ae ...
```

## What to take from it

- The dataset came first, and cost one statement.
- Each deployment has its own catalog. The laptop, the server and the desk ran the same `daily`.
- Bindings say what they cover, and relq holds the queries to it.
- A stored result is a dataset like others, with a definition that keeps it honest.

Next: [Tutorial 4: programs that react](tutorial-4-programs.md).
