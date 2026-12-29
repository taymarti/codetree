"""What a source is asked for may never change the answer."""
import os
import random
import sqlite3

import pytest
from gen import SOURCES, canon, rel, script

import relq as rq
from relq import F64, I64, STR, col
from relq.data import pa_schema, to_arrow


def serve(r, name, rows, asked):
    """The same rows as plain data, a SQL table, or a service with fixed functions; sometimes chosen at run time."""
    schema = SOURCES[name]["schema"]
    kind = r.choice(["data", "sql", "function", "function"])
    if kind == "data":
        return rows
    if kind == "sql":
        db = sqlite3.connect(":memory:")
        db.execute(f"CREATE TABLE t ({', '.join('c_' + c for c in schema)})")
        db.executemany(f"INSERT INTO t VALUES ({', '.join('?' * len(schema))})", [tuple(None if v != v else v for v in x.values()) for x in rows])
        p = rq.Sql(db, "t", {c: "c_" + c for c in schema})
        return (lambda: p) if r.random() < 0.5 else p
    key, t = r.choice(["k", "g"]), "ts"

    def service(only, start, end):
        out = [x for x in rows if (only is None or x[key] in only) and (start is None or (x[t] is not None and x[t] >= start)) and (end is None or (x[t] is not None and x[t] <= end))]
        asked[0] += only is not None
        asked[1] += start is not None or end is not None
        asked[2] += len(rows) - len(out)
        return to_arrow(out, list(schema.items()))
    return rq.Function(service, only=rq.values(key, None), start=rq.lowest(t, None), end=rq.highest(t, None))


@pytest.mark.parametrize("make", ["any", "two"])
def test_providers_never_change_the_answer(make):
    asked = [0, 0, 0]
    for seed in range(int(os.environ.get("RELQ_FETCH", 800))):
        r = random.Random(seed)
        q = rel(r, r.randint(1, 5)) if make == "any" else two_source(r)
        with rq.open_session(q, "pandas") as ref:
            for ups, dels in script(r, 3):
                keyed = {n for n, x in ref.sources.items() if x.key}
                ref.tick({n: v for n, v in ups.items() if n in ref.sources}, {n: v for n, v in dels.items() if n in keyed})
            want, rows = canon(ref.snapshot()), {n: t.to_pylist() for n, t in ref.tables().items()}
        got = rq.run(q, "live", **{n: serve(r, n, x or pa_schema(SOURCES[n]["schema"].items()).empty_table(), asked) if x else to_arrow([], list(SOURCES[n]["schema"].items())) for n, x in rows.items()})
        assert canon(got) == want, f"seed {seed}\n{q.explain()}"
    print("\nkey requests, time requests, rows not sent:", asked)
    assert all(asked)


def two_source(r):
    """One source joined to another, with random steps on each side, so that keys really are passed."""
    a, b = rq.source("ev", **SOURCES["ev"]), rq.source("kv", SOURCES["kv"]["schema"])
    if r.random() < 0.5:
        a = a.filter(col.n > r.randint(-3, 4))
    if r.random() < 0.3:
        b = b.filter(col.y > r.randint(-4, 4))
    key = r.choice(["k", "g"])
    b = b.select(rk=col(key), rt=col.ts, y=col.y, rb=col.b)
    kind = r.choice(["inner", "left", "asof", "asof", "agg"])
    if kind == "asof":
        b = b.group_by("rk", "rt").agg(v=col.y.sum())  # as-of needs unique (by, on)
        j = a.asof_join(b, on=(col.ts + r.randint(-3, 3), "rt"), by=[(key, "rk")], max_age=r.choice([None, 0, 2, 5]))
    elif kind == "agg":
        j = a.join(b.group_by("rk").agg(v=col.y.max(), n2=rq.count()), on=[(key, "rk")], how="left")
    else:
        j = a.join(b, on=[(key, "rk")], how=kind)
    return j.filter(col.x > r.randint(-4, 2)) if r.random() < 0.4 else j


T = rq.source("t", {"s": STR, "ts": I64, "px": F64})
Q = rq.source("q", {"s": STR, "ts": I64, "mid": F64})
J = T.asof_join(Q, on=(col.ts + 5, "ts"), by="s", take={"m": "mid"}, max_age=3)
TD = [{"s": "a", "ts": 10, "px": 1.0}, {"s": "b", "ts": 20, "px": 2.0}, {"s": None, "ts": 30, "px": 3.0}]
QD = [{"s": "a", "ts": 13, "mid": 5.0}, {"s": "b", "ts": 21, "mid": 6.0}, {"s": "c", "ts": 14, "mid": 7.0}, {"s": "a", "ts": 99, "mid": 8.0}]


def test_filters_do_not_revive_replaced_rows():
    kv = rq.source("kv", {"id": I64, "y": I64}, key="id")
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE t (id, y)")
    db.executemany("INSERT INTO t VALUES (?, ?)", [(1, 5), (1, -5), (2, 3)])
    assert canon(rq.run(kv.filter(col.y > 0), "live", kv=rq.Sql(db, "t"))) == [(2, 3)]


def test_asof_max_age_take_and_offset():
    for e in ("pandas", "polars", "live"):
        assert canon(rq.run(J, e, t=TD, q=QD)) == [(None, 30, 3.0, None), ("a", 10, 1.0, 5.0), ("b", 20, 2.0, None)]


def test_service_gets_keys_and_times():
    seen = {}

    def quotes(symbols, start, end):
        seen.update(symbols=symbols, start=start, end=end)
        return QD
    rq.run(J, "live", t=TD, q=rq.Function(quotes, symbols=rq.values("s"), start=rq.lowest("ts"), end=rq.highest("ts")))
    assert seen == {"symbols": ["a", "b"], "start": 12, "end": 35}


def test_service_is_not_called_when_nothing_can_match():
    rq.run(J.filter(col.px > 100), "live", t=TD, q=QD)
    rq.run(T.filter(col.px > 100).asof_join(Q, on="ts", by="s"), "live", t=TD, q=rq.Function(lambda symbols: 1 / 0, symbols=rq.values("s")))


def test_bad_calls_fail_before_running():
    with pytest.raises(TypeError, match="no data for source"):
        rq.run(J, t=TD)
    with pytest.raises(TypeError, match="not a source"):
        rq.run(J, t=TD, q=QD, quote=QD)
    with pytest.raises(ValueError, match="no column"):
        rq.run(J, t=[{"s": "a", "ts": 1}], q=QD)
    with pytest.raises(ValueError, match="needs 'start'"):
        rq.run(T.asof_join(Q, on="ts", by="s"), t=TD, q=rq.Function(lambda start: QD, start=rq.lowest("ts")))
