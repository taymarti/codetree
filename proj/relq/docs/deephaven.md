# relq and Deephaven

Deephaven keeps tables up to date while data arrives, and shows them. relq can use it in three ways:

1. **As a source.** Tables on a Deephaven server fill datasets, and the server does as much of the query as it can.
2. **As the one who drives.** An app whose data is all on one server is turned into ordinary live Deephaven tables. relq has nothing left to do.
3. **As a feed.** relq steps the app itself and follows Deephaven's tables. Listeners, databases and other sinks need this.

The queries are the same in all three.

## The data on this page

The page needs `pip install deephaven-server` and Java 17. It starts a Deephaven worker in its own process. In a real worker or persistent query, leave out the first two statements, and take your tables from `db.live_table(...)`.

```python
from relq.backends.deephaven_ import start
start()                                            # stands in for a real worker

import time

from deephaven import dtypes, new_table
from deephaven.column import datetime_col, double_col, string_col
from deephaven.stream import blink_to_append_only
from deephaven.stream.table_publisher import table_publisher

import relq as rq
from relq import F64, I64, STR, col
from relq.backends.deephaven_server import DeephavenServer

SEC = 1_000_000_000                                # int: relq counts time in nanoseconds here
NINE = 1_766_739_600 * SEC                         # int: 2025-12-26 09:00 UTC


def rows(*what):
    """A Deephaven table of quotes. what: tuples (seconds after nine, symbol, mid)"""
    return new_table([string_col("Symbol", [sym for _, sym, _ in what]),
                      datetime_col("Timestamp", [NINE + s * SEC for s, _, _ in what]),
                      double_col("Mid", [mid for _, _, mid in what])])


blink, publisher = table_publisher("quotes", {"Symbol": dtypes.string, "Timestamp": dtypes.Instant, "Mid": dtypes.double})
quote_table = blink_to_append_only(blink)          # deephaven Table: grows whenever `publisher.add(...)` is called


def publish(*what):
    """Add quotes to quote_table, and give Deephaven the time to notice."""
    publisher.add(rows(*what))
    time.sleep(1.5)


quotes = rq.dataset("quotes", {"sym": STR, "ts": I64, "mid": F64}, time="ts", late=2 * SEC, doc="Middle prices, at most 2 s late.")
NAMES = {"sym": "Symbol", "ts": "Timestamp", "mid": "Mid"}                   # dict: our column -> the table's column
here = DeephavenServer()                           # the worker this code runs in
```

From another process, everything looks the same, except that tables may be given by name:

```python proposed
from pydeephaven import Session                    # pip install pydeephaven

plant = DeephavenServer(Session("host", 10000))    # a server on another machine
remote_quotes = plant.table("quotes", NAMES)       # the table that is called "quotes" there
```

## As a source

```python
history = rows((0, "TY", 110.0), (30, "TY", 110.5), (61, "TY", 111.0), (62, "US", 118.0))        # deephaven Table that stands still

high = quotes.filter(col.sym == "TY").select("mid", bar=(col.ts - NINE).bucket(60 * SEC)).group_by("bar").agg(high=col.mid.max())
print(rq.run(high, "live", log=print, quotes=here.table(history, NAMES)).sort_by("bar").to_pylist())
```

```text
deephaven[quotes]: bar, high -> 2 rows
   ran there:
     #0  Source quotes append-only
     #1  Filter #0: (sym == 'TY')
     #2  Select #1: bar = bucket((ts - 1766739600000000000), 60000000000); __a0 = mid
     #3  AggBy #2: by ['bar']; __a0 = max(__a0)
     #4  Select #3: bar; high = __a0
[{'bar': 0, 'high': 110.5}, {'bar': 60000000000, 'high': 111.0}]
```

The log says which steps ran on the server. When all tables of a query are on it, only the result comes back. If only some are, the largest parts that can run there do so, and the rest runs in your process.

`DeephavenServer(session, allows={"filter"})` limits what relq may ask of the server. That is for servers whose owners don't want joins from outside, and for small queries, where one filter is faster than several steps. relq never sends Python code to a server, and uploads nothing unless `allows` has `"upload"`.

As everywhere, the table is best bound to its dataset in one place, in a catalog:

```python
catalog = rq.Catalog().bind(quotes, here.table(history, NAMES), "history")
print(catalog.run(high, "live").sort_by("bar").to_pylist())
```

```text
[{'bar': 0, 'high': 110.5}, {'bar': 60000000000, 'high': 111.0}]
```

## Deephaven drives

A dashboard needs no code of ours while it runs. It is a few relations over live tables, which is what Deephaven is made for. So relq builds the tables and lets go:

```python
bars = quotes.select("sym", "mid", bar=col.ts.bucket(60 * SEC)).group_by("sym", "bar").agg(high=col.mid.max(), low=col.mid.min())
board = quotes.group_by("sym").agg(high=col.mid.max(), n=rq.count())

app = rq.App(bars=bars.final(), board=board)
running = app.start(quotes=here.table(quote_table, NAMES),
                    to={"bars": here.sink("bars_1m", {"sym": "Symbol", "bar": "Minute"}, times=["bar"], scope=globals()),
                        "board": here.sink("board_now", scope=globals())})
print(type(running.tables["board"]).__name__, "that ticks:", running.tables["board"].is_refreshing)
```

```text
Table that ticks: True
```

`sink` names a table for the people who will look at it. `bars_1m` and `board_now` are ordinary live tables in the worker's scope now, and `scope=globals()` is what puts them there:

```python
def show(what):
    """Print both outputs. what: str"""
    print(what, "| board:", running.read("board").to_pylist(), "| finished bars:", running.read("bars").select(["sym", "high", "low"]).to_pylist())


publish((5, "TY", 110.0), (20, "TY", 110.5))
show("09:00:20")
publish((61, "TY", 111.0))
show("09:01:01")
publish((62, "TY", 111.25))
show("09:01:02")
```

```text
09:00:20 | board: [{'sym': 'TY', 'high': 110.5, 'n': 2}] | finished bars: []
09:01:01 | board: [{'sym': 'TY', 'high': 111.0, 'n': 3}] | finished bars: []
09:01:02 | board: [{'sym': 'TY', 'high': 111.25, 'n': 4}] | finished bars: [{'sym': 'TY', 'high': 110.5, 'low': 110.0}]
```

The first bar isn't published when the first quote of the next minute arrives, since a quote may be two seconds late. It is published as soon as nothing can change it any more. [Tutorial 2](tutorial-2-live-and-final.md) explains `final()`.

What this way can't do is run your code when something changes. Listeners, databases and hand-fed sources are refused, with a message that says what to use instead:

```python
try:
    rq.App(board=board).listen("board", print).start(quotes=here.table(quote_table, NAMES))
except Exception as problem:
    print(type(problem).__name__ + ":", problem)
running.close()
```

```text
ValueError: Deephaven steps this app by itself. For listeners, let relq step it: app.start("python", "live", ...)
```

### Late rows, and tables that aren't append-only

For `final()`, Deephaven has to judge each row by those before it. This takes a table that only grows at its end. relq checks for that and refuses other tables, because a table that is changed in the middle could take back what was final.

Some tables only grow, but don't say so. Partitioned tables may be like that. `accept={"late"}` tells relq to go ahead without the check. A late row then counts, and may change a result that had been released.

## relq steps, Deephaven feeds

When something must happen with the results, relq follows the tables and does the work itself:

```python
import sqlite3

prices_db = sqlite3.connect(":memory:", check_same_thread=False)             # sqlite3.Connection, stands for a real database
prices_db.execute("CREATE TABLE board (sym PRIMARY KEY, high, n)")

following = (rq.App(board=board)
             .listen("board", lambda update, app: print("changed:", update.added))
             .start("python", "live", quotes=here.table(quote_table, NAMES), to={"board": rq.SqlTable(prices_db, "board")}))
following.cycle()
publish((70, "US", 118.5))
following.wait(5)                                  # until there is something new, or 5 seconds
following.cycle()
print(prices_db.execute("SELECT * FROM board ORDER BY sym").fetchall())
following.close()
```

```text
changed: [{'sym': 'TY', 'high': 111.25, 'n': 4}]
changed: [{'sym': 'US', 'high': 118.5, 'n': 1}]
[('TY', 111.25, 4), ('US', 118.5, 1)]
```

In a program that runs by itself, `threading.Thread(target=following.run).start()` or `await following.serve()` takes the place of `wait` and `cycle`.

- In a worker, all tables are followed together. What Deephaven changes in one update arrives as one change, and nothing is missed between the contents of a table and its first change.
- From another process, each table is a subscription of its own, so changes to two tables may arrive apart. This takes `pip install pydeephaven-ticking`.
- Only the columns and rows that are used are sent.
- If a table fails, the app goes on with what it has. `following.lost` says why, and `following.stale` which outputs are affected.

## Which one to use

| | Deephaven drives | relq steps |
|---|---|---|
| Results are | live tables on the server | tables, databases, files, messages |
| Your code runs when something changes | no | yes |
| Data from | one server | anywhere |
| Components, services, record and replay | no | yes |
| Work is done in | Deephaven's update graph | your process |

There is a third possibility, `"deephaven-stepped"`, which uses Deephaven as the engine on an update graph that relq steps. It exists for tests, where it shows that all engines agree. It is slow, since every small step costs a whole update of the graph.

## What was tested

All of this ran against the open-source version of Deephaven, in one process and over a connection, with made-up data. It hasn't run on Deephaven Enterprise. The first thing to find out there is whether live partitioned tables say that they are append-only:

```python proposed
# db: the object for reading tables that every worker of Deephaven Enterprise has
table = db.live_table("Market", "Quotes")          # deephaven Table
print(table.j_table.getAttribute("AppendOnly"))
```

The [roadmap](roadmap.md) has this first in the list.
