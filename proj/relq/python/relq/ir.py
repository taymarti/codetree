"""Typed relational IR.

Meaning is defined on snapshots: at every logical time t, ``output(t) = plan(sources(t))``.
How a backend gets there (recompute or incremental maintenance) is its own business.

Scalar rules, identical on every backend:
  * types are i64, f64, bool, str; the only implicit cast is i64 -> f64
  * null follows SQL three-valued logic; ``if`` and ``filter`` treat null as false
  * NaN does not exist: sources and float operations turn it into null
  * -0.0 equals 0.0
  * i64 arithmetic wraps; ``/`` is always f64 division; ``bucket`` rounds down, also below zero
  * the values -2**63 (i64) and -DBL_MAX (f64) are reserved: Deephaven uses them as null
  * strings support equality only (no collation order)
Relational rules:
  * relations are unordered bags
  * a null group key forms a group; a null join key matches nothing
  * sum/min/max skip nulls and are null when nothing is left
  * grouping an empty input gives no rows, with or without keys
  * as-of join: latest right row with right.on <= left.on; (by, on) must be unique on the right
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Literal

I64, F64, BOOL, STR = "i64", "f64", "bool", "str"
Schema = tuple[tuple[str, str], ...]


@dataclass(frozen=True)
class X:
    """Typed scalar expression."""
    op: str
    ty: str
    args: tuple["X", ...] = ()
    val: str | None = None

    def json(self):
        return {"op": self.op, "ty": self.ty, "args": [a.json() for a in self.args], "val": self.val}


@dataclass(frozen=True)
class Agg:
    out: str
    f: Literal["n", "sum", "min", "max"]
    col: str | None = None


@dataclass(frozen=True)
class Node:
    schema: Schema

    @property
    def types(self) -> dict[str, str]:
        return dict(self.schema)

    @property
    def names(self) -> list[str]:
        return [c for c, _ in self.schema]

    @property
    def inputs(self) -> tuple["Node", ...]:
        return ()


@dataclass(frozen=True)
class Source(Node):
    name: str
    key: tuple[str, ...] | None = None  # None: append-only. Otherwise latest row per key.
    time: str | None = None  # Column that orders the rows. Engines ignore it, final.py and app.py don't.
    late: int | None = None  # How far behind the newest time a row may still arrive.
    too_late: str = "drop"  # or "move": treat it as if it had happened now


@dataclass(frozen=True)
class Filter(Node):
    input: Node
    pred: X
    inputs = property(lambda s: (s.input,))


@dataclass(frozen=True)
class Select(Node):
    input: Node
    cols: tuple[tuple[str, X], ...]
    inputs = property(lambda s: (s.input,))


@dataclass(frozen=True)
class AggBy(Node):
    input: Node
    keys: tuple[str, ...]
    aggs: tuple[Agg, ...]
    inputs = property(lambda s: (s.input,))


@dataclass(frozen=True)
class Join(Node):
    left: Node
    right: Node
    on: tuple[tuple[str, str], ...]
    how: Literal["inner", "left"]
    inputs = property(lambda s: (s.left, s.right))


@dataclass(frozen=True)
class Asof(Node):
    left: Node
    right: Node
    by: tuple[tuple[str, str], ...]
    on: tuple[str, str]
    # Hint for fetching: a later step discards matches older than this. Engines ignore it.
    horizon: int | None = None
    inputs = property(lambda s: (s.left, s.right))


@dataclass(frozen=True)
class Union(Node):
    inputs_: tuple[Node, ...]
    inputs = property(lambda s: s.inputs_)


@dataclass(frozen=True)
class Final(Node):
    """Only the rows that can no longer change. Replaced by ordinary steps before anything runs."""
    input: Node
    inputs = property(lambda s: (s.input,))


@dataclass(frozen=True)
class Release(Node):
    """`Final` for an engine that knows clocks: a row passes once every (source, column, k) in `waits` is
    over, that is, once the clock of the source is past column + k."""
    input: Node
    waits: tuple[tuple[str, str, int], ...]
    inputs = property(lambda s: (s.input,))


@dataclass(frozen=True)
class Outputs(Node):
    """Several results fetched together. Only planning sees this step; engines run its inputs one by one."""
    inputs_: tuple[Node, ...]
    inputs = property(lambda s: s.inputs_)


@dataclass(frozen=True)
class Plan:
    """Topologically ordered DAG. Structurally equal subplans are shared."""
    nodes: tuple[Node, ...]
    index: dict = field(compare=False, hash=False, repr=False)

    @staticmethod
    def of(root: Node) -> "Plan":
        index: dict[Node, int] = {}

        def visit(n: Node):
            if n not in index:
                for i in n.inputs:
                    visit(i)
                index[n] = len(index)

        visit(root)
        plan = Plan(tuple(index), index)
        seen: dict[str, Source] = {}
        for s in plan.sources:
            if seen.setdefault(s.name, s) != s:
                raise ValueError(f"source {s.name!r} is declared twice with different definitions")
        return plan

    @property
    def root(self) -> Node:
        return self.nodes[-1]

    @property
    def sources(self) -> list[Source]:
        return [n for n in self.nodes if isinstance(n, Source)]

    def json(self, notes: dict | None = None, **top) -> str:
        """`notes` adds facts to nodes, `top` to the plan; only engines that know clocks read them."""
        ix, out = self.index, []
        for n in self.nodes:
            match n:
                case Source():
                    d = {"op": "source", "name": n.name, "key": n.key}
                case Filter():
                    d = {"op": "filter", "input": ix[n.input], "pred": n.pred.json()}
                case Select():
                    d = {"op": "select", "input": ix[n.input], "cols": [(c, x.json()) for c, x in n.cols]}
                case AggBy():
                    d = {"op": "agg", "input": ix[n.input], "keys": n.keys, "aggs": [vars(a) for a in n.aggs]}
                case Join():
                    d = {"op": "join", "left": ix[n.left], "right": ix[n.right], "on": n.on, "how": n.how}
                case Asof():
                    d = {"op": "asof", "left": ix[n.left], "right": ix[n.right], "by": n.by, "on": n.on}
                case Union():
                    d = {"op": "union", "inputs": [ix[i] for i in n.inputs]}
                case Release():
                    d = {"op": "release", "input": ix[n.input], "waits": n.waits}
            out.append(d | {"schema": n.schema} | (notes or {}).get(n, {}))
        return json.dumps({"nodes": out} | top)
