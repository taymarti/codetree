"""Apps that follow ticking Deephaven tables, inside a worker and from another process."""
import asyncio
import os
import random
import sqlite3
import threading
import time
from collections import Counter

import pyarrow as pa
import pytest
from gen import SOURCES, canon, rel, script
from test_final import A, B, BARS, MARKS, Q, R, timed
from test_server import put, session  # noqa: F401

import relq as rq
from relq import F64, I64, STR, App, col
from relq.data import pa_schema, to_arrow

pytest.importorskip("deephaven_server")
from relq.backends.deephaven_ import start  # noqa: E402
from relq.backends.deephaven_server import DeephavenServer  # noqa: E402

N = int(os.environ.get("RELQ_FEEDS", 60))


@pytest.fixture(scope="module", autouse=True)
def worker():
    start()
    import jpy
    from deephaven.execution_context import get_exec_ctx
    kind = jpy.get_type("io.deephaven.engine.updategraph.impl.PeriodicUpdateGraph")
    jpy.cast(get_exec_ctx().update_graph.j_update_graph, kind).setTargetCycleDurationMillis(10)


class Ticking:
    """A source as a table in this process that rows can be sent to."""

    def __init__(self, schema, key=None, blink=False):
        from deephaven import dtypes as dt
        from deephaven.stream import blink_to_append_only
        from deephaven.stream.table_publisher import table_publisher
        ty = {"i64": dt.int64, "f64": dt.double, "bool": dt.bool_, "str": dt.string}
        self.schema, self.key = schema, key
        cols = {f"c_{c}": ty[t] for c, t in schema.items()}
        t, self.pub = table_publisher("t", cols | {"Gone": dt.bool_})
        self.table = (t if blink else blink_to_append_only(t)) if key is None else t.last_by([f"c_{key}"]).where("!Gone")
        self.names = {c: f"c_{c}" for c in schema}

    def send(self, rows, gone=()):
        from deephaven.arrow import to_table
        a, b = to_arrow(list(gone and [dict.fromkeys(self.schema) | g for g in gone]), self.schema.items()), to_arrow(rows, self.schema.items())
        t = pa.concat_tables([a, b]).rename_columns(list(self.names.values()))
        if t.num_rows:
            self.pub.add(to_table(t.append_column("Gone", pa.array([True] * a.num_rows + [False] * b.num_rows)).combine_chunks()))


def settle(x, good, seconds=10.0):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if good():
            return True
        x.wait(0.05)
        x.cycle()
    return good()


@pytest.mark.parametrize("engine", ["live", "pandas", "deephaven"])
def test_random_queries_inside_a_worker(engine):
    here, seen = DeephavenServer(), Counter()
    for seed in range(N if engine == "live" else N // 4):
        r = random.Random(seed)
        outs = {f"o{i}": rel(r, r.randint(0, 3)) for i in range(r.randint(1, 2))}
        used = {s.name for q in outs.values() for s in q.plan().sources}
        tables = {n: Ticking(SOURCES[n]["schema"], SOURCES[n]["key"], blink=r.random() < 0.4) for n in used}
        with rq.open_session(rq.source("ev", **SOURCES["ev"]), "pandas") as ev, rq.open_session(rq.source("kv", **SOURCES["kv"]), "pandas") as kv:
            ref = {"ev": ev, "kv": kv}
            steps = [({n: v for n, v in u.items() if n in used}, {n: v for n, v in d.items() if n in used}) for u, d in script(r, 6)]

            def send(step):
                for n in used:
                    ref[n].tick({n: step[0].get(n, [])}, {n: step[1][n]} if n in step[1] else None)
                    tables[n].send(step[0].get(n, []), step[1].get(n, ()))
            blink = any(t.key is None and t.table.is_blink for t in tables.values())
            early = 0 if blink else 2  # a blink table doesn't keep what it held before the app came
            for s in steps[:early]:
                send(s)
            if r.random() < 0.7:
                time.sleep(0.03)  # some of it is there before the app, some arrives while it starts
            x = App(**outs).start(*(("python", engine) if engine != "deephaven" else ("deephaven-stepped",)), **{n: here.table(t.table, t.names) for n, t in tables.items()})
            for s in steps[early:]:
                send(s)
                x.wait(0.02)
                x.cycle()

            def good():
                assert not x.failed and not x.lost, (seed, x.failed, x.lost)
                return all(canon(x.read(o)) == canon(rq.run(q, **{n: ref[n].snapshot() for n in {s.name for s in q.plan().sources}})) for o, q in outs.items())
            seen["blink"] += blink
            assert settle(x, good), f"seed {seed}\n" + "\n".join(q.explain() for q in outs.values())
            seen["columns left out"] += any(len(c) < len(SOURCES[n]["schema"]) for n, (c, _) in x.partial.items())
            seen["conditions sent"] += any(f for _, f in x.partial.values())
            x.close()
    print("\n", dict(seen))
    assert engine != "live" or all(seen[k] for k in ("blink", "columns left out", "conditions sent"))


def test_random_queries_from_another_process(session):  # noqa: F811
    pytest.importorskip("pydeephaven_ticking")
    far = DeephavenServer(session)
    for seed in range(N // 3):
        r = random.Random(seed)
        q = rel(r, r.randint(1, 3))
        used = {s.name for s in q.plan().sources}
        real, src = {}, {}
        for n in used:
            fs = [f"c_{c} = " + {"i64": "NULL_LONG", "f64": "NULL_DOUBLE", "str": "(String)null", "bool": "(Boolean)null"}[t] for c, t in SOURCES[n]["schema"].items()]
            real[n] = session.input_table(init_table=session.empty_table(0).update(fs + ["Real = true"]))
            src[n] = far.table(real[n].where(["Real"]), {c: f"c_{c}" for c in SOURCES[n]["schema"]})
        with rq.open_session(q, "pandas") as ref:
            x = None
            for i, (ups, _) in enumerate(script(r, 5)):
                ups = {n: v for n, v in ups.items() if n in used and v}
                ref.tick(ups)
                for n, v in ups.items():
                    real[n].add(put(session, n, v)[0])
                if i == 1:
                    x = App(o=q).start("python", "live", **src)
            assert settle(x, lambda: canon(x.read("o")) == canon(ref.snapshot())), f"seed {seed} {x.lost} {x.failed}\n{q.explain()}"
            x.close()


def test_one_update_cycle_is_one_app_cycle():
    """Both tables change together in Deephaven, so no app cycle may see only one of them changed."""
    from deephaven import time_table
    from deephaven.stream import blink_to_append_only  # noqa: F401
    base = time_table("PT0.005s").view(["n = ii"])
    a, b = rq.source("a", {"n": I64}), rq.source("b", {"n": I64})
    here, off = DeephavenServer(), []
    q = a.agg(x=col.n.sum(), one=rq.count()).select("x", k=col.one * 0).join(b.agg(y=col.n.sum(), one=rq.count()).select("y", k=col.one * 0), on="k")
    x = App(q=q).listen("q", lambda u, _: off.extend(r for r in u.added if r["x"] != r["y"])).start("python", "live", a=here.table(base), b=here.table(base.view(["n = n + 0"])))
    end = time.monotonic() + 1.5
    n = 0
    while time.monotonic() < end:
        x.wait(0.1)
        n += bool(x.cycle())
    x.close()
    assert n > 20 and not off


@pytest.mark.parametrize("place", ["inside", "outside"])
def test_clocks_do_not_depend_on_what_is_sent(place, session):  # noqa: F811
    """A condition may keep rows from being sent, but the clock counts them. Compared with staging every row."""
    here = 0
    for seed in range(N // 6):
        r = random.Random(seed)
        q = None
        while q is None:
            try:
                q = timed(r, 2)[0]
                q = q.final()
            except ValueError:
                q = None
        q2 = rq.source("a", A, time="ts", late=2).filter(col.g > 0).group_by("k", "ts").agg(n=rq.count()).final()
        outs = {"o": q, "f": q2} if seed % 2 else {"f": q2}
        used = {s.name for x in outs.values() for s in x.plan().sources}
        if place == "inside":
            t = {n: Ticking(A if n == "a" else B, blink=False) for n in used}
            src = {n: DeephavenServer().table(v.table, v.names) for n, v in t.items()}
        else:
            t, src = {}, {}
            for n in used:
                sc = A if n == "a" else B
                like = session.empty_table(0).update([f"c_{c} = " + {"i64": "NULL_LONG", "f64": "NULL_DOUBLE", "str": "(String)null", "bool": "(Boolean)null"}[v] for c, v in sc.items()])
                t[n] = session.input_table(init_table=like)
                src[n] = DeephavenServer(session).table(t[n], {c: f"c_{c}" for c in sc})
        x = App(**outs).on_late(lambda *_: None).start("python", "live", **src)
        y = App(**outs).on_late(lambda *_: None).start("python", "live")
        here += bool(x.partial.get("a") and x.partial["a"][1])
        now = 0
        for _ in range(8):
            now += r.randint(0, 4)
            for n in sorted(used):  # one source at a time, so that both apps get the same cycles
                rows = [{c: (now + r.randint(-4, 1) if c in ("ts", "at") else r.choice([None, "u", "v"]) if v == STR else r.choice([None, 0, 1, 2]) if v == I64 else r.random() < 0.5 if v == "bool" else r.choice([None, -1.5, 0.5]))
                         for c, v in (A if n == "a" else B).items()} for _ in range(r.randint(1, 4))]
                if place == "inside":
                    t[n].send(rows)
                else:
                    t[n].add(session.import_table(to_arrow(rows, t and (A if n == "a" else B).items()).rename_columns([f"c_{c}" for c in (A if n == "a" else B)])))
                y.stage(**{n: rows})
                y.cycle()
                assert settle(x, lambda: x.clock == y.clock and all(canon(x.read(o)) == canon(y.read(o)) for o in outs), 5), f"seed {seed} {n} {x.clock} {y.clock} {x.lost}"
        x.close()
    assert here if place == "inside" else not here


def test_a_table_that_takes_rows_back_is_refused_when_it_does():
    from deephaven import empty_table  # noqa: F401
    t, good = Ticking({"id": I64, "v": I64}, key="id"), Ticking({"id": I64})
    s, g = rq.source("s", {"id": I64, "v": I64}), rq.source("g", {"id": I64})
    here = DeephavenServer()
    x = App(n=s.agg(n=rq.count(), v=col.v.max()), m=g.agg(n=rq.count())).start("python", "live", s=here.table(t.table, t.names))
    t.send([{"id": 1, "v": 1}])
    assert settle(x, lambda: canon(x.read("n")) == [(1, 1)])
    t.send([{"id": 1, "v": 2}])
    assert settle(x, lambda: bool(x.lost)) and "Declare a key" in str(x.lost["s"])
    assert x.stale == {"n": ["s"]} and canon(x.read("n")) == [(1, 1)]
    x.stage(g=[{"id": 1}])  # the rest goes on
    assert "m" in x.cycle()
    x.close()
    assert good


@pytest.mark.parametrize("end", ["kill", "terminate"])
def test_a_server_that_goes_away(end):
    import subprocess
    import sys
    from pathlib import Path

    import pydeephaven
    pytest.importorskip("pydeephaven_ticking")
    p = subprocess.Popen([sys.executable, str(Path(__file__).with_name("dh_server.py")), "10379"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
    try:
        while not p.stdout.readline().startswith("ready"):
            pass
        s = pydeephaven.Session("localhost", 10379)
        x = App(o=rq.source("t", {"n": I64}).agg(n=col.n.max())).start("python", "live", t=DeephavenServer(s).table(s.time_table(period=20_000_000).view(["n = ii"])))
        assert settle(x, lambda: x.read("o").num_rows == 1)
        getattr(p, end)()
        assert settle(x, lambda: "t" in x.lost), "nobody noticed"
        assert x.stale == {"o": ["t"]} and x.read("o").num_rows == 1
        x.close()
    finally:
        p.kill()


def test_run_and_serve():
    from deephaven import time_table
    src = rq.source("t", {"n": I64})
    for how in ("run", "serve"):
        got = []
        x = App(m=src.agg(n=col.n.max())).listen("m", lambda u, rt: got.append(u.added[0]["n"]) or (len(got) >= 5 and rt.stop())).start("python", "live", t=DeephavenServer().table(time_table("PT0.02s").view(["n = ii"])))
        if how == "run":
            th = threading.Thread(target=x.run)
            th.start()
            th.join(10)
            assert not th.is_alive()
        else:
            asyncio.run(asyncio.wait_for(x.serve(), 10))
        assert len(got) == 5 and got == sorted(got)
        x.close()


def test_staging_from_many_threads():
    s = rq.source("s", {"t": I64, "n": I64})
    seen = Counter()
    x = App(n=s.agg(n=rq.count(), v=col.n.sum()), pairs=s.group_by("t").agg(n=rq.count())).listen("pairs", lambda u, _: seen.update(r["n"] % 2 for r in u.added)).start("python", "live")
    ts = [threading.Thread(target=lambda i=i: [x.stage(s=[{"t": i, "n": k}, {"t": i, "n": k}]) for k in range(200)]) for i in range(4)]
    loop = threading.Thread(target=x.run)
    [t.start() for t in (loop, *ts)]
    [t.join() for t in ts]
    end = time.monotonic() + 10
    while x.read("n").to_pylist() != [{"n": 1600, "v": 4 * 2 * sum(range(200))}] and time.monotonic() < end:
        time.sleep(0.01)
    x.stop()
    loop.join(5)
    assert canon(x.read("n")) == [(1600, 8 * sum(range(200)))] and set(seen) == {0}, "a stage call was split"


def test_other_sources_are_read_once_and_later_outputs_are_checked():
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE q (s, ts, mid)")
    db.executemany("INSERT INTO q VALUES (?, ?, ?)", [("a", 3, 1.0), ("a", 12, 2.0), ("b", 13, 3.0)])
    only = Q.filter(col.s == "a").select("s", "ts")
    x = App(o=only).start("python", "live", quotes=rq.Sql(db, "q"))
    x.cycle()
    assert canon(x.read("o")) == [("a", 3), ("a", 12)]
    x.add("fine", Q.filter(col.s == "a").group_by("s").agg(n=rq.count()))
    assert canon(x.read("fine")) == [("a", 2)]
    for words, q in {"column mid": Q.filter(col.s == "a").select("mid"), "rows other than": Q.select("ts")}.items():
        with pytest.raises(ValueError, match=words):
            x.add("more", q)
    with pytest.raises(TypeError, match="not a source"):
        App(o=only).start("python", "live", rfqs=[])
    y = App(m=MARKS.final(), b=BARS.final()).start("python", "live", rfqs=[{"id": 1, "s": "a", "ts": 1}])
    y.stage(quotes=[{"s": "a", "ts": 3, "mid": 1.0}])
    y.advance(rfqs=None, quotes=None)
    y.cycle()
    assert canon(y.read("m")) == [(1, "a", 1, 1.0)]
    assert R and F64 and pa_schema


def test_a_subscription_that_ends_without_an_error(session):  # noqa: F811
    """The client library returns quietly if the stream just ends. Then it has to be said here."""
    pytest.importorskip("pydeephaven_ticking")
    t = session.time_table(period=20_000_000).view(["n = ii"])
    x = App(o=rq.source("t", {"n": I64}).agg(n=col.n.max())).start("python", "live", t=DeephavenServer(session).table(t))

    class Ended:
        def read_chunk(self):
            raise StopIteration

        def cancel(self):
            pass
    x.feeds[0].handles[0]._reader = Ended()
    assert settle(x, lambda: "ended the subscription" in str(x.lost.get("t")))
    x.close()
