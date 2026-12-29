"""Table apps: the programming model of a Deephaven app, separated from Deephaven.

    app = App(by_client=by_client, marks=marks)
    app.listen("by_client", lambda update, rt: print(update.added, update.removed))

    rt = app.start("python", engine="pandas")   # or engine="polars" / "live", or app.start("deephaven")
    rt.stage(quotes=[...], rfqs=[...])          # nothing happens yet
    rt.cycle()                                  # one atomic update of every output, then listeners
    rt.read("by_client")

What every runtime guarantees (tests/test_app.py checks them against each other):

  1. A cycle applies everything staged so far as one change. Each output moves once, from one
     consistent state to the next.
  2. An output whose rows did not change reports nothing.
  3. Listeners get the rows removed and added. A modified row is one of each.
  4. Outputs can be added while running and start from the current data.
  5. Listeners run after the cycle, when every output is up to date, in no particular order. What they
     stage belongs to the next cycle.
  6. A failure stops the outputs that depend on it, for good. Others carry on.
  7. Sinks are written after the cycle and before listeners. One that fails is listed in `behind` and
     tried again after every cycle, with everything it missed. A sink that fails after it has already
     passed something on may get it twice.

  8. A source with a time has a clock, the time before which it takes no more rows. After each cycle it
     moves to the newest time seen minus `late`, or as far as `advance` says. Rows staged for one cycle
     are judged by the clock before it. Those before the clock are refused or moved, for every output.

  9. `stage` and `advance` may be called from any thread, and never wait for a running cycle. What one
     call brings is applied in one cycle, never split.

A runtime never starts a thread, loop or timer to drive itself: `cycle` is the only clock. `run` and
`serve` call it whenever something has arrived, in the caller's thread or event loop.
"""
from __future__ import annotations

import logging
import threading
import time
from collections import Counter
from dataclasses import dataclass

import pyarrow as pa
import pyarrow.compute as pc

from . import ir
from .data import pa_schema, to_arrow


FIRST = -(2**63) + 1  # a clock that has not started. One lower is null in Deephaven


@dataclass
class Update:
    output: str
    added: list[dict]
    removed: list[dict]


class App:
    """A declaration: named outputs over named sources, and listeners. Starting it has no effect on it."""

    def __init__(self, **outputs):
        self.outputs, self.listeners, self.late_listeners = outputs, [], []

    def listen(self, output: str, fn) -> "App":
        if output not in self.outputs:
            raise KeyError(f"no output {output!r}; have {sorted(self.outputs)}")
        self.listeners.append((output, fn))
        return self

    def on_late(self, fn) -> "App":
        """Call fn(source, rows, runtime) after a cycle that met rows before the clock."""
        self.late_listeners.append(fn)
        return self

    def start(self, runtime: str | None = None, engine: str | None = None, to: dict | None = None, late: dict | None = None, keep: bool = True, accept=(), **sources) -> "Runtime":
        """`runtime` says who decides when to step:

          "deephaven"          Deephaven, in its own time. For apps whose tables are all on one Deephaven
                               server; see backends/deephaven_native.py. The default for those.
          "python"             you, with `cycle`, `run` or `serve`; `engine` is pandas (the default), polars or live
          "deephaven-stepped"  you, with Deephaven as the engine

        Each source may be given like in `run`: as data, a Provider, or a function returning either. Tables on
        a Deephaven server are followed: their contents are staged when this returns, their changes as they
        come. Other sources are read once. A source that isn't given is up to you: `stage` its rows.
        `to` maps output names to sinks (sinks.py), which are written after every cycle.
        `late` overrides what sources declare: {"quotes": 5} or {"quotes": (5, "move")}.
        With keep=False, rows of `final()` outputs only go to sinks and listeners, and can't be read; and
        outputs added later can't look back at what sources sent before. This is what lets an app run all
        day in constant memory, on the "live" engine."""
        from .sinks import Delivery
        servers = {s.server for s in sources.values() if hasattr(s, "server")}
        if runtime is None:
            runtime = "deephaven" if engine is None and servers and all(hasattr(s, "server") for s in sources.values()) and len(servers) == 1 else "python"
        if extra := sorted(set(accept) - {"late"}):
            raise ValueError(f"nothing called {extra} to accept; have ['late']")
        if extra := sorted((to or {}).keys() - self.outputs.keys()):
            raise TypeError(f"no output {extra}; have {sorted(self.outputs)}")
        if runtime == "deephaven" and servers:
            if len(servers) > 1:
                raise ValueError("Deephaven can only drive an app whose tables are all on one server. Use app.start(\"python\", \"live\", ...)")
            if engine is not None or not keep:
                raise ValueError("engine and keep=False are for apps that relq steps: Deephaven is the engine here, and keeps its tables")
            from .backends.deephaven_native import DeephavenDriven
            return DeephavenDriven(self, servers.pop(), sources, to or {}, self._lateness(late), set(accept))
        if accept:
            raise ValueError("there is nothing to accept: relq steps this app, and refuses late rows itself")
        engine = engine or "pandas"
        ways = {n: Delivery(n, self.outputs[n], sink, live=True) for n, sink in (to or {}).items()}
        for n, w in ways.items():
            if not keep and w.sink.mode == "replace" and isinstance(self.outputs[n].node, ir.Final):
                raise ValueError(f"output {n!r}: {w.sink} needs the whole result, which keep=False doesn't keep")
        if runtime == "python":
            rt = PythonRuntime(self, engine, keep)
        elif runtime in ("deephaven", "deephaven-stepped"):
            from .backends.deephaven_app import DeephavenRuntime
            rt = DeephavenRuntime(self, keep)
        else:
            raise ValueError(f"no runtime {runtime!r}; have python, deephaven, deephaven-stepped")
        rt.ways = ways
        rt.lateness.update(self._lateness(late))
        if sources:
            try:
                rt._follow(sources)
            except BaseException:
                rt.close()
                raise
        return rt


    def _lateness(self, late: dict | None) -> dict:
        """Overrides of what sources declare, checked."""
        out, sources = {}, {s.name: s for q in self.outputs.values() for s in q.plan().sources}
        for n, v in (late or {}).items():
            if n not in sources or not sources[n].time:
                raise TypeError(f"late: no source with a time called {n!r}")
            v, how = v if isinstance(v, tuple) else (v, sources[n].too_late)
            if how not in ("drop", "move") or not (v is None or type(v) is int and v >= 0):
                raise ValueError(f"late: {n!r} takes a number of at least 0 or None, and drop or move")
            out[n] = (v, how)
        return out


def rows(t: pa.Table) -> Counter:
    return Counter(zip(*(c.to_pylist() for c in t.columns)))


def net(old: Counter, new: Counter, names) -> tuple[list[dict], list[dict]]:
    dicts = lambda c: [dict(zip(names, r)) for r in c.elements()]  # noqa: E731
    return dicts(new - old), dicts(old - new)


class Runtime:
    clocks = False  # whether the engine takes clocks as such, rather than as sources

    def __init__(self, app: App, keep: bool = True):
        self.keep, self.passing, self.past = keep, set(), set()
        self.outputs: dict[str, ir.Plan] = {}
        self.sources: dict[str, ir.Source] = {}
        self.listeners = list(app.listeners)
        self.failed: dict[str, Exception] = {}
        self.listener_errors: list[Exception] = []
        self.staged: list[tuple[str, pa.Table, pa.Table | None]] = []
        self.ways: dict = {}
        self.clock: dict[str, int] = {}
        self.lateness: dict[str, tuple] = {}
        self.late: Counter = Counter()  # rows met before the clock, by source
        self.late_listeners = list(app.late_listeners)
        self.moves: dict[str, int] = {}
        self.newest: dict[str, int] = {}
        self.inbox = threading.Condition()  # guards what is staged
        self.busy = threading.RLock()  # one cycle, add or read at a time
        self.feeds: list = []
        self.partial: dict[str, tuple] = {}  # what a source that is read or followed by relq brings
        self.lost: dict[str, Exception] = {}
        self.stopping, self.wake = False, None
        self.rels = dict(app.outputs)
        for n, r in app.outputs.items():
            self.add(n, r)

    @property
    def behind(self) -> dict[str, Exception]:
        """Outputs whose sink could not be written, and why. Every cycle tries again, also an empty one."""
        return {n: w.error for n, w in self.ways.items() if w.error}

    @property
    def stale(self) -> dict[str, list[str]]:
        """Outputs that go on with old data, and the sources they lost. `lost` has the reasons."""
        return {n: gone for n, p in self.outputs.items() if (gone := sorted({s.name for s in p.sources} & self.lost.keys()))}

    def _lose(self, names, e: Exception):
        for n in names:
            if n not in self.lost:
                self.lost[n] = e
                logging.getLogger("relq").error("source %r stopped: %s", n, e)
        self._woken()

    def _follow(self, given: dict):
        from .dsl import Rel
        from .fetch import Provider, checked, requests
        if extra := sorted(given.keys() - {n for n in self.sources if not n.endswith("@clock")}):
            raise TypeError(f"not a source of this app: {extra}")
        asks, live = requests([r for r in self.rels.values() if isinstance(r, Rel)]), {}
        for n, v in given.items():
            s = self.sources[n]
            v = v() if callable(v) and not isinstance(v, Provider) else v
            if not isinstance(v, Provider):
                self.stage(**{n: checked(v, s)})
            elif n in asks:
                if hasattr(v, "follow"):
                    live.setdefault(v.server, {})[n] = v, asks[n]
                else:
                    self._bring(n, asks[n].schema, asks[n].filters)
                    self._arrive({}, {n: checked(v.fetch(asks[n]), ir.Source(asks[n].schema, n, s.key))})
        for server, parts in live.items():
            whole = []
            for n, (_, ask) in parts.items():
                s = self.sources[n]
                # The clock follows the newest time of all rows, also those that a condition leaves out.
                clocked = s.time if s.time and self.lateness[n][0] is not None and ask.filters else None
                if clocked and not server.together:  # rows and newest time could then arrive in the wrong order
                    ask.filters, clocked = [], None
                self._bring(n, ask.schema, ask.filters)
                whole.append((n, parts[n][0], ir.Source(ask.schema, n, s.key), list(ask.filters), clocked))
            self.feeds.append(server.follow(whole, self._arrive, self._lose))

    def _bring(self, name, schema, filters):
        self.partial[name] = {c for c, _ in schema}, list(filters)

    def _arrive(self, deletes: dict, upserts: dict, newest: dict | None = None):
        """Like `stage`, for sources that bring only some columns. `newest` is the latest time in the table."""
        for n, t in upserts.items():
            s, k = self.sources[n], t.num_rows
            if t.column_names != s.names:
                upserts[n] = pa.table([t.column(c) if c in t.column_names else pa.nulls(k, f.type) for c, f in zip(s.names, pa_schema(s.schema))], schema=pa_schema(s.schema))
        self._stage(deletes, upserts, newest or {})

    def _woken(self):
        with self.inbox:
            self.inbox.notify_all()
        if wake := self.wake:
            wake()

    def wait(self, timeout: float | None = None) -> bool:
        """Block until something is staged, or `stop`. Returns whether there is something to do."""
        with self.inbox:
            self.inbox.wait_for(lambda: self.staged or self.moves or self.newest or self.stopping, timeout)
            return bool(self.staged or self.moves or self.newest)

    def stop(self):
        """Make `run` or `serve` return after the current cycle. From any thread."""
        self.stopping = True
        self._woken()

    def run(self, every: float = 0.0):
        """Cycle whenever something has arrived, at most once per `every` seconds, until `stop`."""
        while not self.stopping:
            if self.wait(1.0 if self.behind else None):
                t = time.monotonic()
                self.cycle()
                if (rest := every - (time.monotonic() - t)) > 0 and not self.stopping:
                    time.sleep(rest)
            elif self.behind:
                self.cycle()

    async def serve(self, every: float = 0.0):
        """`run` for an asyncio event loop."""
        import asyncio
        loop, ready = asyncio.get_running_loop(), asyncio.Event()

        def wake():
            try:
                loop.call_soon_threadsafe(ready.set)
            except RuntimeError:  # the loop is closed
                pass
        self.wake = wake
        try:
            ready.set()
            while not self.stopping:
                try:
                    await asyncio.wait_for(ready.wait(), 1.0 if self.behind else None)
                except TimeoutError:
                    pass
                ready.clear()
                if not self.stopping:
                    self.cycle()
                await asyncio.sleep(every)
        finally:
            self.wake = None

    def _deliver(self, out=()):
        for n, w in self.ways.items():
            if n in out:
                w.push([tuple(r.values()) for r in out[n].added], [tuple(r.values()) for r in out[n].removed])
            w.cycle(lambda: self.read(n))  # noqa: B023

    def add(self, name: str, rel, to=None):
        """Add an output, and a sink for it. It starts from the data already applied."""
        with self.busy:
            self._new(name, rel, to)

    def _new(self, name, rel, to):
        if name in self.outputs:
            raise ValueError(f"output {name!r} exists")
        if self.partial:
            from .explain import show
            from .fetch import requests
            for n, r in requests([rel]).items():
                cols, filters = self.partial.get(n, (set(r.columns), []))
                if lack := [f"column {c}" for c in r.columns if c not in cols] + [f"rows other than {show(f)}" for f in filters if f not in r.filters]:
                    raise ValueError(f"output {name!r} needs {', '.join(lack)} of source {n!r}, which this app didn't ask for when it started. Declare the output before that")
        from .sinks import Delivery
        way = to and Delivery(name, rel, to, live=True)
        from .final import clock, expand
        for s in rel.plan().sources:
            self.lateness.setdefault(s.name, (s.late, s.too_late))
            if s.time:
                self.clock.setdefault(s.name, FIRST)
        if not self.keep and (late := sorted(s.name for s in rel.plan().sources if s.name in self.past)):
            raise ValueError(f"output {name!r}: rows of {', '.join(late)} have already gone by, and keep=False doesn't keep them")
        if way and way.sink.mode == "replace" and not self.keep and isinstance(rel.node, ir.Final):
            raise ValueError(f"output {name!r}: {to} needs the whole result, which keep=False doesn't keep")
        plan = self._plan(rel) if self.clocks else ir.Plan.of(expand(rel.node, "clock"))
        new = [s for s in plan.sources if s.name not in self.sources]
        for s in plan.sources:
            if self.sources.setdefault(s.name, s) != s:
                raise ValueError(f"source {s.name!r} is declared twice with different definitions")
        self._add(name, plan)
        self.outputs[name] = plan
        if not self.keep and isinstance(rel.node, ir.Final):
            self.passing.add(name)
        if now := [self._tick(n) for n in self.clock if clock(n) in new]:
            self._cycle(now)  # no other output uses these clocks yet
        if way:
            way.push(rows(self._read(name)).elements(), ())
            self.ways[name] = way
            way.cycle(lambda: self.read(name))

    def stage(self, deletes: dict | None = None, **upserts):
        """Queue rows for the next cycle, in order. Deletes in one call come before its upserts."""
        self._stage(deletes, upserts, {})

    def _stage(self, deletes, upserts, newest):
        for name in {**(deletes or {}), **upserts}:
            if name not in self.sources or name.endswith("@clock"):
                raise KeyError(f"no source {name!r}; have {sorted(n for n in self.sources if not n.endswith('@clock'))}")
        queue = []
        for name, d in (deletes or {}).items():
            s = self.sources[name]
            if s.key is None:
                raise ValueError(f"{name} is append-only")
            queue.append((name, None, to_arrow(d, [(k, s.types[k]) for k in s.key])))
        for name, d in upserts.items():
            s, t = self.sources[name], to_arrow(d, self.sources[name].schema)
            if any(t.column(k).null_count for k in s.key or ()):
                raise ValueError(f"{name}: null in key {s.key}")
            if s.time and t.column(s.time).null_count:
                raise ValueError(f"{name}: null in its time {s.time}")
            queue.append((name, t, None))
        with self.inbox:
            self.staged += queue
            for n, t in newest.items():
                self.newest[n] = max(t, self.newest.get(n, FIRST))
        self._woken()

    def advance(self, **times):
        """From the next cycle on, a source has no more rows before this time. None: no more rows at all.
        For heartbeats, wall clocks and the end of the day, when rows alone don't move the clock."""
        for n, t in times.items():
            if n not in self.sources or not self.sources[n].time:
                raise KeyError(f"no source with a time called {n!r}")
        with self.inbox:
            for n, t in times.items():
                self.moves[n] = max(2**63 - 1 if t is None else t, self.moves.get(n, FIRST))
        self._woken()

    def _tick(self, name):
        from .final import clock
        c = clock(name)
        return c.name, to_arrow([dict(zip(c.names, (0, self.clock[name])))], c.schema), None

    def _judge(self, staged, moves, newest):
        """Apply the clocks to arriving rows, then move the clocks. Returns what to apply, and late rows."""
        out, met, top = [], {}, {}
        for name, up, gone in staged:
            s, now = self.sources[name], self.clock.get(name)
            if s.time and up is not None:
                at = up.column(s.time)
                if self.lateness[name][0] is not None:
                    top[name] = max(top.get(name, FIRST), pc.max(at).as_py() - self.lateness[name][0])
                if pc.min(at).as_py() < now:
                    ok = pc.greater_equal(at, now)
                    met.setdefault(name, []).extend(up.filter(pc.invert(ok)).to_pylist())
                    if self.lateness[name][1] == "move":
                        i = up.column_names.index(s.time)
                        up = up.set_column(i, up.schema.field(i), pc.if_else(ok, at, pa.scalar(now, pa.int64())))
                    else:
                        up = up.filter(ok)
            if (up if gone is None else gone).num_rows:
                out.append((name, up, gone))
        for name, t in newest.items():
            if self.lateness[name][0] is not None:
                top[name] = max(top.get(name, FIRST), t - self.lateness[name][0])
        for name in top.keys() | moves.keys():
            t = max(top.get(name, FIRST), moves.get(name, FIRST))
            if t > self.clock[name]:
                self.clock[name] = t
                self.moved.add(name)
                if f"{name}@clock" in self.sources:
                    out.append(self._tick(name))
        for name, rs in met.items():
            if not self.late[name] and not self.late_listeners:
                logging.getLogger("relq").warning("%s: rows before the clock arrived and were %s; counted in `late`", name, "moved" if self.lateness[name][1] == "move" else "dropped")
            self.late[name] += len(rs)
        return out, met

    def cycle(self) -> dict[str, Update]:
        """Apply what is staged. Returns the change of each output that moved."""
        with self.busy:
            with self.inbox:
                staged, self.staged = [x for x in self.staged if (x[1] if x[2] is None else x[2]).num_rows], []
                moves, self.moves, newest, self.newest = self.moves, {}, self.newest, {}
            return self._apply(staged, moves, newest)

    def _apply(self, staged, moves, newest):
        self.moved = set()
        staged, met = self._judge(staged, moves, newest)
        self.past.update(n for n, _, _ in staged)
        out = {} if not staged and not (self.clocks and self.moved) else {n: Update(n, a, r) for n, (a, r) in self._cycle(staged).items() if a or r}
        self._deliver(out)
        for n, rs in met.items():
            for fn in self.late_listeners:
                try:
                    fn(n, rs, self)
                except Exception as e:
                    self._heard_badly(n, e)
        for n, fn in self.listeners:
            if n in out:
                try:
                    fn(out[n], self)
                except Exception as e:
                    self._heard_badly(n, e)
        return out

    def _heard_badly(self, name, e):
        """A listener can't stop the app, but it mustn't fail in silence either."""
        self.listener_errors.append(e)
        if len(self.listener_errors) <= 10:
            logging.getLogger("relq").error("a listener of %s failed (kept in listener_errors)", name, exc_info=e)

    def read(self, output: str) -> pa.Table:
        if output in self.passing:
            raise RuntimeError(f"{output!r} isn't kept: its rows only go to sinks and listeners (keep=False)")
        if output in self.failed:
            raise RuntimeError(f"{output} failed") from self.failed[output]
        with self.busy:
            return self._read(output)

    def close(self):
        """Stop `run`, and stop following tables."""
        self.stop()
        feeds, self.feeds = self.feeds, []
        for f in feeds:
            f.close()


class PythonRuntime(Runtime):
    """Runs in the caller's thread over any table engine.

    `pandas` is evaluated node by node, so outputs share common steps and only steps whose inputs
    changed run again. `polars` and `live` are closed: each output is one unit inside the engine.
    `live` reports changes; for the others, results are compared.
    """

    def __init__(self, app, engine, keep=True):
        self.engine, self.clocks, self.notes = engine, engine == "live", {}
        self.log: dict[str, list[pa.Table]] = {}
        self.keyed: dict[str, dict] = {}
        self.units: dict[str, object] = {}
        self.value: dict[ir.Node, object] = {}
        self.seen: dict[str, Counter] = {}
        super().__init__(app, keep)

    def _plan(self, rel):
        from .final import annotate
        plan, notes = annotate(rel.node)
        self.notes[plan] = notes, self.keep or not isinstance(rel.node, ir.Final)
        return plan

    def _table(self, name) -> pa.Table:
        s = self.sources[name]
        if s.key is not None:
            return pa.Table.from_pylist(list(self.keyed[name].values()), schema=pa_schema(s.schema))
        self.log[name] = [pa.concat_tables(self.log[name]).combine_chunks()]
        return self.log[name][0]

    def _add(self, name, plan):
        for s in plan.sources:
            if s.key is None:
                self.log.setdefault(s.name, [pa_schema(s.schema).empty_table()])
            else:
                self.keyed.setdefault(s.name, {})
        if self.engine == "pandas":
            self._nodes(plan, set())
        else:
            from importlib import import_module

            from .session import BACKENDS
            make = import_module(f".backends.{BACKENDS[self.engine]}", __package__).Session
            if self.clocks:
                u = self.units[name] = make(plan, *self.notes.pop(plan))
                u.move(**{s.name: self.clock[s.name] for s in plan.sources if s.time})
            else:
                u = self.units[name] = make(plan)
            u.tick({s.name: self._table(s.name) for s in plan.sources})
            if self.clocks:
                return
        self.seen[name] = rows(self._now(name, plan))

    def _nodes(self, plan, dirty: set):
        """Bring this plan's nodes up to date. `dirty` holds the nodes that changed this cycle."""
        from .backends.pandas_ import lower
        for n in plan.nodes:
            if n in self.value and not dirty.intersection(n.inputs):
                continue
            ins = [self.value[i] for i in n.inputs]
            bad = next((v for v in ins if isinstance(v, Exception)), None)
            try:
                self.value[n] = bad or lower(n, ins, {n.name: self._table(n.name)} if isinstance(n, ir.Source) else {})
            except Exception as e:
                self.value[n] = e
            dirty.add(n)

    def _now(self, name, plan) -> pa.Table:
        if self.engine != "pandas":
            return self.units[name].snapshot()
        v = self.value[plan.root]
        if isinstance(v, Exception):
            raise v
        return pa.Table.from_pandas(v, schema=pa_schema(plan.root.schema), preserve_index=False)

    def _cycle(self, staged):
        ups, dels, touched = {}, {}, {}
        for name, up, gone in staged:
            key = self.sources[name].key
            if key is None:
                if self.keep or not self.clocks:
                    self.log[name].append(up)
                ups.setdefault(name, []).append(up)
                continue
            store = self.keyed[name]
            for r in (gone if up is None else up).to_pylist():
                k = tuple(r[c] for c in key)
                touched.setdefault(name, {})[k] = None
                if up is None:
                    store.pop(k, None)
                else:
                    store[k] = r
        change = {n: pa.concat_tables(t) for n, t in ups.items()}
        for name, ks in touched.items():  # only where each key ended up matters
            s = self.sources[name]
            change[name] = pa.Table.from_pylist([self.keyed[name][k] for k in ks if k in self.keyed[name]], schema=pa_schema(s.schema))
            dels[name] = pa.Table.from_pylist([dict(zip(s.key, k)) for k in ks if k not in self.keyed[name]], schema=pa_schema([(c, s.types[c]) for c in s.key]))
        dirty = {self.sources[n] for n in change}
        for n in dirty:
            if n in self.value:
                from .backends.pandas_ import lower
                self.value[n] = lower(n, [], {n.name: self._table(n.name)})
        out = {}
        for name, plan in self.outputs.items():
            mine = {s.name for s in plan.sources}
            if name in self.failed or not mine & (change.keys() | (self.moved if self.clocks else set())):
                continue
            try:
                if self.engine == "pandas":
                    self._nodes(plan, dirty)
                else:
                    u = self.units[name]
                    if self.clocks:
                        u.move(**{n: self.clock[n] for n in self.moved & mine})
                    u.tick({n: t for n, t in change.items() if n in mine}, {n: t for n, t in dels.items() if n in mine})
                    if self.clocks:
                        d = u.delta()
                        gone = pc.less(d.column("__weight"), 0)
                        d = d.drop_columns(["__weight"])
                        out[name] = net(rows(d.filter(gone)), rows(d.filter(pc.invert(gone))), plan.root.names)
                        continue
                now = rows(self._now(name, plan))
            except Exception as e:
                self.failed[name] = e
                continue
            out[name] = net(self.seen[name], now, plan.root.names)
            self.seen[name] = now
        return out

    def _read(self, output):
        return self._now(output, self.outputs[output])
