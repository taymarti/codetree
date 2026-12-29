"""Incremental execution on Deephaven, embedded through jpy.

Deephaven's own semantics differ from the IR in four places this lowering has to cover:
  * null is a sentinel value and comparisons order it, so they are guarded explicitly
  * joins match null keys to null keys, so null right keys are dropped first
  * booleans are boxed and have no Kleene logic; here they are ints 0 (false), 1 (null), 2 (true),
    which makes `and` a min, `or` a max and `not` 2 - x
  * comparisons order -0.0 before 0.0
"""
from __future__ import annotations

import json
import re

import pyarrow as pa
import pyarrow.compute as pc

from .. import ir
from ..data import pa_schema
from ..optimize import columns, conjuncts
from ..sinks import key_of
from ..session import Session as Base

_server = None


def start(port: int | None = None, heap: str = "2g"):
    """Start Deephaven inside this process, once. Call it first to choose the heap.

    Nothing listens on the network, unless you give a port. Then this machine, and only this machine,
    can connect to it, without logging in: for looking at tables in a browser while developing."""
    global _server
    if _server is None:
        from deephaven_server import Server
        from ..attach import JAR
        args = [] if port is None else ["-DAuthHandlers=io.deephaven.auth.AnonymousAuthenticationHandler"]
        _server = Server(host="127.0.0.1", port=port, extra_classpath=[str(JAR)], jvm_args=[f"-Xmx{heap}", *args])
        if port is not None:
            _server.start()
    return _server


NULL = {"i64": "NULL_LONG", "f64": "NULL_DOUBLE", "str": "(String)null", "bool": "1"}
CMP = {"lt": "<", "le": "<=", "gt": ">", "ge": ">=", "eq": "==", "ne": "!="}
ARITH = {"add": "+", "sub": "-", "mul": "*", "div": "/"}


def _java_str(s: str) -> str:
    """Backtick literal. ASCII specials go in as octal, because Java expands \\uXXXX before it lexes strings."""
    out = []
    for ch in s:
        if ch in '`\\"' or ord(ch) < 32 or ord(ch) == 127:
            out.append(f"\\{ord(ch):03o}")
        elif ord(ch) > 127:
            b = ch.encode("utf-16-be")
            out += [f"\\u{b[i]:02x}{b[i + 1]:02x}" for i in range(0, len(b), 2)]
        else:
            out.append(ch)
    return "`" + "".join(out) + "`"


def _plain(c: pa.ChunkedArray, ty: pa.DataType) -> pa.ChunkedArray:
    """Undo the run-end encoding Deephaven applies to constant columns."""
    if not pa.types.is_run_end_encoded(c.type):
        return c.cast(ty)
    return pa.chunked_array([pc.run_end_decode(pa.RunEndEncodedArray.from_arrays(x.run_ends, x.values.cast(ty)))
                             for x in c.chunks], ty)


def ev(x: ir.X, c: dict[str, str]) -> str:
    """Java expression for `x`. An f64 result may be NaN; `val` turns that into null at each boundary."""
    a = x.args
    if x.op == "col":
        n = c[x.val]
        return f"(isNull({n}) ? 1 : ({n} ? 2 : 0))" if x.ty == "bool" else n
    if x.op == "lit":
        if x.val is None:
            return NULL[x.ty]
        if x.ty == "f64":
            v = float(x.val)
            if v in (float("inf"), float("-inf")):
                return "POS_INFINITY_DOUBLE" if v > 0 else "NEG_INFINITY_DOUBLE"
            return f"({v!r}d)"
        return {"i64": f"({x.val}L)", "bool": "2" if x.val == "true" else "0"}.get(x.ty) or _java_str(x.val)
    if x.op == "f64":
        return f"((double)({ev(a[0], c)}))"
    if x.op in ARITH:
        return f"({ev(a[0], c)} {ARITH[x.op]} {ev(a[1], c)})"
    if x.op == "bucket":  # Java's % keeps the sign of its left side
        v, w = ev(a[0], c), f"{a[1].val}L"
        return f"(isNull({v}) ? NULL_LONG : {v} - (({v} % {w} + {w}) % {w}))"
    if x.op in CMP:
        l, r = val(a[0], c), val(a[1], c)
        if a[0].ty == "bool":
            return f"(({l} == 1 || {r} == 1) ? 1 : ({l} {CMP[x.op]} {r} ? 2 : 0))"
        if a[0].ty == "f64":  # Deephaven orders -0.0 before 0.0; adding 0.0 merges them
            l, r = f"({l} + 0.0d)", f"({r} + 0.0d)"
        return f"((isNull({l}) || isNull({r})) ? 1 : ({l} {CMP[x.op]} {r} ? 2 : 0))"
    if x.op == "is_null":
        v = val(a[0], c)
        return f"({v} == 1 ? 2 : 0)" if a[0].ty == "bool" else f"(isNull({v}) ? 2 : 0)"
    if x.op in ("and", "or"):
        return f"{'min' if x.op == 'and' else 'max'}({ev(a[0], c)}, {ev(a[1], c)})"
    if x.op == "not":
        return f"(2 - {ev(a[0], c)})"
    if x.op == "in":
        v = val(a[0], c)
        hit = " || ".join(f"{v} == {_java_str(k) if a[0].ty == 'str' else f'{k}L'}" for k in json.loads(x.val)) or "false"
        return f"(isNull({v}) ? 1 : (({hit}) ? 2 : 0))"
    if x.op == "if":
        return f"({ev(a[0], c)} == 2 ? {ev(a[1], c)} : {ev(a[2], c)})"
    raise ValueError(x.op)


def val(x: ir.X, c) -> str:
    e = ev(x, c)
    return f"replaceIfNullNaN({e}, NULL_DOUBLE)" if x.ty == "f64" and x.op not in ("col", "lit") else e


def column(x: ir.X, c) -> str:
    v = val(x, c)
    if x.ty != "bool":
        return v
    return c[x.val] if x.op == "col" else f"(({v}) == 1 ? (Boolean)null : (Boolean)(({v}) == 2))"


def filters(p: ir.X, c: dict[str, str]) -> list[str]:
    """Conditions for `where`. Simple ones use Deephaven's own match and range filters, which can skip data."""
    out = []
    for x in conjuncts(p):
        col, op, v = simple(x)
        if col is None or col not in c:
            out.append(f"{ev(x, c)} == 2")
        elif op == "in":
            out.append(f"{c[col]} in {', '.join(v)}")
        else:
            out.append(f"{c[col]} {'=' if op == 'eq' else CMP[op]} {v}")
            if op in ("lt", "le"):  # null sorts first
                out.append(f"!isNull({c[col]})")
    return out


def plain_text(s: str) -> bool:
    """Match filters take text as it stands, without the escapes that formulas understand."""
    return s.isprintable() and not set(s) & set("`\\\"")


def simple(x: ir.X):
    """(column, op, value) if `x` compares a column with constants in a way that means the same here."""
    if x.op == "in" and x.args[0].op == "col":
        vs = json.loads(x.val)
        if not vs or x.args[0].ty == "str" and not all(map(plain_text, vs)):
            return None, None, None
        return x.args[0].val, "in", [f"`{v}`" if x.args[0].ty == "str" else str(v) for v in vs]
    if x.op in ("eq", "lt", "le", "gt", "ge") and {a.op for a in x.args} == {"col", "lit"}:
        (a, b), op = x.args, x.op
        if a.op == "lit":
            a, b, op = b, a, {"eq": "eq", "lt": "gt", "le": "ge", "gt": "lt", "ge": "le"}[op]
        if b.val is not None and (a.ty == "i64" or a.ty == "str" and op == "eq" and plain_text(b.val)):
            return a.val, op, f"`{b.val}`" if a.ty == "str" else b.val
    return None, None, None


class Local:
    """Operations of the in-process library."""

    compute = "update"  # keep computed columns, since a live table is read again and again
    narrow = False

    def __init__(self):
        from deephaven import agg, merge
        self.agg, self.merge = agg, merge

    def left_join(self, l, r, keys, pay, types, hit):
        from deephaven.experimental.outer_joins import left_outer_join
        return left_outer_join(l, r, on=keys, joins=[*pay, hit])


# Words that a column of a Deephaven table can't be called: Java's own, and those that formulas give a meaning.
RESERVED = set("""i ii k in not icase abstract assert boolean break byte case catch char class const continue default do double else
    enum extends false final finally float for goto if implements import instanceof int interface long native new null
    package private protected public return short static strictfp super switch synchronized this throw throws transient
    true try void volatile while Boolean Byte Character Double Float Integer Long Math Object Short String""".split())


def numbered(schema) -> list[str]:
    """Columns named by position, so that any name is legal in the DSL."""
    return [f"C{i}" for i in range(len(schema))]


def own(schema) -> list[str]:
    """Columns under their own names, for tables that people will look at. Only names Deephaven doesn't take change."""
    out = []
    for c, _ in schema:
        n = c
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", c) or c in RESERVED or c.startswith("NULL_") or c.endswith("_INFINITY_DOUBLE"):
            n = "c_" + re.sub(r"[^A-Za-z0-9_]", "_", c)
        while n in out or n != c and any(n == d for d, _ in schema):
            n += "_"
        out.append(n)
    return out


def fresh(name: str, taken) -> str:
    while name in taken:
        name += "_"
    return name


def assign(t, compute: str, cols: list[tuple[str, str, set]]):
    """A table with exactly these columns: (name, formula, columns it reads). Deephaven runs formulas one
    after the other, so where one would read a column that another has just replaced, new names come first."""
    out = [c for c, _, _ in cols]
    todo = [(c, f) for c, f, _ in cols if f != c]
    if any(c in used and c != d for c, _ in todo for d, _, used in cols):
        names = {c: fresh(f"New_{c}", set(out).union(*(u for _, _, u in cols))) for c, _ in todo}
        return getattr(t, compute)([f"{names[c]} = {f}" for c, f in todo]).view([f"{c} = {names[c]}" if c in names else c for c in out])
    if compute == "view":
        return t.view([c if f == c else f"{c} = {f}" for c, f, _ in cols])
    return (getattr(t, compute)([f"{c} = {f}" for c, f in todo]) if todo else t).view(out)


def lower(n: ir.Node, t: list, source, ops, naming=numbered):
    """One plan step as Deephaven operations. `ops` hides the few differences between the
    in-process library and the remote client, whose tables otherwise work alike."""
    agg = ops.agg
    pos = [dict(zip(i.names, naming(i.schema))) for i in n.inputs]
    out = naming(n.schema)

    def drop_null(tab, cols):
        return tab.where([f"!isNull({c})" for c in cols]) if cols else tab

    match n:
        case ir.Source():
            return source(n)
        case ir.Filter():
            return t[0].where(filters(n.pred, pos[0]))
        case ir.Select():
            return assign(t[0], ops.compute, [(o, column(x, pos[0]), {pos[0][c] for c in columns(x)}) for o, (_, x) in zip(out, n.cols)])
        case ir.AggBy():
            k, f = [pos[0][c] for c in n.keys], {"sum": agg.sum_, "min": agg.min_, "max": agg.max_}
            made = [fresh(o, k) for o in out[len(k):]]  # a result may be named like a key, if keys are numbered
            rows = fresh("Rows", {*k, *made})
            aggs = [agg.count_(m) if a.f == "n" else f[a.f](f"{m} = {pos[0][a.col]}") for m, a in zip(made, n.aggs)] or [agg.count_(rows)]
            if k:
                r = t[0].agg_by(aggs, by=k)
            else:  # without keys Deephaven keeps one row for an empty input
                r = t[0].agg_by([*aggs, agg.count_(rows)] if n.aggs else aggs, by=[]).where(f"{rows} > 0")
            cols = [(o, c, {c}) for o, c in zip(out, k)]
            cols += [(o, f"replaceIfNullNaN({m}, NULL_DOUBLE)" if n.types[a.out] == "f64" else m, {m}) for o, m, a in zip(out[len(k):], made, n.aggs)]
            return assign(r, "view", cols)
        case ir.Union():
            return ops.merge(t)
        case ir.Join() | ir.Asof():
            on = n.on if isinstance(n, ir.Join) else n.by
            left, right = list(pos[0].values()), {}
            for c in n.right.names:  # the right side's columns, told apart from everything else
                right[c] = fresh(f"R_{pos[1][c]}", {*left, *out, *pos[1].values(), *right.values()})
            hit = fresh("RX", {*left, *out, *right.values()})
            keys = [f"{pos[0][a]} = {right[b]}" for a, b in on]
            r = t[1].view([f"{right[c]} = {pos[1][c]}" for c in n.right.names] + [f"{hit} = 1"])
            r = drop_null(r, [right[b] for _, b in on])
            single = isinstance(n, ir.Join) and (k := key_of(n.right)) is not None and set(k) <= {b for _, b in on}
            if ops.narrow and keys and not single:  # only right rows whose key occurs on the left can matter
                r = r.where_in(t[0], [f"{y} = {x}" for x, y in (k.split(" = ") for k in keys)])
            pay = [right[c] for c in n.names[len(left):]]
            if isinstance(n, ir.Asof):
                a, b = pos[0][n.on[0]], right[n.on[1]]
                j = t[0].aj(drop_null(r, [b]), on=[*keys, f"{a} >= {b}"], joins=pay + [hit])
            elif single:  # at most one match. The general join reserves room for many, which takes far more memory
                j = t[0].natural_join(r, on=keys, joins=pay + [hit])
                j = j if n.how == "left" else j.where(f"{hit} == 1")
            elif n.how == "left":
                j = ops.left_join(t[0], r, keys, pay, [n.types[c] for c in n.names[len(left):]], hit)
            else:
                j = t[0].join(r, on=keys, joins=pay + [hit])
            return assign(j, "view", [(o, c, {c}) for o, c in zip(out, left + pay)])


class Session(Base):
    incremental = True

    def __init__(self, plan):
        super().__init__(plan)
        start()
        from deephaven import input_table
        from deephaven import dtypes as dt
        from deephaven.liveness_scope import LivenessScope
        ty = {"i64": dt.int64, "f64": dt.double, "bool": dt.bool_, "str": dt.string}
        self.scope = LivenessScope()
        with self.scope.open():
            # Columns are positional (C0, C1, ...) inside Deephaven, so any name is legal in the DSL.
            self.inputs = {
                n: input_table({f"C{i}": ty[t] for i, (_, t) in enumerate(s.schema)},
                               key_cols=[f"C{s.names.index(k)}" for k in s.key] if s.key else None)
                for n, s in self.sources.items()}
            self.tables, ops = [], Local()
            for n in plan.nodes:
                self.tables.append(lower(n, [self.tables[plan.index[i]] for i in n.inputs], lambda s: self.inputs[s.name], ops))

    def _tick(self, ups, dels):
        from deephaven.arrow import to_table
        for n, t in dels.items():
            if t.num_rows:
                s = self.sources[n]
                self.inputs[n].delete(to_table(t.rename_columns([f"C{s.names.index(k)}" for k in s.key])))
        for n, t in ups.items():
            if t.num_rows:
                self.inputs[n].add(to_table(t.rename_columns([f"C{i}" for i in range(t.num_columns)])))

    @property
    def table(self):
        """The live Deephaven table, with positional column names C0, C1, ..."""
        return self.tables[-1]

    def snapshot(self):
        from deephaven.arrow import to_arrow
        from deephaven.execution_context import get_exec_ctx
        from deephaven.update_graph import shared_lock
        with shared_lock(get_exec_ctx().update_graph):
            t = to_arrow(self.tables[-1])
        want = pa_schema(self.plan.root.schema)
        return pa.table([_plain(c, f.type) for c, f in zip(t.columns, want)], schema=want)

    def close(self):
        self.tables, self.inputs = [], {}
        self.scope.release()
