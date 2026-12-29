"""The event manager: runs programs with components and services. This is the reference for their meaning.

What it promises (tests/test_events.py):

  1. Outside events form one sequence, ordered by time. At the same time, rows come before timers, so a timer
     for time t runs when everything up to and including t has been seen.
  2. One event is one change of the data. Every relation moves once, from one consistent state to the next.
  3. A component is called with the net change of what it reads, after every component that writes any of
     it. The order in which parts were registered never matters. What one call emits is one change.
  4. By default, all of this ends before the next event, and only then do services get the net change.
  5. Whatever a service gives back is a new outside event, with a time and place of its own.
  6. Rows within a change are sorted. No clock, thread or engine shows through to a component.
  7. Everything is recorded: outside events, what components emit, what is sent to services. Running the
     outside events again gives exactly the rest.
  8. An error in a handler stops the program before anything more is sent. Services are told.

In simulated time (`run`) the manager jumps from event to event. In real time (`run_live`) it waits. The
components can't tell which.
"""
from __future__ import annotations

import heapq
import itertools
import json
import logging
import threading
import time as _time
from collections import Counter, deque
from dataclasses import dataclass, field

from . import ir
from .app import App, PythonRuntime
from .data import to_arrow
from .datasets import KNOWN, Catalog
from .fetch import Provider, checked

ROWS, TIMER = 0, 1  # what goes first at the same time


def order(row: tuple):
    return tuple((v is not None, v) for v in row)


class Change:
    """Net change of one relation. A modified row is one removed and one added."""
    __slots__ = ("added", "removed")

    def __init__(self, added=(), removed=()):
        self.added, self.removed = list(added), list(removed)

    def __bool__(self):
        return bool(self.added or self.removed)

    def __repr__(self):
        return f"Change(added={self.added}, removed={self.removed})"

    def by(self, *cols) -> dict:
        """{key: (row before or None, row after or None)}, for relations with one row per key."""
        out = {}
        for i, rows in enumerate((self.removed, self.added)):
            for r in rows:
                k = tuple(r[c] for c in cols) if len(cols) > 1 else r[cols[0]]
                old = out.get(k, (None, None))
                if old[i] is not None:
                    raise ValueError(f"more than one row for {k!r}")
                out[k] = (r, old[1]) if i == 0 else (old[0], r)
        return out


class Changes:
    """What a part is called with: a Change per relation it reads, and the keys of timers that are due."""

    def __init__(self, names, changes: dict, timers=(), started=False):
        self._all = changes
        self.timers, self.started = list(timers), started
        for n in names:
            setattr(self, n, changes.get(n) or Change())

    def __repr__(self):
        return f"Changes({self._all}, timers={self.timers})"


class State(dict):
    """What a component remembers. Only names it declared."""

    def __getattr__(self, k):
        try:
            return self[k]
        except KeyError:
            raise AttributeError(f"no state called {k!r}; declare it in state=") from None

    def __setattr__(self, k, v):
        self[k] = v

    def __setitem__(self, k, v):
        if k not in self:
            raise AttributeError(f"no state called {k!r}; declare it in state=")
        super().__setitem__(k, v)


class Mirror:
    """Rows of a relation at hand, looked up by any columns."""

    def __init__(self, rows):
        self.rows, self.index = Counter(), {}
        self.apply(rows, ())

    def apply(self, added, removed):
        for sign, rows in ((1, added), (-1, removed)):
            for r in rows:
                t = tuple(r.items())
                self.rows[t] += sign
                if not self.rows[t]:
                    del self.rows[t]
                for cols, ix in self.index.items():
                    self._put(ix, cols, r, t, sign)

    def _put(self, ix, cols, r, t, sign):
        c = ix.setdefault(tuple(r[x] for x in cols), Counter())
        c[t] += sign
        if not c[t]:
            del c[t]

    def find(self, where: dict) -> list[dict]:
        cols = tuple(sorted(where))
        if not cols:
            hits = self.rows
        else:
            if cols not in self.index:
                ix = self.index[cols] = {}
                for t, k in self.rows.items():
                    self._put(ix, cols, dict(t), t, k)
            hits = self.index[cols].get(tuple(where[c] for c in cols), {})
        rows = [dict(t) for t, k in hits.items() for _ in range(k)]
        return sorted(rows, key=lambda r: order(tuple(r.values()))) if len(rows) > 1 else rows


class Me:
    """What a component can do while it is being called."""

    def __init__(self, manager: "EventManager", part):
        self._m, self._part, self.name, self.state = manager, part, part.name, None
        self._ups, self._dels = {}, {}

    @property
    def now(self) -> int:
        """The time of the event being handled. There is no other clock."""
        return self._m.now

    def rows(self, relation: str, **where) -> list[dict]:
        """Current rows of something it reads, with these values."""
        return self._m._mirror(f"_{self.name}.{relation}").find(where)

    def row(self, relation: str, **where) -> dict | None:
        """The one row with these values, or None."""
        r = self.rows(relation, **where)
        if len(r) > 1:
            raise ValueError(f"{self.name}: {len(r)} rows of {relation} with {where}")
        return r[0] if r else None

    def at(self, time: int, key=None):
        """Call me at this time, with `key` in change.timers. Setting a key again replaces it; a time that
        has passed means as soon as possible, after what already waits."""
        self._m._timer(self.name, key, int(time))

    def after(self, delay: int, key=None):
        self.at(self.now + int(delay), key)

    def cancel(self, key=None):
        self._m.timers.pop((self.name, _key(key)), None)

    def _writes(self):
        return self._part.emits

    def _check(self, dataset, row, cols):
        name = dataset if isinstance(dataset, str) else dataset.node.name
        if name not in self._writes():
            raise ValueError(f"{self.name} may not write to {name!r}; it declared {sorted(self._writes())}")
        s = self._writes()[name]
        want = s.names if cols is None else cols(s)
        if row.keys() != set(want):
            raise ValueError(f"{self.name}: a row for {name} needs exactly {list(want)}, not {sorted(row)}")
        if gone := [c for c in s.key or () if row[c] is None]:
            raise ValueError(f"{self.name}: null in the key of {name}: {gone}")
        if cols is None:
            bad = [c for c, t in s.schema if row[c] is not None and not isinstance(row[c], TYPES[t]) or isinstance(row[c], bool) and t != "bool"]
            if bad:
                raise TypeError(f"{self.name}: {name}.{bad[0]} is {s.types[bad[0]]}, not {row[bad[0]]!r}")
        return name, s, {c: float(row[c]) if s.types[c] == "f64" and row[c] is not None else row[c] for c in want}

    def emit(self, dataset, _row: dict | None = None, **row):
        """Add a row, or for datasets with a key, replace the row with that key."""
        name, _, row = self._check(dataset, {**(_row or {}), **row}, None)
        self._ups.setdefault(name, []).append(row)

    def delete(self, dataset, **key):
        """Remove the row with this key. Within one call, deletes come before new rows."""
        name, s, row = self._check(dataset, key, lambda s: s.key or ())
        if not s.key:
            raise ValueError(f"{name} has no key: its rows are never taken back")
        self._dels.setdefault(name, []).append(row)

    def count(self, what: str = "") -> int:
        """1, 2, 3... for making identifiers. Goes on after a restart."""
        c = self._m.counts
        c[self.name, what] = c.get((self.name, what), 0) + 1
        return c[self.name, what]


TYPES = {"i64": int, "f64": (int, float), "bool": bool, "str": str}


class Outside(Me):
    """What an implementation of a service can do."""

    def _writes(self):
        return self._part.gives

    def emit(self, *_, **__):
        raise TypeError("a service replies: me.reply(dataset, rows)")

    delete = emit

    def given(self, dataset) -> list[dict]:
        """What this service has replied so far, as far as it is still there."""
        n = dataset if isinstance(dataset, str) else dataset.node.name
        if n not in self._part.gives:
            raise ValueError(f"{self.name} doesn't give {n!r}")
        if n not in self._m.rt.sources:
            raise ValueError(f"nothing in the program reads {n!r}, so it isn't kept. Make it an output to be able to look back")
        return self._m.rt._table(n).to_pylist()

    def reply(self, dataset=None, rows=(), at: int | None = None, delay: int = 0, delete=(), **more):
        """Send rows back in, as an event of its own. From any thread. `rows` is one row or a list; `delete`
        takes keys. `more` adds rows for other datasets to the same event, by name. Without a dataset, `delete`
        is {dataset: keys}."""
        ups, dels = {}, {}
        for d, rs in ([(dataset, rows)] if dataset is not None else []) + list(more.items()):
            for r in [rs] if isinstance(rs, dict) else rs:
                n, _, r = self._check(d, r, None)
                ups.setdefault(n, []).append(r)
        for d, rs in delete.items() if dataset is None and delete else [(dataset, delete)] if delete else ():
            for r in [rs] if isinstance(rs, dict) else rs:
                n, _, r = self._check(d, r, lambda s: s.key or ())
                dels.setdefault(n, []).append(r)
        if ups or dels:
            self._m._reply(self.name, ups, dels, at, delay)


def _key(k):
    if k is not None and not isinstance(k, (str, int)):
        raise TypeError(f"the key of a timer has to be text or an integer, not {k!r}")
    return k


@dataclass
class Event:
    """Something from outside. `by` says who brought it; `timer` is (part, key)."""
    at: int
    by: str = "outside"
    up: dict = field(default_factory=dict)
    gone: dict = field(default_factory=dict)
    timer: tuple | None = None
    moves: dict = field(default_factory=dict)  # `advance`
    newest: dict = field(default_factory=dict)
    inside: str | None = None  # with feedback="next_step": which component emitted it
    done: object = None  # called when everything it causes inside the program is done


class Diverged(RuntimeError):
    """A replay did something else than the record says."""


class EventManager:
    """A running program.

    services   {name: implementation}. An implementation has `receive(change, me)`, and optionally:
                 watch     {name: relation}, to see data of its own choosing (a simulated market does)
                 start(me)                          before the first event
                 failed(error, me)                  when the program stops because of an error
                 stop()                             when it is closed
                 resume(change, unsure, me)         after a restart; see recover.py
    catalog    where datasets come from
    sources    or directly, like in App.start. What nobody fills is up to you: `post`
    record     a list, or anything with `append`, for everything that happens
    store      a recover.Store, in place of `record`: go on from what is in it. A changed program is
               refused, unless accept={"program"} and it had stopped right after a checkpoint
    every      make a checkpoint after this many events. Or call `checkpoint` between events
    """

    def __init__(self, program, engine: str = "live", services: dict | None = None, catalog: Catalog | None = None, allow_partial: bool = False, record=None, store=None, every: int | None = None, accept=(), late: dict | None = None,
                 log=None, unit: int = 1_000_000_000, now: int | None = None, _muted: bool = False, _first: dict | None = None, **sources):
        self.program, self.engine, self.unit = program, engine, unit
        given = dict(services or {})
        if extra := sorted(given.keys() - {s.name for s in program.services}):
            raise TypeError(f"not a service of this program: {extra}")
        self.impl = {}
        for s in program.services:
            x = given[s.name] if s.name in given else s.default() if s.default else None
            if x is None and not _muted:
                raise TypeError(f"nobody fills service {s.name!r}. Give services={{{s.name!r}: ...}}")
            self.impl[s.name] = None if _muted else x() if isinstance(x, type) else x
        rels, supply, notes = program._resolve(catalog or Catalog(), sources, True, allow_partial, lenient=catalog is None)
        for x in notes if log else ():
            log(x)
        self.rank = program.ranks(rels)
        self.parts = {c.name: c for c in program.components}
        self.services = {s.name: s for s in program.services}
        watched = {}
        for n, x in self.impl.items():
            for w, r in (getattr(x, "watch", None) or {}).items():
                watched[f"_{n}.{w}"] = r
        if watched:  # an implementation may look at anything, but doesn't change what the program means
            nodes, supply2, _ = (catalog or Catalog()).resolve([r.node for r in watched.values()], True, allow_partial, {**sources, **supply}, leave=program.inside.keys(), lenient=True)
            from .dsl import Rel
            supply |= supply2
            rels |= {n: Rel(x) for n, x in zip(watched, nodes)}
        self.rels, self.readers = rels, {}
        # The same relation read in several places is computed once.
        self.output_of, outs = {}, {}
        first: dict = {}
        for n, r in rels.items():
            self.output_of[n] = first.setdefault(r.node, n)
            outs[self.output_of[n]] = r
            if n.startswith("_"):
                part, _, name = n[1:].rpartition(".")
                self.readers.setdefault(self.output_of[n], []).append((part, name))
        app = App(**outs)
        if engine == "live":
            from .rows import RowRuntime
            self.rt = RowRuntime(app)
        else:
            self.rt = PythonRuntime(app, engine, True)
        self.rt.lateness.update(app._lateness(late))
        self.now = 0 if now is None else now
        self.heap, self.seq, self.timers, self.counts = [], itertools.count(), {}, {}
        self.net: dict[str, dict] = {}
        self.mirrors: dict[str, Mirror] = {}
        self.me = {n: Me(self, c) for n, c in self.parts.items()} | {n: Outside(self, s) for n, s in self.services.items()}
        for n in self.parts:
            self.me[n].state = State(program.fresh_state(n))
        if store is not None and record is not None:
            raise TypeError("a store is also the record: give one of them")
        self.record = store if store is not None else [] if record is None else record
        self.store, self.every, self.told = store, every, {}
        self.lines, self.steps, self.events, self.chain, self.due_out = 0, 0, 0, 0, {}
        self.lock, self.running = threading.Condition(), threading.RLock()
        self.busy = threading.RLock()  # held while an event is handled
        self.live, self.stopping, self.error, self.started = False, False, None, False
        self.listeners: list = []
        self.after_event: list = []
        self.unread = {n for n in program.inside if n not in self.rt.sources}
        self.rt._stage = self._incoming  # followed tables bring their changes as events
        self.muted, self.checker, self.begin = _muted, None, None
        try:
            if supply:
                self.rt._follow({n: v for n, v in supply.items() if n in self.rt.sources})
            before, lines = store.load() if store is not None else (None, [])
            if before or lines:
                self._resume(before, lines, accept, supply, _first)
            elif not _muted:
                given = {n: KNOWN[n].defaults for n in self.open if n in KNOWN and KNOWN[n].defaults and n not in supply}
                begin = Event(self._stamp(), "start", {**given, **{n: r for n, r in (_first or {}).items() if len(r)}})
                while self.heap:  # what the sources hold is there when the program starts
                    e = heapq.heappop(self.heap)[3]
                    begin.up |= e.up
                    begin.newest |= e.newest
                self.begin = begin
                for n, x in self.impl.items():
                    if hasattr(x, "start"):
                        x.start(self.me[n])
        except BaseException:
            self.close()
            raise

    def _resume(self, before, lines, accept, supply, first):
        from . import recover
        fresh, self.heap = [x[3] for x in sorted(self.heap, key=lambda x: x[:3])], []
        begin, self.now = self.now, lines[0]["at"] if lines else self.now
        if before:
            if before["format"] != recover.FORMAT:
                raise ValueError(f"the checkpoint has format {before['format']}, this version of relq writes {recover.FORMAT}")
            if before["meaning"] != self.program.meaning:
                if "program" not in accept:
                    raise ValueError("the program is not the one that made this checkpoint. To go on with the new one, start it with accept={\"program\"}")
                if lines:
                    raise ValueError(f"the program has changed, and {len(lines)} lines were logged after the last checkpoint. Run the old one once more and stop it after a checkpoint")
            for n in before["rows"].keys() & self.rt.sources.keys():
                type(self.rt)._stage(self.rt, {}, {n: checked(before["rows"][n], self.rt.sources[n]) if before["rows"][n] else []}, {})
            self.rt.advance(**{n: t for n, t in before["clocks"].items() if n in self.rt.sources})
            self.rt.cycle()
            self.now, self.lines, self.started = before["now"], before["line"], before["started"]
            for n, old in before["state"].items():
                if n in self.parts:
                    self.me[n].state.update({k: v for k, v in old.items() if k in self.me[n].state})
            self.counts = {(p, w): c for p, w, c in before["counts"]}
            for x in before["waiting"]:
                self._push(Event(x["at"], x["by"], x["up"], x["gone"], inside=x["by"]))
            for p, k, at in before["timers"]:
                if p in self.parts:
                    self._timer(p, k, at)
        # What services were told so far: everything there is at a checkpoint, then what the log says.
        self.told = {n: {k: Mirror(self.rt.read(self.output_of[f"_{n}.{k}"]).to_pylist() if before else ()).rows for k in self._takes(n)} for n in self.services}
        for x in lines:
            if "to" in x:
                for k in {**x["add"], **x["gone"]}:
                    for sign, rows in ((1, x["add"].get(k, ())), (-1, x["gone"].get(k, ()))):
                        for r in rows:
                            self.told[x["to"]][k][tuple(r.items())] += sign
        self.muted, self.after, self.last = True, [], lines[-1] if lines else {}
        _rerun(self, lines, True)
        self.now = max(self.now, begin)
        if before and before["meaning"] != self.program.meaning:
            self.checkpoint()  # from here on it is the new one
        self._speak()
        back = Event(self._stamp(), "resume")
        ups: dict = {}
        for e in fresh:
            back.newest |= e.newest
            for n, t in e.up.items():
                ups.setdefault(n, []).extend(self._plain(t))
        for n, rs in (first or {}).items():
            ups.setdefault(n, []).extend(rs)
        for n, rs in ups.items():
            up, gone = recover.difference(n, self.rt.sources[n], self.rt._table(n).to_pylist(), rs)
            back.up |= {n: up} if up else {}
            back.gone |= {n: gone} if gone else {}
        self.begin = back

    def _speak(self):
        """The log ends here: services take over from it."""
        if not self.muted:
            return
        self.muted, self.checker = False, None
        for n, x in self.impl.items():
            rows = {k: [dict(t) for t, c in sorted(m.items(), key=lambda x: order(tuple(v for _, v in x[0]))) for _ in range(c)] for k, m in self.told[n].items()}
            names = [*self._takes(n), *(getattr(x, "watch", None) or {})]
            change = Changes(names, {k: Change(v) for k, v in rows.items() if v})
            last = self.last if self.last.get("to") == n else {"add": {}, "gone": {}}
            unsure = Changes(self._takes(n), {k: Change(last["add"].get(k, ()), last["gone"].get(k, ())) for k in {**last["add"], **last["gone"]}})
            if hasattr(x, "resume"):
                x.resume(change, unsure, self.me[n])
            elif change._all:
                x.receive(change, self.me[n])

    def _takes(self, n) -> list[str]:
        s = self.services[n]
        return [*s.takes, *(["topics"] if f"_{n}.topics" in self.rels else [])]

    def checkpoint(self) -> dict:
        """Save where the program is. Between events: from the thread that runs it, or when it isn't running."""
        from . import recover
        cp = recover.save(self)
        if self.store is not None:
            self.store.save(cp)
        return cp

    # --- events coming in

    def _incoming(self, deletes, upserts, newest):
        self._push(Event(self._stamp(), "feed", dict(upserts), dict(deletes or {}), newest=dict(newest or {})))

    def _stamp(self, at=None, delay=0):
        if at is not None:
            return int(at)
        return (max(self.now, self.clock()) if self.live else self.now) + int(delay)

    def clock(self) -> int:
        return _time.time_ns() * self.unit // 1_000_000_000

    def _push(self, e: Event):
        with self.lock:
            heapq.heappush(self.heap, (e.at, TIMER if e.timer else ROWS, next(self.seq), e))
            self.lock.notify_all()

    def post(self, dataset, rows=(), at: int | None = None, delete=(), done=None, **more):
        """Bring rows in from outside, as one event. From any thread. `at` is only for simulated time.
        `done` is called when everything this causes inside the program is done, and logged."""
        name = lambda d: d if isinstance(d, str) else d.node.name  # noqa: E731
        ups = {name(d): rs for d, rs in [(dataset, rows), *more.items()]}
        dels = {name(dataset): [delete] if isinstance(delete, dict) else list(delete)} if delete else {}
        inside = self.program.inside
        for n in {**ups, **dels}:
            if n in inside:
                raise ValueError(f"{n} is written by the program itself, so nobody else may")
            if n not in self.rt.sources:
                raise KeyError(f"no dataset {n!r} is read here; have {sorted(self.open)}")
        ups = {n: [r] if isinstance(r, dict) and not any(isinstance(v, (list, tuple)) for v in r.values()) else r for n, r in ups.items()}
        ups = {n: checked(r, self.rt.sources[n]) for n, r in ups.items() if not hasattr(r, "__len__") or len(r)}  # an error belongs to the caller
        for n, t in ups.items():
            if gone := [k for k in self.rt.sources[n].key or () if t.column(k).null_count]:
                raise ValueError(f"{n}: null in its key {gone}")
        self._push(Event(self._stamp(at), "outside", ups, dels, done=done))

    @property
    def open(self) -> set[str]:
        """Datasets that rows can be posted to."""
        return {n for n in self.rt.sources if not n.endswith("@clock")} - self.program.inside.keys()

    def advance(self, at: int | None = None, **times):
        """Say that a dataset has no more rows before this time. None: no more at all."""
        for n in times:
            if n not in self.rt.sources or not self.rt.sources[n].time:
                raise KeyError(f"no dataset with a time called {n!r}")
        self._push(Event(self._stamp(at), "outside", moves=times))

    def _reply(self, by, ups, dels, at, delay):
        t = self._stamp(at, delay)
        self._push(Event(max(t, self.now), by, ups, dels))

    def _timer(self, part, key, at):
        n = next(self.seq)
        self.timers[part, _key(key)] = (at, n)
        with self.lock:
            heapq.heappush(self.heap, (max(at, self.now), TIMER, n, Event(max(at, self.now), "timer", timer=(part, key))))
            self.lock.notify_all()

    # --- one event

    def _write(self, line: dict):
        line = {"n": self.lines, "at": self.now, **line}
        self.lines += 1
        if self.checker and self.checker(line):
            return
        if self.muted and self.store is not None:
            self._speak()
        self.record.append(line)

    def _plain(self, rows):
        return rows.to_pylist() if hasattr(rows, "to_pylist") else rows

    def _apply(self, ups: dict, gone: dict, moves=None, newest=None):
        """One change of the data. Notes what changed for whom."""
        self.steps += 1
        rt = self.rt
        if ups or gone or newest:
            type(rt)._stage(rt, {n: r for n, r in gone.items() if n in rt.sources}, {n: r for n, r in ups.items() if n in rt.sources}, newest or {})
        if moves:
            rt.advance(**moves)
        changed = rt.cycle()
        if rt.failed:
            n, e = next(iter(rt.failed.items()))
            raise RuntimeError(f"relation {n} failed: {e}") from e
        for o, u in changed.items():
            if m := self.mirrors.get(o):
                m.apply(u.added, u.removed)
            for part, name in self.readers.get(o, ()):
                net = self.net.setdefault(part, {}).setdefault(name, Counter())
                for sign, rows in ((1, u.added), (-1, u.removed)):
                    for r in rows:
                        net[tuple(r.items())] += sign
        for f in self.listeners:
            f(self.now, {o: u for o, u in changed.items() if not o.startswith("_")})
        if self.program.settings["send"] == "each_step":
            self._send()

    def _mirror(self, relation) -> Mirror:
        o = self.output_of.get(relation)
        if o is None:
            raise KeyError(f"{relation[1:]}: declare it to read it")
        if o not in self.mirrors:
            self.mirrors[o] = Mirror(self.rt.read(o).to_pylist())
        return self.mirrors[o]

    def _take(self, part, reads, timers=(), started=False) -> Changes | None:
        out = {}
        for n, c in self.net.pop(part, {}).items():
            rows = sorted((t, k) for t, k in c.items() if k) if len(c) < 2 else sorted(((t, k) for t, k in c.items() if k), key=lambda x: order(tuple(v for _, v in x[0])))
            if rows:
                out[n] = Change([dict(t) for t, k in rows for _ in range(k)], [dict(t) for t, k in rows for _ in range(-k)])
        return Changes(reads, out, timers, started) if out or timers or started else None

    def _call(self, name, change) -> tuple[dict, dict]:
        me, c = self.me[name], self.parts[name]
        me._ups, me._dels = {}, {}
        c.handle(change, me)
        ups, dels = me._ups, me._dels
        me._ups, me._dels = {}, {}
        if (ups or dels) and self.program.settings["feedback"] != "next_step":
            self._write({"by": name, "inside": True, "up": ups, "gone": dels})
        return ups, dels

    def _settle(self, due: dict, started: bool):
        """Call components, each after those before it, until nothing is left to tell anybody."""
        begin = {n for n, c in self.parts.items() if c.start} if started else set()
        late = self.program.settings["feedback"] == "next_step"
        for _ in range(self.program.limit):
            todo = [n for n in self.parts if n in due or n in begin or any(any(c.values()) for c in self.net.get(n, {}).values())]
            if not todo:
                return
            n = min(todo, key=lambda n: (self.rank[n], n))
            ch = self._take(n, self.parts[n].reads, due.pop(n, ()), n in begin)
            begin.discard(n)
            ups, dels = self._call(n, ch)
            if ups or dels:
                if late:
                    self._push(Event(self.now, n, ups, dels, inside=n))
                else:
                    self._apply(ups, dels)
        raise RuntimeError(f"one event caused more than {self.program.limit} steps. Last called: {n}. Either two components keep answering each other, or raise limit=")

    def _send(self):
        for n, s in self.services.items():
            names = [*s.takes, *(["topics"] if s.topics is not None else []), *(getattr(self.impl[n], "watch", None) or {})]
            net = self.net.get(n, {})
            commands = {k: v for k, v in net.items() if k in self._takes(n)}
            ch = self._take(n, names, self.due_out.pop(n, ()))
            if ch is None:
                continue
            if any(k in commands for k in ch._all):
                self._write({"to": n, "add": {k: v.added for k, v in ch._all.items() if k in commands and v.added}, "gone": {k: v.removed for k, v in ch._all.items() if k in commands and v.removed}})
            if not self.muted:
                self.impl[n].receive(ch, self.me[n])

    def handle(self, e: Event):
        """One outside event, with everything it causes."""
        with self.busy:
            try:
                self._handle(e)
                for f in self.after_event:
                    f()
            finally:
                if e.done:
                    e.done()

    def _handle(self, e: Event):
        if self.error:
            raise RuntimeError("the program has stopped") from self.error
        due: dict = {}
        if e.timer:
            part, key = e.timer
            self.timers.pop((part, key), None)
            due[part] = [key]
        self.now = max(self.now, e.at)
        self.events += 1
        self.due_out = {n: due.pop(n) for n in list(due) if n in self.services}
        first, self.started = not self.started, True
        try:
            if e.inside:
                self.chain += 1
                if self.chain > self.program.limit:
                    raise RuntimeError(f"components caused more than {self.program.limit} steps in a row. Last: {e.inside}")
                self._write({"by": e.inside, "inside": True, "up": e.up, "gone": e.gone})
            else:
                self.chain = 0
                line = {"by": e.by}
                for k, v in (("up", {n: self._plain(r) for n, r in e.up.items()}), ("gone", {n: self._plain(r) for n, r in e.gone.items()}), ("moves", e.moves), ("newest", e.newest)):
                    if v:
                        line[k] = v
                if e.timer:
                    line["timer"] = list(e.timer)
                self._write(line)
            if e.up or e.gone or e.moves or e.newest or first:
                self._apply(e.up, e.gone, e.moves, e.newest)
            self._settle(due, first)
            self._send()
            if self.every and not self.muted and self.events % self.every == 0:
                self.net = {}
                self.checkpoint()
            if self.net:  # what is left nets out to nothing
                self.net = {}
        except Exception as error:
            self.error = error
            for n, x in self.impl.items():
                if hasattr(x, "failed"):
                    try:
                        x.failed(error, self.me[n])
                    except Exception:
                        logging.getLogger("relq").exception("service %s failed while being told of an error", n)
            raise

    # --- many events

    def _pop(self, upto=None) -> Event | None:
        """The next event that is due, leaving out timers that have been replaced or cancelled."""
        with self.lock:
            while self.heap:
                at, _, n, e = self.heap[0]
                if e.timer and self.timers.get(e.timer) is None or e.timer and self.timers[e.timer][1] != n:
                    heapq.heappop(self.heap)
                    continue
                if upto is not None and at > upto:
                    return None
                return heapq.heappop(self.heap)[3]
        return None

    def _begin(self):
        begin, self.begin = self.begin, None
        if begin:
            begin.at = max(begin.at, self.now)
            self.handle(begin)

    def run(self, events=(), until: int | None = None) -> "EventManager":
        """Simulated time: handle these events, given in the order of their time, and all they lead to.
        Stops when nothing is left, or everything up to and including `until` is done."""
        self._begin()
        it = iter(events)
        nxt = next(it, None)
        while True:
            if nxt is not None and (until is None or nxt.at <= until):
                if (e := self._pop(nxt.at - 1)) is None:
                    e, before = nxt, nxt.at
                    nxt = next(it, None)
                    if nxt is not None and nxt.at < before:
                        raise ValueError(f"events are out of order: {nxt.at} after {before}")
            else:
                e = self._pop(until)
            if e is None:
                break
            self.handle(e)
        for e in [nxt, *it] if nxt is not None else ():  # for the next call
            self._push(e)
        if until is not None:
            self.now = max(self.now, until)
        return self

    def run_live(self, until: int | None = None):
        """Real time: handle events as they come and timers when they are due, until `stop`."""
        with self.running:
            return self._run_live(until)

    def _run_live(self, until):
        self.live = True
        self.now = max(self.now, self.clock())
        self._begin()
        while not self.stopping:
            t = self.clock()
            if until is not None and t > until:
                return self
            if e := self._pop(t):
                if e.at > t:
                    e.at = t
                self.handle(e)
                continue
            with self.lock:
                if self.heap and self.heap[0][0] <= self.clock() or self.stopping:
                    continue
                wait = min((self.heap[0][0] if self.heap else t + self.unit), t + self.unit if until is None else until + 1) - t
                self.lock.wait(max(wait / self.unit, 1e-5))
        return self

    def stop(self):
        self.stopping = True
        with self.lock:
            self.lock.notify_all()

    # --- looking at it

    def read(self, output: str):
        """The rows of an output now, as an Arrow table."""
        return self.rt.read(self.output_of[output])

    def rows(self, output: str) -> list[dict]:
        return sorted(self.read(output).to_pylist(), key=lambda r: order(tuple(r.values())))

    def listen(self, fn) -> "EventManager":
        """Call fn(now, {output: Update}) after every change of the data. Only for looking."""
        self.listeners.append(fn)
        return self

    def close(self):
        """Stop, wait for the event being handled, and let go of everything."""
        self.stop()
        with self.running:
            pass
        for x in self.impl.values():
            if hasattr(x, "stop"):
                x.stop()
        self.rt.close()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


# --- running over history ---------------------------------------------------------------------------

def simulate(program, data, services=None, engine: str = "live", since: int | None = None, until: int | None = None, arrives: dict | None = None, together: bool = True, **options) -> EventManager:
    """Run a program over history in simulated time.

    `data` is a Catalog, or {dataset or its name: rows, a Provider, ...}. Rows come in at their time; with `arrives`,
    {dataset: column}, at the time in that column instead. What has no time is there from the start.
    What came before `since` arrives as one event at the start. Rows with the same time are one event, or
    with together=False, one each. Runs until nothing is left, or until just before `until`."""
    whole = isinstance(data, Catalog)
    by_name = lambda given: {d if isinstance(d, str) else d.node.name: v for d, v in given.items()}  # noqa: E731
    data, arrives = data if whole else by_name(data), by_name(arrives or {})
    names = program.outside(program._resolve(Catalog(), {}, live=False)[0])
    watched = [r.node for x in (services or {}).values() for r in (getattr(x, "watch", None) or {}).values()]
    for n in Catalog().resolve(watched, False, lenient=True)[0]:
        names |= {s.name: s for s in ir.Plan.of(n).sources if s.name not in program.inside}
    if not whole and (extra := sorted(data.keys() - names.keys())):
        raise TypeError(f"not a dataset that this program reads from outside: {extra}")
    first, later = {}, []
    from .dsl import Rel, col, lit
    for n, s in sorted(names.items()):
        d = KNOWN.get(n)
        t = arrives.get(n) or s.time or (d.time if d is not None and d.node == s else None)
        if whole:
            q = Rel(s)
            if t and until is not None:
                q = q.filter(col(t) < lit(until))
            table = data.run(q, "polars")
        elif n in data:
            v = data[n]() if callable(data[n]) and not isinstance(data[n], Provider) else data[n]
            if isinstance(v, Provider):
                from .session import run
                table = run(Rel(s), **{n: v})
            else:
                table = to_arrow(checked(v, s), s.schema)
        else:
            continue  # it may be posted, or stay empty
        rows = table.to_pylist()
        if t is None:
            first[n] = rows
            continue
        if missing := sum(r[t] is None for r in rows):
            raise ValueError(f"{n}: {missing} rows have no {t}")
        rows.sort(key=lambda r: r[t])
        if until is not None:
            rows = [r for r in rows if r[t] < until]
        if since is not None:
            first[n] = [r for r in rows if r[t] < since]
            rows = rows[len(first[n]):]
        later += [(r[t], i, n, r) for i, r in enumerate(rows)]
    later.sort(key=lambda x: (x[0], x[2], x[1]))
    begin = since if since is not None else later[0][0] if later else 0
    m = EventManager(program, engine, services, now=begin, _first=first, **options)

    def events():
        for at, group in itertools.groupby(later, key=lambda x: x[0]):
            if together:
                up: dict = {}
                for _, _, n, r in group:
                    up.setdefault(n, []).append(r)
                yield Event(at, "outside", up)
            else:
                for _, _, n, r in group:
                    yield Event(at, "outside", {n: [r]})

    try:
        return m.run(events(), None if until is None else until - 1)
    except BaseException:
        m.close()
        raise


def replay(program, record, engine: str = "live", upto: int | None = None, check: bool = True, into=None) -> EventManager:
    """Run the outside events of a record again, without services. By default, whatever the program does
    along the way has to be what the record says, or `Diverged` is raised."""
    lines = [json.loads(json.dumps(x)) for x in record if upto is None or x["n"] < upto]
    m = EventManager(program, engine, _muted=True, record=into)
    todo = _rerun(m, lines, check)
    if check and todo:
        raise Diverged(f"the record goes on with {_short(todo[0])}, but the program did nothing more")
    return m


def _rerun(m, lines, check):
    todo = deque(lines)

    def checker(line):
        """Whether the line is in the record already."""
        if not todo:
            return False
        want = todo.popleft()
        if (got := json.loads(json.dumps(line))) != want:
            raise Diverged(f"line {line['n']}: the record says {_short(want)}, now it is {_short(got)}")
        return m.store is not None

    if check and lines:
        m.checker = checker
    for x in lines:
        if "to" in x:
            continue
        if x.get("inside"):
            if m.program.settings["feedback"] == "next_step":  # queued until here
                m.handle(m._pop(x["at"]))
            continue
        m.now = max(m.now, x["at"])
        m.handle(Event(x["at"], x["by"], x.get("up", {}), x.get("gone", {}), tuple(x["timer"]) if "timer" in x else None, x.get("moves", {}), x.get("newest", {})))
    return todo


def _short(x):
    s = json.dumps({k: v for k, v in x.items() if k not in ("n",)})
    return s if len(s) < 300 else s[:300] + "..."


def contents(record, upto: int | None = None, at: int | None = None) -> dict[str, list[dict]]:
    """Rows of every dataset as the record leaves them, for running any relation without the program:

        rq.run(position, **pick(contents(record), position))

    `at` stops after everything up to that time. Datasets need to be known (declared in this process)."""
    out: dict[str, dict] = {}
    keys = {n: d.node.key for n, d in KNOWN.items()}
    for x in record:
        if upto is not None and x["n"] >= upto or at is not None and x["at"] > at:
            break
        if "to" in x:
            continue
        for n, rows in x.get("gone", {}).items():
            for r in rows:
                out.setdefault(n, {}).pop(tuple(r[c] for c in keys[n.split("/")[0]]), None)
        for n, rows in x.get("up", {}).items():
            have, k = out.setdefault(n, {}), keys.get(n.split("/")[0])
            for r in rows:
                have[tuple(r[c] for c in k) if k else ("row", len(have))] = r
    return {n: list(v.values()) for n, v in out.items()}


def history(record, dataset) -> list[dict]:
    """Every row that a dataset ever got, with the time it came in and who brought it."""
    n = dataset if isinstance(dataset, str) else dataset.node.name
    return [{"arrived": x["at"], "by": x["by"], **r} for x in record if "to" not in x for r in x.get("up", {}).get(n, ())]
