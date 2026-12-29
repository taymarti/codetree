"""Parts of a query run on a Deephaven server in another process. The answer may not change."""
import os
import pathlib
import random
import subprocess
import sys
import time

import pyarrow as pa
import pytest
from gen import SOURCES, canon, rel, script
from test_fetch import serve, two_source

import relq as rq
from relq import F64, I64, STR, col
from relq.data import to_arrow

pytest.importorskip("deephaven_server")
pydeephaven = pytest.importorskip("pydeephaven")
from relq.backends.deephaven_ import start  # noqa: E402
from relq.backends.deephaven_server import STEPS, DeephavenServer  # noqa: E402

PORT = 10377


@pytest.fixture(scope="module")
def session():
    p = subprocess.Popen([sys.executable, str(pathlib.Path(__file__).with_name("dh_server.py")), str(PORT)], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
    try:
        for line in p.stdout:
            if line.startswith("ready"):
                break
        s = pydeephaven.Session("localhost", PORT)
        yield s
        s.close()
    finally:
        p.kill()


def put(session, name, rows):
    schema = list(SOURCES[name]["schema"].items())
    # The client hangs forever when it uploads an empty table, so upload one row more and filter it out.
    t = to_arrow([*rows, dict.fromkeys(dict(schema))], schema)
    t = t.rename_columns([f"c_{c}" for c, _ in schema]).append_column("Real", pa.array([True] * len(rows) + [False]))
    if session is None:
        from deephaven.arrow import to_table
        t = to_table(t)
    else:
        t = session.import_table(t)
    return t.where(["Real"]), {c: f"c_{c}" for c, _ in schema}


@pytest.mark.parametrize("place", ["outside", "worker"])
def test_random_queries(place, request):
    session = None
    if place == "outside":
        session = request.getfixturevalue("session")
    else:
        start()
    seen = {"all there": 0, "part there": 0, "keys sent": 0}
    for seed in range(int(os.environ.get("RELQ_SERVER", 120))):
        r = random.Random(seed)
        q = rel(r, r.randint(1, 4)) if r.random() < 0.5 else two_source(r)
        with rq.open_session(q, "pandas") as ref:
            keyed = {n for n, x in ref.sources.items() if x.key}
            for ups, dels in script(r, 3):
                ref.tick({n: v for n, v in ups.items() if n in ref.sources}, {n: v for n, v in dels.items() if n in keyed})
            want, rows = canon(ref.snapshot()), {n: t.to_pylist() for n, t in ref.tables().items()}
        allows = STEPS if r.random() < 0.6 else r.sample(STEPS, r.randint(0, 5))
        server = DeephavenServer(session, allows)
        src = {}
        for n, x in rows.items():
            if r.random() < 0.7:
                src[n] = server.table(*put(session, n, x))
            else:
                src[n] = serve(r, n, x, [0, 0, 0]) if x else to_arrow([], list(SOURCES[n]["schema"].items()))
        log = []
        got = rq.run(q, "live", log=log.append, **src)
        assert canon(got) == want, f"seed {seed} {allows}\n{q.explain()}\n" + "\n".join(log)
        there = sum(m.startswith("   ran there") for m in log)
        seen["all there"] += there == 1 and len(log) == 2
        seen["part there"] += there >= 1 and len(log) > 2
        seen["keys sent"] += any(m.startswith("deephaven") and " in " in m for m in log)
    print("\n", seen)
    assert all(seen.values())


def test_storage_types_and_errors(session):
    session.run_script("""
from deephaven import empty_table
prices = empty_table(4).update(["Sym = ii == 3 ? (String)null : `S` + ii", "At = epochNanosToInstant(1700000000000000000L + ii)",
    "Px = ii == 1 ? 0.0 / 0.0 : (float)ii", "Qty = (int)(ii == 2 ? NULL_INT : ii)", "Hot = ii == 0"])
""")
    server = DeephavenServer(session)
    p = rq.source("p", {"s": STR, "at": I64, "px": F64, "q": I64, "hot": rq.BOOL})
    names = {"s": "Sym", "at": "At", "px": "Px", "q": "Qty", "hot": "Hot"}
    B = 1_700_000_000_000_000_000
    got = rq.run(p.filter(col.at >= B + 1), p=server.table("prices", names))
    assert canon(got) == canon(rq.run(p, p=[
        {"s": "S1", "at": B + 1, "px": None, "q": 1, "hot": False}, {"s": "S2", "at": B + 2, "px": 2.0, "q": None, "hot": False}, {"s": None, "at": B + 3, "px": 3.0, "q": 3, "hot": False}]))
    with pytest.raises(ValueError, match="no column"):
        rq.run(p, p=server.table("prices", names | {"q": "Quantity"}))
    with pytest.raises(TypeError, match="declared i64"):
        rq.run(rq.source("p", {"s": I64}), p=server.table("prices", {"s": "Sym"}))


def test_filters_do_not_revive_replaced_rows(session):
    session.run_script("""
from deephaven import new_table
from deephaven.column import long_col
versions = new_table([long_col("id", [1, 1, 2]), long_col("y", [5, -5, 3])])
""")
    kv = rq.source("kv", {"id": I64, "y": I64}, key="id")
    for allows in (STEPS, ["filter"], []):
        assert canon(rq.run(kv.filter(col.y > 0), kv=DeephavenServer(session, allows).table("versions"))) == [(2, 3)]


def test_only_allowed_steps_run_there():
    from relq import ir
    from relq.backends.deephaven_server import Fragment, cut
    ran = 0
    for seed in range(300):
        r = random.Random(seed)
        root = rel(r, r.randint(1, 5)).node
        allows = r.sample(STEPS, r.randint(0, 6))
        servers = [DeephavenServer(object(), allows, "a"), DeephavenServer(object(), allows, "b")]  # nothing is run
        _, supply = cut(root, {s.name: r.choice(servers).table(s.name) for s in ir.Plan.of(root).sources})
        for part in supply.values():
            assert isinstance(part, Fragment) and all(t.server is part.server for t in part.tables.values())
            used = {type(n).__name__.lower() for n in ir.Plan.of(part.root).nodes} - {"source"}
            assert used <= set(allows)
            ran += bool(used)
    assert ran


def test_publishing_keeps_rows_on_the_server(session):
    session.run_script("""
from deephaven import new_table, empty_table
from deephaven.column import long_col, string_col, double_col
trades = new_table([string_col("Sym", ["a", "a", "b"]), long_col("At", [1, 2, 3]), double_col("Px", [1.0, 2.0, 4.0])])
""")
    t = rq.source("t", {"s": STR, "at": I64, "px": F64})
    q = t.group_by("s").agg(last=col.at.max(), px=col.px.sum())
    names = {"s": "Sym", "at": "At", "px": "Px"}
    server, log = DeephavenServer(session), []
    out = rq.run(rq.App(totals=q, big=t.filter(col.px > 1.5)), log=log.append, t=server.table("trades", names),
                 to={"totals": server.sink("rq_totals", {"s": "Sym", "last": "LastSeen"}, times=["last"])})
    assert canon(out["big"]) == [("a", 2, 2.0), ("b", 3, 4.0)]
    assert sum(" rows" in m for m in log) == 1 and "totals -> deephaven.rq_totals: stays on the server" in log
    back = session.open_table("rq_totals")
    assert [str(f.type) for f in back.schema] == ["string", "timestamp[ns, tz=UTC]", "double"]
    assert canon(rq.run(rq.source("r", {"Sym": STR, "LastSeen": I64, "px": F64}), r=server.table("rq_totals"))) == [("a", 2, 3.0), ("b", 3, 4.0)]
    # Computed elsewhere: needs an upload, which has to be allowed, and that is known before anything is read
    split = DeephavenServer(session, allows={"filter"})
    asked = []
    with pytest.raises(ValueError, match="uploads aren't allowed"):
        rq.run(t.union(rq.source("u", {"s": STR, "at": I64, "px": F64})), to=server.sink("x"), t=server.table("trades", names), u=rq.Function(lambda: asked.append(1)))
    assert not asked
    with pytest.raises(ValueError, match="uploads aren't allowed"):
        rq.run(q, to=split.sink("x"), t=split.table("trades", names))
    may = DeephavenServer(session, allows={"upload"})
    for cut_off, want in ((0, [("a", 2, 3.0), ("b", 3, 4.0)]), (99, [])):  # an empty result too
        rq.run(q.filter(col.px > cut_off), to=may.sink("rq_up", times=["last"]), t=may.table("trades", names))
        assert canon(rq.run(rq.source("r", {"s": STR, "last": I64, "px": F64}), r=server.table("rq_up"))) == want


def test_a_published_table_follows_ticking_sources(session):
    """Random queries published once. Afterwards only the sources change."""
    ran = 0
    for seed in range(int(os.environ.get("RELQ_SERVER", 120)) // 4):
        r = random.Random(seed)
        q = rel(r, r.randint(1, 3))
        used = {s.name for s in q.plan().sources}
        with rq.open_session(q, "pandas") as ref:
            server, src, real = DeephavenServer(session), {}, {}
            for n in used:
                schema = list(SOURCES[n]["schema"].items())
                like = session.empty_table(0).update([f"c_{c} = " + {"i64": "NULL_LONG", "f64": "NULL_DOUBLE", "str": "(String)null", "bool": "(Boolean)null"}[t] for c, t in schema] + ["Real = true"])
                real[n] = session.input_table(init_table=like)
                src[n] = server.table(real[n].where(["Real"]), {c: f"c_{c}" for c, _ in schema})
            rq.run(q, to=server.sink("follow", {c: f"r_{c}" for c in q.schema}), **src)
            for ups, _ in script(r, 4):
                ups = {n: v for n, v in ups.items() if n in used and v}
                ref.tick(ups)
                for n, v in ups.items():
                    real[n].add(put(session, n, v)[0])
                want, got = canon(ref.snapshot()), None
                for _ in range(100):  # the server updates in its own time
                    if (got := canon(rq.run(rq.source("f", q.schema), f=server.table("follow", {c: f"r_{c}" for c in q.schema})))) == want:
                        break
                    time.sleep(0.05)
                assert got == want, f"seed {seed}\n{q.explain()}"
                ran += 1
    assert ran


def test_publishing_inside_a_worker():
    start()
    from deephaven import new_table
    from deephaven.arrow import to_arrow as arrow
    from deephaven.column import double_col, string_col
    here, scope = DeephavenServer(), {}
    t = rq.source("t", {"s": STR, "px": F64})
    q = t.group_by("s").agg(px=col.px.sum())
    trades = new_table([string_col("s", ["a", "a"]), double_col("px", [1.0, 2.0])])
    rq.run(q, to=here.sink("totals", scope=scope), t=here.table(trades))
    rq.run(q, to=here.sink("again", scope=scope), t=[{"s": "z", "px": 5.0}])
    assert arrow(scope["totals"]).to_pylist() == [{"s": "a", "px": 3.0}] and arrow(scope["again"]).to_pylist() == [{"s": "z", "px": 5.0}]
    with pytest.raises(ValueError, match="names="):
        rq.run(q.select(k=col.s), to=here.sink("totals", scope=scope), t=here.table(trades))
    with pytest.raises(ValueError, match="globals"):
        rq.run(q, to=here.sink("totals"), t=here.table(trades))
