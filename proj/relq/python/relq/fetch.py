"""Filling the leaves: work out what each source must supply, ask for no more, and check what arrives.

A request may always be answered with *more* rows than it asks for. The whole plan still runs on what
arrives, so a provider that ignores part of a request costs time, never correctness.
"""
from __future__ import annotations

import json
from collections import Counter
from dataclasses import dataclass, field

import pyarrow as pa
import pyarrow.compute as pc

from . import ir
from .data import pa_schema, to_arrow
from .ir import X
from .optimize import columns, optimize

FLIP = {"lt": "gt", "le": "ge", "gt": "lt", "ge": "le", "eq": "eq"}


@dataclass
class Request:
    """The rows a query can use. Rows outside `filters`, `keys` or `range` cannot affect its result."""
    source: str
    schema: ir.Schema
    filters: list[X] = field(default_factory=list)
    keys: dict[str, list] = field(default_factory=dict)      # column -> the only values that matter
    range: dict[str, tuple] = field(default_factory=dict)    # column -> (lowest, highest), None if open

    @property
    def columns(self) -> list[str]:
        return [c for c, _ in self.schema]

    def limit(self, column, values=None, lo=None, hi=None):
        if values is not None:
            old = self.keys.get(column)
            self.keys[column] = sorted(set(values) if old is None else set(values) & set(old))
        if lo is not None or hi is not None:
            a, b = self.range.get(column, (None, None))
            self.range[column] = (lo if a is None else a if lo is None else max(a, lo), hi if b is None else b if hi is None else min(b, hi))

    def __str__(self):
        from .explain import show
        out = [", ".join(self.columns)] + [show(f) for f in self.filters]
        out += [f"{c} in {v if len(v) <= 5 else f'<{len(v)} values>'}" for c, v in self.keys.items()]
        out += [f"{c} between {'any' if a is None else a} and {'any' if b is None else b}" for c, (a, b) in self.range.items()]
        return f"{self.source}: " + "; ".join(out)


class Provider:
    """Answers requests for one source. `uses` says which parts of a request it can act on, asked on every run."""

    def uses(self) -> set[str]:
        return set()  # any of "keys", "range"; columns and filters are always offered

    max_keys = 10_000

    def fetch(self, request: Request):
        raise NotImplementedError


class Function(Provider):
    """A service with fixed functions. `args` maps its parameters to parts of a request:

        Function(get_quotes, symbols=values("sym"), start=lowest("ts"), end=highest("ts"))

    A parameter the query cannot supply is an error, unless it was declared with a default.
    """

    def __init__(self, fn, **args):
        self.fn, self.args = fn, args

    def uses(self):
        return {{"values": "keys"}.get(a.part, "range") for a in self.args.values()}

    def fetch(self, request):
        return self.fn(**{name: a.read(request, name) for name, a in self.args.items()})


_NEEDED = object()


@dataclass
class Arg:
    part: str
    column: str
    default: object = _NEEDED

    def read(self, r: Request, name: str):
        if self.part == "values":
            v = r.keys.get(self.column)
        else:
            v = r.range.get(self.column, (None, None))[self.part == "highest"]
        if v is None:
            if self.default is _NEEDED:
                raise ValueError(f"{r.source}: the service needs {name!r}, but the query puts no limit on {self.column!r}")
            return self.default
        return v


def values(column, default=_NEEDED):
    return Arg("values", column, default)


def lowest(column, default=_NEEDED):
    return Arg("lowest", column, default)


def highest(column, default=_NEEDED):
    return Arg("highest", column, default)


class Sql(Provider):
    """A table behind any DB-API connection that takes `?` parameters. `names` maps columns that differ."""

    max_keys = 500

    def __init__(self, connection, table: str, names: dict[str, str] | None = None):
        self.connection, self.table, self.names = connection, table, names or {}
        self.last = None

    def uses(self):
        return {"keys", "range"}

    def fetch(self, r):
        where, params = [], []
        # Qualified, because SQLite reads an unknown "name" as a piece of text.
        col = lambda c: 't."' + self.names.get(c, c) + '"'  # noqa: E731
        for f in r.filters:
            if (s := _sql(f, col)) is not None:
                where.append(s[0])
                params += s[1]
        for c, v in r.keys.items():
            where.append(f"{col(c)} IN ({', '.join('?' * len(v))})")
            params += v
        for c, (lo, hi) in r.range.items():
            for op, v in ((">=", lo), ("<=", hi)):
                if v is not None:
                    where.append(f"{col(c)} {op} ?")
                    params.append(v)
        self.last = f"SELECT {', '.join(map(col, r.columns))} FROM {self.table} t" + (" WHERE " + " AND ".join(where) if where else "")
        rows = self.connection.execute(self.last, params).fetchall()
        cols = list(zip(*rows)) if rows else [()] * len(r.schema)
        return {c: [None if v is None else bool(v) for v in vs] if t == "bool" else list(vs) for (c, t), vs in zip(r.schema, cols)}


def _sql(x: X, col):
    """The condition in SQL, or None if it has a part that might not mean the same there."""
    ops = {"eq": "=", "ne": "<>", "lt": "<", "le": "<=", "gt": ">", "ge": ">=", "and": "AND", "or": "OR"}
    if x.op == "col":
        return col(x.val), []
    if x.op == "lit":
        if x.val is None:
            return None
        return "?", [{"i64": int, "f64": float, "bool": lambda v: v == "true", "str": str}[x.ty](x.val)]
    if x.op == "is_null" and x.args[0].op == "col":
        return f"({col(x.args[0].val)} IS NULL)", []
    if x.op == "in" and x.args[0].op == "col" and 0 < len(vs := json.loads(x.val)) <= 500:
        return f"({col(x.args[0].val)} IN ({', '.join('?' * len(vs))}))", vs
    if x.op in ops:
        if x.op not in ("and", "or") and any(a.op not in ("col", "lit") for a in x.args):
            return None
        a, b = (_sql(e, col) for e in x.args)
        return None if a is None or b is None else (f"({a[0]} {ops[x.op]} {b[0]})", a[1] + b[1])
    return None


def _origin(plan, uses, n: ir.Node, c: str):
    """The source column that `c` is a plain copy of, if this is the only path that reads that source."""
    while True:
        if uses[n] > 1:
            return None
        match n:
            case ir.Source():
                return n, c
            case ir.Filter():
                n = n.input
            case ir.Select():
                x = dict(n.cols)[c]
                if x.op != "col":
                    return None
                n, c = n.input, x.val
            case ir.AggBy() if c in n.keys:  # leaving out whole groups does not change the others
                n = n.input
            case _:
                return None


def asked(plan: ir.Plan, uses: Counter) -> dict[ir.Source, Request]:
    """What an optimized plan needs of each source, as far as the source can tell by itself."""
    asks = {s: Request(s.name, s.schema) for s in plan.sources}
    for s in plan.sources:  # conditions sitting directly on a source that nothing else reads
        n = s
        while uses[n] == 1 and isinstance(up := next(p for p in plan.nodes if n in p.inputs), ir.Filter):
            # With a key, the latest row counts, so dropping it for another reason would expose an older one.
            if s.key is None or columns(up.pred) <= set(s.key):
                asks[s].filters.append(up.pred)
                _bounds(asks[s], up.pred)
            n = up
    return asks


def requests(rels) -> dict[str, Request]:
    """What all of these together need of each source. Keys and times are always included."""
    from .final import expand
    plan = ir.Plan.of(optimize(ir.Outputs((), tuple(expand(r.node) for r in rels))))
    asks = {s.name: r for s, r in asked(plan, Counter(i for n in plan.nodes for i in n.inputs)).items()}
    for s in ir.Plan.of(ir.Outputs((), tuple(r.node for r in rels))).sources:
        if s.name in asks:  # not if the optimizer found that nothing depends on it
            have = set(asks[s.name].columns) | set(s.key or ()) | ({s.time} if s.time else set())
            asks[s.name].schema = tuple((c, t) for c, t in s.schema if c in have)
    return asks


def fetch(rels: list, sources: dict, engine: str = "pandas", log=None, stay: dict | None = None):
    """Returns the optimized relations and one checked Arrow table per source.

    `stay` maps positions in `rels` to sinks on a server. An output that is computed on that very server
    is not fetched: its place in the result holds the server's part instead of a relation.
    """
    from .dsl import Rel
    from .session import open_session
    root = ir.Outputs((), tuple(r.node for r in rels))
    declared = {s.name for s in ir.Plan.of(root).sources}
    if declared != sources.keys():
        missing, extra = sorted(declared - sources.keys()), sorted(sources.keys() - declared)
        raise TypeError("; ".join(filter(None, [f"no data for source {missing}" if missing else "", f"not a source of this query: {extra}" if extra else ""])))
    root = optimize(root)
    supply = {n: v() if callable(v) and not isinstance(v, Provider) else v for n, v in sources.items()}
    if any(hasattr(v, "server") for v in supply.values()):
        from .backends.deephaven_server import cut
        root, supply = cut(root, supply)
    out: list = [Rel(n) for n in root.inputs]
    for i, sink in (stay or {}).items():
        n = root.inputs[i]
        part = supply.get(n.name) if isinstance(n, ir.Source) else None
        if getattr(part, "server", None) == sink.server:
            out[i] = part
        else:
            sink.need_upload()
    plan = ir.Plan.of(root)
    uses = Counter(i for n in plan.nodes for i in n.inputs)
    asks = asked(plan, uses)
    driven: dict[ir.Source, list] = {}
    for n in plan.nodes:  # the left side of a join decides which right rows can matter
        if isinstance(n, (ir.Join, ir.Asof)):
            pairs = [(a, b, "keys") for a, b in (n.on if isinstance(n, ir.Join) else n.by)]
            for a, b, part in pairs + ([(*n.on, "range")] if isinstance(n, ir.Asof) else []):
                if (o := _origin(plan, uses, n.right, b)) and isinstance(supply[o[0].name], Provider) and part in supply[o[0].name].uses() and (o[0].key is None or o[1] in o[0].key):
                    driven.setdefault(o[0], []).append((n, a, o[1], part))
    tables: dict[str, pa.Table] = {}
    busy: set = set()

    def under(n):
        return [s for s in ir.Plan.of(n).sources]

    def get(s: ir.Source):
        if s.name in tables or s in busy:
            return
        busy.add(s)
        ask, given = asks[s], supply[s.name]
        for n, a, c, part in driven.get(s, []):
            for d in under(n.left):
                get(d)
            if any(d.name not in tables for d in under(n.left)):
                continue  # the two sides depend on each other
            with open_session(Rel(n.left), engine) as run:
                run.tick({d.name: tables[d.name] for d in under(n.left)})
                v = pc.unique(run.snapshot().column(a).combine_chunks()).drop_null()
            if part == "keys":
                if len(v) <= given.max_keys:
                    ask.limit(c, values=v.to_pylist())
            elif len(v):
                m = pc.min_max(v).as_py()
                ask.limit(c, hi=m["max"], lo=None if n.horizon is None else m["min"] - n.horizon)
            else:
                ask.limit(c, values=[])
        if any(not v for v in ask.keys.values()):  # nothing can match, and some services read [] as "all"
            t, note = pa_schema(s.schema).empty_table(), "not needed"
        else:
            try:
                t = checked(given.fetch(ask) if isinstance(given, Provider) else given, s)
            except (KeyError, pa.ArrowException) as e:
                raise ValueError(f"source {s.name!r}: {e}") from e
            note = f"{t.num_rows:,} rows"
        if log:
            log(f"{ask} -> {note}")
            if hasattr(given, "ran"):
                from .explain import explain
                log("   ran there:\n" + "\n".join("     " + x for x in explain(Rel(given.ran)).split("\n")))
        tables[s.name] = t

    for r in out:
        for s in r.plan().sources if isinstance(r, Rel) else ():
            get(s)
    return out, tables


def _bounds(ask: Request, p: X):
    from .optimize import conjuncts
    for x in conjuncts(p):
        if x.op == "in" and x.args[0].op == "col":
            ask.limit(x.args[0].val, values=json.loads(x.val))
        if x.op not in FLIP or {a.op for a in x.args} != {"col", "lit"}:
            continue
        (a, b), op = x.args, x.op
        if a.op == "lit":
            a, b, op = b, a, FLIP[op]
        if b.val is None or b.ty not in ("i64", "str"):
            continue
        v = int(b.val) if b.ty == "i64" else b.val
        if op == "eq":
            ask.limit(a.val, values=[v])
        if b.ty == "i64":
            ask.limit(a.val, lo=v if op in ("eq", "ge", "gt") else None, hi=v if op in ("eq", "le", "lt") else None)


def checked(data, s: ir.Source) -> pa.Table:
    """Arrow with exactly the declared columns. A column that is absent is an error, not a column of nulls."""
    if isinstance(data, list) and data:
        have = set().union(*data)
        if gone := [c for c in s.names if c not in have]:
            raise KeyError(f"no column {gone}; have {sorted(have)}")
    elif isinstance(data, dict) or hasattr(data, "columns"):
        have = list(data) if isinstance(data, dict) else getattr(data, "column_names", None) or list(data.columns)
        if gone := [c for c in s.names if c not in have]:
            raise KeyError(f"no column {gone}; have {sorted(map(str, have))}")
    return to_arrow(data, s.schema)
