"""Rows that can no longer change.

    marks.final()     # each markout once, when no quote can alter it any more

A source with a time column has a clock: no row before it will be accepted from now on. relq works out,
step by step, how the time of a source row limits which results it can still touch. So a result row is
final once the clocks of the sources behind it have passed a time that can be read off the row itself.

`expand` turns `final()` into ordinary steps: a join with the clocks, which are small sources of their
own, and a filter. That runs on any engine. The Rust engine knows clocks itself: `annotate` gives it a
Release step, and tells it when the rows of every other step can be forgotten, final() or not.

How the limit is tracked. For each source, a relation has a bound for changes (rows added or taken back)
and one for revisions (rows taken back). A bound {root: k} promises that whatever that source still does
only touches rows with root + k >= clock; several roots are alternatives. A root stands for some time
column at the leaves, and `lines` says how visible columns relate to it: column c with (root, off, slack)
lies between root + off - slack and root + off. Where the time is null, the source cannot touch the row.
A bound that is a string says why there is none.
"""
from __future__ import annotations

from dataclasses import dataclass
from itertools import count

from . import ir
from .ir import BOOL, I64, X

Bound = "dict[object, int] | str"


@dataclass
class Info:
    node: ir.Node  # the relation, perhaps with extra columns
    lines: dict[str, tuple]  # column -> (root, off, slack)
    change: dict[str, Bound]
    revise: dict[str, Bound]


def _col(c):
    return X("col", I64, val=c)


def _lit(v):
    return X("lit", I64, val=str(v))


def _plus(x, k):
    return x if k == 0 else X("add", I64, (x, _lit(k)))


def clock(source: str) -> ir.Source:
    return ir.Source((("one", I64), (f"__clock_{source}", I64)), f"{source}@clock", ("one",))


def has_final(root: ir.Node) -> bool:
    return any(isinstance(n, ir.Final) for n in ir.Plan.of(root).nodes)


def _line(x: X, lines):
    """How `x` relates to a root, if it is a time shifted by constants or put into buckets."""
    if x.ty != I64:
        return None
    if x.op == "col":
        return lines.get(x.val)
    if x.op not in ("add", "sub", "bucket"):
        return None
    a, b = x.args
    if x.op == "add" and a.op == "lit":
        a, b = b, a
    if b.op != "lit" or b.val is None or not (at := _line(a, lines)):
        return None
    (root, off, slack), k = at, int(b.val)
    if x.op == "bucket":
        return root, off, slack + k - 1
    return root, off + (k if x.op == "add" else -k), slack


class _Walk:
    def __init__(self, until):
        self.until, self.seen, self.ids, self.notes = until, {}, count(), {}

    def __call__(self, n: ir.Node) -> Info:
        if n not in self.seen:
            self.seen[n] = getattr(self, type(n).__name__.lower())(n)
        return self.seen[n]

    # --- helpers

    def when(self, *bounds) -> list | None:
        """(source, column, k) for all of these (bounds, lines), or None if one of them can't be seen."""
        out = []
        for bs, lines in bounds:
            for s, b in bs.items():
                reach = {} if isinstance(b, str) else self.reach(b, lines)
                if not reach:
                    return None
                c = min(reach, key=lambda c: reach[c][1])
                if (s, c, reach[c][0]) not in out:
                    out.append((s, c, reach[c][0]))
        return out

    def reach(self, bound, lines) -> dict[str, tuple[int, int]]:
        """Visible columns c with a promise c + k >= clock, as {c: (k, how much later than needed)}."""
        return {c: (bound[r] - off + slack, slack) for c, (r, off, slack) in lines.items() if r in bound}

    def extra(self, node, lines, cols: list[tuple[str, X]]):
        """Append columns to a relation; each becomes a root of its own."""
        keep = tuple((c, X("col", t, val=c)) for c, t in node.schema)
        lines = lines | {c: (c, 0, 0) for c, _ in cols}
        return ir.Select(node.schema + tuple((c, I64) for c, _ in cols), node, keep + tuple(cols)), lines

    def apart(self, i: Info) -> Info:
        """The same with roots of its own: the two sides of a join may read one source, but different rows."""
        new: dict = {}
        root = lambda r: new.setdefault(r, self.fresh())  # noqa: E731
        moved = lambda bs: {s: b if isinstance(b, str) else {root(r): k for r, k in b.items()} for s, b in bs.items()}  # noqa: E731
        return Info(i.node, {c: (root(r), off, slack) for c, (r, off, slack) in i.lines.items()}, moved(i.change), moved(i.revise))

    def fresh(self):
        return f"__f{next(self.ids)}"

    def both(self, node, lines, a: dict, b: dict):
        """Bounds that cover a and b. If one source is in both, the later time counts."""
        out, new = {**a, **b}, []
        for s in a.keys() & b.keys():
            p, q = a[s], b[s]
            if isinstance(p, str) or isinstance(q, str):
                out[s] = p if isinstance(p, str) else q
            elif common := p.keys() & q.keys():
                out[s] = {r: max(p[r], q[r]) for r in common}
            else:
                (x, k), (y, m) = (min(((c, k) for c, (k, _) in self.reach(z, lines).items()), default=(None, 0)) for z in (p, q))
                if x is None or y is None:
                    out[s] = f"the times at which {s!r} matters are not in the result"
                    continue
                x, y, name = _plus(_col(x), k), _plus(_col(y), m), self.fresh()
                null = lambda e: X("is_null", BOOL, (e,))  # noqa: E731
                new.append((name, X("if", I64, (X("or", BOOL, (null(y), X("gt", BOOL, (x, y)))), X("if", I64, (null(x), y, x)), y))))
                out[s] = {name: 0}
        if new:
            node, lines = self.extra(node, lines, new)
        return node, lines, out

    # --- steps

    def source(self, n):
        if n.key is not None:
            why = f"source {n.name!r} can replace rows at any time"
            self.notes[n] = {"settle": None}
            return Info(n, {}, {n.name: why}, {n.name: why})
        self.notes[n] = {"settle": []}
        lines = {c: ((n.name, c), 0, 0) for c, t in n.schema if t == I64}
        return Info(n, lines, {n.name: {(n.name, n.time): 0} if n.time else f"source {n.name!r} declares no time"}, {})

    def filter(self, n):
        i = self(n.input)
        return Info(ir.Filter(i.node.schema, i.node, n.pred), i.lines, i.change, i.revise)

    def select(self, n):
        i = self(n.input)
        cols = list(n.cols)
        lines = {c: at for c, x in cols if (at := _line(x, i.lines))}
        exact = {r for r, _, slack in lines.values() if slack == 0}
        for b in (*i.change.values(), *i.revise.values()):  # keep the times that the result still depends on
            if not isinstance(b, str) and not b.keys() & exact:
                for c, (r, off, slack) in i.lines.items():
                    if r in b and slack == 0:
                        name = self.fresh()
                        cols.append((name, _col(c)))
                        lines[name] = (r, off, 0)
                        exact.add(r)
                        break
        return Info(ir.Select(tuple((c, x.ty) for c, x in cols), i.node, tuple(cols)), lines, i.change, i.revise)

    def aggby(self, n):
        i = self(n.input)
        lines = {k: i.lines[k] for k in n.keys if k in i.lines}
        roots = {r for r, _, _ in lines.values()}

        def on_keys(bounds):
            return {s: b if isinstance(b, str) else {r: k for r, k in b.items() if r in roots} or
                    f"a total by {', '.join(n.keys) or 'nothing'} has no last row: include the time of {s!r} or a bucket of it" for s, b in bounds.items()}
        change = on_keys(i.change)
        node, revise = ir.AggBy(n.schema, i.node, n.keys, n.aggs), change if n.aggs else on_keys(i.revise)
        # Its first row may already be final, but a group has to be remembered for as long as rows can join it.
        self.notes[node] = {"settle": self.when((change, lines))}
        return Info(node, lines, change, revise)

    def over(self, pairs, left, right, bounds, why):
        """Bounds on right rows, as bounds on the left rows they can reach. `pairs` has columns with right <= left."""
        out = {}
        for s, b in bounds.items():
            if isinstance(b, str):
                out[s] = b
                continue
            reach, found = self.reach(b, right), {}
            for a, c in pairs:
                if c in reach and a in left:
                    root, off, _ = left[a]
                    k = reach[c][0] + off
                    found[root] = min(k, found.get(root, k))
            out[s] = found or f"{why} {s!r}"
        return out

    def join(self, n):
        l, r = self(n.left), self.apart(self(n.right))
        drop = {b for _, b in n.on}
        right = r.node
        node = ir.Join(l.node.schema + tuple((c, t) for c, t in right.schema if c not in drop), l.node, right, n.on, n.how)
        why = f"any row can still find a match on {', '.join(b for _, b in n.on)}, which doesn't follow the time of"
        here = self.over(n.on, l.lines, r.lines, r.change, why)
        there = self.over([(b, a) for a, b in n.on], r.lines, l.lines, l.change, why)
        until = self.when((here, l.lines), (l.revise, l.lines)), self.when((there, r.lines), (r.revise, r.lines))
        if n.how == "left":
            self.notes[node] = {"settle": self.when((l.revise, l.lines), (here, l.lines)), "until": until}
            node, lines, change = self.both(node, l.lines, l.change, here)
            node, lines, revise = self.both(node, lines, l.revise, here)
            return Info(node, lines, change, revise)
        lines = l.lines | {c: at for c, at in r.lines.items() if c not in drop}
        roots = {root for root, _, _ in lines.values()}

        def seen(bounds, moved):  # through a column of the right side that is still there, or an equal one on the left
            out = {}
            for s, b in bounds.items():
                m = {} if isinstance(moved[s], str) else moved[s]
                out[s] = b if isinstance(b, str) else {**{q: k for q, k in b.items() if q in roots}, **m} or moved[s]
            return out
        gone = seen(r.revise, self.over(n.on, l.lines, r.lines, r.revise, why))
        self.notes[node] = {"settle": self.when((l.revise, lines), (gone, lines)), "until": until}
        node, lines, change = self.both(node, lines, l.change, seen(r.change, here))
        node, lines, revise = self.both(node, lines, l.revise, gone)
        return Info(node, lines, change, revise)

    def asof(self, n):
        l, r = self(n.left), self(n.right)
        drop = {b for _, b in (*n.by, n.on)}
        node = ir.Asof(l.node.schema + tuple((c, t) for c, t in r.node.schema if c not in drop), l.node, r.node, n.by, n.on, n.horizon)
        left = l.lines if n.on[0] in l.lines else l.lines | {n.on[0]: (self.fresh(), 0, 0)}
        here = self.over((n.on, *n.by), left, r.lines, r.change, f"{n.on[1]} on the right of the as-of join doesn't follow the time of")
        low = [(s, None if isinstance(b, str) else self.reach(b, left).get(n.on[0])) for s, b in l.change.items()]
        self.notes[node] = {"settle": self.when((l.revise, left), (here, left)), "floor": None if any(k is None for _, k in low) else [(s, k[0]) for s, k in low]}
        node, lines, change = self.both(node, left, l.change, here)
        node, lines, revise = self.both(node, lines, l.revise, here)
        return Info(node, lines, change, revise)

    def union(self, n):
        ins = [self(i) for i in n.inputs]
        names = n.names
        lines, new, bases = {}, [[] for _ in ins], {}
        for c, t in n.schema:  # relations between columns survive where every branch agrees on them
            if t != I64:
                continue
            for base, root in bases.items():
                ways = {None if not (x := i.lines.get(c)) or not (y := i.lines.get(base)) or x[0] != y[0] or y[2] else (x[1] - y[1], x[2]) for i in ins}
                if len(ways) == 1 and None not in ways:
                    lines[c] = (root, *ways.pop())
                    break
            else:
                bases[c] = self.fresh()
                lines[c] = (bases[c], 0, 0)

        def merged(which):
            out = {}
            for s in dict.fromkeys(s for i in ins for s in getattr(i, which)):
                bounds = [getattr(i, which).get(s) for i in ins]
                if why := next((b for b in bounds if isinstance(b, str)), None):
                    out[s] = why
                    continue
                reach = [None if b is None else {c: k for c, (k, _) in self.reach(b, i.lines).items()} for b, i in zip(bounds, ins)]
                there = [x for x in reach if x is not None]
                common = [c for c in names if all(c in x for x in there)]
                if common:
                    out[s] = {}
                    for c in common:
                        root, off, _ = lines[c]
                        k = max(x[c] for x in there) + off
                        out[s][root] = min(k, out[s].get(root, k))
                    continue
                name = self.fresh()
                for cols, x in zip(new, reach):
                    c = x and min(x, key=x.get)
                    cols.append((name, X("lit", I64) if x is None else _plus(_col(c), x[c])))
                lines[name], out[s] = (name, 0, 0), {name: 0}
            return out
        change, revise = merged("change"), merged("revise")
        if not any(new):
            ins = [_only(i.node, names) for i in ins]
        else:
            ins = [ir.Select(n.schema + tuple((c, I64) for c, _ in cols), i.node, tuple((c, X("col", t, val=c)) for c, t in n.schema) + tuple(cols)) for i, cols in zip(ins, new)]
        node = ir.Union(ins[0].schema, tuple(ins))
        self.notes[node] = {"settle": self.when((revise, lines))}
        return Info(node, lines, change, revise)

    def waits(self, i: Info) -> list[tuple[str, str, int]]:
        """(source, column, k): final once the clock of the source is past column + k, for every entry."""
        out = []
        for s, b in i.revise.items():
            reach = {} if isinstance(b, str) else self.reach(b, i.lines)
            if not reach:
                raise ValueError(f"rows of this result never become final: {b if isinstance(b, str) else f'the time of {s!r} is not in it'}")
            c = min(reach, key=lambda c: (reach[c][1], c.startswith("__")))
            out.append((s, c, reach[c][0]))
        return out

    def final(self, n):
        i = self(n.input)
        waits = self.waits(i)
        node, schema = i.node, i.node.schema
        if waits and self.until == "engine":
            node = ir.Release(schema, node, tuple(waits))
        elif waits and self.until is not None:
            if self.until == "clock":
                node = ir.Select(schema + (("__one", I64),), node, tuple((c, X("col", t, val=c)) for c, t in schema) + (("__one", _lit(0)),))
            for s, c, k in waits:
                if self.until == "clock":
                    q = clock(s)
                    node = ir.Join(node.schema + q.schema[1:], node, q, (("__one", "one"),), "inner")
                    now = _col(q.names[1])
                elif s in self.until:
                    now = _lit(self.until[s])
                else:
                    raise ValueError(f"until says nothing about source {s!r}")
                e = _col(c)
                node = ir.Filter(node.schema, node, X("or", BOOL, (X("is_null", BOOL, (e,)), X("lt", BOOL, (_plus(e, k), now)))))
            node = _only(node, [c for c, _ in schema])
        return Info(node, i.lines, i.change, {})


def _only(n, names):
    return n if n.names == list(names) else ir.Select(tuple((c, n.types[c]) for c in names), n, tuple((c, X("col", n.types[c], val=c)) for c in names))


def expand(root: ir.Node, until=None) -> ir.Node:
    """The plan without `final()`. `until` is "clock" for a running app, a dict of times by source, or
    None if the data is complete, in which case every row is final."""
    return _only(_Walk(until)(root).node, root.names) if has_final(root) else root


def annotate(root: ir.Node) -> tuple[ir.Plan, dict]:
    """The plan for an engine that knows clocks, and per step when its rows can be forgotten."""
    w = _Walk("engine")
    return ir.Plan.of(_only(w(root).node, root.names)), w.notes


def waits(n: ir.Final) -> str:
    """For explain, and to refuse queries that could never release a row."""
    w = _Walk(None)
    out = [f"{s} is past " + ("a time that isn't in the result" if c.startswith("__") else c if k == 0 else f"{c} {'+' if k > 0 else '-'} {abs(k)}") for s, c, k in w.waits(w(n.input))]
    return "once " + " and ".join(out) if out else "at once"
