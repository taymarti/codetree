# Tutorial 2: live results and final ones

[Tutorial 1](tutorial-1-relations.md) asked questions about rows that were there. Here the rows keep coming. The tutorial shows how to keep results current, how to pass them on, and how to tell a result that may still change from one that can't. The example is a bicycle counter at two bridges.

## The data on this page

```python
import relq as rq
from relq import I64, STR, col, count

COUNTS = [                                         # list of dicts in the order they arrive; ts is in seconds
    {"bridge": "north", "ts": 5,   "bikes": 3},
    {"bridge": "south", "ts": 20,  "bikes": 1},
    {"bridge": "north", "ts": 48,  "bikes": 4},
    {"bridge": "north", "ts": 63,  "bikes": 2},
    {"bridge": "south", "ts": 57,  "bikes": 6},    # 6 seconds behind the newest
    {"bridge": "south", "ts": 90,  "bikes": 2},
    {"bridge": "north", "ts": 40,  "bikes": 9},    # 50 seconds behind the newest
    {"bridge": "north", "ts": 131, "bikes": 5},
]

counts = rq.dataset("counts", {"bridge": STR, "ts": I64, "bikes": I64}, time="ts", late=10, doc="Bikes counted since the last report.")

per_minute = (counts.select("bridge", "bikes", minute=col.ts.bucket(60))
              .group_by("bridge", "minute").agg(bikes=col.bikes.sum(), reports=count()))
```

## An app

An `App` names the results that should stay current. Starting it gives a running copy, which has the rows so far and an answer for each output. The app itself is only a description and can be started many times.

```python
app = rq.App(per_minute=per_minute, by_bridge=per_minute.group_by("bridge").agg(bikes=col.bikes.sum()))
running = app.start("python", "live")              # runtime "python", engine "live"
print(type(running).__name__, sorted(running.sources))
```

```text
PythonRuntime ['counts']
```

"python" is the runtime, which decides when things happen. "live" is the engine, which computes: the one in Rust that works from changes. `"pandas"` and `"polars"` do the same by running the query again.

Rows are staged, and a cycle applies everything staged as one change:

```python
running.stage(counts=COUNTS[:2])
changes = running.cycle()                          # dict: output name -> Update with .added and .removed
print(sorted(changes))
print(changes["per_minute"].added)

running.stage(counts=COUNTS[2:3])
changes = running.cycle()
print("gone:", changes["per_minute"].removed)
print("new: ", changes["per_minute"].added)
print(sorted(running.read("by_bridge").to_pylist(), key=str))                # read: the whole output now, as a pyarrow.Table
```

```text
['by_bridge', 'per_minute']
[{'bridge': 'north', 'minute': 0, 'bikes': 3, 'reports': 1}, {'bridge': 'south', 'minute': 0, 'bikes': 1, 'reports': 1}]
gone: [{'bridge': 'north', 'minute': 0, 'bikes': 3, 'reports': 1}]
new:  [{'bridge': 'north', 'minute': 0, 'bikes': 7, 'reports': 2}]
[{'bridge': 'north', 'bikes': 7}, {'bridge': 'south', 'bikes': 1}]
```

A row that changes is one row gone and one new. Both outputs move in the same cycle, so they never contradict each other. An output that didn't change isn't in `changes` at all.

Datasets with a `key` take new versions of a row, and rows can be deleted with `running.stage({"name": [keys]})`. Rows of a dataset without a key stay for good.

## Being told

Reading after every cycle is one way. The other is a listener, a function that gets the changes of one output and the running app:

```python
log = []                                           # list of str
watched = (rq.App(by_bridge=per_minute.group_by("bridge").agg(bikes=col.bikes.sum()))
           .listen("by_bridge", lambda update, app: log.extend(f"{r['bridge']} is at {r['bikes']}" for r in update.added)))
second = watched.start("python", "live")
for row in COUNTS[:3]:
    second.stage(counts=[row])
    second.cycle()
second.close()
print(log)
```

```text
['north is at 3', 'south is at 1', 'north is at 7']
```

Listeners are for looking and for passing on. They run after the cycle, when every output is up to date. One that fails is logged and doesn't stop the app. If a program has to decide something, see [tutorial 4](tutorial-4-programs.md).

## Sinks

A sink sends an output somewhere after every cycle. It is given when the app starts, because where results go is a matter of the deployment:

```python
import sqlite3

db = sqlite3.connect(":memory:")                   # stands for a real database
db.execute("create table bridges(bridge text primary key, bikes integer)")

third = rq.App(by_bridge=per_minute.group_by("bridge").agg(bikes=col.bikes.sum())).start(
    "python", "live", to={"by_bridge": rq.SqlTable(db, "bridges", mode="update")})
third.stage(counts=COUNTS[:3])
third.cycle()
print(db.execute("select * from bridges order by bridge").fetchall())
third.close()
```

```text
[('north', 7), ('south', 1)]
```

There are four modes. `update` writes rows by key, `replace` writes the whole output, `append` adds rows, and `changes` passes on what was added and removed. relq finds out from the query which are possible. This output changes its rows, so it can't be appended to a log:

```python
try:
    rq.App(minutes=per_minute).start("python", "live", to={"minutes": rq.Send(print, mode="append")})
except ValueError as error:
    print(error)
```

```text
output 'minutes': Send(print, append) can only append, but totals by bridge, minute change as rows arrive. If later rows are bounded in time, use .final()
```

It is easy to see why. The count for a minute goes up while the minute lasts, and a log can't take a line back. What would help is to write each minute once, when it is over.

## Final rows

`final()` lets a row out when nothing can change it any more, and then only once:

```python
lines = []                                         # list of str: a log that is only ever added to
fourth = rq.App(minutes=per_minute.final()).start(
    "python", "live", to={"minutes": rq.Send(lambda table: lines.extend(map(str, table.to_pylist())), mode="append")})
for row in COUNTS:
    before = len(lines)
    fourth.stage(counts=[row])
    fourth.cycle()
    print(f"at {row['ts']:3}:", lines[before:])
```

```text
at   5: []
at  20: []
at  48: []
at  63: []
at  57: []
at  90: ["{'bridge': 'north', 'minute': 0, 'bikes': 7, 'reports': 2}", "{'bridge': 'south', 'minute': 0, 'bikes': 7, 'reports': 2}"]
at  40: []
at 131: ["{'bridge': 'north', 'minute': 60, 'bikes': 2, 'reports': 1}", "{'bridge': 'south', 'minute': 60, 'bikes': 2, 'reports': 1}"]
```

Here is what happened. `late=10` promises that no row comes more than 10 seconds behind the newest. When a row for 90 is there, nothing before 80 can come any more, so the first minute, which ends at 60, is over for both bridges. The row for 57 came in time. The row for 40 didn't:

```python
print(dict(fourth.late), "came too late")
```

```text
{'counts': 1} came too late
```

It was dropped, and counted, and an app can be told with `on_late`. With `too_late="move"` in the dataset, it would have been counted in the earliest minute still open instead. Either way it is treated alike in every output of the app.

The last minute stays open, because no newer row says that it is over. A clock can be moved by hand, for a heartbeat or at the end of the day:

```python
fourth.advance(counts=None)                        # None: no more rows at all; a number: none before that time
fourth.cycle()
print(lines[-1])
fourth.close()
```

```text
{'bridge': 'north', 'minute': 120, 'bikes': 5, 'reports': 1}
```

## How relq knows

What a row waits for follows from the query. `explain()` ends with it:

```python
print(per_minute.final().explain())
```

```text
#0  Source counts append-only
#1  Select #0: bridge, bikes; minute = bucket(ts, 60)
#2  Select #1: bridge, minute; __a0 = bikes
#3  AggBy #2: by ['bridge', 'minute']; __a0 = sum(__a0); __a1 = n()
#4  Select #3: bridge, minute; bikes = __a0; reports = __a1
#5  Final #4: once counts is past minute + 59
```

It works through joins too. This compares each report with the last one before it on the other bridge, and waits for that bridge as well:

```python
north = counts.filter(col.bridge == "north").select("ts", "bikes")
south = counts.filter(col.bridge == "south").select("ts", other=col.bikes)
latest = south.group_by("ts").agg(other=col.other.max())                     # one row per time, as an as-of join needs
both = north.asof_join(latest, on="ts", take=["other"])
print(both.final().explain().splitlines()[-1])
```

```text
#11 Final #10: once counts is past ts
```

If the rows of a query could never become final, `final()` refuses and says why:

```python
try:
    counts.group_by("bridge").agg(bikes=col.bikes.sum()).final()
except ValueError as error:
    print(error)
```

```text
rows of this result never become final: a total by bridge has no last row: include the time of 'counts' or a bucket of it
```

A total since the beginning can always grow, so there is no moment at which it is done.

## Asking once

`final()` also works in `rq.run`. The data then counts as complete, unless `until` says how far it goes:

```python
print(rq.run(per_minute.final(), counts=COUNTS).num_rows, "minutes in all")
print(rq.run(per_minute.final(), counts=COUNTS, until=100).num_rows, "of them over at 100")
```

```text
5 minutes in all
2 of them over at 100
```

The late row counts here. A question asked once has all rows from the start, so nothing is late.

## Letting it run

So far each cycle was started by hand. In a real program the rows come from other threads, and `run` makes a cycle whenever there is something to do:

```python
import threading
import time

fifth = app.start("python", "live")
worker = threading.Thread(target=fifth.run, daemon=True)
worker.start()
for row in COUNTS[:6]:
    fifth.stage(counts=[row])                      # from this thread, while the other one works
deadline = time.monotonic() + 10
while sum(r["reports"] for r in fifth.read("per_minute").to_pylist()) < 6 and time.monotonic() < deadline:
    time.sleep(0.01)
fifth.stop()
worker.join()
print(sorted(tuple(r.values()) for r in fifth.read("per_minute").to_pylist()))
fifth.close()
running.close()
```

```text
[('north', 0, 7, 2), ('north', 60, 2, 1), ('south', 0, 7, 2), ('south', 60, 2, 1)]
```

With asyncio, use `await rt.serve()`. If the sources are tables of a Deephaven server, give them to `start`, and either relq follows them or Deephaven runs the whole app. [relq and Deephaven](deephaven.md) explains the choice.

## Memory

An app keeps its rows, so that new outputs can be added and read from the beginning. For long runs, `start(..., keep=False)` lets the `live` engine forget rows as soon as the clocks show that nothing can need them. An output like `per_minute.final()` then needs memory for the open minutes only.

Next: [Tutorial 3: one dataset, many sources](tutorial-3-datasets.md).
