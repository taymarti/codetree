# Extending relq

relq is meant to grow at its edges. The core changes rarely; datasets and the sources behind them are added all the time. This page is a quick start for the people who add them. The first half is about datasets and bindings, the second about everything else that can be added.

| To add | You write | Usually by |
|---|---|---|
| [A dataset](#1-declare-a-dataset) | A name, columns and a contract | Whoever owns the data |
| [A binding](#2-bind-it-to-a-source) | Which source holds which rows | Whoever runs a deployment |
| [A provider](#4-write-a-provider) | A class with one method, for a new kind of source | Whoever knows the source |
| [A derived dataset](#5-derive-a-dataset) | A query with a name | Anybody |
| [A package of datasets](#7-ship-datasets-as-a-package) | A module and one line of configuration | Teams |
| [A sink, a service, a live feed or an engine](#other-things-to-add) | A small class | Platform developers |

## The data on this page

An example from outside finance: weather stations. The readings live in three places, as such things do. Times are in seconds.

```python
import sqlite3

import relq as rq
from relq import F64, I64, STR, col, count

DAY = 86_400                                       # int: seconds
ARCHIVE = [                                        # list of tuples: rows of a database table, in Fahrenheit
    ("KNYC", 0 * DAY + 3_600, 41.0),
    ("KNYC", 0 * DAY + 7_200, 39.2),
    ("KBOS", 0 * DAY + 3_600, 32.0),
    ("KNYC", 1 * DAY + 3_600, 50.0),
]
TODAY = [                                          # list of dicts: what a service has for the last two days, in Celsius
    {"station": "KNYC", "time": 1 * DAY + 3_600, "celsius": 10.0},
    {"station": "KNYC", "time": 2 * DAY + 3_600, "celsius": 12.5},
    {"station": "KBOS", "time": 2 * DAY + 3_600, "celsius": 4.0},
]

db = sqlite3.connect(":memory:")                   # sqlite3.Connection, stands for the real archive
db.execute("create table OBS(STATION_ID text, OBS_TIME integer, TEMP_F real)")
db.executemany("insert into OBS values (?, ?, ?)", ARCHIVE)


def show(table):
    """Print a pyarrow.Table, sorted, because the rows of a result have no order."""
    print(table.sort_by([(c, "ascending") for c in table.column_names]).to_pandas().to_string(index=False))
```

## 1. Declare a dataset

A dataset is a promise about rows, made to everybody who will ever query them. It says nothing about where they are.

```python
readings = rq.dataset(
    "readings",
    {"station": STR, "ts": I64, "temp": F64},      # columns, in this order
    time="ts",                                     # the column that orders the rows
    late=600,                                      # a row may arrive up to 10 minutes behind the newest
    units={"ts": "seconds since the first day", "temp": "degrees Celsius"},
    owner="weather team",
    doc="One row per observation. Corrections come as new rows.",
)
print(readings)
```

```text
Dataset(readings: station: str, ts: i64, temp: f64)
```

Things to settle before anybody uses it, because changing them later changes what queries mean:

- **What is one row?** Write it in `doc`, in one sentence. If you can't, it is two datasets.
- **Is there a key?** Without `key`, rows are only ever added, like readings, trades or log lines. With `key="station"` there is one row per station, and a new one replaces it, like the state of something. Both are useful, and they are different datasets.
- **Which time?** Usually when the thing happened. When it was recorded can be a second column.
- **How late can a row be?** `late` is what `final()` relies on. Too small and rows are dropped, too large and results wait.
- **Which units?** One unit per column, for all sources. Converting is the job of bindings.

Types are `I64`, `F64`, `BOOL` and `STR`. Times are whole numbers in any unit you like. Nanoseconds since 1970 is the usual choice for real data, because services in real time use it by default.

A stable reference table works the same way:

```python
stations = rq.dataset("stations", {"station": STR, "city": STR}, key="station", owner="weather team", doc="One row per station.")
STATIONS = [{"station": "KNYC", "city": "New York"}, {"station": "KBOS", "city": "Boston"}]      # list of dicts
```

## 2. Bind it to a source

A `Catalog` holds the bindings of one deployment. The simplest source is a list of rows:

```python
test = rq.Catalog()
test.bind(stations, STATIONS)
test.bind(readings, [{"station": "KNYC", "ts": 0, "temp": 5.0}])
show(test.run(readings.join(stations, on="station")))
```

```text
station  ts  temp     city
   KNYC   0   5.0 New York
```

A list with a few rows is also the right thing for the tests of a query. Real sources come with names and units of their own. `via` is a query that turns what the source has into what the dataset promises:

```python
obs = rq.source("obs", {"STATION_ID": STR, "OBS_TIME": I64, "TEMP_F": F64})      # the columns as the database has them
celsius = obs.select(station=col.STATION_ID, ts=col.OBS_TIME, temp=(col.TEMP_F - 32) / 1.8)

catalog = rq.Catalog()
catalog.bind(stations, STATIONS, "list")
catalog.bind(readings, {"obs": rq.Sql(db, "OBS")}, "archive", via=celsius, until=2 * DAY)
show(catalog.run(readings.filter(col.ts < 2 * DAY)))
```

```text
station    ts  temp
   KBOS  3600   0.0
   KNYC  3600   5.0
   KNYC  7200   4.0
   KNYC 90000  10.0
```

If only the names differ, a dict does it without `via`: `rq.Sql(db, "OBS", {"station": "STATION_ID", "ts": "OBS_TIME"})`.

What a binding can be given:

| Source | Give |
|---|---|
| Rows in memory | A list of dicts, a pandas or Arrow table |
| Rows made when asked | A function without arguments that returns any of these |
| A database | `rq.Sql(connection, table, names)` |
| A service with fixed calls | `rq.Function(fn, ...)`, see [below](#4-write-a-provider) |
| A table on a Deephaven server | `server.table(...)`, see [relq and Deephaven](deephaven.md) |
| Anything else | A provider of your own |

## 3. Say what it covers

`until=2 * DAY` above is a claim: *this binding has every row before the third day, and is not to be asked about later ones*. relq believes it. So claim only what is true, and say everything you know:

The query above had to say `ts < 2 * DAY` too. Without that it would have asked for rows that nobody claims to have.

- `since` and `until` bound the time. `since` is included, `until` isn't. Either can be a function, which is asked at every start, for limits that move such as last midnight.
- `only={"station": ["KNYC"]}` limits a binding to certain values of a column.

A second binding continues where the first ends. The order matters where they overlap: a row is read from the first binding that covers it.

```python
def recent(stations, start):
    """Stands for a web service. Returns rows of the given stations from a time on."""
    print("  service asked for", stations, "from", start)
    return [{"station": r["station"], "ts": r["time"], "temp": r["celsius"]}
            for r in TODAY if (stations is None or r["station"] in stations) and r["time"] >= start]


service = rq.Function(recent, stations=rq.values("station", default=None), start=rq.lowest("ts"))
catalog.bind(readings, service, "service", since=1 * DAY)

warmest = readings.group_by("station").agg(high=col.temp.max(), readings=count())
show(catalog.run(warmest))
print(catalog.explain(warmest))
```

```text
  service asked for None from 172800
station  high  readings
   KBOS   4.0         2
   KNYC  12.5         4
readings: archive, where (ts < 172800)
readings: service, where (ts >= 172800)
```

The service has the second day too, but the archive comes first and covers it, so the service is asked from the third day on. A query about the first day doesn't ask it at all:

```python
show(catalog.run(readings.filter(col.ts < DAY).group_by("station").agg(high=col.temp.max())))
```

```text
station  high
   KBOS   0.0
   KNYC   5.0
```

And if the bindings leave a hole, the query is refused before anything is read:

```python
holey = rq.Catalog()
holey.bind(readings, {"obs": rq.Sql(db, "OBS")}, "archive", via=celsius, until=1 * DAY)
holey.bind(readings, service, "service", since=2 * DAY)
try:
    holey.run(warmest)
except rq.Gap as gap:
    print(gap)
```

```text
readings: nothing covers it from 86400 until 172800. Bindings: archive (before 86400), service (from 172800 on). Limit the query, bind more, or accept it with allow_partial=True
```

**Datasets with a key** can be divided by time only if the time is part of the key. Otherwise a station might have an old row in one place and its newer one in another, and both would count. They can always be divided by the key, with `only`.

**Live bindings.** Tables that tick are recognised. For rows that you stage or post yourself, say `live=True`. A binding that isn't live needs an `until` in a running app, so that it is clear where its rows end.

## 4. Write a provider

`rq.Function` covers services with fixed calls. `values`, `lowest` and `highest` say which part of a request goes to which argument. For more control, write a `Provider`. Its `fetch` gets a `Request`, which says what the query can use:

```python
class Shelf(rq.Provider):
    """Rows kept in a dict by station, as a stand-in for a store with one file per station."""

    def __init__(self, files):
        self.files = files                         # dict: station -> list of row dicts

    def uses(self):
        return {"keys", "range"}                   # what fetch acts on; relq works these out only if they are used

    def fetch(self, request):
        print("  asked:", request)
        wanted = request.keys.get("station", self.files)                     # None of the others can matter
        low, high = request.range.get("ts", (None, None))
        return [row for station in wanted for row in self.files.get(station, [])
                if (low is None or row["ts"] >= low) and (high is None or row["ts"] <= high)]


FILES = {"KNYC": [{"station": "KNYC", "ts": 100, "temp": 5.0}, {"station": "KNYC", "ts": 900, "temp": 6.0}],
         "KBOS": [{"station": "KBOS", "ts": 200, "temp": 1.0}]}
shelf = rq.Catalog().bind(readings, Shelf(FILES), "files").bind(stations, STATIONS)

boston = stations.filter(col.city == "Boston").join(readings.filter(col.ts < 500), on="station")
show(shelf.run(boston))
```

```text
  asked: readings/files: station, ts, temp; (ts < 500); station in ['KBOS']; ts between any and 500
station   city  ts  temp
   KBOS Boston 200   1.0
```

relq read the stations first and then asked only for the one that matters.

There is one rule: **a provider may return more rows than it was asked for, and never fewer.** The whole query still runs on what arrives. So ignoring a part of a request is slow but right, and applying it wrongly is wrong. When in doubt, leave it out of `uses`.

`fetch` may return a list of dicts, a dict of columns, a pandas or Arrow table. Names and types are checked when it does.

## 5. Derive a dataset

A query can have a name too. Then others can use it without knowing how it is made:

```python
daily = rq.dataset(
    "daily",
    define=readings.select("station", "temp", day=col.ts.bucket(DAY)).group_by("station", "day").agg(high=col.temp.max(), n=count()),
    key=("station", "day"), time="day", owner="weather team", doc="The highest temperature per station and day.",
)
show(catalog.run(daily))
```

```text
  service asked for None from 172800
station    day  high  n
   KBOS      0   0.0  1
   KBOS 172800   4.0  1
   KNYC      0   5.0  2
   KNYC  86400  10.0  1
   KNYC 172800  12.5  1
```

Nothing is bound to `daily`, so it is computed. If it is expensive or needed often, somebody will store it. The table can then be bound like any other, with one precaution: relq has to know that it means the same. The publisher keeps a `record` with the table, and whoever binds the table gives it back:

```python
stored = catalog.run(daily.filter(col.day < 2 * DAY)).to_pylist()             # list of dicts, stands for a stored table
record = catalog.record(daily, until=2 * DAY)                                 # plain dict; keep it with the table
print({k: record[k] for k in ("dataset", "until")}, len(record["meaning"]))

reader = rq.Catalog()
reader.bind(stations, STATIONS).bind(readings, service, "service", since=2 * DAY)
reader.bind(daily, stored, "stored", record=record).compute(daily)            # the table where it reaches, computed after that
show(reader.run(daily))
print(reader.explain(daily))
```

```text
{'dataset': 'daily', 'until': 172800} 16
  service asked for None from 172800
station    day  high  n
   KBOS      0   0.0  1
   KBOS 172800   4.0  1
   KNYC      0   5.0  2
   KNYC  86400  10.0  1
   KNYC 172800  12.5  1
daily: stored, where (day < 172800)
daily: computed, where (day >= 172800)
readings: service, where (ts >= 172800)
```

`meaning` is a fingerprint of the definition and of everything it is built on. If somebody changes the definition, tables published before are refused rather than mixed in:

```python
warmer = rq.dataset("daily", define=readings.select("station", "temp", day=col.ts.bucket(DAY)).group_by("station", "day").agg(high=col.temp.mean(), n=count()),
                    key=("station", "day"), time="day")                        # somebody turns the highest into the average
try:
    rq.Catalog().bind(warmer, stored, "stored", record=record)
except ValueError as error:
    print(str(error).split(" (")[0])
```

```text
daily: this table was published with another definition
```

For a table that was made without relq, say who vouches for it with `vouched_by="..."`, and use `catalog.compare` from time to time. It returns the rows that only the table has, and those that only the definition gives.

## 6. Check a binding

A binding is a claim, so test it like one. This function looks for the usual mistakes: a wrong type or name, a duplicate key, a claim to rows that aren't there, and two sources that disagree where they overlap.

```python
def check(catalog, dataset, since, until):
    """Problems of the bindings of a dataset in a stretch of time. list of str, empty if all is well."""
    problems, rows_of = [], {}
    at = dataset.time                                                         # str: the time column
    window = dataset.filter((col(at) >= since) & (col(at) < until))
    for binding in catalog.bindings[dataset.name]:
        alone = rq.Catalog()
        alone.bindings = {**catalog.bindings, dataset.name: [binding]}        # as if this were the only one
        rows = alone.run(window, allow_partial=True).to_pylist()              # reading checks names and types
        rows_of[binding.name] = {tuple(r.values()) for r in rows}
        if not rows:
            problems.append(f"{binding.name}: no rows at all")
        if any(r[at] is None for r in rows):
            problems.append(f"{binding.name}: rows without {at}")
        key = dataset.node.key or ()
        if key and len({tuple(r[c] for c in key) for r in rows}) < len(rows):
            problems.append(f"{binding.name}: more than one row for some {key}")
    names = list(rows_of)
    for one, two in zip(names, names[1:]):
        times = [{r[dataset.node.names.index(at)] for r in rows_of[n]} for n in (one, two)]
        both = times[0] & times[1]                                            # times that both have rows for
        odd = [r for r in rows_of[one] ^ rows_of[two] if r[dataset.node.names.index(at)] in both]
        if odd:
            problems.append(f"{one} and {two} differ at the same times, e.g. {min(odd)}")
    return problems


readings_again = rq.dataset("readings", {"station": STR, "ts": I64, "temp": F64}, time="ts", late=600)
claims = rq.Catalog()
claims.bind(readings_again, {"obs": rq.Sql(db, "OBS")}, "archive", via=celsius)
claims.bind(readings_again, [{"station": "KNYC", "ts": 1 * DAY + 3_600, "temp": 50.0}], "forgot to convert")
print(check(claims, readings_again, 0, 3 * DAY))
```

```text
["archive and forgot to convert differ at the same times, e.g. ('KNYC', 90000, 10.0)"]
```

Run it for a few days of data whenever a binding or its source changes.

## 7. Ship datasets as a package

Datasets are ordinary Python objects, so a package that declares them is all it takes to share them. A package says where its datasets are with an *entry point* called `relq.datasets`:

```toml
# pyproject.toml of the package "weather-data"
[project]
name = "weather-data"
version = "1.0"
dependencies = ["relq"]

[project.entry-points."relq.datasets"]
weather = "weather_data"            # the module that declares them
```

After `pip install`, any program can load what is there. The block below does by hand what `pip` would do, so that this page runs by itself:

```python
import sys
from pathlib import Path

site = Path("site")                                                           # a folder that stands for site-packages
(site / "weather_data-1.0.dist-info").mkdir(parents=True)
(site / "weather_data-1.0.dist-info" / "METADATA").write_text("Metadata-Version: 2.1\nName: weather-data\nVersion: 1.0\n")
(site / "weather_data-1.0.dist-info" / "entry_points.txt").write_text("[relq.datasets]\nweather = weather_data\n")
(site / "weather_data.py").write_text('''
import relq as rq
from relq import F64, I64, STR

rain = rq.dataset("rain", {"station": STR, "ts": I64, "mm": F64}, time="ts", owner="weather team", units={"mm": "millimetres"})
''')
sys.path.insert(0, str(site))

print(rq.load_packages())
from weather_data import rain
print(rain, "| owner:", rain.owner)
```

```text
['weather']
Dataset(rain: station: str, ts: i64, mm: f64) | owner: weather team
```

If two packages give different meanings to one name, `load_packages` refuses and names both.

A layout to start from:

- **Definitions in shared packages**, one per owner. They change slowly and with review.
- **Bindings in the deployment**, in one module per environment: production, test, a laptop. They hold addresses and are nobody else's business. Never put passwords in them; take a connection that the environment provides.
- **Tests next to the definitions**, with a dozen rows each.

**Changing a dataset.** A new optional column is a new dataset version in all but name, because existing bindings don't have it. Add the column to every binding first, with a null where a source has none. For anything that changes meaning, such as a unit, a key or a time, take a new name and let the old one be derived from it until nobody uses it.

**What can't be converted yet.** A binding can turn seconds into milliseconds by multiplying. The other way needs integer division, which the language doesn't have. Until then, choose the finer unit for the dataset.

## Other things to add

The rest is smaller. Each has a base class or a short list of methods, and the file named here has an example to start from.

### A sink

Where results go. `mode` says what `write` gets, `check` can refuse before anything runs.

```python
class Printer(rq.Sink):
    """Prints what changed."""
    mode = "changes"                               # or "replace", "append", "update"

    def write(self, added, removed):               # two pyarrow.Table
        for sign, table in (("-", removed), ("+", added)):
            for row in table.to_pylist():
                print(sign, row)


COLD = [{"station": "KBOS", "ts": 0, "temp": -3.0}, {"station": "KNYC", "ts": 0, "temp": 4.0}]    # list of dicts
running = rq.App(freezing=readings_again.filter(col.temp < 0)).start("python", "live", to={"freezing": Printer()})
running.stage(readings=COLD)
running.cycle()
running.close()
```

```text
+ {'station': 'KBOS', 'ts': 0, 'temp': -3.0}
```

See `python/relq/sinks.py`.

### A service

The other side of a protocol: something a program sends rows to and gets rows from. It needs `receive`, and `resume` if it should survive a restart. [Tutorial 4](tutorial-4-programs.md) builds one, and [tutorial 5](tutorial-5-subscriptions-and-recovery.md) adds `resume`. `python/relq/events.py` lists the methods.

### A live feed

To connect a message bus or a market data API, you don't write the hard part. `rq.Subscriptions` joins history and live rows, and needs an object with two methods from you:

```python
class Bus:
    """Stands for a client of a message bus."""

    def __init__(self):
        self.listeners = {}                        # dict: station -> function to call with new rows

    def subscribe(self, topic, push):              # topic: dict with the topic's columns
        self.listeners[topic["station"]] = lambda row: push("readings", row)

    def unsubscribe(self, topic):
        del self.listeners[topic["station"]]


bus = Bus()
live = rq.Subscriptions(bus, history=lambda topic, after: {"readings": [r for r in COLD if r["station"] == topic["station"]]})
print(type(live).__name__)
```

```text
Subscriptions
```

[Tutorial 5](tutorial-5-subscriptions-and-recovery.md#subscriptions) uses it. `python/relq/feeds.py` says what it promises.

### A component for others to use

A function that returns a component can take relations as arguments, so it works with anybody's datasets. `python/relq_trading/parts.py` has two.

### An engine

An engine evaluates a plan, and has to agree with the reference on every one it accepts. It is a module in `python/relq/backends/` with a `Session` class. `polars_.py` is the shortest one that calls something else. Add its name to `BACKENDS` in `session.py`, and run `tests/test_diff.py`, which compares engines on random queries and random changes. Refuse what you can't do exactly. A backend that is almost right is worse than none.

### A setting

If a new backend differs from the reference in a way that programs can notice, that is a sign of a choice nobody had seen. Then the choice becomes a setting: the reference learns both ways, a test tells them apart, and the backend says which it supports. `feedback` in `python/relq/program.py` came about like this.
