"""The Deephaven bridge: random plans over tables whose rows are added, modified, removed and shifted."""
import os
import random
import time

import pytest
from gen import SOURCES, canon, rel, script

pytest.importorskip("deephaven_server")
import relq as rq  # noqa: E402
from relq import F64, I64, STR, BOOL  # noqa: E402
from relq.attach import attach  # noqa: E402
from relq.backends.deephaven_ import start  # noqa: E402

start()
from deephaven import dtypes as dt, input_table  # noqa: E402
from deephaven.arrow import to_table  # noqa: E402
from deephaven.execution_context import get_exec_ctx  # noqa: E402
from deephaven.update_graph import shared_lock  # noqa: E402

from relq.data import pa_schema, to_arrow  # noqa: E402
import pyarrow as pa  # noqa: E402

P = "c_"  # Deephaven reserves some names, such as k
COLS = {n: {c: P + c for c in d["schema"]} for n, d in SOURCES.items()}
DT = {I64: dt.int64, F64: dt.double, STR: dt.string, BOOL: dt.bool_}


def read(t, schema):
    from deephaven.arrow import to_arrow as dh_arrow
    from relq.backends.deephaven_ import _plain
    a, want = dh_arrow(t), pa_schema(schema)
    return pa.table([_plain(a.column(P + f.name), f.type) for f in want], schema=want)


def dh_table(a):
    return to_table(a.rename_columns([P + c for c in a.column_names]))


def make(name):
    d = SOURCES[name]
    return input_table({P + c: DT[t] for c, t in d["schema"].items()}, key_cols=d["key"] and P + d["key"])


def test_random_plans_over_mutating_tables():
    seen = {"removed": 0, "modified": 0, "shifted": 0}
    for seed in range(int(os.environ.get("RELQ_ATTACH", 60))):
        r = random.Random(seed)
        q = rel(r, r.randint(1, 4))
        names = [s.name for s in q.plan().sources]
        inp = {n: make(n) for n in names}
        # Sorting makes Deephaven shift rows as others arrive; filtering turns modifications into adds and removes.
        view_of = {"plain": lambda t: t, "sorted": lambda t: t.sort([P + "g", P + "ts"]), "filtered": lambda t: t.where("isNull(c_g) || c_g != 2").sort_descending(P + "ts")}
        kind = {n: r.choice(list(view_of)) for n in names}
        t = {n: view_of[kind[n]](inp[n]) for n in names}
        from deephaven.table_listener import listen
        def count(u, _):
            up = u.j_table_update if hasattr(u, "j_table_update") else None
            if up is not None:
                seen["removed"] += int(up.removed().size()); seen["modified"] += int(up.modified().size()); seen["shifted"] += int(up.shifted().size())
        hs = [listen(x, count) for x in t.values()]
        v = None
        for i, (ups, dels) in enumerate(script(r, 7)):
            if i == 2:  # attach part-way, so the first snapshot is not empty
                v = attach(q, COLS, **t)
            for n in names:
                if dels.get(n):
                    inp[n].delete(dh_table(to_arrow(dels[n], [("id", I64)])))
                if ups.get(n):
                    inp[n].add(dh_table(to_arrow(ups[n], list(SOURCES[n]["schema"].items()))))
            if v is None:
                continue
            with shared_lock(get_exec_ctx().update_graph):
                now = {n: read(t[n], SOURCES[n]["schema"].items()) for n in names}
            v.wait()
            ref = rq.open_session(rq.Rel(_unkeyed(q)), "pandas")
            ref.tick(now)
            assert canon(v.snapshot()) == canon(ref.snapshot()), f"seed {seed}, cycle {i}, {kind}"
        v.close()
        for h in hs:
            h.stop()
    print("\nrows seen:", seen)
    assert min(seen.values()) > 0


def _unkeyed(q):
    import dataclasses
    from relq import ir
    def go(n):
        if isinstance(n, ir.Source):
            return dataclasses.replace(n, key=None)
        ch = {f.name: go(getattr(n, f.name)) for f in dataclasses.fields(n) if isinstance(getattr(n, f.name), ir.Node)}
        if isinstance(n, ir.Union):
            ch["inputs_"] = tuple(map(go, n.inputs_))
        return dataclasses.replace(n, **ch)
    return go(q.node)


def test_column_types():
    from deephaven import empty_table
    t = empty_table(4).update([
        "a = ii == 1 ? NULL_INT : (int)ii", "f = ii == 1 ? NULL_FLOAT : 0.5f * ii", "d = ii == 1 ? NULL_DOUBLE : ii == 2 ? 0.0 / 0.0 : 1.5 * ii",
        "at = ii == 1 ? (Instant)null : epochNanosToInstant(1700000000000000000L + ii)", "b = ii == 1 ? (Boolean)null : (Boolean)(ii % 2 == 0)", "s = ii == 1 ? (String)null : `sé` + ii"])
    q = rq.source("t", {"a": I64, "f": F64, "d": F64, "at": I64, "b": BOOL, "s": STR}).select("a", "f", "d", "at", "b", "s")
    v = attach(q, t=t)
    v.wait()
    B = 1_700_000_000_000_000_000
    assert v.snapshot().to_pylist() == [
        {"a": 0, "f": 0.0, "d": 0.0, "at": B, "b": True, "s": "sé0"}, {"a": None, "f": None, "d": None, "at": None, "b": None, "s": None},
        {"a": 2, "f": 1.0, "d": None, "at": B + 2, "b": True, "s": "sé2"}, {"a": 3, "f": 1.5, "d": 4.5, "at": B + 3, "b": False, "s": "sé3"}]
    v.close()


def _simple():
    inp = make("ev")
    q = rq.source("ev", SOURCES["ev"]["schema"]).group_by("k").agg(n=rq.count())
    row = dh_table(to_arrow([{"k": "a", "g": 1, "ts": 1, "x": 1.0, "n": 1, "b": True}], list(SOURCES["ev"]["schema"].items())))
    return inp, attach(q, COLS, ev=inp), row


def test_slow_engine_does_not_block_deephaven():
    import threading
    inp, v, row = _simple()
    inp.add(row); v.wait()
    th = threading.Thread(target=v.engine._sabotage, args=(1500,)); th.start(); time.sleep(0.1)
    t0 = time.perf_counter()
    for _ in range(5):
        inp.add(row)
    took = time.perf_counter() - t0
    assert took < 1.0 and v.engine.queued() >= 1, (took, v.engine.queued())
    assert inp.size == 6
    th.join(); v.wait()
    assert v.snapshot().to_pylist() == [{"k": "a", "n": 6}]
    v.close()


def test_engine_failure_does_not_break_deephaven():
    inp, v, row = _simple()
    inp.add(row); v.wait()
    v.engine._sabotage(0)
    with pytest.raises(RuntimeError):
        v.wait()
    inp.add(row)
    assert inp.size == 2 and not inp.j_table.isFailed()
    with pytest.raises(RuntimeError):
        v.wait()
    v.close()
