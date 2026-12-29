# Tutorial 5: subscriptions and recovery

Two things separate a demonstration from a program that runs for months. It must ask only for the data it needs, although what it needs changes while it runs. And it must survive being stopped. This tutorial covers both. The example is a parcel service that follows parcels and tells people when they arrive.

## The data on this page

```python
from pathlib import Path

import relq as rq
from relq import I64, STR, col

SCANS = [                                          # list of dicts: where parcels were seen; ts is in minutes
    {"parcel": "P1", "ts": 10,  "place": "depot"},
    {"parcel": "P2", "ts": 15,  "place": "depot"},
    {"parcel": "P1", "ts": 60,  "place": "van"},
    {"parcel": "P3", "ts": 70,  "place": "depot"},
    {"parcel": "P2", "ts": 80,  "place": "van"},
    {"parcel": "P1", "ts": 95,  "place": "door"},
    {"parcel": "P2", "ts": 150, "place": "door"},
]

scans = rq.dataset("scans", {"parcel": STR, "ts": I64, "place": STR}, time="ts", doc="One row each time a parcel is seen.")
watched = rq.dataset("watched", {"parcel": STR, "who": STR}, key=("parcel", "who"), doc="Who wants to know about which parcel.")
```

## Subscriptions

There may be millions of parcels, and the program should follow a handful. A *feed* is a service with topics. The program says what it needs, as a relation, and the feed supplies that and nothing else:

```python
tracker = rq.feed("tracker", topics={"parcel": STR}, gives=[scans])

last = scans.group_by("parcel").agg(ts=col.ts.max()).join(scans, on=["parcel", "ts"])            # where each one was last

board = rq.Program(services=[tracker], needs={tracker: watched.select("parcel")},
                   last=last, topics=tracker.status, ready=tracker.ready)
```

`needs` is a relation like any other. When somebody starts to watch a parcel, a row appears in it, and the feed subscribes. When nobody watches it any more, the row goes, and the feed lets go. If several parts of a program need the same topic, it is subscribed to once and kept until the last of them is done with it.

`Playback` is a feed for simulations. It has the rows of history and hands them out at their time, to those who subscribed. `delay` is how long it takes to look up what happened before:

```python
run = board.start(services={"tracker": rq.Playback({scans: (SCANS, "ts")}, delay=2)}, now=0)


def now(minute):
    """Let the program run until a minute, then print the topics and what is known. minute: int"""
    run.run(until=minute)
    print(minute, "|", {r["parcel"]: r["state"] for r in run.rows("topics")}, "|", {r["parcel"]: r["place"] for r in run.rows("last")})


run.post(watched, {"parcel": "P1", "who": "Ann"}, at=50)
now(51)
now(52)
now(60)
run.post(watched, {"parcel": "P2", "who": "Bob"}, at=90)
now(100)
```

```text
51 | {'P1': 'warming'} | {}
52 | {'P1': 'live'} | {'P1': 'depot'}
60 | {'P1': 'live'} | {'P1': 'van'}
100 | {'P1': 'live', 'P2': 'live'} | {'P1': 'door', 'P2': 'van'}
```

Look at minute 51 and 52. The topic is `warming` first: it has been asked for, and nothing is known yet. Then everything up to now arrives in one piece, together with the word that it is complete. No query ever sees half a history. `tracker.ready` has the topics that are complete, and joining with it is the way to hold off a decision until the data is there.

For real data, `Subscriptions` takes a live source and a function that looks up history, and joins the two. Live rows that come before the history is there are kept back, and what both have is counted once:

```python
class Vendor:
    """Stands for the client of a message bus: calls `push` with each new row of a topic."""

    def __init__(self):
        self.push = {}                             # dict: parcel -> function(dataset, rows)

    def subscribe(self, topic, push):
        self.push[topic["parcel"]] = push

    def unsubscribe(self, topic):
        del self.push[topic["parcel"]]


def look_up(topic, after):
    """History of one topic. topic: dict; after: dict, dataset name -> the time to go on from."""
    return {"scans": [r for r in SCANS if r["parcel"] == topic["parcel"] and r["ts"] >= after.get("scans", 0) and r["ts"] <= 80]}


vendor = Vendor()
real = board.start(services={"tracker": rq.Subscriptions(vendor, look_up, workers=0)}, now=80)   # workers=0: no threads, for this page
real.post(watched, {"parcel": "P1", "who": "Ann"})
real.run()
vendor.push["P1"]("scans", {"parcel": "P1", "ts": 95, "place": "door"})      # the bus has a new row
real.run()
print(real.rows("last"))
```

```text
[{'parcel': 'P1', 'ts': 95, 'place': 'door'}]
```

`linger` keeps a topic for a while after the last one has let go, and `retry` says when to try a failed one again. A failed topic is a row in `tracker.status` with the reason, so a program can show it.

## Why needs are a relation

Suppose somebody stops watching a parcel while a message about it is being sent. If the program drops the topic at once, it may never learn how the matter ended. What is needed isn't what is wanted. It is what is wanted, plus everything that is still open. That is a union:

```python
messages = rq.dataset("messages", {"parcel": STR, "who": STR}, key=("parcel", "who"), doc="Messages we want delivered.")
delivered = rq.dataset("delivered", {"parcel": STR, "who": STR, "at": I64}, key=("parcel", "who"))
open_messages = messages.join(delivered, on=["parcel", "who"], how="left").filter(col.at.is_null()).select("parcel")

needed = watched.select("parcel").union(open_messages)                       # wanted, or not finished
```

The same pattern keeps the prices of a security that is still held, or a machine that is still running. [Tutorial 6](tutorial-6-trading.md) depends on it.

## Hours and facts that take effect

Messages should only go out while people are awake. Whether they are is a matter of data too. `Sessions` has a dataset of opening times, and a relation of those that are open at this moment:

```python
hours = rq.Sessions("hours")
print(hours.dataset)
print(hours.open)
```

```text
Dataset(hours: calendar: str, session: str, opens: i64, closes: i64)
Rel(calendar: str, session: str, opens: i64, closes: i64)
```

`rq.effective` does the same for facts with a starting date, and `rq.moments` for any time that has to pass. The event manager fills them as time goes by. In a query that is asked once, say what time it is:

```python
DAYS = [{"calendar": "home", "session": "day 1", "opens": 90, "closes": 140},                    # list of dicts, in minutes
        {"calendar": "home", "session": "day 2", "opens": 200, "closes": 300}]
for minute in (80, 100, 150):
    print(minute, [r["session"] for r in rq.Catalog().bind(hours.dataset, DAYS).run(hours.open, now=minute).to_pylist()])
```

```text
80 []
100 ['day 1']
150 []
```

Now the parts come together. Tell those who watch a parcel when it is at the door, as soon as they are awake:

```python
arrived = last.filter(col.place == "door").select("parcel")
awake = hours.open.agg(n=rq.count()).select(yes=1)                           # one row while anything is open, else none
to_tell = (arrived.join(tracker.ready, on="parcel").join(watched, on="parcel")
           .with_columns(yes=1).join(awake, on="yes").select("parcel", "who"))


@rq.component(reads={"to_tell": to_tell, "messages": messages}, emits=[messages], needs={tracker: open_messages})
def notify(change, me):
    for row in change.to_tell.added:
        if me.row("messages", **row) is None:      # never twice
            me.emit(messages, **row)


post = rq.service("post", takes=messages, gives=[delivered])
service = rq.Program(components=[notify], services=[tracker, post], needs={tracker: watched.select("parcel")},
                     messages=messages, delivered=delivered, topics=tracker.status)
```

`post` is the world outside here. This stand-in delivers after three minutes and keeps a list, which outlives the program, as a real post office would:

```python
class PostOffice:
    """The world outside. It goes on when our program doesn't."""

    def __init__(self):
        self.accepted = []                         # list of dicts: every message it was given


class Counter:
    """Our side of it, made anew at each start. office: PostOffice"""

    def __init__(self, office):
        self.office = office

    def receive(self, change, me):
        for row in change.commands.added:
            self.office.accepted.append(row)
            me.reply(delivered, {**row, "at": me.now + 3}, delay=3)


office = PostOffice()
everything = {"watched": [{"parcel": "P1", "who": "Ann"}, {"parcel": "P2", "who": "Bob"}], "hours": DAYS}   # dict: dataset name -> rows
done = service.simulate(everything, {"tracker": rq.Playback({scans: (SCANS, "ts")}), "post": Counter(office)}, until=400)
print([(r["parcel"], r["who"], r["at"]) for r in done.rows("delivered")])
```

```text
[('P1', 'Ann', 98), ('P2', 'Bob', 203)]
```

P1 was at the door at 95 and Ann is awake, so she is told at once. P2 came at 150, in the night, and Bob is told when the day begins at 200.

## Being stopped

Give the program a `Store`, and it writes down everything that happens, each event before anything reacts to it. Started again with the same store, it goes on where it was:

```python
office = PostOffice()


def start(minute, tell=Counter):
    """Start the service, or go on with it. minute: int, the time now; tell: class of the counter. EventManager"""
    return service.start(services={"tracker": rq.Playback({scans: (SCANS, "ts")}), "post": tell(office)},
                         store=rq.Store("parcels"), now=minute)


first = start(0)
for name, rows in everything.items():
    first.post(name, rows)
first.run(until=96)                                # Ann's message has gone out, and no answer has come yet
print("told:", [r["who"] for r in office.accepted], " delivered:", first.rows("delivered"))
first.record.close()                               # the machine goes down here
```

```text
told: ['Ann']  delivered: []
```

What should happen after a restart? The program's own state is no problem. It runs its log again and is back where it was. The message to Ann is one. It was sent, and the answer was lost. Sending it again would tell her twice, and forgetting it would leave it open forever.

The program can't know which of the two is right. Only the post office does. So a service gets the word first, before anything new is sent. `resume` is given everything it had been told, and it can look up what it had answered:

```python
class CarefulCounter(Counter):
    """After a restart, compares what we asked for with what the post office has."""

    def resume(self, change, unsure, me):
        answered = {(r["parcel"], r["who"]) for r in me.given(delivered)}
        for row in change.commands.added:          # every message ever sent
            if (row["parcel"], row["who"]) in answered:
                continue
            if row not in self.office.accepted:    # it never got there
                self.office.accepted.append(row)
            me.reply(delivered, {**row, "at": me.now})


second = start(180, CarefulCounter)                # up again in the night
second.run(until=181)
print("delivered:", [(r["who"], r["at"]) for r in second.rows("delivered")])
second.run(until=400)
print("delivered:", [(r["who"], r["at"]) for r in second.rows("delivered")])
print("told:     ", [r["who"] for r in office.accepted])
```

```text
delivered: [('Ann', 180)]
delivered: [('Ann', 180), ('Bob', 183)]
told:      ['Ann', 'Bob']
```

Ann was told once and is no longer open. Bob's parcel came while the program was down. The feed subscribed again, filled in what had happened meanwhile, and Bob was told in the morning.

`unsure` has the last commands if the program stopped so close to sending them that they may or may not have got through. A service without `resume` is simply told everything again, which is fine for one that shows a table on a screen, and not for one that sends messages or orders.

## Checkpoints

The log grows. A checkpoint writes down the state of the program between two events, and only the log after it has to be run again. Ask for one after every so many events with `every=`, or make one by hand:

```python
second.checkpoint()
second.record.close()
print(len(list(Path("parcels").glob("checkpoint*"))), "checkpoint")
```

```text
1 checkpoint
```

A checkpoint has rows, clocks, component state and timers. Results of queries aren't in it, since they follow from the rows. That is also why a program may go on with another engine, or, right after a checkpoint, in a new version. For that, relq wants to hear `accept={"program"}`.

If the log and the program disagree, for instance because the code of a component was changed without a checkpoint, relq stops with `Diverged` rather than going on from a state that never was.

## What to take from it

- Say what is needed as a relation, and include what is unfinished.
- Wait for `ready` before deciding anything.
- A service that has effects needs `resume`, and only its author can write it.
- Test restarts like anything else. Stop the program at an awkward moment and look at what it does next. `tests/test_recover.py` does so at every line of a log.

Next: [Tutorial 6: trading](tutorial-6-trading.md).
