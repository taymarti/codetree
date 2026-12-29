# Tutorial 4: programs that react

Queries say what is the case. Some programs also have to do something about it: remember, wait, decide, and talk to the world. This tutorial builds such a program step by step. The example is a greenhouse, whose heaters should keep the beds warm without wearing out the switches.

## The data on this page

```python
import relq as rq
from relq import BOOL, F64, I64, STR, col

MIN = 60                                           # int: times are in seconds
SENSORS = [                                        # list of dicts: temperatures of two beds, in the order they arrive
    {"bed": "ferns",  "ts": 0 * MIN,  "temp": 17.0},
    {"bed": "tomato", "ts": 1 * MIN,  "temp": 21.0},
    {"bed": "ferns",  "ts": 5 * MIN,  "temp": 15.5},
    {"bed": "ferns",  "ts": 6 * MIN,  "temp": 16.2},
    {"bed": "ferns",  "ts": 7 * MIN,  "temp": 15.0},
    {"bed": "tomato", "ts": 9 * MIN,  "temp": 17.0},
    {"bed": "ferns",  "ts": 30 * MIN, "temp": 19.5},
]
WANTED = [{"bed": "ferns", "low": 16.0, "high": 19.0}, {"bed": "tomato", "low": 18.0, "high": 24.0}]     # list of dicts

temps = rq.dataset("temps", {"bed": STR, "ts": I64, "temp": F64}, key="bed", time="ts", doc="The latest temperature of each bed.")
wanted = rq.dataset("wanted", {"bed": STR, "low": F64, "high": F64}, key="bed")
```

## What can be a relation should be one

Which beds are too cold is a plain question:

```python
state = temps.join(wanted, on="bed").select("bed", "temp", cold=col.temp < col.low, hot=col.temp > col.high)
print(rq.run(state, temps=SENSORS[:2], wanted=WANTED).to_pylist())
```

```text
[{'bed': 'ferns', 'temp': 17.0, 'cold': False, 'hot': False}, {'bed': 'tomato', 'temp': 21.0, 'cold': False, 'hot': False}]
```

It could be tested, plotted or put on a screen as it stands. What a relation can't do is decide when to switch, because that depends on what was done before.

## A component

A component is a function that relq calls when something it reads has changed. It declares everything it uses:

```python
switches = rq.dataset("switches", {"bed": STR, "on": BOOL, "at": I64}, key="bed", doc="Whether each heater should be on, and since when.")


@rq.component(reads={"state": state, "switches": switches}, emits=[switches])
def thermostat(change, me):
    for row in change.state.added:                                # rows that are new or have changed
        heater = me.row("switches", bed=row["bed"])               # the current row, or None
        on = heater is not None and heater["on"]
        if row["cold"] and not on:
            me.emit(switches, bed=row["bed"], on=True, at=me.now)
        if row["hot"] and on:
            me.emit(switches, bed=row["bed"], on=False, at=me.now)


program = rq.Program(components=[thermostat], switches=switches)
```

- `reads` names relations. In `change`, each has `.added` and `.removed`, as in an app. `me.rows(name, ...)` and `me.row(name, ...)` look up what is there now, by any columns.
- `emits` lists datasets it may write. `me.emit` adds a row, or replaces the one with the same key. `me.delete` removes one by key.
- `me.now` is the time of the event. There is no other clock. Asking the computer for the time would give a different answer on every run.

The switch positions are a dataset, so what the component remembers can be read, shown and stored like everything else.

`simulate` plays history to the program in its own time and returns when nothing is left to do:

```python
history = {"temps": SENSORS, "wanted": WANTED}     # dict: dataset name -> rows
done = program.simulate(history)
print(done.rows("switches"))                       # rows: like read, as a sorted list of dicts

for row in rq.history(done.record, switches):      # every row the dataset ever got
    print(row["arrived"] // MIN, "min:", row["bed"], "on" if row["on"] else "off")
```

```text
[{'bed': 'ferns', 'on': False, 'at': 1800}, {'bed': 'tomato', 'on': True, 'at': 540}]
5 min: ferns on
9 min: tomato on
30 min: ferns off
```

## Waiting

A single cold reading may be a draught. Let the bed be cold for three minutes before the heater comes on. For that a component sets a timer with `me.after` or `me.at`, and finds it in `change.timers` when it is due. Setting a timer again moves it, and `me.cancel` removes it.

```python
@rq.component(reads={"state": state, "switches": switches}, emits=[switches])
def patient(change, me):
    for row in change.state.added:
        heater = me.row("switches", bed=row["bed"])
        on = heater is not None and heater["on"]
        was = next((old for old in change.state.removed if old["bed"] == row["bed"]), None)
        if row["cold"] and not on and not (was and was["cold"]):
            me.after(3 * MIN, row["bed"])          # the key of the timer: a text or a whole number
        if not row["cold"]:
            me.cancel(row["bed"])
        if row["hot"] and on:
            me.emit(switches, bed=row["bed"], on=False, at=me.now)
    for bed in change.timers:
        me.emit(switches, bed=bed, on=True, at=me.now)


calm = rq.Program(components=[patient], switches=switches)
for row in rq.history(calm.simulate(history).record, switches):
    print(row["arrived"] // MIN, "min:", row["bed"], "on" if row["on"] else "off")
```

```text
10 min: ferns on
12 min: tomato on
30 min: ferns off
```

The ferns were cold at 5 minutes, warm at 6 and cold again from 7, so their heater comes on at 10. If a row and a timer have the same time, the row comes first. A timer for ten o'clock runs when everything up to ten o'clock has been seen.

## Several components

Heating takes power, and there is only enough for one heater. That is a different concern, so it gets its own component. It reads what the first one writes and decides what really happens:

```python
heaters = rq.dataset("heaters", {"bed": STR, "on": BOOL}, key="bed", doc="What the heaters are told.")
asked = switches.join(temps.select("bed", "temp"), on="bed").filter(col.on).select("bed", "temp")


@rq.component(reads={"asked": asked, "heaters": heaters}, emits=[heaters])
def power(change, me):
    coldest = min(me.rows("asked"), key=lambda r: (r["temp"], r["bed"]), default=None)
    for row in me.rows("heaters", on=True):
        if coldest is None or row["bed"] != coldest["bed"]:
            me.emit(heaters, bed=row["bed"], on=False)
    if coldest is not None and not me.rows("heaters", bed=coldest["bed"], on=True):
        me.emit(heaters, bed=coldest["bed"], on=True)


house = rq.Program(components=[power, patient], switches=switches, heaters=heaters)
print({name: part["rank"] for name, part in house.describe()["components"].items()})
for row in rq.history(house.simulate(history).record, heaters):
    print(row["arrived"] // MIN, "min:", row["bed"], "on" if row["on"] else "off")
```

```text
{'patient': 1, 'power': 2}
10 min: ferns on
30 min: ferns off
30 min: tomato on
```

Nobody said which runs first. `power` reads what `patient` writes, so it runs after it, in whatever order they are listed. Both run within the event that caused them, so `power` never sees new switches with old temperatures.

If two components each read what the other writes, there is no such order, and starting the program is an error that shows the loop. Sometimes one of them may see the other's rows after the fact. It then says so with `feedback=[dataset]`.

## The world outside

So far nothing has been switched. Heaters are reached through a service, which has two sides. The program declares a protocol, that is, what goes out and what may come back:

```python
confirmed = rq.dataset("confirmed", {"bed": STR, "on": BOOL, "at": I64}, key="bed", doc="What the heaters say they are doing.")
relay = rq.service("relay", takes=heaters, gives=[confirmed])

trouble = (heaters.join(confirmed.select("bed", really=col.on), on="bed", how="left")
           .filter(col.on != col.really.fill_null(False)).select("bed", "on"))          # told one thing, doing another

real = rq.Program(components=[power, patient], services=[relay], heaters=heaters, confirmed=confirmed, trouble=trouble)
```

The deployment says who fills it. For a simulation, that is a class that behaves like heaters which take a while:

```python
class SlowHeaters:
    """Confirms every command after a delay."""

    def __init__(self, delay):
        self.delay = delay                         # int: seconds

    def receive(self, change, me):
        for row in change.commands.added:          # a single relation in `takes` is called commands here
            me.reply(confirmed, {"bed": row["bed"], "on": row["on"], "at": me.now + self.delay}, delay=self.delay)


done = real.simulate(history, services={"relay": SlowHeaters(20)})
for line in done.record:                           # list of dicts: everything that happened, in order
    if "to" in line:
        print(line["at"], "sent     ", [(r["bed"], r["on"]) for r in line["add"]["commands"]])
    if line.get("by") == "relay":
        print(line["at"], "confirmed", [(r["bed"], r["on"]) for r in line["up"]["confirmed"]])
```

```text
600 sent      [('ferns', True)]
620 confirmed [('ferns', True)]
1800 sent      [('ferns', False), ('tomato', True)]
1820 confirmed [('ferns', False)]
1820 confirmed [('tomato', True)]
```

A service gets the net change after everything inside has settled. If a heater were turned off and on again within one event, nothing would be sent. What it replies is a new event from outside, with a time of its own.

A real one has the same `receive`. It may call `me.reply` from any thread, whenever the heater answers. The program can't tell the difference.

## In real time

`start` and `run_live` do for the present what `simulate` does for the past. Times are then nanoseconds since 1970, unless `unit` says how many ticks a second has:

```python
import threading
import time

live = real.start(services={"relay": SlowHeaters(0)}, unit=1)                # one tick per second
thread = threading.Thread(target=live.run_live, daemon=True)
thread.start()
live.post(wanted, WANTED)                                                    # from any thread
live.post(temps, {"bed": "ferns", "ts": int(time.time()), "temp": 25.0})
deadline = time.monotonic() + 10
while live.events < 3 and time.monotonic() < deadline:                       # the start, and the two posts
    time.sleep(0.01)
live.close()
thread.join()
print(live.rows("heaters"), "nothing is cold")
```

```text
[] nothing is cold
```

## Looking back

Everything that happened is in the record. Running it again must give the same, which makes it a test of the program and of any change to it:

```python
print("lines:", len(done.record))
again = rq.replay(real, done.record)               # raises rq.Diverged at the first difference
print("same: ", again.rows("heaters") == done.rows("heaters"))
```

```text
lines: 20
same:  True
```

The record also has all the data. So a question that nobody thought of when the program ran can be asked later, without the program:

```python
rows = rq.contents(done.record, at=8 * MIN)        # dict: dataset name -> rows, as they were after 8 minutes
print(rq.run(state, temps=rows["temps"], wanted=rows["wanted"]).to_pylist())
```

```text
[{'bed': 'ferns', 'temp': 15.0, 'cold': True, 'hot': False}, {'bed': 'tomato', 'temp': 21.0, 'cold': False, 'hot': False}]
```

## Settings and windows on the program

A number that somebody may want to change while the program runs is a parameter: a dataset with one row and defaults.

```python
knobs = rq.parameters("knobs", margin=0.0)                                   # one float, called margin
careful = knobs.on(temps.join(wanted, on="bed")).select("bed", "temp", cold=col.temp < col.low + col.margin, hot=col.temp > col.high)
beds = rq.Program(careful=careful, knobs=knobs)
```

`Api` lets others look and change things. It serves only this machine, and only the datasets named in `writable` can be written:

```python
show = beds.start(temps=SENSORS[:2], wanted=WANTED)
thread = threading.Thread(target=show.run_live, daemon=True)
thread.start()

api = rq.Api(show, writable=[knobs])
client = rq.Client(api.serve())                                              # an address like http://127.0.0.1:41234
print(client.read("careful", bed="tomato"))
client.request("knobs", {"one": 0, "margin": 4.0})                           # `one` is the key of its only row
print(client.read("careful", bed="tomato"))
print(client.describe()["inputs"]["knobs"]["columns"])

api.close()
show.close()
thread.join()
```

```text
[{'bed': 'tomato', 'temp': 21.0, 'cold': False, 'hot': False}]
[{'bed': 'tomato', 'temp': 21.0, 'cold': True, 'hot': False}]
{'one': 'i64', 'margin': 'f64'}
```

`client.follow("careful")` gives the rows and then every change. A request comes back when everything it caused inside the program is done.

## What to take from it

- Put into relations whatever fits. Components are for memory, time and decisions.
- Let components write datasets, and read each other through them.
- Keep the outside behind services, and give the simulation its own.
- Use `me.now` and nothing else for the time.

Next: [Tutorial 5: subscriptions and recovery](tutorial-5-subscriptions-and-recovery.md).
