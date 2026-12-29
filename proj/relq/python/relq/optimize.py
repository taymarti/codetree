"""Plan rewrites. Each rule turns a plan into another plan with the same answer.

Rules only ever remove work or move it towards the sources, so there is nothing to tune and no order
in which they make a plan worse. Choices that depend on data sizes do not belong here.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import replace

from . import ir
from .ir import X


def columns(x: X) -> set[str]:
    return {x.val} if x.op == "col" else set().union(*map(columns, x.args)) if x.args else set()


def substitute(x: X, by: dict[str, X]) -> X:
    return by[x.val] if x.op == "col" else replace(x, args=tuple(substitute(a, by) for a in x.args))


def conjuncts(x: X) -> list[X]:
    return [c for a in x.args for c in conjuncts(a)] if x.op == "and" else [x]


def filtered(n: ir.Node, preds: list[X]) -> ir.Node:
    for p in preds:
        n = ir.Filter(n.schema, n, p)
    return n


def rebuild(n: ir.Node, ins: list[ir.Node]) -> ir.Node:
    """The same step over new inputs, with its schema worked out again."""
    match n:
        case ir.Filter():
            return ir.Filter(ins[0].schema, ins[0], n.pred)
        case ir.Select() | ir.AggBy():
            return replace(n, input=ins[0])
        case ir.Join() | ir.Asof():
            drop = {b for _, b in (n.on if isinstance(n, ir.Join) else (*n.by, n.on))}
            return replace(n, left=ins[0], right=ins[1], schema=ins[0].schema + tuple((c, t) for c, t in ins[1].schema if c not in drop))
        case ir.Union():
            return ir.Union(ins[0].schema, tuple(ins))
        case ir.Outputs():
            return ir.Outputs((), tuple(ins))
    return n


def transform(root: ir.Node, rule) -> ir.Node:
    """Apply `rule(node, uses)` bottom-up. `uses` counts consumers: work must not be pushed into a shared step."""
    plan = ir.Plan.of(root)
    uses = Counter(i for n in plan.nodes for i in n.inputs)
    new: dict[ir.Node, ir.Node] = {}
    for n in plan.nodes:
        new[n] = rule(rebuild(n, [new[i] for i in n.inputs]), [uses[i] for i in n.inputs])
    return new[root]


def push_filters(n: ir.Node, uses) -> ir.Node:
    """Move each part of a condition below the step under it, if that step does not affect the outcome."""
    if not isinstance(n, ir.Filter) or uses[0] > 1:
        return n
    below, parts = n.input, conjuncts(n.pred)
    match below:
        case ir.Select():
            by = dict(below.cols)
            return replace(below, input=filtered(below.input, [substitute(p, by) for p in parts]))
        case ir.Union():
            return ir.Union(below.schema, tuple(filtered(i, parts) for i in below.inputs))
        case ir.AggBy():  # a condition on the keys keeps or drops whole groups
            sides = {0: [p for p in parts if columns(p) and columns(p) <= set(below.keys)]}
        case ir.Join() | ir.Asof():
            left = set(below.left.names)
            sides = {0: [p for p in parts if columns(p) and columns(p) <= left]}
            if isinstance(below, ir.Join) and below.how == "inner":  # otherwise unmatched rows must survive
                sides[1] = [p for p in parts if columns(p) and not columns(p) & left]
        case _:
            return n
    moved = [p for ps in sides.values() for p in ps]
    if not moved:
        return n
    ins = [filtered(i, sides.get(k, [])) for k, i in enumerate(below.inputs)]
    return filtered(rebuild(below, ins), [p for p in parts if p not in moved])


def merge_selects(n: ir.Node, uses) -> ir.Node:
    """Two projections in a row become one, unless that would compute something twice."""
    if not isinstance(n, ir.Select) or not isinstance(n.input, ir.Select):
        return n
    by = dict(n.input.cols)

    def refs(x):
        return Counter([x.val]) if x.op == "col" else sum(map(refs, x.args), Counter())

    count = sum((refs(x) for _, x in n.cols), Counter())
    if any(by[c].args and (k > 1 or uses[0] > 1) for c, k in count.items()):
        return n
    return replace(n, input=n.input.input, cols=tuple((c, substitute(x, by)) for c, x in n.cols))


def prune(root: ir.Node) -> ir.Node:
    """Ask every step only for the columns that something above it uses."""
    plan = ir.Plan.of(root)
    need: dict[ir.Node, set[str]] = {n: set() for n in plan.nodes}
    need[root] = set(root.names)
    dead = set()
    for n in reversed(plan.nodes):
        if isinstance(n, ir.Outputs):
            for i in n.inputs:
                need[i] |= set(i.names)
            continue
        w = need[n] = need[n] or {n.names[0]}  # a row count still needs rows
        match n:
            case ir.Filter():
                need[n.input] |= w | columns(n.pred)
            case ir.Select():
                need[n.input] |= set().union(*(columns(x) for c, x in n.cols if c in w))
            case ir.AggBy():
                need[n.input] |= set(n.keys) | {a.col for a in n.aggs if a.out in w and a.col}
            case ir.Join() | ir.Asof():
                on = n.on if isinstance(n, ir.Join) else (*n.by, n.on)
                left = set(n.left.names)
                if isinstance(n, ir.Asof) and w <= left:  # keeps each left row exactly once, so it does nothing
                    dead.add(n)
                    need[n.left] |= w
                    continue
                need[n.left] |= (w & left) | {a for a, _ in on}
                need[n.right] |= (w - left) | {b for _, b in on}
            case ir.Union():
                for i in n.inputs:
                    need[i] |= w
            case ir.Source():
                w |= set(n.key or ())
    new: dict[ir.Node, ir.Node] = {}

    def only(n, names):
        return n if n.names == names else ir.Select(tuple((c, n.types[c]) for c in names), n, tuple((c, X("col", n.types[c], val=c)) for c in names))

    for n in plan.nodes:
        if n in dead:
            new[n] = new[n.left]
            continue
        # a step dropped for one consumer may be alive for none
        ins = [new.get(i, i) for i in n.inputs]
        w = need[n]
        keep = [c for c in n.names if c in w]
        if isinstance(n, ir.Outputs):
            return ir.Outputs((), tuple(only(m, i.names) for m, i in zip(ins, n.inputs)))
        match n:
            case ir.Source():
                m = replace(n, schema=tuple((c, t) for c, t in n.schema if c in w))
            case ir.Select():
                m = ir.Select(tuple((c, t) for c, t in n.schema if c in w), ins[0], tuple((c, x) for c, x in n.cols if c in w))
            case ir.AggBy():
                aggs = tuple(a for a in n.aggs if a.out in w)
                m = ir.AggBy(tuple((c, t) for c, t in n.schema if c in n.keys or c in w), ins[0], n.keys, aggs)
            case ir.Union():
                ins = [only(i, keep) for i in ins]
                m = ir.Union(ins[0].schema, tuple(ins))
            case _:
                m = rebuild(n, ins)
        new[n] = m
    return only(new[root], root.names)


def optimize(root: ir.Node) -> ir.Node:
    for _ in range(50):
        before = root
        root = prune(transform(transform(root, push_filters), merge_selects))
        if root == before:
            break
    return root
