"""One interface for all backends: push changes into sources, read the output relation.

    s = open_session(rel, "live")
    s.tick({"trades": rows}, deletes={"quotes": keys})   # one atomic cycle
    s.snapshot()                                         # pyarrow.Table
"""
from __future__ import annotations

from importlib import import_module

import pyarrow as pa

from . import ir
from .data import pa_schema, to_arrow

BACKENDS = {"pandas": "pandas_", "polars": "polars_", "deephaven": "deephaven_", "live": "live"}


class Session:
    incremental = False

    def __init__(self, plan: ir.Plan):
        self.plan = plan
        self.sources = {s.name: s for s in plan.sources}

    def tick(self, upserts=None, deletes=None):
        ups, dels = {}, {}
        for name, d in (upserts or {}).items():
            s = self.sources[name]
            t = ups[name] = to_arrow(d, s.schema)
            if any(t.column(k).null_count for k in s.key or ()):
                raise ValueError(f"{name}: null in key {s.key}")
        for name, d in (deletes or {}).items():
            s = self.sources[name]
            if s.key is None:
                raise ValueError(f"{name} is append-only")
            dels[name] = to_arrow(d, [(k, s.types[k]) for k in s.key])
        self._tick(ups, dels)

    def _tick(self, ups: dict[str, pa.Table], dels: dict[str, pa.Table]):
        raise NotImplementedError

    def snapshot(self) -> pa.Table:
        raise NotImplementedError

    def close(self):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


class BatchSession(Session):
    """Accumulates source state and recomputes the whole plan per snapshot. Deletes precede upserts."""

    def __init__(self, plan):
        super().__init__(plan)
        self.appended = {n: [pa_schema(s.schema).empty_table()] for n, s in self.sources.items() if s.key is None}
        self.keyed = {n: {} for n, s in self.sources.items() if s.key is not None}

    def _tick(self, ups, dels):
        for n, t in dels.items():
            for r in t.to_pylist():
                self.keyed[n].pop(tuple(r.values()), None)
        for n, t in ups.items():
            if n in self.appended:
                self.appended[n].append(t)
            else:
                key = self.sources[n].key
                for r in t.to_pylist():
                    self.keyed[n][tuple(r[k] for k in key)] = r

    def tables(self) -> dict[str, pa.Table]:
        out = {}
        for n, s in self.sources.items():
            if n in self.appended:
                self.appended[n] = [pa.concat_tables(self.appended[n]).combine_chunks()]
                out[n] = self.appended[n][0]
            else:
                out[n] = pa.Table.from_pylist(list(self.keyed[n].values()), schema=pa_schema(s.schema))
        return out

    def snapshot(self):
        return self.execute(self.tables())

    def execute(self, tables: dict[str, pa.Table]) -> pa.Table:
        raise NotImplementedError


def open_session(rel, backend: str) -> Session:
    from .final import has_final
    if has_final(rel.node):
        raise TypeError("final() needs a clock: use run() or an App")
    return import_module(f".backends.{BACKENDS[backend]}", __package__).Session(rel.plan())


def run(query, engine: str = "pandas", log=None, to=None, until=None, **sources):
    """Evaluate once. `query` is a relation, or an App with several outputs, which then see the same data.

    Each source is given as data, a Provider, or a function returning either. Without `to`, the result is
    returned: a pyarrow.Table, or a dict of them for an App. `to` is a sink, or a dict of sinks by output
    name; outputs without one are returned. Nothing is written until everything has been computed.
    The data counts as complete, so `final()` lets every row through. If it isn't, `until` says up to
    which time it is: one value, or a dict by source.
    `log=print` shows what was asked of each source and what was written.
    """
    from .dsl import Rel
    from .fetch import fetch
    from .final import expand, has_final
    from .sinks import Delivery
    one = isinstance(query, Rel)
    outputs = {"result": query} if one else query.outputs
    to = {} if to is None else {"result": to} if one else dict(to)
    if extra := sorted(to.keys() - outputs.keys()):
        raise TypeError(f"no output {extra}; have {sorted(outputs)}")
    ways = {n: Delivery(n, outputs[n], sink, live=False) for n, sink in to.items()}
    names = list(outputs)
    times = {s.name for q in outputs.values() for s in q.plan().sources if s.time}
    until = dict.fromkeys(times, until) if isinstance(until, int) else until
    if until is not None and (extra := sorted(until.keys() - times)):
        raise TypeError(f"until: no source with a time called {extra}; have {sorted(times)}")
    for n, s in to.items():
        if hasattr(s, "server") and until is None and has_final(outputs[n].node):
            raise ValueError(f"output {n!r}: a published table follows its sources, so final() needs `until` to hold")
    rels, tables = fetch([Rel(expand(outputs[n].node, until)) for n in names], sources, engine, log, {names.index(n): s for n, s in to.items() if hasattr(s, "server")})
    done = {}
    for n, rel in zip(names, rels):
        if isinstance(rel, Rel):
            with open_session(rel, engine) as s:
                s.tick({x.name: tables[x.name] for x in rel.plan().sources})
                done[n] = s.snapshot()
        else:
            done[n] = rel  # stays on its server
    for n, way in ways.items():
        if isinstance(done[n], pa.Table):
            if way.sink.mode != "replace":
                way.push(list(zip(*(c.to_pylist() for c in done[n].columns))), ())
            note = way.write(lambda: done[n])  # noqa: B023
        else:
            note = f"{n} -> {way.sink}: stays on the server"
            way.sink.publish(done[n])
        if log:
            log(note)
    left = {n: t for n, t in done.items() if n not in ways}
    return left.get("result") if one else left
