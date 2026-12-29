"""Runs an App on Deephaven, with Deephaven in charge.

    rt = app.start(quotes=server.table(quotes), rfqs=server.table(rfqs))     # all on one server
    rt.tables["bars"]          # an ordinary live table, columns under their own names
    rt.read("bars")            # its rows now

relq builds the tables once and is not involved again: the server's update graph decides when to step and
what goes into a step. So there is nothing to stage or cycle, and no code of the app runs in a step. Apps
that need that (listeners, sinks other than tables on the server) are refused here, and run on
app.start("python", "live", ...), which follows the same tables.

Late rows. A source that declares how late its rows may be has a clock, and rows before it are dropped or
moved. Here that is worked out row by row from the order of the rows in the table, so it takes a table
that only grows at its end, and it reads every row of it. Other tables are refused, unless the deployment
accepts={"late"}: then late rows count, and can change a result that final() had already released.
"""
from __future__ import annotations

import threading

import pyarrow as pa

from .. import ir
from ..data import pa_schema
from ..fetch import Provider, Request, checked
from ..final import clock, expand, has_final
from ..optimize import optimize
from .deephaven_ import Local, _plain, fresh, own
from .deephaven_server import Remote, ServerSink, ServerTable


class Kept(Remote):
    compute = "update"  # keep computed columns, since a live table is read again and again


class DeephavenDriven:
    def __init__(self, app, server, sources: dict, to: dict, late: dict, accept: set):
        self.app, self.server, self.over = app, server, threading.Event()
        self.outputs = app.outputs
        declared = {s.name: s for q in app.outputs.values() for s in q.plan().sources}
        if missing := sorted(declared.keys() - sources.keys()):
            raise TypeError(f"no data for source {missing}. Deephaven drives this app, so every source is needed from the start")
        if extra := sorted(sources.keys() - declared.keys()):
            raise TypeError(f"not a source of this app: {extra}")
        self._possible(to)
        self.lateness = {n: late.get(n, (s.late, s.too_late)) for n, s in declared.items() if s.time}
        finals = {s.name for q in app.outputs.values() if has_final(q.node) for s in ir.Plan.of(expand(q.node, "clock")).sources}
        plan = optimize(ir.Outputs((), tuple(expand(q.node, "clock") for q in app.outputs.values())))
        steps = {type(n).__name__.lower() for n in ir.Plan.of(plan).nodes} - {"source", "outputs"}
        if not steps <= server.allows:
            raise ValueError(f"{server.name} doesn't allow {sorted(steps - server.allows)}, so it can't run this app by itself. Use app.start(\"python\", \"live\", ...)")
        given = {}
        self.scope = None
        if server.session is None:
            from deephaven.liveness_scope import LivenessScope
            self.scope = LivenessScope()
        with self.scope.open() if self.scope else _nothing():
            for n, s in declared.items():
                given[n], top = self._source(s, sources[n], f"{n}@clock" in finals, accept)
                if top is not None:
                    given[f"{n}@clock"] = top
            done: dict = {}
            ops = Kept(server.session) if server.session else Local()
            built = {n: server.build(root, given, done, ops) for n, root in zip(app.outputs, plan.inputs)}
            #: the live tables, by output
            self.tables = built
            for n, sink in to.items():
                schema = app.outputs[n].node.schema
                sink._put(built[n], schema, own(schema))

    def _possible(self, to):
        instead = "Deephaven steps this app by itself. For {}, let relq step it: app.start(\"python\", \"live\", ...)"
        if self.app.listeners or self.app.late_listeners:
            raise ValueError(instead.format("listeners"))
        for n, sink in to.items():
            if not isinstance(sink, ServerSink) or sink.server != self.server:
                raise ValueError(f"output {n!r}: " + instead.format(f"the sink {sink}"))
            sink.check(self.outputs[n].node.schema, None)

    def _source(self, s: ir.Source, what, needs_clock: bool, accept):
        """The source as a table on the server and, if a final() waits for it, its clock."""
        if not isinstance(what, ServerTable):  # read once
            what = checked(what.fetch(Request(s.name, s.schema)) if isinstance(what, Provider) else what, s)
            what = ServerTable(self.server, self.server.put(what.rename_columns(own(s.schema))), dict(zip(s.names, own(s.schema))))
        if what.server != self.server:
            raise ValueError(f"source {s.name!r} is on another server. Deephaven can only drive an app whose tables are all on one")
        t, names = what.table(), what.names
        inside = self.server.session is None
        grows = inside and (not t.is_refreshing or t.is_blink or bool(t.j_table.getAttribute("AppendOnly")))
        if inside and t.is_blink:  # it would show the rows of one step only
            from deephaven.stream import blink_to_append_only
            t = blink_to_append_only(t)
        late, how = self.lateness.get(s.name, (None, None))
        if not t.is_refreshing:  # nothing more will come, so nothing in it is late, and its clock is past every time
            top = None
            if needs_clock:
                top = checked([dict(zip(clock(s.name).names, (0, 2**63 - 1)))], clock(s.name))
                q = clock(s.name)
                top = ServerTable(self.server, self.server.put(top.rename_columns(own(q.schema))), dict(zip(q.names, own(q.schema))))
            return ServerTable(self.server, t, names), top
        if late is None:
            if needs_clock:
                raise ValueError(f"source {s.name!r} doesn't say how late its rows can be, so final() would never release a row here. Give it late=, or start(..., late={{{s.name!r}: ...}})")
            return ServerTable(self.server, t, names), None
        taken = {*names.values(), *(c.name if hasattr(c, "name") else c for c in (t.columns if inside else t.schema.names)), *s.names}
        at, newest = fresh("RelqTime", taken), fresh("RelqNewest", taken)
        timed = t.update_view([f"{at} = {ServerTable(self.server, t, names).formula(s, s.time)}"])
        top = None
        if needs_clock:
            q = clock(s.name)
            agg = Kept(self.server.session).agg if self.server.session else Local().agg
            top = timed.agg_by([agg.max_(f"{newest} = {at}")], by=[]).where(f"!isNull({newest})").view(["one = 0L", f"{own(q.schema)[1]} = {newest} - {late}L"])
            top = ServerTable(self.server, top, dict(zip(q.names, own(q.schema))))
        if "late" in accept:
            return ServerTable(self.server, t, names), top
        if not grows:
            raise ValueError(f"source {s.name!r} refuses rows more than {late} late. That takes a table that only grows at its end, and this one doesn't say it does. "
                             "Append-only tables do; or start(..., accept={\"late\"}) lets late rows count, even in results already final")
        from deephaven.updateby import cum_max
        seen = timed.update_by(cum_max(f"{newest} = {at}"))
        if how == "move":
            seen = seen.update_view([f"{at} = {at} < {newest} - {late}L ? {newest} - {late}L : {at}"])
            return ServerTable(self.server, seen, {**{c: c for c in s.names}, **names, s.time: at}), top
        return ServerTable(self.server, seen.where(f"{at} >= {newest} - {late}L"), names), top

    # --- what a running app offers

    def read(self, output: str) -> pa.Table:
        t = self.tables[output]
        if self.server.session is None:
            from deephaven.arrow import to_arrow
            t = to_arrow(t)
        else:
            t = t.to_arrow()
        want = pa_schema(self.outputs[output].node.schema)
        return pa.table([_plain(c, f.type) for c, f in zip(t.columns, want)], schema=want)

    @property
    def failed(self) -> dict[str, str]:
        """Outputs that Deephaven has given up on. Only known inside the worker."""
        if self.server.session is not None:
            return {}
        return {n: "Deephaven stopped updating this table; its log says why" for n, t in self.tables.items() if t.j_table.isFailed()}

    def _not_here(self, *_, **__):
        raise RuntimeError("Deephaven decides when this app steps, and takes its rows from the tables it was started with")

    stage = cycle = advance = add = wait = _not_here

    def run(self, every: float = 0.0):
        """Block until `stop`, so that a script which ends with run() works on any runtime."""
        self.over.wait()

    def stop(self):
        self.over.set()

    def close(self):
        """Let go of every table, including published ones."""
        self.stop()
        self.tables = {}
        if self.scope:
            self.scope.release()
            self.scope = None

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


class _nothing:
    def __enter__(self):
        pass

    def __exit__(self, *_):
        pass
