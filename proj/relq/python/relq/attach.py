"""Run a relation on the Rust engine over live Deephaven tables, inside the Deephaven process.

    view = attach(rel, trades=trades_table, quotes=quotes_table)
    view.snapshot()          # pyarrow.Table
    view.close()

Needs relq-bridge.jar on the JVM classpath. Data goes from Deephaven's columns to Rust through shared
memory; Python only sets it up.
"""
from __future__ import annotations

import dataclasses
import time
from pathlib import Path

import pyarrow as pa

from . import ir

JAR = Path(__file__).parent / "jars" / "relq-bridge.jar"
ROW = "__row"
_loaded = False


def _bridge():
    global _loaded
    import jpy
    import relq_live
    cls = jpy.get_type("relq.Bridge")
    if not _loaded:
        cls.load(relq_live.relq_live.__file__ if hasattr(relq_live, "relq_live") else relq_live.__file__)
        _loaded = True
    return cls


def _is_append(j) -> bool:
    return not j.isRefreshing() or any(j.getAttribute(a) for a in ("AppendOnly", "AddOnly", "BlinkTable"))


def _with_row_ids(node: ir.Node, mutable: set[str]) -> ir.Node:
    """Sources whose rows can change are keyed by a hidden row id, then projected back to their schema."""
    if isinstance(node, ir.Source):
        if node.name not in mutable:
            return dataclasses.replace(node, key=None)
        src = ir.Source(node.schema + ((ROW, ir.I64),), node.name, (ROW,))
        return ir.Select(node.schema, src, tuple((c, ir.X("col", t, val=c)) for c, t in node.schema))
    new = {}
    for f in dataclasses.fields(node):
        v = getattr(node, f.name)
        if isinstance(v, ir.Node):
            new[f.name] = _with_row_ids(v, mutable)
        elif f.name == "inputs_":
            new[f.name] = tuple(_with_row_ids(x, mutable) for x in v)
    return dataclasses.replace(node, **new)


class View:
    def __init__(self, rel, tables: dict, columns: dict):
        import jpy
        import relq_live
        plan = rel.plan()
        self.sources = {s.name: s for s in plan.sources}
        if missing := self.sources.keys() - tables.keys():
            raise ValueError(f"no table for {sorted(missing)}")
        j = {n: tables[n].j_table for n in self.sources}
        append = {n: _is_append(t) for n, t in j.items()}
        plan = ir.Plan.of(_with_row_ids(plan.root, {n for n, a in append.items() if not a}))
        self.engine = relq_live.DhSession(plan.json(), [(n, append[n]) for n in j])
        cls = _bridge()
        jcols = jpy.array("[Ljava.lang.String;", [jpy.array("java.lang.String", [columns.get(n, {}).get(c, c) for c in self.sources[n].names]) for n in j])
        self.bridge = cls(self.engine.handle(), jpy.array("io.deephaven.engine.table.Table", list(j.values())), jcols,
                          jpy.array("boolean", [append[n] for n in j]))
        self._ready()

    def _ready(self):
        while not self.bridge.ready():
            time.sleep(0.001)  # releases the GIL, which a running update cycle may need

    def wait(self, timeout: float = 30.0):
        self.engine.wait(timeout)

    def snapshot(self) -> pa.Table:
        return pa.ipc.open_stream(self.engine.snapshot()).read_all()

    def close(self):
        self.bridge.close()
        self._ready()
        self.engine.close()


def attach(rel, columns: dict[str, dict[str, str]] | None = None, **tables) -> View:
    """`columns` maps a source's column names to the table's, where they differ."""
    return View(rel, tables, columns or {})
