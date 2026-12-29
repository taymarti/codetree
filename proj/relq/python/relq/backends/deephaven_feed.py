"""Follows Deephaven tables for an app.

Inside a worker, all tables share one listener, so the changes of one update cycle arrive as one. The
listener only copies the changed rows and returns: it never waits for the app.
From outside, each table is a subscription of its own, and changes to two tables may arrive apart.
"""
import pyarrow as pa
import pyarrow.compute as pc

from .. import ir
from ..data import pa_schema
from .deephaven_ import _plain


def pieces(s: ir.Source, added, modified, removed):
    """Changed rows as (deletes, upserts)."""
    if s.key is None:
        if modified is not None and modified.num_rows or removed is not None and removed.num_rows:
            raise TypeError(f"source {s.name!r} only adds rows, but the table has changed or removed some. Declare a key, or use a table that only grows")
        return None, added
    # A key may go and come back at once; the app applies deletes first.
    return None if removed is None else removed.select(list(s.key)), pa.concat_tables([t for t in (added, modified) if t is not None])


class Inside:
    def __init__(self, server, parts, put, lost):
        from deephaven import agg, update_graph
        from deephaven.arrow import to_arrow
        from deephaven.table_listener import listen, merged_listen
        self.put, self.names, self.lost, self.handle, self.over = put, [p[0] for p in parts], lost, None, False
        self.parts, self.tables, self.blink, first, live = parts, {}, set(), {}, []
        for name, table, s, conds, time in parts:
            t = table.read(s, conds)
            first[name] = t
            if t.is_blink:
                self.blink.add(name)
            self.tables[name] = t.view(encoded(s.schema))
            if time:
                top = table.read(ir.Source(((time, "i64"),), name), []).agg_by([agg.max_("C0")], by=[])
                first[name, "top"] = self.tables[name, "top"] = top
        live = [n for n, t in self.tables.items() if t.is_refreshing]
        self.sources = {name: s for name, _, s, _, _ in parts}

        def begin():
            now = {n: to_arrow(t) for n, t in first.items()}
            if len(live) == 1:
                self.handle = listen(self.tables[live[0]], lambda u, _: self._update({live[0]: u}), on_error=self._error)
            elif live:
                back = {self.tables[n]: n for n in live}
                self.handle = merged_listen([self.tables[n] for n in live], lambda us, _: self._update({back[t]: u for t, u in us.items()}), on_error=self._error)
            return now
        if live:  # contents and listener start from the same cycle
            with update_graph.auto_locking_ctx(self.tables[live[0]]):
                now = begin()
        else:
            now = begin()
        ups, newest = {}, {}
        for name, s in self.sources.items():
            want = pa_schema(s.schema)
            ups[name] = pa.table([_plain(c, f.type) for c, f in zip(now[name].columns, want)], schema=want)
            if (name, "top") in now and now[name, "top"].num_rows:
                newest[name] = _plain(now[name, "top"].column(0), pa.int64())[0].as_py()
        put({}, ups, newest)

    def _update(self, us):
        if self.over:
            return
        try:
            dels, ups, newest = {}, {}, {}
            for name, u in us.items():
                if u is None:
                    continue
                if isinstance(name, tuple):
                    if new := [v for cs in (u.added(), u.modified()) for c in cs.values() for v in c.tolist()]:
                        newest[name[0]] = max(new)
                    continue
                s = self.sources[name]
                grab = lambda cols: decoded(cols, s.schema)  # noqa: B023, E731
                gone, new = pieces(s, grab(u.added()), grab(u.modified()), None if name in self.blink else grab(u.removed()))
                if gone is not None and gone.num_rows:
                    dels[name] = gone
                if new is not None and new.num_rows:
                    ups[name] = new
            if dels or ups or newest:
                self.put(dels, ups, newest)
        except Exception as e:
            self._error(e)

    def _error(self, e):
        self.over = True
        self.lost(self.names, e)

    def close(self):
        self.over = True
        if self.handle:
            self.handle.stop()
        self.tables.clear()


def encoded(schema):
    """Deephaven hands listeners NumPy arrays, where a null boolean reads True and a null string "None"."""
    f = {"bool": "isNull({c}) ? NULL_LONG : ({c} ? 1L : 0L)", "str": "isNull({c}) ? `` : `=` + {c}"}
    return [f"C{i} = " + f.get(t, "{c}").format(c=f"C{i}") for i, (_, t) in enumerate(schema)]


def decoded(cols, schema) -> pa.Table:
    want = pa_schema(schema)
    if not cols:
        return want.empty_table()
    out = []
    for i, (_, t) in enumerate(schema):
        a = cols[f"C{i}"]
        if t == "str":
            x = pa.array(a, pa.string())
            out.append(pc.if_else(pc.equal(x, ""), pa.scalar(None, pa.string()), pc.utf8_slice_codeunits(x, 1)))
        elif t == "f64":
            out.append(pa.array(a, pa.float64(), mask=(a != a) | (a == -1.7976931348623157e308)))
        else:
            x = pa.array(a, pa.int64(), mask=a == -(2**63))
            out.append(pc.equal(x, 1) if t == "bool" else x)
    return pa.table(out, schema=want)


class Outside:
    def __init__(self, server, parts, put, lost):
        import threading

        from pydeephaven_ticking.table_listener import TableListener, TableListenerHandle
        self.handles, ready = [], []

        class Handle(TableListenerHandle):
            def _process_data(self):
                super()._process_data()
                if not self._cancelled:  # the client library ends quietly when the server goes away
                    self._listener.on_error(ConnectionError("the server ended the subscription"))

        class Follow(TableListener):
            def __init__(self, s, blink):
                self.s, self.blink, self.came = s, blink, threading.Event()

            def on_update(self, u):
                want = pa_schema(self.s.schema)
                grab = lambda cols: pa.table([c.cast(f.type) for c, f in zip(cols.values(), want)], schema=want) if cols else want.empty_table()  # noqa: E731
                gone, new = pieces(self.s, grab(u.added()), grab(u.modified()), None if self.blink else grab(u.removed()))
                dels, ups = {self.s.name: gone} if gone is not None and gone.num_rows else {}, {self.s.name: new} if new.num_rows else {}
                if dels or ups:
                    put(dels, ups)
                self.came.set()

            def on_error(self, e):
                self.failed = e
                self.came.set()
                lost([self.s.name], e)
        try:
            for _, table, s, conds, _ in parts:
                t = table.read(s, conds)
                if not t.is_refreshing:
                    now, want = t.to_arrow(), pa_schema(s.schema)
                    put({}, {s.name: pa.table([_plain(c, f.type) for c, f in zip(now.columns, want)], schema=want)})
                    continue
                blink = (t.schema.metadata or {}).get(b"deephaven:attribute.BlinkTable") == b"true"
                f = Follow(s, blink)
                h = Handle(t, f)
                h.start()
                self.handles.append(h)
                ready.append(f)
            for f in ready:
                if not f.came.wait(60):
                    raise TimeoutError(f"source {f.s.name!r}: no answer to the subscription")
                if e := getattr(f, "failed", None):
                    raise e
        except BaseException:
            self.close()
            raise

    def close(self):
        for h in self.handles:
            h.stop()
        self.handles = []
