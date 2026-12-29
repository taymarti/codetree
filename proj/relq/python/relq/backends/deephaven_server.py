"""A Deephaven server that runs whole parts of a query.

    server = DeephavenServer(Session("host", 10000))        # from outside, through pydeephaven
    server = DeephavenServer()                              # from inside a worker or PQ

    rq.run(q, quotes=server.table("quotes", {"sym": "Symbol", "ts": "Timestamp"}), ...)

`table` takes a table name (remote only), a table, or a function returning one, such as
`lambda: db.historical_table("Market", "Quotes").where("Date = `2026-12-24`")`. relq column names map to
the table's; timestamps become i64 nanoseconds. Steps whose inputs all live on one server run there, if
`allows` includes them; only their result crosses.
"""
from __future__ import annotations

import json

import pyarrow as pa

from .. import ir
from ..data import pa_schema
from ..fetch import Provider, Request
from ..ir import X
from ..optimize import conjuncts, optimize
from ..sinks import Sink
from .deephaven_ import RESERVED, Local, _plain, assign, filters, fresh, lower, numbered, own, simple

STEPS = ("filter", "select", "aggby", "join", "asof", "union")


class Remote:
    """Operations of the pydeephaven client."""

    compute, narrow = "update_view", True

    def __init__(self, session):
        from pydeephaven import agg
        self.session, self.agg = session, agg

    def merge(self, t):
        return self.session.merge_tables(t)

    def left_join(self, l, r, keys, pay, types, hit):
        # The client has no outer join: matched rows, plus unmatched ones with null columns.
        null = {"i64": "NULL_LONG", "f64": "NULL_DOUBLE", "str": "(String)null", "bool": "(Boolean)null"}
        rest = l.where_not_in(r, keys).update_view([f"{p} = {null[t]}" for p, t in zip(pay, types)] + [f"{hit} = NULL_INT"])
        return self.session.merge_tables([l.join(r, on=keys, joins=[*pay, hit]), rest])


class Worker(Local):
    compute, narrow = "update_view", True


class DeephavenServer:
    def __init__(self, session=None, allows=STEPS, name="deephaven"):
        self.session, self.allows, self.name = session, set(allows), name
        self.ops = Remote(session) if session else Worker()

    def __eq__(self, other):
        return isinstance(other, DeephavenServer) and self.session is other.session and self.allows == other.allows

    def __hash__(self):
        return hash((id(self.session), frozenset(self.allows)))

    def table(self, table, names: dict[str, str] | None = None) -> "ServerTable":
        return ServerTable(self, table, names or {})

    @property
    def together(self) -> bool:
        """Whether tables are followed as one, so that a change to several arrives in one piece."""
        return self.session is None

    def follow(self, parts, put, lost):
        """Send the contents of tables to `put(deletes, upserts, newest)`, and then their changes. `parts`
        has (name, table, source, conditions, time): with a time, its newest value goes along."""
        from . import deephaven_feed as f
        return (f.Inside if self.session is None else f.Outside)(self, parts, put, lost)

    def sink(self, name: str, names: dict[str, str] | None = None, times=(), scope: dict | None = None) -> "ServerSink":
        """A table called `name` on this server. `times` lists columns to publish as timestamps.
        Inside a worker, `scope` is where the script's tables live, normally `globals()`."""
        return ServerSink(self, name, names or {}, times, scope)

    def build(self, root: ir.Node, tables: dict[str, "ServerTable"], done: dict | None = None, ops=None):
        """The result as a table on the server. Its columns, and those of every table on the way, have the
        names of the query, except where Deephaven doesn't take them (see `own`)."""
        done, ops = {} if done is None else done, ops or self.ops

        def value(n):
            if n not in done:
                base, preds = n, []
                while isinstance(base, ir.Filter):
                    base, preds = base.input, conjuncts(base.pred) + preds
                if isinstance(base, ir.Source) and (not preds or base.key is None):
                    done[n] = tables[base.name].read(base, preds, own)  # filter the table before anything else
                else:
                    done[n] = lower(n, [value(i) for i in n.inputs], None, ops, own)
            return done[n]

        return value(root)

    def put(self, t: pa.Table):
        """Upload an Arrow table."""
        if self.session is None:
            from deephaven.arrow import to_table
            return to_table(t)
        if "upload" not in self.allows:
            raise ValueError("uploads aren't allowed there. Add \"upload\" to allows if they are")
        # pydeephaven hangs when it uploads an empty table, so there is always one row more
        extra, real = pa.table([pa.nulls(1, ty) for ty in t.schema.types], names=t.column_names), fresh("Real", t.column_names)
        t = pa.concat_tables([t, extra]).append_column(real, pa.array([True] * t.num_rows + [False])).combine_chunks()
        return self.session.import_table(t).where([real]).drop_columns([real])

    def run(self, root: ir.Node, tables: dict[str, "ServerTable"]) -> pa.Table:
        t = self.build(root, tables)
        if self.session is None:
            from deephaven.arrow import to_arrow
            t = to_arrow(t)
        else:
            t = t.to_arrow()
        want = pa_schema(root.schema)
        return pa.table([_plain(c, f.type) for c, f in zip(t.columns, want)], schema=want)


class ServerTable(Provider):
    max_keys = 1000

    def __init__(self, server, table, names):
        self.server, self.what, self.names = server, table, names

    def uses(self):
        return {"keys", "range"}

    def follow(self):
        """Marks tables as something an app can follow; see DeephavenServer.follow."""

    def fetch(self, request: Request):
        return Fragment(self.server, None, {request.source: self}).of(ir.Source(request.schema, request.source), request)

    def table(self):
        t = self.what() if callable(self.what) else self.what
        if isinstance(t, str):
            if self.server.session is None:
                raise TypeError(f"inside a worker, give the table itself, not its name {t!r}")
            t = self.server.session.open_table(t)
        return t

    def types(self, t) -> pa.Schema:
        if self.server.session is None:
            from deephaven.arrow import to_arrow
            return to_arrow(t.head(0)).schema
        return t.schema

    def formula(self, s: ir.Source, c: str, types=None) -> str:
        """Column `c` of the source, from the column of the table that holds it."""
        types, p, ty = types or self.types(self.table()), self.names.get(c, c), s.types[c]
        if p not in types.names:
            raise KeyError(f"no column [{p!r}]; have {types.names}")
        have = types.field(p).type
        while pa.types.is_dictionary(have) or pa.types.is_run_end_encoded(have):  # may be nested
            have = have.value_type
        if ty == "i64" and pa.types.is_timestamp(have):
            return f"epochNanos({p})"
        if ty == "i64" and pa.types.is_integer(have):
            return p if have == pa.int64() else f"(long){p}"
        if ty == "f64" and pa.types.is_floating(have):
            return f"replaceIfNullNaN({p if have == pa.float64() else f'(double){p}'}, NULL_DOUBLE)"
        if not (ty == "str" and (pa.types.is_string(have) or pa.types.is_large_string(have)) or ty == "bool" and pa.types.is_boolean(have)):
            raise TypeError(f"{s.name}.{c} is declared {ty} but the table has {have}")
        return p

    def read(self, s: ir.Source, preds: list[X], naming=numbered):
        """The table with relq's columns and types. Conditions that allow it are applied to the table as
        stored, where partitions and indexes can help."""
        t = self.table()
        types, read, direct, names = self.types(t), [], {}, naming(s.schema)
        for o, (c, _) in zip(names, s.schema):
            p = self.formula(s, c, types)
            if p == self.names.get(c, c):
                direct[c] = p
            read.append((o, p, {self.names.get(c, c)}))
        first = [x for x in preds if simple(x)[0] in direct]
        if first:
            t = t.where([f for x in first for f in filters(x, direct)])
        t = assign(t, "view", read)
        pos = dict(zip(s.names, names))
        if s.key is not None:
            keys = [pos[k] for k in s.key]
            t = t.last_by(keys) if len(keys) < len(pos) else t.select_distinct(keys)
        rest = [f for x in preds if x not in first for f in filters(x, pos)]
        return t.where(rest) if rest else t


class ServerSink(Sink):
    """Publishes a result as a table on a Deephaven server.

    If the query runs entirely on that server, no rows leave it, and the table keeps following its
    sources if they tick. Otherwise the result is uploaded, which the server must allow ("upload").
    """

    live = False

    def __init__(self, server, name, names, times, scope):
        self.server, self.name, self.names, self.times, self.scope = server, name, names, times, scope

    def check(self, schema, key):
        if not self.name.isidentifier():
            raise ValueError(f"{self.name!r} is not a usable table name")
        shown = [self.names.get(c, c) for c, _ in schema]
        if bad := [c for c in shown if not c.isidentifier() or c in RESERVED]:
            raise ValueError(f"Deephaven doesn't take {bad} as column names. Rename them with names={{...}}")
        if bad := [c for c in self.times if dict(schema).get(c) != "i64"]:
            raise TypeError(f"times: {bad} must be i64 columns, in nanoseconds")
        if self.server.session is None and self.scope is None:
            raise ValueError("inside a worker, say where the table should go: sink(name, scope=globals())")

    def need_upload(self):
        if self.server.session is not None and "upload" not in self.server.allows:
            raise ValueError(f"{self}: the result isn't computed on that server, and uploads aren't allowed there. Add \"upload\" to allows if they are")

    def publish(self, part: "Fragment"):
        self._put(self.server.build(part.root, part.tables), part.root.schema, own(part.root.schema))

    def write(self, t):
        schema = [(c, {"int64": "i64"}.get(str(ty), "")) for c, ty in zip(t.column_names, t.schema.types)]
        up = self.server.put(t.rename_columns(numbered(schema)))
        self._put(up, schema, numbered(schema))

    def _put(self, t, schema, at):
        t = assign(t, "view", [(self.names.get(c, c), f"epochNanosToInstant({p})" if c in self.times else p, {p}) for (c, _), p in zip(schema, at)])
        if self.server.session is None:
            self.scope[self.name] = t
        else:
            self.server.session.bind_table(self.name, t)

    def __str__(self):
        return f"{self.server.name}.{self.name}"


class Fragment(Provider):
    """A part of the plan that runs on a server, seen by the rest of the plan as a source."""

    max_keys = 1000

    def __init__(self, server, root, tables):
        self.server, self.root, self.tables = server, root, tables

    def uses(self):
        return {"keys", "range"} if "filter" in self.server.allows else set()

    def fetch(self, request):
        return self.of(self.root, request)

    def of(self, root, r: Request) -> pa.Table:
        ty = dict(root.schema)
        col = lambda c: X("col", ty[c], val=c)  # noqa: E731
        preds = []
        if "filter" in self.server.allows:
            preds += [X("in", "bool", (col(c),), json.dumps(v)) for c, v in r.keys.items() if ty[c] in ("i64", "str")]
            for c, (lo, hi) in r.range.items():
                preds += [X(op, "bool", (col(c), X("lit", "i64", val=str(v)))) for op, v in (("ge", lo), ("le", hi)) if v is not None]
            preds += r.filters
        if preds:
            p = preds[0]
            for q in preds[1:]:
                p = X("and", "bool", (p, q))
            root = optimize(ir.Filter(root.schema, root, p))
        self.ran = root
        return self.server.run(root, self.tables)


def cut(root: ir.Node, supply: dict) -> tuple[ir.Node, dict]:
    """Replace each largest part that one server can run by a source. Returns the rest and its supply."""
    plan = ir.Plan.of(root)
    where: dict[ir.Node, DeephavenServer | None] = {}
    for n in plan.nodes:
        if isinstance(n, ir.Source):
            where[n] = supply[n.name].server if isinstance(supply[n.name], ServerTable) else None
        else:
            s = {where[i] for i in n.inputs}
            server = s.pop() if len(s) == 1 else None
            where[n] = server if server and type(n).__name__.lower() in server.allows else None
    from ..optimize import rebuild
    new, out = {}, {}
    leaves = lambda n: {s.name: supply[s.name] for s in ir.Plan.of(n).sources}  # noqa: E731
    users = {n: [p for p in plan.nodes if n in p.inputs] for n in plan.nodes}
    for n in plan.nodes:
        if where[n] is not None:
            if n == root or any(where[p] != where[n] for p in users[n]):
                name = f"{where[n].name}[{', '.join(sorted(leaves(n)))}]" + "'" * sum(k.startswith(f"{where[n].name}[{', '.join(sorted(leaves(n)))}]") for k in out)
                new[n], out[name] = ir.Source(n.schema, name), Fragment(where[n], n, leaves(n))
        else:
            new[n] = rebuild(n, [new[i] for i in n.inputs])
            if isinstance(n, ir.Source):
                out[n.name] = supply[n.name]
    return new[root], out
