"""Runs an App on Deephaven, on an event-driven update graph of its own, so `cycle` is the clock.

User code never runs inside Deephaven's cycle. One internal listener per output notes what changed;
listeners are called after the cycle returns.
"""
from collections import Counter

import pyarrow as pa

from .. import ir
from ..app import Runtime
from ..data import pa_schema
from .deephaven_ import Local, _plain, lower, start

_n = 0


class DeephavenRuntime(Runtime):
    def __init__(self, app, keep=True):
        global _n
        start()
        import jpy
        from deephaven.execution_context import ExecutionContext, get_exec_ctx
        from deephaven.liveness_scope import LivenessScope
        _n += 1
        self.name, kind = f"relq{_n}", jpy.get_type("io.deephaven.engine.updategraph.impl.EventDrivenUpdateGraph")
        self.graph = kind.newBuilder(self.name).build()
        base = get_exec_ctx()
        self.ctx = lambda: ExecutionContext(j_exec_ctx=base.j_exec_ctx.withUpdateGraph(self.graph))
        self.scope = LivenessScope()
        self.publishers, self.tables, self.handles, self.changes = {}, {}, {}, {}
        super().__init__(app, keep)

    def _source(self, s: ir.Source):
        from deephaven import dtypes as dt
        from deephaven.stream import blink_to_append_only
        from deephaven.stream.table_publisher import table_publisher
        ty = {"i64": dt.int64, "f64": dt.double, "bool": dt.bool_, "str": dt.string}
        cols = {f"C{i}": ty[t] for i, (_, t) in enumerate(s.schema)}
        blink, self.publishers[s.name] = table_publisher(s.name, cols if s.key is None else cols | {"Gone": dt.bool_})
        if s.key is None:
            return blink_to_append_only(blink)
        return blink.last_by([f"C{s.names.index(k)}" for k in s.key]).where("!Gone").view(list(cols))

    def _add(self, name, plan):
        from deephaven.table_listener import listen
        ops, made = Local(), _Sources(self)
        with self.ctx(), self.scope.open():
            for n in plan.nodes:
                if n not in self.tables:
                    self.tables[n] = lower(n, [self.tables[i] for i in n.inputs], lambda s: made[s.name], ops)
            self.handles[name] = listen(self.tables[plan.root].view(_encoded(plan.root.schema)), lambda u, _: self._note(name, plan, u),
                                        on_error=lambda e: self.failed.__setitem__(name, e))

    def _note(self, name, plan, u):
        def grab(cols):
            if not cols:
                return Counter()
            return Counter(zip(*(_decode(cols[f"C{i}"], t) for i, (_, t) in enumerate(plan.root.schema))))
        old, new = grab(u.removed()) + grab(u.modified_prev()), grab(u.added()) + grab(u.modified())
        self.changes[name] = (old, new)

    def _cycle(self, staged):
        from deephaven.arrow import to_table
        self.changes = {}
        with self.ctx():
            for name, up, gone in staged:
                s = self.sources[name]
                t = up
                if s.key is not None:
                    n = (gone if up is None else up).num_rows
                    if up is None:  # a deletion is a last row that says so
                        t = pa.table([gone.column(c) if c in s.key else pa.nulls(n, ty) for c, ty in zip(s.names, pa_schema(s.schema).types)], names=s.names)
                    t = t.append_column("Gone", pa.array([up is None] * n))
                self.publishers[name].add(to_table(t.rename_columns([f"C{i}" for i in range(len(s.schema))] + ["Gone"] * (s.key is not None))))
            self.graph.requestRefresh()
        names = {n: p.root.names for n, p in self.outputs.items()}
        out = {}
        for n, (old, new) in self.changes.items():
            d = lambda c: [dict(zip(names[n], r)) for r in c.elements()]  # noqa: B023, E731
            out[n] = d(new - old), d(old - new)
        return out

    def _read(self, output):
        from deephaven.arrow import to_arrow
        root = self.outputs[output].root
        with self.ctx():
            t = to_arrow(self.tables[root])
        want = pa_schema(root.schema)
        return pa.table([_plain(c, f.type) for c, f in zip(t.columns, want)], schema=want)

    def close(self):
        super().close()
        for h in self.handles.values():
            h.stop()
        self.tables.clear()
        self.publishers.clear()
        self.handles.clear()
        self.scope.release()
        self.graph.stop()  # Deephaven keeps every graph, and all it refers to, until told otherwise
        import jpy
        jpy.get_type("io.deephaven.engine.updategraph.impl.BaseUpdateGraph").removeInstance(self.name)


class _Sources(dict):
    """Creates a source table the first time a plan needs it."""

    def __init__(self, rt):
        self.rt = rt

    def __missing__(self, name):
        s = self.rt.sources[name]
        t = self[name] = self.rt._source(s)
        return t


def _encoded(schema):
    """Deephaven hands listeners NumPy arrays, where a null boolean reads True and a null string "None"."""
    f = {"bool": "isNull({c}) ? NULL_LONG : ({c} ? 1L : 0L)", "str": "isNull({c}) ? `` : `=` + {c}"}
    return [f"C{i} = " + f.get(t, "{c}").format(c=f"C{i}") for i, (_, t) in enumerate(schema)]


def _decode(a, ty):
    if ty == "i64":
        return [None if v == -(2**63) else v for v in a.tolist()]
    if ty == "f64":
        return [None if v != v or v == -1.7976931348623157e308 else v for v in a.tolist()]
    if ty == "bool":
        return [None if v < 0 else v == 1 for v in a.tolist()]
    return [v[1:] if v else None for v in map(str, a.tolist())]
