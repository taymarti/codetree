"""User-facing builder. Checks types while building and emits `ir` nodes."""
from __future__ import annotations

import json
from dataclasses import dataclass

from . import ir
from .ir import BOOL, F64, I64, STR, X


class Expr:
    """Untyped scalar expression, typed when it is attached to a relation."""
    __slots__ = ("op", "args", "val")
    __hash__ = object.__hash__

    def __init__(self, op, args=(), val=None):
        self.op, self.args, self.val = op, tuple(wrap(a) for a in args), val

    def _(op, flip=False):  # noqa: N805
        return (lambda s, o: Expr(op, (o, s))) if flip else (lambda s, o: Expr(op, (s, o)))

    __add__, __radd__ = _("add"), _("add", True)
    __sub__, __rsub__ = _("sub"), _("sub", True)
    __mul__, __rmul__ = _("mul"), _("mul", True)
    __truediv__, __rtruediv__ = _("div"), _("div", True)
    __lt__, __le__, __gt__, __ge__ = _("lt"), _("le"), _("gt"), _("ge")
    __eq__, __ne__ = _("eq"), _("ne")
    __and__, __rand__, __or__, __ror__ = _("and"), _("and", True), _("or"), _("or", True)
    del _

    def __invert__(self):
        return Expr("not", (self,))

    def __neg__(self):
        return Expr("sub", (0, self))

    def __bool__(self):
        raise TypeError("use &, | and ~ on expressions, not and/or/not")

    def is_null(self):
        return Expr("is_null", (self,))

    def is_in(self, values):
        """Whether the value, an integer or text, is one of these."""
        return Expr("in", (self, tuple(dict.fromkeys(values))))

    def fill_null(self, v):
        return if_else(self.is_null(), v, self)

    def to_f64(self):
        return Expr("f64", (self,))

    def bucket(self, width: int):
        """The start of the interval of this width that a value falls in, counted from 0."""
        if type(width) is not int or not 0 < width < 2**62:
            raise ValueError(f"bucket width must be a positive int, got {width!r}")
        return Expr("bucket", (self, width))

    def sum(self):
        return AggExpr("sum", self)

    def min(self):
        return AggExpr("min", self)

    def max(self):
        return AggExpr("max", self)

    def mean(self):
        return AggExpr("mean", self)

    def count(self):
        """Number of non-null values."""
        return AggExpr("count", self)


def wrap(v):
    return v if isinstance(v, Expr) else lit(v)


def lit(v):
    e = Expr("lit")
    e.val = v
    return e


def if_else(c, a, b):
    return Expr("if", (c, a, b))


class _Col:
    def __call__(self, name):
        return Expr("col", val=name)

    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)
        return Expr("col", val=name)


col = _Col()


@dataclass
class AggExpr:
    f: str
    arg: Expr | None = None


def count():
    """Number of rows in the group."""
    return AggExpr("n")


def _cast(x: X, ty: str) -> X:
    if x.ty == ty:
        return x
    if x.ty == "null":
        return X("lit", ty)
    if (x.ty, ty) == (I64, F64):
        return X("lit", F64, val=repr(float(x.val))) if x.op == "lit" else X("f64", F64, (x,))
    raise TypeError(f"expected {ty}, got {x.ty}")


def _unify(*xs: X) -> tuple[X, ...]:
    tys = {x.ty for x in xs} - {"null"}
    if tys == {I64, F64}:
        tys = {F64}
    if len(tys) != 1:
        raise TypeError(f"incompatible types {sorted(tys) or 'null'}")
    ty = tys.pop()
    return tuple(_cast(x, ty) for x in xs)


def typed(e: Expr, schema: dict[str, str]) -> X:
    """Elaborate an untyped expression against a schema, making every cast explicit."""
    if e.op == "col":
        if e.val not in schema:
            raise KeyError(f"no column {e.val!r}; have {list(schema)}")
        return X("col", schema[e.val], val=e.val)
    if e.op == "lit":
        v = e.val
        if v is None or v != v:
            return X("lit", "null")
        if isinstance(v, bool):
            return X("lit", BOOL, val=str(v).lower())
        if isinstance(v, int):
            if not -(2**63) < v < 2**63:
                raise OverflowError(v)
            return X("lit", I64, val=str(v))
        if isinstance(v, float):
            return X("lit", F64, val=repr(v))
        if isinstance(v, str):
            return X("lit", STR, val=v)
        raise TypeError(f"unsupported literal {v!r}")
    if e.op == "in":
        x, vs = typed(e.args[0], schema), e.args[1].val
        if x.ty not in (I64, STR) or any(type(v) is not (int if x.ty == I64 else str) for v in vs):
            raise TypeError(f"is_in needs integers or text on both sides, got {x.ty} and {sorted({type(v).__name__ for v in vs})}")
        return X("in", BOOL, (x,), json.dumps(vs))
    a = tuple(typed(x, schema) for x in e.args)
    match e.op:
        case "add" | "sub" | "mul" | "div":
            a = _unify(*a)
            if a[0].ty not in (I64, F64):
                raise TypeError(f"{e.op} needs numbers, got {a[0].ty}")
            if e.op == "div":
                a = tuple(_cast(x, F64) for x in a)
            return X(e.op, a[0].ty, a)
        case "bucket":
            if a[0].ty not in (I64, "null"):
                raise TypeError(f"bucket needs i64, got {a[0].ty}")
            return X("bucket", I64, (_cast(a[0], I64), a[1]))
        case "eq" | "ne":
            return X(e.op, BOOL, _unify(*a))
        case "lt" | "le" | "gt" | "ge":
            a = _unify(*a)
            if a[0].ty not in (I64, F64):
                raise TypeError(f"{e.op} needs numbers, got {a[0].ty}")
            return X(e.op, BOOL, a)
        case "and" | "or" | "not":
            return X(e.op, BOOL, tuple(_cast(x, BOOL) for x in a))
        case "is_null":
            if a[0].ty == "null":
                return X("lit", BOOL, val="true")
            return X("is_null", BOOL, a)
        case "f64":
            return _cast(a[0], F64)
        case "if":
            t, f = _unify(*a[1:])
            return X("if", t.ty, (_cast(a[0], BOOL), t, f))
    raise ValueError(e.op)


def _pairs(on):
    on = [on] if isinstance(on, (str, tuple)) else list(on)
    return tuple((p, p) if isinstance(p, str) else tuple(p) for p in on)


class Rel:
    def __init__(self, node: ir.Node, key: tuple[str, ...] | None = None):
        self.node, self.key = node, key

    def __repr__(self):
        return f"Rel({', '.join(f'{c}: {t}' for c, t in self.node.schema)})"

    @property
    def schema(self):
        return self.node.types

    def plan(self) -> ir.Plan:
        return ir.Plan.of(self.node)

    def keyed(self, *names: str) -> "Rel":
        """Declare that these columns identify a row, for sinks that update by key. Only needed where
        the query doesn't guarantee it by itself. Checked when rows are written."""
        if not names or (gone := set(names) - set(self.schema)):
            raise ValueError(f"no column {sorted(gone)}" if names else "name at least one column")
        return Rel(self.node, names)

    def explain(self, target: str = "plan") -> str:
        """What this compiles to: "plan", or "pandas" for equivalent source code."""
        from .explain import explain
        return explain(self, target)

    def filter(self, pred) -> "Rel":
        return Rel(ir.Filter(self.node.schema, self.node, _cast(typed(wrap(pred), self.schema), BOOL)))

    def select(self, *names: str, **exprs) -> "Rel":
        cols = [(n, typed(col(n), self.schema)) for n in names]
        cols += [(n, typed(wrap(e), self.schema)) for n, e in exprs.items()]
        for n, x in cols:
            if x.ty == "null":
                raise TypeError(f"{n}: untyped null; give it a type with if_else or fill_null")
            if n.startswith("__"):
                raise ValueError(f"{n}: names starting with __ are reserved")
        if not cols or len({n for n, _ in cols}) != len(cols):
            raise ValueError("select needs at least one column and unique names")
        return Rel(ir.Select(tuple((n, x.ty) for n, x in cols), self.node, tuple(cols)))

    def with_columns(self, **exprs) -> "Rel":
        return self.select(**{c: col(c) for c in self.schema} | exprs)

    def group_by(self, *keys: str) -> "GroupBy":
        for k in keys:
            if self.schema[k] == F64:
                raise TypeError(f"cannot group by f64 column {k!r}")
        return GroupBy(self, keys)

    def agg(self, **aggs) -> "Rel":
        return self.group_by().agg(**aggs)

    def distinct(self) -> "Rel":
        return self.group_by(*self.schema).agg()

    def _on(self, other, pairs):
        for a, b in pairs:
            if self.schema[a] != other.schema[b]:
                raise TypeError(f"key types differ: {a} is {self.schema[a]}, {b} is {other.schema[b]}")
            if self.schema[a] == F64:
                raise TypeError(f"cannot join on f64 column {a!r}")

    def _joined(self, other, dropped):
        right = tuple((c, t) for c, t in other.node.schema if c not in dropped)
        if clash := {c for c, _ in right} & set(self.schema):
            raise ValueError(f"both sides have {sorted(clash)}; rename with select")
        return self.node.schema + right

    def join(self, other: "Rel", on, how="inner") -> "Rel":
        """Equi-join. The output is the left columns, then the right columns without their keys."""
        if how not in ("inner", "left"):
            raise ValueError(how)
        on = _pairs(on)
        self._on(other, on)
        return Rel(ir.Join(self._joined(other, {b for _, b in on}), self.node, other.node, on, how))

    def asof_join(self, other: "Rel", on, by=(), take=None, max_age: int | None = None) -> "Rel":
        """Left as-of join: latest `other` row per `by` whose `on` is at or before ours.

        `on` is a column of both sides, or a pair whose left part may be an expression: (col.ts + 300, "ts").
        `take` picks and renames columns of `other`: ["mid"] or {"m5": "mid"}. Without it, all but the keys.
        A match more than `max_age` before our time counts as no match.
        """
        (left, right), by = (on, on) if isinstance(on, str) else on, _pairs(by) if by else ()
        plain = isinstance(left, str)
        if take is None and max_age is None and plain:
            return self._asof(other, by, (left, right))
        l = self if plain else self._project([(c, X("col", t, val=c)) for c, t in self.node.schema] + [("__at", typed(wrap(left), self.schema))])
        at = left if plain else "__at"
        keys = {b for _, b in by} | {right}
        take = {c: c for c in other.schema if c not in keys} if take is None else take if isinstance(take, dict) else {c: c for c in take}
        if clash := take.keys() & self.schema.keys():
            raise ValueError(f"both sides have {sorted(clash)}; rename with take={{new: old}}")
        pick = {f"__k{i}": b for i, (_, b) in enumerate(by)} | {"__t": right} | ({"__seen": right} if max_age is not None else {}) | take
        for c in pick.values():
            if c not in other.schema:
                raise KeyError(f"no column {c!r}; have {list(other.schema)}")
        r = other._project([(n, X("col", other.schema[c], val=c)) for n, c in pick.items()])
        j = l._asof(r, tuple((a, f"__k{i}") for i, (a, _) in enumerate(by)), (at, "__t"), max_age)
        out = [(c, X("col", t, val=c)) for c, t in self.node.schema]
        fresh = None if max_age is None else X("le", BOOL, (X("sub", I64, (X("col", I64, val=at), X("col", I64, val="__seen"))), X("lit", I64, val=str(int(max_age)))))
        for n in take:
            x = X("col", j.schema[n], val=n)
            out.append((n, x if fresh is None else X("if", x.ty, (fresh, x, X("lit", x.ty)))))
        return j._project(out)

    def _project(self, cols) -> "Rel":
        return Rel(ir.Select(tuple((n, x.ty) for n, x in cols), self.node, tuple(cols)))

    def _asof(self, other, by, on, horizon=None) -> "Rel":
        self._on(other, by + (on,))
        if self.schema[on[0]] != I64:
            raise TypeError("the as-of column must be i64")
        return Rel(ir.Asof(self._joined(other, {b for _, b in by + (on,)}), self.node, other.node, by, on, horizon))

    def final(self) -> "Rel":
        """Only the rows that can no longer change, each one once. In an app they appear as the clocks of
        the sources move on; `explain()` says what they wait for. Needs `time` on those sources."""
        from .final import waits
        n = ir.Final(self.node.schema, self.node)
        waits(n)
        return Rel(n, self.key)

    def union(self, *others: "Rel") -> "Rel":
        """Bag union (UNION ALL)."""
        for o in others:
            if o.node.schema != self.node.schema:
                raise TypeError(f"schemas differ: {self} and {o}")
        return Rel(ir.Union(self.node.schema, (self.node, *(o.node for o in others))))


@dataclass
class GroupBy:
    rel: Rel
    keys: tuple[str, ...]

    def agg(self, **aggs: AggExpr) -> Rel:
        """Desugars to select -> primitive aggregates (n, sum, min, max) -> select."""
        if not aggs and not self.keys:
            raise ValueError("nothing to compute")
        pre = {k: col(k) for k in self.keys}
        prims: dict[tuple, str] = {}
        post = {k: col(k) for k in self.keys}
        cols: list[tuple[str, X]] = [(k, typed(e, self.rel.schema)) for k, e in pre.items()]

        def prim(f, e: Expr | None):
            x = None if e is None else typed(e, self.rel.schema)
            if x is not None and x.ty not in (I64, F64):
                raise TypeError(f"{f} needs numbers, got {x.ty}")
            if (f, x) not in prims:
                prims[f, x] = f"__a{len(prims)}"
                if x is not None:
                    cols.append((prims[f, x], x))
            return col(prims[f, x])

        for out, a in aggs.items():
            if out in self.keys:
                raise ValueError(f"{out!r} is both a key and an aggregate")
            nn = lambda: prim("sum", if_else(a.arg.is_null(), 0, 1))  # noqa: E731
            match a.f:
                case "count":
                    post[out] = nn()
                case "mean":
                    post[out] = prim("sum", a.arg.to_f64()) / nn()
                case _:
                    post[out] = prim(a.f, a.arg)
        src = self.rel.node
        if cols:
            src = ir.Select(tuple((n, x.ty) for n, x in cols), src, tuple(cols))
        ty = src.types
        prs = tuple(ir.Agg(n, f, None if x is None else n) for (f, x), n in prims.items())
        schema = tuple((k, ty[k]) for k in self.keys)
        schema += tuple((p.out, I64 if p.f == "n" else ty[p.col]) for p in prs)
        return Rel(ir.AggBy(schema, src, tuple(self.keys), prs)).select(**post)


def source(name: str, schema: dict[str, str], key=None, time: str | None = None, late: int | None = None, too_late: str = "drop") -> Rel:
    """Leaf. Without `key` it is append-only; with `key` it holds the latest row per key.

    `time` names the column that orders an append-only source. `late` says how far behind the newest
    time a row may still arrive; an app refuses rows later than that, or with too_late="move" gives them
    the earliest time that is still open. Without `late`, only `advance` moves the source's clock.
    """
    if key is not None:
        key = (key,) if isinstance(key, str) else tuple(key)
        if any(schema[k] == F64 for k in key):
            raise TypeError("f64 columns cannot be keys")
    if bad := [t for t in schema.values() if t not in (I64, F64, BOOL, STR)]:
        raise TypeError(f"unknown types {bad}")
    if time is not None and (key is not None or schema.get(time) != I64):
        raise TypeError("time must be an i64 column of a source without a key")
    if late is not None and (time is None or type(late) is not int or late < 0):
        raise ValueError("late needs a time column, and must be an int of at least 0")
    if too_late not in ("drop", "move"):
        raise ValueError(f"too_late is drop or move, not {too_late!r}")
    return Rel(ir.Source(tuple(schema.items()), name, key, time, late, too_late))
