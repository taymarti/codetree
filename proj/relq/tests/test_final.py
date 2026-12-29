"""final(): a row comes out once, never goes back, and is what the full data would have given."""
import os
import random
import sqlite3
from collections import Counter

import pytest
from gen import SOURCES, canon, rel
from test_app import RUNTIMES, start

import relq as rq
from relq import BOOL, F64, I64, STR, App, col, ir

A = {"k": STR, "g": I64, "ts": I64, "x": F64, "b": BOOL}
B = {"k": STR, "g": I64, "at": I64, "y": F64}


def leaf(r):
    if r.random() < 0.5:
        return rq.source("a", A, time="ts", late=2)
    return rq.source("b", B, time="at", late=0)


def timed(r, depth):
    """Random queries in which times mostly survive. Returns the relation and its columns that hold times."""
    if depth == 0:
        q = leaf(r)
        return q, [c for c in ("ts", "at") if c in q.schema]
    q, times = timed(r, depth - 1)
    s, t = q.schema, r.choice(times) if times else None
    keys = [c for c in s if s[c] != F64 and c not in times]
    nums = [c for c in s if s[c] in (I64, F64)]
    op = r.choice(["filter", "select", "agg", "agg", "asof", "asof", "join", "left", "union", "final"])
    if not nums:
        return q, times
    tag = f"_{depth}{r.randint(0, 10**9)}"
    if op == "filter":
        c = r.choice(nums)
        return q.filter((col(c) > r.randint(-2, 3)) | (col(c).is_null() if r.random() < 0.3 else col(c) < -1)), times
    if op == "select" and t:
        keep = [c for c in s if r.random() < 0.8]
        e = r.choice([col(t) + r.randint(-4, 9), col(t) - 3, col(t).bucket(r.choice([2, 5])), (col(t) + 1).bucket(4) + 2, 7 + col(t)])
        return q.select(*keep, **{"t" + tag: e}), [c for c in times if c in keep] + ["t" + tag]
    if op == "agg":
        by = r.sample(keys, min(len(keys), r.randint(0, 1))) + ([t] if t and r.random() < 0.9 else [])
        if not by:
            return q, times
        c = r.choice(nums)
        aggs = {"n" + tag: rq.count(), "m" + tag: r.choice([col(c).max(), col(c).sum(), col(c).min()])} if r.random() < 0.85 else {}
        return q.group_by(*by).agg(**aggs), [c for c in times if c in by]
    if op == "final":
        try:
            return q.final(), times
        except ValueError:
            return q, times
    o, ot = timed(r, r.randint(0, depth - 1))
    if op == "union":
        if r.random() < 0.5 and t and ot:  # two branches whose times relate differently to the result
            both = [q.select(k=col(r.choice(times)), v=col(t) + 1), o.select(k=col(r.choice(ot)) - 2, v=col(r.choice(ot)))]
            return both[0].union(both[1]), ["k", "v"]
        return q.union(q.filter(col(r.choice(nums)) > 0)), times
    o = o.select(**{f"{c}{tag}": col(c) for c in o.schema})
    ot, os_ = [f"{c}{tag}" for c in ot], o.schema
    pairs = [(x, y) for x in keys for y in os_ if s[x] == os_[y] and y not in ot]
    if op == "asof":
        if not t or not ot:
            return q, times
        by, on = r.sample(pairs, min(len(pairs), r.randint(0, 1))), r.choice(ot)
        v = r.choice([c for c in os_ if os_[c] in (I64, F64)])
        o = o.group_by(*[y for _, y in by], on).agg(**{"sum" + tag: col(v).sum()})
        return q.asof_join(o, on=(col(t) + r.randint(-2, 6), on), by=by, max_age=r.choice([None, 3])), times
    on = r.sample(pairs, min(len(pairs), 1)) + ([(t, r.choice(ot))] if t and ot and r.random() < 0.7 else [])
    if not on:
        return q, times
    return q.join(o, on=on, how="inner" if op == "join" else "left"), times + ([c for c in ot if c not in {y for _, y in on}] if op == "join" else [])


def bag(t):
    return Counter(map(tuple, canon(t)))


@pytest.mark.parametrize("rt", RUNTIMES, ids=lambda r: r[1] or r[0])
def test_final_rows_stay(rt):
    seen = Counter()
    for seed in range(int(os.environ.get("RELQ_FINAL", 250))):
        r = random.Random(seed)
        try:
            q = (timed(r, r.randint(1, 4))[0] if seed % 5 else rel(r, r.randint(1, 3))).final()
        except ValueError as e:
            assert "never become final" in str(e)
            seen["refused"] += 1
            continue
        raw = q
        while isinstance(raw.node, ir.Final):
            raw = rq.Rel(raw.node.input)
        x = start(App(o=q, raw=raw).on_late(lambda *_: None), rt)
        # The same without keeping anything, which only has changes to show for it.
        y = App(o=q, raw=raw).on_late(lambda *_: None).start("python", rt[1], keep=False) if rt[1] == "live" else None
        for s in (n for n in x.sources if n in ("a", "b")):
            x.lateness[s] = (r.choice([0, 1, 3]), r.choice(["drop", "drop", "move"]))
        kept, now, out = {n: [] for n in x.sources if not n.endswith("@clock")}, 0, Counter()
        slim: Counter = Counter()
        if kept.keys() & SOURCES.keys():
            x.close()
            continue  # sources without a time: only the refusal is of interest
        for cycle in range(9):
            now += r.randint(0, 4)
            before = dict(x.clock)
            for n in kept:
                rows = [{c: (now + r.randint(-4, 1) if c in ("ts", "at") else r.choice([None, "u", "v"]) if t == STR else r.choice([None, 0, 1, 2]) if t == I64 else r.random() < 0.5 if t == BOOL else r.choice([None, -1.5, 0.5, 2.0]))
                         for c, t in (A if n == "a" else B).items()} for _ in range(r.randint(0, 4))]
                x.stage(**{n: rows})
                tc = "ts" if n == "a" else "at"
                for row in rows:
                    if row[tc] >= before[n]:
                        kept[n].append(row)
                    elif x.lateness[n][1] == "move":
                        kept[n].append(row | {tc: before[n]})
                        seen["moved"] += 1
                    else:
                        seen["dropped"] += 1
            if r.random() < 0.1:
                x.advance(**{r.choice(list(kept)): now - 1})
            if cycle == 5:
                x.add("late", q)  # an output that joins later knows the clocks
            if y:
                y.lateness, y.moves, y.staged = dict(x.lateness), dict(x.moves), list(x.staged)
            u = x.cycle().get("o")
            if y:
                v = y.cycle()
                assert not y.failed, (seed, y.failed)
                slim += Counter(map(tuple, canon(_table(v["o"].added, q)))) if "o" in v else {}
                assert bag(y.read("raw")) == bag(x.read("raw"))
            assert not x.failed, x.failed
            if u:
                assert not u.removed, f"seed {seed}: took back {u.removed}\n{q.explain()}"
                out += Counter(map(tuple, canon(_table(u.added, q))))
            clocks = {n: x.clock[n] for n in kept}
            want = bag(rq.run(q, until=clocks, **{n: _table(v, None, n) for n, v in kept.items()}))
            assert out == want == bag(x.read("o")), f"seed {seed} cycle {cycle} {clocks}\n{q.explain()}"
            assert bag(x.read("raw")) == bag(rq.run(raw, until=clocks, **{n: _table(v, None, n) for n, v in kept.items()})), f"seed {seed} cycle {cycle} raw\n{q.explain()}"
            assert not y or slim == out
            if cycle >= 5:
                assert bag(x.read("late")) == want
        if y:
            for name in ("o", "raw"):
                seen["held"] += y.units[name].held()["rows"] + y.units[name].held()["index"]
                seen["held, keeping"] += x.units[name].held()["rows"] + x.units[name].held()["index"]
        seen["early"] += sum(out.values())
        x.advance(**dict.fromkeys(kept))
        x.cycle()
        want = bag(rq.run(q, **{n: _table(v, None, n) for n, v in kept.items()}))
        assert bag(x.read("o")) == want and not out - want, f"seed {seed} at the end\n{q.explain()}"
        seen["at the end"] += sum((want - out).values())
        seen["queries"] += 1
        x.close()
    print("\n", dict(seen))
    assert all(seen[k] for k in ("refused", "moved", "dropped", "early", "at the end", "queries"))


def _table(rows, q, name=None):
    from relq.data import to_arrow
    return to_arrow(rows, q.node.schema if q else list((A if name == "a" else B).items()))


R = rq.source("rfqs", {"id": I64, "s": STR, "ts": I64}, time="ts", late=0)
Q = rq.source("quotes", {"s": STR, "ts": I64, "mid": F64}, time="ts", late=2)
MARKS = R.asof_join(Q, on=(col.ts + 10, "ts"), by="s", take={"m": "mid"})
BARS = Q.select("s", "mid", bar=col.ts.bucket(10)).group_by("s", "bar").agg(hi=col.mid.max(), n=rq.count())


@pytest.fixture(params=RUNTIMES, ids=lambda r: r[1] or r[0])
def rt(request):
    return lambda app, **kw: app.start(request.param[0], *filter(None, request.param[1:]), **kw)


def quote(ts, mid, s="a"):
    return [{"s": s, "ts": ts, "mid": mid}]


def test_a_markout_is_logged_once(rt):
    log, met = [], []
    app = App(m=MARKS.final()).on_late(lambda s, rows, _: met.append((s, rows)))
    x = rt(app, to={"m": rq.Send(lambda t: log.extend(t.to_pylist()), "append")})
    x.stage(rfqs=[{"id": 1, "s": "a", "ts": 100}], quotes=quote(100, 1.0))
    x.cycle()
    for ts, mid in ((109, 2.0), (112, 3.0)):  # at 112 a quote for 110 may still come
        x.stage(quotes=quote(ts, mid))
        x.cycle()
    assert log == []
    x.stage(quotes=quote(110, 2.5) + quote(113, 4.0))
    x.cycle()
    want = [{"id": 1, "s": "a", "ts": 100, "m": 2.5}]
    assert log == want and x.clock == {"rfqs": 100, "quotes": 111}
    x.stage(quotes=quote(110, 9.9))
    x.cycle()
    assert log == want and met == [("quotes", quote(110, 9.9))] and x.late == {"quotes": 1}


def test_bars_and_late_ticks(rt):
    for how, second in (("drop", 1), ("move", 2)):
        x = rt(App(b=BARS.final()), late={"quotes": (0, how)})
        x.stage(quotes=quote(5, 1.0))
        x.cycle()
        assert x.read("b").num_rows == 0
        x.stage(quotes=quote(11, 2.0))
        x.cycle()
        assert canon(x.read("b")) == [("a", 0, 1.0, 1)]
        x.stage(quotes=quote(9, 7.0))  # belongs to the closed bar
        x.cycle()
        x.advance(quotes=20)  # a heartbeat closes a bar without a quote
        assert canon(x.cycle()["b"] and x.read("b")) == [("a", 0, 1.0, 1), ("a", 10, 7.0 if second == 2 else 2.0, second)]


def test_what_a_row_waits_for():
    line = lambda q: q.final().explain().split("\n")[-1].split(": ", 1)[1]  # noqa: E731
    assert line(MARKS) == "once quotes is past ts + 10"
    assert line(BARS) == "once quotes is past bar + 9"
    assert line(R) == "at once"
    five = MARKS.select("m", five=col.ts.bucket(5)).group_by("five").agg(m=col.m.mean())
    assert line(five) == "once rfqs is past five + 4 and quotes is past five + 14"
    k = rq.source("ref", {"s": STR, "w": F64}, key="s")
    for words, q in {"replace rows at any time": MARKS.join(k, on="s"), "has no last row": MARKS.group_by("s").agg(n=rq.count()),
                     "declares no time": R.asof_join(rq.source("u", {"t": I64, "z": F64}), on=("ts", "t")), "still find a match": R.join(Q.select("s", "mid"), on="s", how="left"),
                     "doesn't follow the time": R.asof_join(rq.source("w", {"t": I64, "u": I64, "z": F64}, time="t"), on=("ts", "u"), take=["z"])}.items():
        with pytest.raises(ValueError, match=words):
            q.final()


def test_declarations_and_misuse(tmp_path):
    with pytest.raises(TypeError, match="time must be"):
        rq.source("x", {"t": F64}, time="t")
    with pytest.raises(TypeError, match="time must be"):
        rq.source("x", {"t": I64}, key="t", time="t")
    with pytest.raises(ValueError, match="late needs"):
        rq.source("x", {"t": I64}, late=3)
    with pytest.raises(TypeError, match="needs a clock"):
        rq.open_session(BARS.final(), "pandas")
    x = App(b=BARS).start()
    with pytest.raises(ValueError, match="null in its time"):
        x.stage(quotes=quote(None, 1.0))
    with pytest.raises(KeyError):
        x.stage(**{"quotes@clock": []})
    with pytest.raises(TypeError, match="until"):
        rq.run(BARS.final(), until={"rfqs": 3}, quotes=[])


def test_a_run_over_unfinished_data():
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE q (s, ts, mid)")
    db.executemany("INSERT INTO q VALUES (?, ?, ?)", [("a", 3, 1.0), ("a", 12, 2.0), ("a", 21, 3.0)])
    src = rq.Sql(db, "q")
    assert rq.run(BARS.final(), quotes=src).num_rows == 3
    assert canon(rq.run(BARS.final(), "live", until=20, quotes=src)) == [("a", 0, 1.0, 1), ("a", 10, 2.0, 1)]
    assert rq.run(BARS.final(), until=19, quotes=src).num_rows == 1


def test_the_later_of_two_unrelated_times_counts(rt):
    """Two markouts in one row, each waiting for the same quotes, up to times that have nothing to do with each other."""
    other = rq.source("hedges", {"id": I64, "s": STR, "ts": I64}, time="ts", late=0)
    a = MARKS.select("id", first=col.ts, m1=col.m)
    b = other.asof_join(Q, on=(col.ts + 1, "ts"), by="s", take={"m2": "mid"}).select("id", second=col.ts, m2=col.m2)
    x = rt(App(o=a.join(b, on="id").final()))
    x.stage(rfqs=[{"id": 1, "s": "a", "ts": 10}, {"id": 2, "s": "a", "ts": 20}], hedges=[{"id": 1, "s": "a", "ts": 25}, {"id": 2, "s": "a", "ts": 21}])
    x.cycle()
    seen = []
    for ts in range(18, 36):
        x.stage(quotes=quote(ts, float(ts)))
        if "o" in (u := x.cycle()):
            assert not u["o"].removed
            seen += [(ts, r["id"], r["m1"], r["m2"]) for r in u["o"].added]
    # id 1 waits for quotes up to max(20, 26), id 2 up to max(30, 22), and quotes may be 2 late
    assert seen == [(29, 1, 20.0, 26.0), (33, 2, 30.0, 22.0)]


def test_joining_a_keyed_table(rt):
    """Such a join has at most one match, and Deephaven has a step of its own for it."""
    ref = rq.source("ref", {"s": STR, "w": I64}, key="s")
    x = rt(App(inner=Q.join(ref, on="s"), left=Q.join(ref, on="s", how="left")))
    x.stage(quotes=quote(1, 1.0) + quote(1, 2.0, "b") + quote(1, 3.0, None), ref=[{"s": "a", "w": 5}])
    x.cycle()
    assert canon(x.read("inner")) == [("a", 1, 1.0, 5)]
    assert canon(x.read("left")) == [(None, 1, 3.0, None), ("a", 1, 1.0, 5), ("b", 1, 2.0, None)]
    x.stage(ref=[{"s": "b", "w": 6}, {"s": "a", "w": 7}])
    x.cycle()
    assert canon(x.read("inner")) == [("a", 1, 1.0, 7), ("b", 1, 2.0, 6)]
    x.stage(deletes={"ref": [{"s": "a"}]})
    x.cycle()
    assert canon(x.read("inner")) == [("b", 1, 2.0, 6)] and x.read("left").num_rows == 3


def test_forgetting_while_sources_drift_apart():
    """The engine that forgets, against the reference, with one source far ahead of the other."""
    held = 0
    twice = Q.select("s", at=col.ts.bucket(4), mid=col.mid).group_by("s", "at").agg(m=col.mid.max(), n=rq.count()).filter(col.n < 2)
    queries = {
        "direct": R.asof_join(Q, on=(col.ts + 2, "ts"), by="s", take={"m": "mid"}),
        "vanishing": R.asof_join(twice, on=(col.ts + 2, "at"), by="s", take=["m"]),  # a right row goes when a second tick arrives
        "last": R.asof_join(R.select("s", "ts", prev=col.id).group_by("s", "ts").agg(prev=col.prev.max()), on=(col.ts - 1, "ts"), by="s"),
        "left": R.join(twice.select("s", "at", "m"), on=[("s", "s"), ("ts", "at")], how="left"),
        "inner": twice.select("s", "at", "m").join(R, on=[("s", "s"), ("at", "ts")]),
        "filtered": R.filter(col.id < 5).asof_join(Q.filter(col.mid < 5), on=(col.ts + 2, "ts"), by="s", take={"m": "mid"}),
        "union": R.select("s", "ts").union(Q.select("s", ts=col.ts + 3)).group_by("s", "ts").agg(n=rq.count()),
    }
    for seed in range(int(os.environ.get("RELQ_FINAL", 250)) // 4):
        r = random.Random(seed)
        x = App(**queries, **{f"{n}_final": q.final() for n, q in queries.items()}).on_late(lambda *_: None).start("python", "live", keep=False)
        x.lateness = {"rfqs": (r.choice([0, 3, 8]), "drop"), "quotes": (r.choice([0, 3, 8]), "drop")}
        kept, times, once, lag = {"rfqs": [], "quotes": []}, set(), {n: Counter() for n in queries}, r.choice([0, 0, 6, 15])
        for i in range(14):
            for n, now in (("rfqs", 2 * i), ("quotes", 2 * i - lag) if seed % 2 else ("quotes", 2 * i + lag)):
                rows = [{"s": r.choice(["a", "b"]), "ts": now + r.randint(-5, 2)} | ({"id": r.randint(0, 9)} if n == "rfqs" else {"mid": float(r.randint(0, 9))}) for _ in range(r.randint(0, 3))]
                rows = [w for w in rows if w["ts"] >= x.clock[n] and (n == "rfqs" or (w["s"], w["ts"]) not in times and not times.add((w["s"], w["ts"])))]
                x.stage(**{n: rows})
                kept[n] += rows
            u = x.cycle()
            assert not x.failed, (seed, x.failed)
            data = {n: v or _empty(n) for n, v in kept.items()}
            for n, q in queries.items():
                mine = {s.name: data[s.name] for s in q.plan().sources}
                assert canon(x.read(n)) == canon(rq.run(q, "polars", **mine)), f"seed {seed} cycle {i} {n}"
                if f"{n}_final" in u:
                    assert not u[f"{n}_final"].removed
                    once[n] += Counter(map(tuple, canon(_table(u[f"{n}_final"].added, q))))
                assert once[n] == bag(rq.run(q.final(), "polars", until={s: x.clock[s] for s in mine}, **mine)), f"seed {seed} cycle {i} {n} final"
        x.advance(rfqs=None, quotes=None)
        x.cycle()
        for n in queries:  # everything is over, so all that may be left is the last right row of each key
            h = x.units[f"{n}_final"].held()
            assert h["waiting"] == 0 and h["rows"] <= 6 and h["index"] <= 6, (n, h)
            held += h["rows"]
    assert held


def test_memory_stays_flat_when_the_newest_row_is_always_open():
    """Quotes grouped first, and looked up ahead of time: found with bench/feeds.py."""
    last = Q.group_by("s", "ts").agg(m=col.mid.max())
    x = App(m=R.asof_join(last, on=(col.ts + 20, "ts"), by="s").final()).start("python", "live", keep=False)
    most = 0
    for i in range(600):
        x.stage(quotes=quote(i, 1.0) + quote(i, 2.0, "b"), rfqs=[{"id": i, "s": "a", "ts": i}])
        x.cycle()
        if i > 100:
            most = max(most, sum(x.units["m"].held().values()))
    assert most < 300, most


def _empty(name):
    from relq.data import pa_schema
    return pa_schema({"rfqs": R, "quotes": Q}[name].node.schema).empty_table()
