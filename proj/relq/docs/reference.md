# Reference

What there is, in short. The [tutorials](index.md) explain it. Where a rule has details, the text at the top of the named module has them, and the tests named there check them.

## The data on this page

```python
import sqlite3

import relq as rq
from relq import BOOL, F64, I64, STR, col, count, if_else, lit

A = [                                              # list of dicts: rows of `a`
    {"k": "x", "ts": 10, "n": 7,  "v": 1.5},
    {"k": "x", "ts": 25, "n": -3, "v": None},
    {"k": "y", "ts": 40, "n": 4,  "v": 0.5},
]
B = [{"k": "x", "ts": 5, "w": 100}, {"k": "x", "ts": 20, "w": 200}, {"k": "z", "ts": 0, "w": 300}]      # list of dicts: rows of `b`

a = rq.dataset("a", {"k": STR, "ts": I64, "n": I64, "v": F64}, time="ts", late=5)
b = rq.dataset("b", {"k": STR, "ts": I64, "w": I64}, time="ts", late=5)
c = rq.dataset("c", {"k": STR, "label": STR}, key="k")


def show(relation):
    """Run a relation over A and B and print the rows. relation: Rel"""
    rows = {"a": A, "b": B, "c": [{"k": "x", "label": "first"}]}                                 # dict: dataset name -> rows
    needed = [s.name for s in relation.plan().sources]                                           # list of str
    for row in sorted(rq.run(relation, **{n: rows[n] for n in needed}).to_pylist(), key=str):
        print(row)
```

## Types

`I64`, `F64`, `STR` and `BOOL`. Every column may be null. Times are whole numbers in one unit of your choice; nanoseconds are usual. Decimals and dates don't exist.

## Expressions

```python
examples = {                                       # dict: text -> expression over the columns of `a`
    "arithmetic": col.n * 2 + 1,
    "division gives a float": col.n / 2,
    "comparison": col.n > 0,
    "and, or, not": (col.n > 0) & ~(col.k == "y"),
    "is_null": col.v.is_null(),
    "fill_null": col.v.fill_null(0.0),
    "is_in": col.k.is_in(["y", "z"]),
    "if_else": if_else(col.n > 0, "up", "down"),
    "bucket rounds down": col.ts.bucket(20),
    "to_f64": col.n.to_f64(),
    "a constant": lit(1),
}
for what, expression in examples.items():
    table = rq.run(a.select("ts", value=expression), a=A).sort_by("ts")
    print(f"{what:24}", table.column("value").to_pylist())
```

```text
arithmetic               [15, -5, 9]
division gives a float   [3.5, -1.5, 2.0]
comparison               [True, False, True]
and, or, not             [True, False, False]
is_null                  [False, True, False]
fill_null                [1.5, 0.0, 0.5]
is_in                    [False, False, True]
if_else                  ['up', 'down', 'up']
bucket rounds down       [0, 20, 40]
to_f64                   [7.0, -3.0, 4.0]
a constant               [1, 1, 1]
```

Null in arithmetic and comparisons gives null. `&` and `|` follow SQL: false and null is false, true or null is true. `filter` keeps rows whose condition is true, not those where it is null. NaN becomes null.

## Relations

| | |
|---|---|
| `r.filter(condition)` | rows where it is true |
| `r.select("x", y=expression)` | these columns, in this order |
| `r.with_columns(y=expression)` | all columns, and these |
| `r.group_by("k").agg(s=col.n.sum())` | `sum`, `min`, `max`, `mean`, `count` of an expression, and `count()` of rows |
| `r.agg(...)` | one group of everything. An empty input gives no row |
| `r.distinct()` | each row once |
| `r.join(s, on="k", how="inner")` | `how` is `inner` or `left`. `on` takes a name or a list. Null matches nothing |
| `r.asof_join(s, on=("ts", "ts"), by="k", take={"w": "w"}, max_age=60)` | the last row of `s` at or before a time |
| `r.union(s, t)` | all rows of each, repeated ones too |
| `r.keyed("id")` | claims a key that relq can't prove. It is checked |
| `r.final()` | live: each row once, when it can't change any more |
| `r.schema`, `r.explain()` | column types, and what the query does |

```python
show(a.join(c, on="k", how="left").select("k", "ts", "label"))
show(a.asof_join(b, on=("ts", "ts"), by="k", take={"w": "w"}, max_age=10).select("k", "ts", "w"))
show(a.group_by("k").agg(total=col.n.sum(), known=col.v.count(), rows=count()))
```

```text
{'k': 'x', 'ts': 10, 'label': 'first'}
{'k': 'x', 'ts': 25, 'label': 'first'}
{'k': 'y', 'ts': 40, 'label': None}
{'k': 'x', 'ts': 10, 'w': 100}
{'k': 'x', 'ts': 25, 'w': 200}
{'k': 'y', 'ts': 40, 'w': None}
{'k': 'x', 'total': 4, 'known': 1, 'rows': 2}
{'k': 'y', 'total': 4, 'known': 1, 'rows': 1}
```

A result has no order. Rows with the same values are kept apart: a relation is a bag, not a set.

## Datasets

`rq.dataset(name, columns, key=, time=, late=, too_late=, units=, owner=, doc=)`

| | |
|---|---|
| `key` | columns that identify a row. Writing a row with the same key replaces it |
| `time` | the column that orders the rows |
| `late` | how far behind the newest row one may arrive, in the unit of `time` |
| `too_late` | `"drop"` rows that come later than that, or `"move"` them to the earliest time still open |
| `units`, `owner`, `doc` | for people |

`rq.dataset(name, define=relation, key=, time=)` is a derived dataset. `rq.source` is a dataset without the documentation, for small things.

## Bindings

`catalog.bind(dataset, source, name=None, since=, until=, only=, live=, via=, record=, vouched_by=)`

| | |
|---|---|
| `source` | rows, pandas, Arrow, `rq.Sql`, `rq.Function`, a Deephaven table, or a `Provider` of yours |
| `since`, `until` | the stretch of time it covers. `since` belongs to it, `until` doesn't |
| `only` | `{column: [values]}` that it covers |
| `live` | whether rows keep coming. A Deephaven table says so itself; say `live=True` for rows that you `stage` |
| `via` | a relation that turns a source with other columns or units into the dataset |
| `record` | for a stored derived dataset: the fingerprint made with `catalog.record` when it was written |
| `vouched_by` | in place of a record: who says that it follows the definition |

`catalog.run(query)`, `catalog.start(app)`, `catalog.explain(query)`, `catalog.compute(dataset)` and `catalog.compare(...)` use the bindings. A query that needs rows which no binding covers is refused with `Gap`. [Tutorial 3](tutorial-3-datasets.md) and [Extending relq](extending.md) have examples.

## Running

```python
print(rq.run(a.agg(n=col.n.sum()), "polars", a=A).to_pylist())                # once, on an engine

with rq.open_session(a.group_by("k").agg(n=col.n.sum()), "live") as session:  # step by step, for one relation
    session.tick({"a": A[:1]})
    session.tick({"a": A[1:]})
    print(session.snapshot().sort_by("k").to_pylist())
```

```text
[{'n': 8}]
[{'k': 'x', 'n': 4}, {'k': 'y', 'n': 4}]
```

| Engine | How it works | For |
|---|---|---|
| `pandas` | computes everything again | the reference: written to be obviously right |
| `polars` | computes everything again, optimised, in Rust | large questions asked once |
| `live` | follows changes, in Rust | anything that runs |
| `deephaven` | follows changes, in Java | tables that people look at. See [Deephaven](deephaven.md) |

## Apps

`rq.App(name=relation, ...)`, then `.listen(output, function)` and `.on_late(function)`, then `.start(...)`:

```python
app = rq.App(total=a.group_by("k").agg(n=col.n.sum()))
running = app.start("python", "live")
running.stage(a=A)                                 # nothing happens yet
running.cycle()                                    # one change of every output
print(running.read("total").sort_by("k").to_pylist())
```

```text
[{'k': 'x', 'n': 4}, {'k': 'y', 'n': 4}]
```

| `start(...)` takes | |
|---|---|
| runtime, engine | `"python"` with an engine, or `"deephaven"`. Left out, relq chooses by the sources |
| `to={output: sink}` | where results go |
| `late={"a": 10}` | overrides what a dataset says |
| `keep=False` | don't keep released rows of final outputs |
| `accept={"late"}` | see [Deephaven](deephaven.md#late-rows-and-tables-that-arent-append-only) |
| `name=source` | what fills a dataset. What is left out is yours to `stage` |

`running.behind` has sinks that are behind, `running.failed` outputs that failed, `running.lost` sources that stopped, and `running.listener_errors` what listeners raised. The guarantees are at the top of `python/relq/app.py`.

## Sinks

| Mode | `write` gets | Needs |
|---|---|---|
| `replace` | the whole result | |
| `append` | new rows | a result that never takes a row back |
| `update` | rows to write by key, and keys to delete | a key |
| `changes` | rows added and rows removed | |

`rq.File(path)`, `rq.SqlTable(connection, table, names, mode)`, `rq.Send(function, mode)`, and `server.sink(name)` for Deephaven tables. In a one-off run nothing is written before every output has been computed:

```python
db = sqlite3.connect(":memory:")                   # sqlite3.Connection
db.execute("create table totals(k text primary key, n integer)")
rq.run(rq.App(total=a.group_by("k").agg(n=col.n.sum())), to={"total": rq.SqlTable(db, "totals")}, a=A)
print(db.execute("select * from totals order by k").fetchall())
```

```text
[('x', 4), ('y', 4)]
```

## Programs

`rq.Program(components=, services=, needs=, feedback=, send=, limit=, **outputs)`

| | |
|---|---|
| `@rq.component(reads=, emits=, needs=, state=, feedback=, start=)` | a function `(change, me)` that is called when something it reads changes |
| `rq.service(name, takes=, gives=)` | a protocol with something outside |
| `rq.feed(name, topics=, gives=)` | a service that one subscribes to. `.ready` and `.status` are relations |
| `needs={feed: relation}` | which topics to subscribe to |

| In a component | |
|---|---|
| `change.x.added`, `change.x.removed` | rows of the relation it reads as `x` |
| `change.x.by("k")` | `{key: (row before, row after)}` |
| `change.timers` | keys of the timers that are due |
| `me.now` | the time. There is no other |
| `me.row("x", k="a")`, `me.rows("x", k="a")` | look something up in a relation it reads |
| `me.emit(dataset, column=value)` | write a row |
| `me.at(time, key)`, `me.after(delay, key)` | set a timer |
| `me.state.name` | what it remembers. Has to be declared |
| `me.count("name")` | numbers 0, 1, 2, for making ids |

| Running it | |
|---|---|
| `program.simulate(data, services, until=)` | simulated time, to the end |
| `program.start(services=, catalog=, store=, now=)` | returns a manager `m` |
| `m.post(dataset, rows, at=)` | something happened |
| `m.run(until=)`, `m.run_live()` | simulated time, or real time |
| `m.rows(output)`, `m.read(output)`, `m.record`, `m.checkpoint()` | |
| `rq.replay(program, record)` | do it again, and raise `Diverged` if it comes out differently |
| `rq.contents(record)`, `rq.history(record, dataset)` | the rows of a record, now and over time |

### Settings of a program

| Setting | Value | Meaning |
|---|---|---|
| `feedback` | `"before_next_tick"` (default) | What components write runs its course before the next event from outside |
| | `"next_step"` | It queues behind the events that already wait |
| `send` | `"settled"` (default) | Services get the net change when that is done |
| | `"each_step"` | They get every change on the way |
| `limit` | 1000 | How many steps one event may cause before the program is stopped |

A setting belongs to the program, and not to the deployment, because the results depend on it. The theory behind them is in [Theory](theory.md#6-reactions).

### What a service implements

| | |
|---|---|
| `receive(change, me)` | rows of what it takes, as `change.commands` or `change.topics` |
| `me.reply(dataset, rows, delay=)` | send rows back in. Allowed from any thread |
| `resume(change, unsure, me)` | optional: after a restart. `me.given(dataset)` has what it had replied |
| `start(me)`, `failed(error, me)`, `stop()` | optional |

## Facts about time

| | |
|---|---|
| `rq.Sessions(name)` | `.dataset` with opening and closing times, `.open` with those open now |
| `rq.effective(name, facts, by, at)` | for each `by`, the fact that took effect last |
| `rq.moments(name, instants)` | the instants that have passed |

## Clients

`rq.parameters(name, x=1.0)` is a dataset with one row, joined with `.on(relation)`. `rq.Api(m, writable=[...], user=, may=)` serves a running program, and `rq.Client(address)` has `describe`, `read`, `request` and `follow`. Only this machine is served unless you pass `user=`, which says who is asking. `may=` limits what each may read and write.

## Inside csp

`relq.backends.csp_` runs a program as a node of a csp graph, with the same results. csp 0.19.1 asks for pyarrow below 24. The adapter's tests also pass with 27.

## The meaning of a plan

`python/relq/ir.py` is the contract: the meaning of a plan is defined on snapshots, and an engine is right if its output after every step equals the plan evaluated on the data at that point. Where an engine differs by nature, relq corrects it:

| Rule | Corrected in |
|---|---|
| Null join keys match nothing | pandas, Deephaven |
| The sum of nothing but nulls is null | pandas, Polars |
| NaN becomes null | all |
| -0.0 equals 0.0 | Deephaven |
| Whole numbers have 64 bits | Polars |
| And, or, not with null | Deephaven |
| Grouping an empty input gives no rows | Deephaven |

## Limits

- Programs with components keep every row of their datasets in memory, and so do checkpoints.
- The event manager is Python. `python bench/events.py` measures it. On the machine it was written on it does about 17,000 quotes a second with one component, and 300 on the pandas reference.
- An as-of join needs its times to be unique for each key on the right. `pandas` and `live` raise an error if they aren't; `polars` and `deephaven` don't check.
- `live` uses one thread, holds everything in memory and never forgets a text it has seen. Use numbers for order ids.
- After an error in the middle of a step, a `live` session has to be opened again.
- A step that changes several datasets is one change on `live`, but reaches Deephaven as one update for each.
- `-2**63` and the smallest float are Deephaven's null values and must not appear in data.
- What the query language lacks is on the [roadmap](roadmap.md#sorting-running-totals-and-windows).

## Tests

`make test` runs everything. Most tests are random: they make up queries, data and interruptions, and compare with the reference. An environment variable makes each one longer.

| Test | Checks | Longer with |
|---|---|---|
| `test_diff.py` | every engine against pandas, after every step | `RELQ_LIVE`, `RELQ_POLARS`, `RELQ_DEEPHAVEN` |
| `test_server.py` | queries split between a Deephaven server and here | `RELQ_SERVER` |
| `test_sinks.py` | sinks that keep failing | `RELQ_SINKS` |
| `test_final.py` | rows that are late and out of order | `RELQ_FINAL` |
| `test_feeds.py`, `test_native.py` | ticking Deephaven tables, with relq or Deephaven stepping | `RELQ_FEEDS`, `RELQ_NATIVE` |
| `test_events.py`, `test_rows.py` | programs, in every order of registration, and their replays | `RELQ_ROWS` |
| `test_recover.py` | programs cut off at every line of their log | |
| `test_subscriptions.py` | topics that come and go, and restarts | |
| `test_trading.py` | that no limit is passed, after every fill | |
| `test_docs.py` | that the code on these pages runs, and prints what they say | |
