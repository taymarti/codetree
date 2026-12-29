# Motivation

Large organizations rarely lack data. They have it many times over: a database with years of history, a table server with today's rows, a message bus with the last second, files that somebody exported once. The same prices sit in all of them, with different column names, different units and different gaps.

Every program that uses the data starts by finding out where it is. That work goes into the program's own code, mixed with the question it was meant to answer. The next program does it again, slightly differently. After a few years there are hundreds of queries that nobody can reuse, because each is tied to one source, one range of dates and one author's reading of the columns.

relq separates the two. A program says **what data it needs, what follows from it and what it reacts to**. A deployment says **where the data is and what does the work**. A planner connects them, and refuses when they don't fit.

## The data on this page

```python
import sqlite3

import relq as rq
from relq import F64, I64, STR, col

MINUTE = 60_000                                    # int: times on this page are in milliseconds
SCHEMA = {"sym": STR, "ts": I64, "mid": F64}       # dict: column -> type
ROWS = [                                           # list of dicts: prices of two bonds
    {"sym": "10Y", "ts": 10_000,  "mid": 99.50},
    {"sym": "2Y",  "ts": 20_000,  "mid": 100.25},
    {"sym": "10Y", "ts": 70_000,  "mid": 99.75},
    {"sym": "10Y", "ts": 100_000, "mid": 99.25},
    {"sym": "2Y",  "ts": 130_000, "mid": 100.50},
]


def show(table):
    """Print a pyarrow.Table, sorted, because the rows of a result have no order."""
    print(table.sort_by([(c, "ascending") for c in table.column_names]).to_pandas().to_string(index=False))
```

## The usual way

The question is simple: the highest price of each bond in each minute. Here is how it tends to look in a database, and in a script over exported rows.

```python
db = sqlite3.connect(":memory:")                   # stands for the database with history
db.execute("create table QUOTE_HIST(TICKER text, SECS integer, PX32 real)")     # seconds, and 32nds of a point
db.executemany("insert into QUOTE_HIST values (?, ?, ?)", [(r["sym"], r["ts"] // 1000, r["mid"] * 32) for r in ROWS])

from_database = db.execute("""
    select TICKER, SECS / 60 * 60000 as minute, max(PX32) / 32 as high
    from QUOTE_HIST group by 1, 2 order by 1, 2""").fetchall()

highs = {}                                         # dict: (bond, minute) -> highest price
for r in ROWS:
    key = r["sym"], r["ts"] // MINUTE * MINUTE
    highs[key] = max(highs.get(key, r["mid"]), r["mid"])
from_script = [(*key, high) for key, high in sorted(highs.items())]

print(from_database)
print(from_database == from_script)
```

```text
[('10Y', 0, 99.5), ('10Y', 60000, 99.75), ('2Y', 0, 100.25), ('2Y', 120000, 100.5)]
True
```

They agree here, because the example is small and one person wrote both. The knowledge that the database counts in seconds and 32nds now lives inside one query, where the next person won't find it. A third version, which keeps the numbers current as prices arrive, would share nothing with either.

## The same thing in relq

The question is written once, about a dataset that has a name and a contract but no location:

```python
quotes = rq.dataset("quotes", SCHEMA, time="ts", units={"mid": "points", "ts": "milliseconds"}, owner="prices team")
minutes = quotes.select("sym", "mid", minute=col.ts.bucket(MINUTE)).group_by("sym", "minute").agg(high=col.mid.max())
```

What is odd about the database is also written once, by whoever knows it, where the database is bound to the dataset:

```python
table = rq.source("table", {"TICKER": STR, "SECS": I64, "PX32": F64})           # the columns as the database has them
readable = table.select(sym=col.TICKER, ts=col.SECS * 1000, mid=col.PX32 / 32)  # the same rows as the dataset wants them

research = rq.Catalog().bind(quotes, {"table": rq.Sql(db, "QUOTE_HIST")}, "database", via=readable)
show(research.run(minutes))
```

```text
sym  minute    high
10Y       0    99.5
10Y   60000   99.75
 2Y       0  100.25
 2Y  120000   100.5
```

Now the same question runs elsewhere without being touched. Another deployment takes history from the database until a certain time, and newer rows as they arrive:

```python
NOW = 90_000                                       # int: where history ends in this deployment
desk = rq.Catalog()
desk.bind(quotes, {"table": rq.Sql(db, "QUOTE_HIST")}, "database", until=NOW, via=readable)
desk.bind(quotes, [], "feed", since=NOW, live=True)

running = desk.start(rq.App(minutes=minutes), "python", "live")
running.cycle()
running.stage(**{"quotes/feed": [r for r in ROWS if r["ts"] >= NOW]})           # rows arriving on the live side
running.cycle()
print(running.read("minutes").num_rows, "rows, the same as before:",
      sorted(map(str, running.read("minutes").to_pylist())) == sorted(map(str, research.run(minutes).to_pylist())))
running.close()
```

```text
4 rows, the same as before: True
```

If the two parts didn't meet, the program would not start. It would say which rows nobody covers.

## What this buys

**Queries become shared property.** A definition such as "the price a minute after the trade" is a value in a module. It can be imported, tested on ten rows, and used by a report, a dashboard and an alert.

**Knowledge about sources has one home.** When a column is renamed or a feed moves, one binding changes. The people who know a source maintain its bindings; everybody else reads datasets.

**Research and production run the same text.** There is no second version of a calculation to keep in step with the first.

**Engines can be exchanged.** pandas is the reference, since its implementation is the easiest to check. Polars, Deephaven and an incremental engine in Rust have to agree with it, and random tests compare them. Choosing a fast one is then a decision about speed and not about results.

**Errors come early.** Types are checked while a query is built. Coverage, keys and meanings are checked before anything is read.

## Why reactions belong to it

Many programs stop at a table on a screen. Others have to do something: raise an alert when a feed goes quiet, answer a request, place an order and remember that it is on its way. Such programs usually leave the world of queries altogether. Every number they need is then computed a second time inside event handlers, where nobody can run it on history.

relq keeps as much as possible in relations and adds only what they can't express: components, which are called when something they read has changed, and services, which talk to the outside. A component reads relations and writes datasets. So whatever it saw and whatever it did is data too, and can be studied later with the same queries.

The core knows data, time, components and services. It knows nothing about any trade or science. The [trading library](tutorial-6-trading.md) is a separate package that uses the core like any other program would.

## How it compares

Each of these is good at something, and relq uses several of them.

| | Good at | What relq adds |
|---|---|---|
| SQL databases, Polars, pandas | Questions about rows that are there | The same question on rows that keep coming, and from several places at once |
| [Deephaven](https://deephaven.io/core/docs/conceptual/deephaven-overview/) | Live tables, and tools for looking at them | Datasets that don't depend on one server, results that are marked as final, ordered reactions. Deephaven can run a relq app by itself |
| [Flink](https://nightlies.apache.org/flink/flink-docs-stable/) | Streams at scale, over many machines | Outputs that are right at every step, on one machine |
| [csp](https://github.com/Point72/csp), [hgraph](https://github.com/hhenson/hgraph) | Fast graphs of events | Relations as the main language. A relq program can run as a node of a csp graph |
| Backtesting frameworks | Trading strategies in the shape they foresee | No shape: orders, limits and markets are ordinary datasets and components |

## What it costs

- **Another layer.** When something goes wrong, there is a planner between the question and the engine. `explain` shows what it decided, but one more thing has to be learned.
- **A smaller language.** relq has what all its engines can do in the same way. It has no sorting, no rolling windows and no functions of your own inside a query yet. The [roadmap](roadmap.md) says what is planned.
- **Someone has to own the datasets.** The planner can only be as right as the bindings. If a binding claims to hold rows that it doesn't, relq can't know.
- **It is young.** It has been tested on made-up data and on the open-source version of Deephaven, and not yet in production.

If all your data is in one database and nothing is live, use SQL. If all of it is in Deephaven and your apps are dashboards, Deephaven alone does the job. relq starts to pay when the same questions are asked in several places, or in several modes.

## Principles

1. **Meaning first.** What a query gives is defined on the rows that are there at a moment, and nowhere else. How an engine gets there is its own business.
2. **Refuse rather than guess.** A gap, an ambiguous key or a setting that a backend can't honour is an error that names the way out.
3. **A setting is part of the program, an exception part of the deployment.** Whoever accepts partial data or late rows does so by name, where it can be seen.
4. **The reference is readable.** Every feature exists in plain Python first. Faster versions have to agree with it.
5. **Relations wherever possible.** What is a relation can be tested, reused and studied. Handlers are for the rest.
6. **Nothing is locked.** An engine's own objects can be reached, and every part can be replaced by one that reads and writes the same datasets.
