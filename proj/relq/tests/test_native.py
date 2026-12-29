"""Apps that Deephaven drives by itself: same settled results, own column names, clear refusals."""
import os
import random
import time
from collections import Counter

import pytest
from gen import SOURCES, canon, rel, script
from test_feeds import Ticking, worker  # noqa: F401
from test_final import A, B, BARS, MARKS, bag, timed
from test_server import put, session  # noqa: F401

import relq as rq
from relq import BOOL, F64, I64, STR, App, col, ir

pytest.importorskip("deephaven_server")
from relq.backends.deephaven_ import own  # noqa: E402
from relq.backends.deephaven_native import DeephavenDriven  # noqa: E402
from relq.backends.deephaven_server import DeephavenServer  # noqa: E402

N = int(os.environ.get("RELQ_NATIVE", 60))


def settle(good, seconds=10.0):
    end = time.monotonic() + seconds
    while not (ok := good()) and time.monotonic() < end:
        time.sleep(0.01)
    return ok


def test_random_queries():
    here, blinks = DeephavenServer(), 0
    for seed in range(N):
        r = random.Random(seed)
        outs = {f"o{i}": rel(r, r.randint(0, 3)) for i in range(r.randint(1, 3))}
        used = {s.name for q in outs.values() for s in q.plan().sources}
        fixed = {n for n in used if len(used) == 2 and r.random() < 0.2}  # read once
        if fixed == used:
            fixed = set()
        steps = script(r, 6)
        with rq.open_session(rq.source("ev", **SOURCES["ev"]), "pandas") as ev, rq.open_session(rq.source("kv", **SOURCES["kv"]), "pandas") as kv:
            ref, src, real = {"ev": ev, "kv": kv}, {}, {}
            for n in used:
                if n in fixed:
                    rows = [x for u, _ in steps for x in u.get(n, [])]
                    ref[n].tick({n: rows})
                    src[n] = ref[n].snapshot()
                else:
                    blink = r.random() < 0.4
                    real[n] = Ticking(SOURCES[n]["schema"], SOURCES[n]["key"], blink=blink)
                    src[n] = here.table(real[n].table, real[n].names)
                    blinks += blink and real[n].key is None
            x = App(**outs).start("deephaven", **src)
            for u, d in steps:
                for n in real:
                    ref[n].tick({n: u.get(n, [])}, {n: d[n]} if n in d else None)
                    real[n].send(u.get(n, []), d.get(n, ()))
                want = {o: canon(rq.run(q, **{n: ref[n].snapshot() for n in {s.name for s in q.plan().sources}})) for o, q in outs.items()}
                assert settle(lambda: all(canon(x.read(o)) == want[o] for o in outs)), f"seed {seed}\n" + "\n".join(q.explain() for q in outs.values())  # noqa: B023
                assert not x.failed
            for o, q in outs.items():
                assert [c.name for c in x.tables[o].columns] == own(q.node.schema)
            x.close()
    assert blinks


def test_final_rows_stay():
    """Rows are judged one by one here, so the clock is the newest time so far, whatever arrives together."""
    here, seen = DeephavenServer(), Counter()
    from deephaven.table_listener import listen
    for seed in range(N * 3):
        r = random.Random(seed)
        try:
            q = timed(r, r.randint(1, 4))[0].final()
        except ValueError:
            continue
        names = {s.name for s in q.plan().sources}
        late = {n: (r.choice([0, 1, 3]), r.choice(["drop", "drop", "move"])) for n in names}
        real = {n: Ticking(A if n == "a" else B) for n in names}
        x = App(o=q).start("deephaven", late=late, **{n: here.table(t.table, t.names) for n, t in real.items()})
        now_there, taken = [Counter()], []

        def on(u, _):
            grab = lambda cs: Counter(map(repr, zip(*(c.tolist() for c in cs.values())))) if cs else Counter()  # noqa: E731
            new = now_there[0] + grab(u.added()) + grab(u.modified()) - grab(u.removed()) - grab(u.modified_prev())  # noqa: B023
            if now_there[0] - new:  # noqa: B023
                taken.append(now_there[0] - new)  # noqa: B023
            now_there[0] = new  # noqa: B023
        h = listen(x.tables["o"], on)
        kept, newest, now = {n: [] for n in names}, {}, 0
        for _ in range(6):
            now += r.randint(0, 4)
            for n in names:
                tc, (k, how) = "ts" if n == "a" else "at", late[n]
                rows = [{c: (now + r.randint(-4, 1) if c in ("ts", "at") else r.choice([None, "u", "v"]) if t == STR else r.choice([None, 0, 1, 2]) if t == I64 else r.random() < 0.5 if t == BOOL else r.choice([None, -1.5, 0.5, 2.0]))
                         for c, t in (A if n == "a" else B).items()} for _ in range(r.randint(0, 4))]
                real[n].send(rows)
                for row in rows:
                    newest[n] = max(row[tc], newest.get(n, row[tc]))
                    if row[tc] >= newest[n] - k:
                        kept[n].append(row)
                    elif how == "move":
                        kept[n].append(row | {tc: newest[n] - k})
                        seen["moved"] += 1
                    else:
                        seen["dropped"] += 1
            clocks = {n: newest[n] - late[n][0] if n in newest else -(2**63) + 1 for n in names}
            want = bag(rq.run(q, until=clocks, **{n: rq.data.to_arrow(v, list((A if n == "a" else B).items())) for n, v in kept.items()}))
            assert settle(lambda: bag(x.read("o")) == want), f"seed {seed} {late} {clocks}\n{q.explain()}\n{want}\n{bag(x.read('o'))}"  # noqa: B023
        assert not taken, f"seed {seed}: took back {taken}\n{q.explain()}"
        seen["rows"] += sum(want.values())
        seen["queries"] += 1
        h.stop()
        x.close()
    print("\n", dict(seen))
    assert all(seen[k] for k in ("moved", "dropped", "rows", "queries"))


def test_awkward_names():
    """Names that Deephaven reserves, that relq uses itself, or that swap places along the way."""
    here = DeephavenServer()
    names = ["i", "k", "class", "a b", "a_b", "c_i", "Rows", "R_x", "x", "RX", "New_x", "NULL_LONG", "é", "String", "in"]
    rows = [{c: j * 10 + n for n, c in enumerate(names)} for j in range(4)]
    t = rq.source("t", dict.fromkeys(names, I64))
    swap = t.select(**{a: col(b) + 1 for a, b in zip(names, names[1:] + names[:1])})
    queries = {
        "same": t, "swap": swap,
        "agg": swap.group_by("i", "x").agg(Rows=rq.count(), k=col("class").max(), R_x=col("a b").sum(), RX=col.k.min()),
        "total": t.agg(**{"class": col.x.sum(), "Rows": rq.count()}),
        "keys": t.group_by("Rows", "k").agg(),
        "join": t.join(swap.select(**{"i": col.i - 2, "R_i": col.x, "R_R_i": col.k, "RX_": col.RX}), on="i", how="left"),
        "asof": t.asof_join(swap.select("x", y="k", z="String"), on="x"),
        "both": t.union(swap),
    }
    want = {n: canon(rq.run(q, t=rows)) for n, q in queries.items()}
    table = here.table(here.put(rq.data.to_arrow(rows, list(t.schema.items())).rename_columns([f"n{n}" for n in range(len(names))])), {c: f"n{n}" for n, c in enumerate(names)})
    with App(**queries).start(t=table) as x:
        assert isinstance(x, DeephavenDriven)
        assert {n: canon(x.read(n)) for n in queries} == want
        assert [c.name for c in x.tables["same"].columns][3:9] == ["c_a_b", "a_b", "c_i", "Rows", "R_x", "x"]


def test_every_table_on_the_way_is_readable():
    """Someone who looks at any step in Deephaven's own tools sees the names of the query."""
    here, made = DeephavenServer(), []
    q = Ticking({"s": STR, "ts": I64, "mid": F64})
    build = here.build
    here.build = lambda root, tables, done, ops: (build(root, tables, done, ops), made.append(done))[0]
    x = App(bars=BARS).start(quotes=here.table(q.table, q.names))
    seen = {c.name for t in made[0].values() for c in t.columns}
    assert seen >= {"s", "mid", "bar", "hi", "n"} and not any(c[0] == "C" and c[1:].isdigit() for c in seen)
    x.close()


def test_who_steps():
    here, q = DeephavenServer(), Ticking({"s": STR, "ts": I64, "mid": F64})
    t = here.table(q.table, q.names)
    app = App(b=BARS)
    for kw, kind in (({}, DeephavenDriven), ({"runtime": "deephaven"}, DeephavenDriven), ({"engine": "live"}, None), ({"runtime": "python"}, None), ({"runtime": "deephaven-stepped"}, None)):
        with_ = app.start(quotes=t, **kw)
        assert isinstance(with_, DeephavenDriven) == (kind is not None)
        with_.close()
    assert not isinstance(app.start(), DeephavenDriven)
    x = app.start(quotes=t)
    for f in (x.cycle, x.stage, lambda: x.advance(quotes=1)):
        with pytest.raises(RuntimeError, match="Deephaven decides"):
            f()
    x.close()


def test_what_it_refuses():
    here, scope = DeephavenServer(), {}
    q, f = Ticking({"s": STR, "ts": I64, "mid": F64}), Ticking({"id": I64, "s": STR, "ts": I64})
    t, u = here.table(q.table, q.names), here.table(f.table, f.names)
    with pytest.raises(ValueError, match="listeners, let relq step it"):
        App(b=BARS).listen("b", print).start(quotes=t)
    with pytest.raises(ValueError, match="output 'b'.*let relq step it"):
        App(b=BARS).start(quotes=t, to={"b": rq.Send(print, "changes")})
    with pytest.raises(TypeError, match=r"no data for source \['rfqs'\]"):
        App(m=MARKS).start(quotes=t)
    with pytest.raises(ValueError, match="all on one"):
        App(m=MARKS).start("deephaven", quotes=t, rfqs=DeephavenServer(object()).table("rfqs"))
    with pytest.raises(ValueError, match=r"doesn't allow \['aggby'\]"):
        App(b=BARS).start(quotes=DeephavenServer(allows={"select", "filter"}).table(q.table, q.names))
    never = rq.source("quotes", {"s": STR, "ts": I64, "mid": F64}, time="ts")
    with pytest.raises(ValueError, match="doesn't say how late"):
        App(n=never.group_by("ts").agg(n=rq.count()).final()).start(quotes=t)
    with pytest.raises(ValueError, match="nothing called"):
        App(b=BARS).start(quotes=t, accept={"everything"})
    # A table that may change anywhere can't show which rows came late
    shuffled = here.table(q.table.sort("c_mid"), q.names)
    with pytest.raises(ValueError, match=r"accept=\{\"late\"\}"):
        App(b=BARS.final()).start(quotes=shuffled)
    x = App(b=BARS.final()).start(quotes=shuffled, accept={"late"}, to={"b": here.sink("bars", scope=scope)})
    rows = [{"s": "a", "ts": ts, "mid": 1.0 * ts} for ts in (1, 5, 14, 3, 25)]
    q.send(rows)
    assert settle(lambda: canon(x.read("b")) == [("a", 0, 5.0, 3), ("a", 10, 14.0, 1)])  # 3 counts, though it was late
    assert scope["bars"].is_refreshing and [c.name for c in scope["bars"].columns] == ["s", "bar", "hi", "n"]
    y = App(b=BARS.final()).start(quotes=t)
    assert settle(lambda: canon(y.read("b")) == [("a", 0, 5.0, 2), ("a", 10, 14.0, 1)])
    x.close()
    y.close()
    del u


def test_from_another_process(session):  # noqa: F811
    far = DeephavenServer(session, allows={"filter", "select", "aggby", "join", "asof", "union", "upload"})
    for seed in range(max(N // 6, 5)):
        r = random.Random(seed)
        outs = {f"o{i}": rel(r, r.randint(1, 3)) for i in range(2)}
        used = {s.name for q in outs.values() for s in q.plan().sources}
        with rq.open_session(rq.source("ev", **SOURCES["ev"]), "pandas") as ev, rq.open_session(rq.source("kv", **SOURCES["kv"]), "pandas") as kv:
            ref, src, real = {"ev": ev, "kv": kv}, {}, {}
            for n in used:
                schema = list(SOURCES[n]["schema"].items())
                like = session.empty_table(0).update([f"c_{c} = " + {"i64": "NULL_LONG", "f64": "NULL_DOUBLE", "str": "(String)null", "bool": "(Boolean)null"}[t] for c, t in schema] + ["Real = true"])
                real[n] = session.input_table(init_table=like)
                src[n] = far.table(real[n].where(["Real"]), {c: f"c_{c}" for c, _ in schema})
            x = App(**outs).start(**src, to={"o0": far.sink("native_o0", {c: f"r_{c}" for c in outs["o0"].schema})})
            for u, _ in script(r, 3):
                for n in used:
                    if u.get(n):
                        ref[n].tick({n: u[n]})
                        real[n].add(put(session, n, u[n])[0])
                want = {o: canon(rq.run(q, **{n: ref[n].snapshot() for n in {s.name for s in q.plan().sources}})) for o, q in outs.items()}
                assert settle(lambda: all(canon(x.read(o)) == want[o] for o in outs)), f"seed {seed}"  # noqa: B023
            assert "native_o0" in session.tables
            x.close()
    assert ir
