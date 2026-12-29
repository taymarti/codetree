# Quick start

This page takes about ten minutes. It ends with a program that runs on history, on live rows and in simulated time, from one definition. Everything on it runs as it stands: copy the blocks in order.

## Install

relq needs Python 3.11 or later. The engine for live rows is written in Rust, so building it needs a Rust compiler.

```sh
cd proj/relq
pip install maturin
maturin build --release -m crates/relq-live/Cargo.toml -o dist   # the engine for live rows
pip install dist/*.whl
pip install -e .
```

The Polars engine is a second crate, `crates/relq-polars`. It takes over 20 minutes to compile the first time, and nothing on this page needs it. The Deephaven parts need Java 17.

## The data on this page

Two small lists of rows. `quotes` has mid prices of two bonds, `rfqs` has requests for quotes from clients. Times are whole seconds from some start. Any whole number will do, as long as a program uses one unit throughout; real data usually has nanoseconds.

```python
import relq as rq
from relq import F64, I64, STR, col, count

QUOTES = [                                         # list of dicts, one per row
    {"sym": "10Y", "ts": 0,   "mid": 99.50},
    {"sym": "2Y",  "ts": 5,   "mid": 100.125},
    {"sym": "10Y", "ts": 60,  "mid": 99.75},
    {"sym": "2Y",  "ts": 85,  "mid": 100.25},
    {"sym": "10Y", "ts": 130, "mid": 99.25},
]
RFQS = [
    {"id": 1, "client": "Ann", "sym": "10Y", "side": 1,  "ts": 20},    # side: 1 the client buys, -1 sells
    {"id": 2, "client": "Bob", "sym": "2Y",  "side": -1, "ts": 30},
    {"id": 3, "client": "Ann", "sym": "10Y", "side": -1, "ts": 70},
]


def show(table):
    """Print a result. Every result is a pyarrow.Table; its rows have no order, so sort them."""
    print(table.sort_by([(c, "ascending") for c in table.column_names]).to_pandas().to_string(index=False))
```

## Ask a question

First say what the data looks like. A `dataset` is a name with typed columns. It holds no rows and doesn't say where they are.

```python
quotes = rq.dataset("quotes", {"sym": STR, "ts": I64, "mid": F64}, time="ts", late=2)
rfqs = rq.dataset("rfqs", {"id": I64, "client": STR, "sym": STR, "side": I64, "ts": I64}, time="ts", late=2)
```

`time` names the column that orders the rows, and `late=2` says that a row may arrive up to 2 seconds behind the newest one. Both matter later, for live data.

A query is built from datasets with `filter`, `select`, `join` and `group_by`. This one finds the price when each request came in, the price a minute later, and how far it moved in the client's favour:

```python
priced = (rfqs
          .asof_join(quotes, on="ts", by="sym", take={"then": "mid"})                  # latest quote at or before the request
          .asof_join(quotes, on=(col.ts + 60, "ts"), by="sym", take={"after": "mid"}))  # and 60 seconds later
marks = priced.select("id", "client", "sym", "ts", move=(col.after - col.then) * col.side)

print(marks)          # a query is a plain value: nothing has run yet
```

```text
Rel(id: i64, client: str, sym: str, ts: i64, move: f64)
```

Now give it data:

```python
show(rq.run(marks, quotes=QUOTES, rfqs=RFQS))
```

```text
 id client sym  ts   move
  1    Ann 10Y  20   0.25
  2    Bob  2Y  30 -0.125
  3    Ann 10Y  70    0.5
```

`rq.run` takes each dataset by name. A list of dicts is the simplest thing to give it. pandas and Arrow tables, functions, SQL tables and Deephaven tables work too.

Queries are values, so one can be built from another:

```python
by_client = marks.group_by("client").agg(requests=count(), average=col.move.mean())
show(rq.run(by_client, quotes=QUOTES, rfqs=RFQS))
```

```text
client  requests  average
   Ann         2    0.375
   Bob         1   -0.125
```

Mistakes show up while the query is built, before any data is read:

```python
try:
    marks.filter(col.client > 3)
except TypeError as error:
    print(error)
```

```text
incompatible types ['i64', 'str']
```

## Say where the data is

Naming the data in every call is fine for a test. In a deployment, a `Catalog` says once what fills each dataset. Here the older quotes are in a database and the newer ones in memory. Neither the query nor its author needs to know.

```python
import sqlite3

db = sqlite3.connect(":memory:")                                   # stands for a real database
db.execute("create table QUOTE_HIST(TICKER text, T integer, PX real)")
db.executemany("insert into QUOTE_HIST values (?, ?, ?)", [(q["sym"], q["ts"], q["mid"]) for q in QUOTES if q["ts"] < 80])
recent = [q for q in QUOTES if q["ts"] >= 80]                      # list of dicts, like QUOTES

here = rq.Catalog()
here.bind(quotes, rq.Sql(db, "QUOTE_HIST", {"sym": "TICKER", "ts": "T", "mid": "PX"}), "database", until=80)
here.bind(quotes, recent, "memory", since=80)
here.bind(rfqs, RFQS, "list")

show(here.run(by_client))
print(here.explain(by_client))
```

```text
client  requests  average
   Ann         2    0.375
   Bob         1   -0.125
rfqs: list
quotes: database, where (ts < 80)
quotes: memory, where (ts >= 80)
```

If the bindings leave a gap that the query needs, relq refuses before it reads anything:

```python
partly = rq.Catalog().bind(quotes, recent, "memory", since=80).bind(rfqs, RFQS)
try:
    partly.run(by_client)
except rq.Gap as error:
    print(error)
```

```text
quotes: nothing covers it before 80. Bindings: memory (from 80 on). Limit the query, bind more, or accept it with allow_partial=True
```

[Adding datasets and sources](extending.md) is about writing these.

## Keep it up to date

An `App` is a set of named queries that stay current as rows arrive. `stage` brings rows in, and `cycle` applies everything staged as one change and returns what it did.

```python
app = rq.App(marks=marks, by_client=by_client)
running = app.start("python", "live")               # relq's own runtime, on the Rust engine
running.stage(quotes=QUOTES[:3], rfqs=RFQS[:2])
running.cycle()
show(running.read("by_client"))

running.stage(quotes=QUOTES[3:], rfqs=RFQS[2:])
changes = running.cycle()                           # dict: output name -> Update
for row in sorted(changes["by_client"].removed, key=str):
    print("gone", row)
for row in sorted(changes["by_client"].added, key=str):
    print("new ", row)
running.close()
```

```text
client  requests  average
   Ann         1     0.25
   Bob         1     0.00
gone {'client': 'Ann', 'requests': 1, 'average': 0.25}
gone {'client': 'Bob', 'requests': 1, 'average': 0.0}
new  {'client': 'Ann', 'requests': 2, 'average': 0.375}
new  {'client': 'Bob', 'requests': 1, 'average': -0.125}
```

The numbers at the end are those of `rq.run`. That is the main promise: at every moment, an output is what the query would give on the rows so far.

If your tables are on a Deephaven server, `app.start(quotes=..., rfqs=...)` with those tables lets Deephaven keep them up to date by itself. See [relq and Deephaven](deephaven.md).

## Wait until a result can't change

The mark of a request is a guess until no quote for its sixtieth second can arrive any more. `final()` holds each row back until then, and lets it out once:

```python
app = rq.App(done=marks.final())
running = app.start("python", "live")
for newest in (62, 90, 135, 200):                   # quotes arrive, and time moves on
    running.stage(quotes=[{"sym": "2Y", "ts": newest, "mid": 100.0}], rfqs=RFQS if newest == 62 else [])
    released = running.cycle().get("done")
    print(newest, [row["id"] for row in released.added] if released else [])
running.close()
```

```text
62 []
90 [1]
135 [2, 3]
200 []
```

Request 1 came at 20, so its mark needs every quote up to 80. A quote at 90 proves that nothing before 88 is missing, so it is released. Request 2 came at 30 and needs every quote up to 90, which takes until the quote at 135.

## React

Some programs have to remember, wait or act. For those there are components: functions that are called when something they read has changed. This one raises an alert when a bond hasn't been quoted for 45 seconds:

```python
alerts = rq.dataset("alerts", {"sym": STR, "at": I64})


@rq.component(reads={"seen": quotes.group_by("sym").agg(last=col.ts.max())}, emits=[alerts])
def silent(change, me):
    for row in change.seen.added:                   # a newer quote moves the timer of its bond
        me.at(row["last"] + 45, row["sym"])
    for sym in change.timers:                       # nobody moved this one in time
        me.emit(alerts, sym=sym, at=me.now)


program = rq.Program(components=[silent], alerts=alerts)
done = program.simulate({"quotes": QUOTES})         # plays the rows in their own time, to the end
show(done.read("alerts"))
```

```text
sym  at
10Y  45
10Y 105
10Y 175
 2Y  50
 2Y 130
```

`program.start(...)` with `run_live()` runs the same program in real time. Everything that happened is in `done.record`, and running it again gives the same record:

```python
again = rq.replay(program, done.record)
print(again.rows("alerts") == done.rows("alerts"), len(done.record), "lines")
```

```text
True 16 lines
```

## Where to go next

| You want to | Read |
|---|---|
| Know why this exists | [Motivation](motivation.md) |
| Write queries | [Tutorial 1: relations](tutorial-1-relations.md) |
| Run live queries | [Tutorial 2: live results and final ones](tutorial-2-live-and-final.md) |
| Add a dataset or a source | [Extending relq](extending.md), then [Tutorial 3: one dataset, many sources](tutorial-3-datasets.md) |
| Write alerts, services or strategies | [Tutorial 4: programs that react](tutorial-4-programs.md) |
| Survive restarts, or trade | [Tutorial 5](tutorial-5-subscriptions-and-recovery.md) and [Tutorial 6](tutorial-6-trading.md) |
| Look something up | [Reference](reference.md) |
| Know what is planned | [Roadmap](roadmap.md) |
