"""The engine for a few rows at a time agrees with the reference: contents, changes and late rows."""
import os
import random
from collections import Counter

import pytest
from gen import SOURCES, canon, rel, script
from test_final import A, B, timed

import relq as rq
from relq import App, col
from relq.app import PythonRuntime
from relq.rows import RowRuntime

N = int(os.environ.get("RELQ_ROWS", 400))


def bag(rows):
    return Counter(repr(canon_row(r)) for r in rows)


def canon_row(r):
    return tuple(float(f"{v:.10g}") + 0.0 if isinstance(v, float) else v for v in r.values())


def test_random_queries():
    shared = 0
    for seed in range(N):
        r = random.Random(seed)
        outs = {f"o{i}": rel(r, r.randint(0, 3)) for i in range(r.randint(1, 4))}
        if r.random() < 0.5:  # the same steps and rows used by several outputs
            a = outs["o0"]
            outs |= {"s1": a.filter(next(iter(a.select(k=col(c)).schema.values())) != "f64" and ~col(c).is_null()) for c in list(a.schema)[:1] if a.schema[c] != "f64"} | {"s2": a}
            shared += 1
        a, b = RowRuntime(App(**outs)), PythonRuntime(App(**outs), "pandas")
        for ups, dels in script(r, 6):
            u, d = ({n: x for n, x in v.items() if n in b.sources} for v in (ups, dels))
            a.stage(d, **u)
            b.stage(d, **u)
            x, y = a.cycle(), b.cycle()
            assert x.keys() == y.keys(), seed
            for o in x:
                assert bag(x[o].added) == bag(y[o].added) and bag(x[o].removed) == bag(y[o].removed), (seed, o)
            for o in outs:
                assert canon(a.read(o)) == canon(b.read(o)), (seed, o)
        for n in a.sources:
            assert canon(a._table(n)) == canon(b._table(n))
    assert shared


def test_random_clocks():
    finals = 0
    for seed in range(N // 4):
        r = random.Random(seed)
        outs = {}
        for i in range(r.randint(1, 3)):
            q = timed(r, r.randint(1, 3))[0]
            try:
                outs[f"o{i}"] = q.final() if r.random() < 0.7 else q
                rq.App(x=outs[f"o{i}"]).start()
            except ValueError:
                outs[f"o{i}"] = q
        names = {s.name for q in outs.values() for s in q.plan().sources}
        late = {n: (r.choice([None, 0, 1, 3]), r.choice(["drop", "move"])) for n in names}
        a, b = RowRuntime(App(**outs)), PythonRuntime(App(**outs), "pandas")
        for rt in (a, b):
            rt.lateness.update(late)
        t = 0
        for _ in range(12):
            t += r.randint(0, 3)
            ups = {}
            for n in names:
                sch = A if n == "a" else B
                ups[n] = [{c: max(0, t - r.randint(0, 5)) if c == "ts" else r.randint(0, 2) if ty == "i64" else r.choice(["x", "y"]) if ty == "str" else r.random() < 0.5 if ty == "bool" else r.randint(0, 9) / 2 for c, ty in sch.items()} for _ in range(r.randint(0, 3))]
            moves = {n: r.choice([t, t + 2, None if _ == 11 else t]) for n in names if r.random() < 0.3 or _ == 11}
            for rt in (a, b):
                rt.stage(**ups)
                rt.advance(**moves)
            x, y = a.cycle(), b.cycle()
            assert x.keys() == y.keys(), (seed, x, y)
            for o in outs:
                assert canon(a.read(o)) == canon(b.read(o)), (seed, o)
                finals += isinstance(outs[o].node, rq.ir.Final) and a.read(o).num_rows
            assert a.late == b.late and a.clock == b.clock
    assert finals


def test_errors_leave_a_clear_message():
    q = rq.source("kv", **SOURCES["kv"]).select("id", "y")
    rt = RowRuntime(App(q=q))
    with pytest.raises(ValueError, match="null in key"):
        rt.stage(kv=[{"id": None, "k": "", "g": 1, "ts": 1, "y": 1.0, "b": True}])
    rt.stage(kv=[{"id": 1, "k": "", "g": 1, "ts": 1, "y": float("nan"), "b": True}])
    assert rt.cycle()["q"].added == [{"id": 1, "y": None}] and rt.read("q").to_pylist() == [{"id": 1, "y": None}]
