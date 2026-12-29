"""The Rust engine for a few rows at a time, as the event manager needs it.

PythonRuntime moves tables: every change goes through Arrow, and every output has an engine of its own. That
suits thousands of rows per cycle. Here rows cross as tuples, and one engine holds all outputs, so steps
and sources that they share exist once. The meaning is that of PythonRuntime; tests compare the two.
"""
from __future__ import annotations

import logging
from collections import Counter

import pyarrow as pa

from . import ir
from .app import FIRST, PythonRuntime, Update
from .data import pa_schema


class RowRuntime(PythonRuntime):
    def __init__(self, app):
        import relq_live

        from .final import _only, _Walk
        super().__init__(app, "live", True)
        walk = _Walk("engine")
        self.names = list(self.outputs)
        roots = [_only(walk(self.rels[n].node).node, self.rels[n].node.names) for n in self.names]
        plan = ir.Plan.of(ir.Outputs((), tuple(roots)))
        body = ir.Plan(plan.nodes[:-1], plan.index)
        self.engine_ = relq_live.Live(body.json(walk.notes, clocks=[s.name for s in body.sources if s.time], forget=True, keep=True, outs=[plan.index[r] for r in roots]))
        self.columns = [r.names for r in roots]
        self.append = {n: [] for n, s in self.sources.items() if s.key is None}
        self.floats = {n: [i for i, (_, t) in enumerate(s.schema) if t == "f64"] for n, s in self.sources.items()}
        self.keys = {n: [s.names.index(k) for k in s.key or ()] for n, s in self.sources.items()}
        self.time_at = {n: s.names.index(s.time) for n, s in self.sources.items() if s.time}

    def _new(self, name, rel, to):
        plan = rel.plan()
        for s in plan.sources:
            if self.sources.setdefault(s.name, s) != s:
                raise ValueError(f"source {s.name!r} is declared twice with different definitions")
            self.lateness.setdefault(s.name, (s.late, s.too_late))
            if s.time:
                self.clock.setdefault(s.name, FIRST)
            if s.key is not None:
                self.keyed.setdefault(s.name, {})
        self.outputs[name] = plan

    def _tuples(self, name, rows, names):
        if hasattr(rows, "to_pylist"):
            out = list(zip(*(rows.column(c).to_pylist() for c in names)))
        else:
            out = [tuple([r[c] for c in names]) for r in rows]
        if len(names) == len(self.sources[name].schema):
            for i in self.floats[name]:
                if any(t[i] is not None and t[i] != t[i] for t in out):  # NaN is null, see ir.py
                    out = [t[:i] + (None,) + t[i + 1:] if t[i] != t[i] else t for t in out]
        return out

    def _stage(self, deletes, upserts, newest):
        queue = []
        for n, rows in (deletes or {}).items():
            s = self.sources[n]
            if s.key is None:
                raise ValueError(f"{n} is append-only")
            queue.append((n, None, self._tuples(n, rows, s.key)))
        for n, rows in (upserts or {}).items():
            t = self._tuples(n, rows, self.sources[n].names)
            if any(r[i] is None for i in self.keys[n] for r in t):
                raise ValueError(f"{n}: null in key {self.sources[n].key}")
            if n in self.time_at and any(r[self.time_at[n]] is None for r in t):
                raise ValueError(f"{n}: null in its time {self.sources[n].time}")
            queue.append((n, t, None))
        with self.inbox:
            self.staged += queue
            for n, t in newest.items():
                self.newest[n] = max(t, self.newest.get(n, FIRST))
        self._woken()

    def cycle(self) -> dict[str, Update]:
        with self.busy:
            with self.inbox:
                staged, self.staged, moves, self.moves, newest, self.newest = self.staged, [], self.moves, {}, self.newest, {}
            return self._step(staged, moves, newest)

    def _step(self, staged, moves, newest):
        top, met, ups, touched = {}, {}, {}, {}
        for n, up, gone in staged:
            if up and (i := self.time_at.get(n)) is not None:
                now, (late, how) = self.clock[n], self.lateness[n]
                if late is not None:
                    top[n] = max(top.get(n, FIRST), max(t[i] for t in up) - late)
                if any(t[i] < now for t in up):
                    met.setdefault(n, []).extend(t for t in up if t[i] < now)
                    up = [t if t[i] >= now else t[:i] + (now,) + t[i + 1:] for t in up] if how == "move" else [t for t in up if t[i] >= now]
            if n in self.append:
                if up:
                    self.append[n] += up
                    ups.setdefault(n, []).extend(up)
                continue
            store, ks = self.keyed[n], touched.setdefault(n, {})
            for k in gone or ():
                ks[k] = None
                store.pop(k, None)
            ix = self.keys[n]
            for t in up or ():
                k = tuple([t[i] for i in ix])
                ks[k] = None
                store[k] = t
        for n, t in newest.items():
            if self.lateness[n][0] is not None:
                top[n] = max(top.get(n, FIRST), t - self.lateness[n][0])
        clocks = []
        for n in top.keys() | moves.keys():
            if (t := max(top.get(n, FIRST), moves.get(n, FIRST))) > self.clock[n]:
                self.clock[n] = t
                clocks.append((n, t))
        for n, rs in met.items():
            if not self.late[n]:
                logging.getLogger("relq").warning("%s: rows before the clock arrived and were %s; counted in `late`", n, "moved" if self.lateness[n][1] == "move" else "dropped")
            self.late[n] += len(rs)
        changes = [(n, t, []) for n, t in ups.items()]
        for n, ks in touched.items():  # only where each key ended up matters
            store = self.keyed[n]
            changes.append((n, [store[k] for k in ks if k in store], [k for k in ks if k not in store]))
        out = {}
        if not changes and not clocks:
            return out
        for o, gone, new in self.engine_.tick_rows(changes, clocks):
            if gone and new:
                a, b = Counter(new), Counter(gone)
                new, gone = list((a - b).elements()), list((b - a).elements())
            if gone or new:
                c = self.columns[o]
                out[self.names[o]] = Update(self.names[o], [dict(zip(c, t)) for t in new], [dict(zip(c, t)) for t in gone])
        return {n: out[n] for n in self.names if n in out}

    def _table(self, name) -> pa.Table:
        rows, schema = list(self.keyed[name].values()) if name in self.keyed else self.append[name], pa_schema(self.sources[name].schema)
        return pa.table([pa.array(c, f.type) for c, f in zip(zip(*rows), schema)], schema=schema) if rows else schema.empty_table()

    def _read(self, output):
        o = self.names.index(output)
        t = pa.ipc.open_stream(self.engine_.snapshot(o)).read_all()
        return t.cast(pa_schema(self.outputs[output].root.schema))

    def held(self) -> dict:
        return dict(zip(("rows", "waiting", "index"), self.engine_.held()))
