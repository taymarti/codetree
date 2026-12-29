"""Whatever a sink accepts, and however often it fails, it ends up holding the output."""
import os
import random
import sqlite3
from collections import Counter

import pyarrow.parquet as pq
import pytest
from gen import SOURCES, canon, rel, script
from test_app import RUNTIMES

import relq as rq
from relq import F64, I64, STR, App, col
from relq.sinks import MODES, key_of, revises


def cell(v):
    return v + 0.0 if isinstance(v, float) else v


def bag(t):
    return Counter(tuple(map(cell, r.values())) for r in t.to_pylist())


class Mirror(rq.Sink):
    """Keeps what it was told, and fails now and then before doing anything."""

    def __init__(self, r, mode, fails):
        self.r, self.mode, self.fails, self.rows, self.log = r, mode, fails, Counter(), []

    def write(self, a, b=None):
        if self.r.random() < self.fails:
            raise OSError("away")
        self.log.append((a.num_rows, b and b.num_rows))
        if self.mode == "replace":
            self.rows = bag(a)
        elif self.mode == "update":
            assert not b.num_columns or not bag(b) & bag(a.select(b.column_names)), "a key both written and deleted"
            for k in (bag(b) | bag(a.select(b.column_names))) if b.num_columns else ([()] if a.num_rows or self.rows else []):
                at = [a.column_names.index(c) for c in b.column_names]
                self.rows = Counter({r: n for r, n in self.rows.items() if tuple(r[i] for i in at) != k})
            self.rows += bag(a)
        else:
            self.rows += bag(a)
            if b is not None:
                assert not bag(b) - self.rows, "removed a row that is not there"
                self.rows -= bag(b)


def modes(q):
    return [m for m in MODES if not (m == "update" and key_of(q.node) is None) and not (m == "append" and revises(q.node))]


@pytest.mark.parametrize("rt", RUNTIMES, ids=lambda r: r[1] or r[0])
def test_sinks_follow_the_app(rt):
    seen = Counter()
    for seed in range(int(os.environ.get("RELQ_SINKS", 80))):
        r = random.Random(seed)
        outs = {f"o{i}": rel(r, r.randint(0, 3)) for i in range(r.randint(1, 3))}
        late = rel(r, r.randint(0, 2))
        to = {o: Mirror(r, r.choice(modes(q)), 0.4) for o, q in outs.items()}
        if rt[0] == "deephaven":
            pytest.importorskip("deephaven_server")
        x = App(**outs).start(*(("python", rt[1]) if rt[1] else ("deephaven",)), to=to)
        for i, (ups, dels) in enumerate(script(r, 6)):
            if i == 3:
                to["late"] = Mirror(r, r.choice(modes(late)), 0.4)
                x.add("late", late, to["late"])
            x.stage(deletes={n: v for n, v in dels.items() if n in x.sources}, **{n: v for n, v in ups.items() if n in x.sources})
            x.cycle()
            for o, s in to.items():
                assert o in x.behind or s.rows == bag(x.read(o)), f"seed {seed} cycle {i} {o} {s.mode}"
            seen["behind"] += bool(x.behind)
        for s in to.values():
            s.fails = 0
        x.cycle()
        assert not x.behind
        for o, s in to.items():
            assert s.rows == bag(x.read(o)), f"seed {seed} {o} {s.mode}"
            seen[s.mode] += bool(s.rows)
        x.close()
    print("\n", dict(seen))
    assert all(seen[m] for m in (*MODES, "behind"))


def test_random_results_in_sql():
    """Once and live, with null keys, into a table that also holds rows of someone else."""
    hits = 0
    for seed in range(int(os.environ.get("RELQ_SINKS", 80)) * 3):
        r = random.Random(seed)
        q = rel(r, r.randint(1, 3))
        key = key_of(q.node)
        mode = r.choice(["update"] * bool(key) + ["replace"] + ["append"] * (not revises(q.node)))
        db = sqlite3.connect(":memory:")
        db.execute(f"CREATE TABLE t ({', '.join('c_' + c for c in q.schema)})")
        sink = rq.SqlTable(db, "t", {c: "c_" + c for c in q.schema}, mode)
        x = App(o=q).start(to={"o": sink})
        fix = lambda rows: Counter(tuple((None if v is None else bool(v)) if t == "bool" else cell(v) for v, t in zip(row, q.schema.values())) for row in rows)  # noqa: B023, E731
        for ups, dels in script(r, 4):
            x.stage(deletes={n: v for n, v in dels.items() if n in x.sources}, **{n: v for n, v in ups.items() if n in x.sources})
            x.cycle()
            assert not x.behind, x.behind
            assert fix(db.execute("SELECT * FROM t")) == bag(x.read("o")), f"seed {seed} {mode}"
        hits += mode == "update" and any(None in k for k in db.execute(f"SELECT {', '.join('c_' + k for k in key)} FROM t"))
        if mode != "append":  # writing the same result again changes nothing
            x.ways["o"].push(list(bag(x.read("o")).elements()), ())
            x.cycle()
            assert fix(db.execute("SELECT * FROM t")) == bag(x.read("o"))
    assert hits


T = rq.source("t", {"id": I64, "s": STR, "v": F64})
Q = rq.source("q", {"s": STR, "ts": I64, "mid": F64})
TOTAL = T.group_by("s").agg(v=col.v.sum())
ROWS = [{"id": 1, "s": "a", "v": 1.0}, {"id": 2, "s": "a", "v": 2.0}, {"id": 3, "s": "b", "v": 4.0}]


def never(*_):
    raise AssertionError("a source was read before the sinks were checked")


def test_mistakes_are_found_before_anything_is_read(tmp_path):
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE totals (s, v)")
    bad = {
        "guarantees none": (T, rq.SqlTable(db, "totals")),
        "nosuch": (TOTAL, rq.SqlTable(db, "nosuch")),
        "no such column": (TOTAL, rq.SqlTable(db, "totals", {"v": "amount"})),
        "no folder": (TOTAL, rq.File(tmp_path / "gone" / "x.csv")),
        "not a sink": (TOTAL, print),
        "single row": (T.agg(n=rq.count()), rq.SqlTable(db, "totals", {"n": "v"})),
    }
    for words, (q, sink) in bad.items():
        with pytest.raises((ValueError, TypeError), match=words):
            rq.run(q, to=sink, t=never)
    with pytest.raises(TypeError, match="no output"):
        rq.run(App(a=TOTAL), to={"b": rq.Send(print)}, t=never)


def test_appending_needs_results_that_are_never_revised():
    log = rq.Send(lambda _: None, "append")
    for words, q in {"totals by s": TOTAL, "as-of match": T.asof_join(Q, on=("id", "ts"), by="s"), "left join": T.join(Q.group_by("s").agg(), on="s", how="left"),
                     "replaces rows": rq.source("k", {"s": STR}, key="s")}.items():
        with pytest.raises(ValueError, match=words):
            App(o=q).start(to={"o": log})
    App(o=T.filter(col.v > 1).join(Q, on="s"), names=T.group_by("s").agg()).start(to={"o": log, "names": log})
    rq.run(TOTAL, to=log, t=ROWS)  # a one-off result is never revised


def test_a_declared_key_is_checked():
    got = []
    x = App(o=T.keyed("id")).start(to={"o": rq.Send(lambda a, b: got.append((a.num_rows, b.num_rows)), "update")})
    x.stage(t=ROWS)
    x.cycle()
    x.stage(t=[{"id": 3, "s": "z", "v": 0.0}])
    x.cycle()
    assert got == [(3, 0)] and "id = 3 is declared" in str(x.behind["o"])
    with pytest.raises(ValueError, match="has 2 rows"):
        rq.run(T.keyed("s"), to=rq.Send(print, "update"), t=ROWS)


def test_one_run_several_outputs(tmp_path):
    asked = []

    def rows():
        asked.append(1)
        return ROWS
    app, sent = App(total=TOTAL, big=T.filter(col.v > 1), n=T.agg(n=rq.count())), []
    left = rq.run(app, "live", to={"total": rq.File(tmp_path / "x.parquet"), "big": rq.Send(lambda a, r: sent.append((canon(a), r.num_rows)))}, t=rows)
    assert canon(pq.read_table(tmp_path / "x.parquet")) == canon(rq.run(TOTAL, t=ROWS)) and asked == [1]
    assert canon(left["n"]) == [(3,)] and list(left) == ["n"] and sent == [([(2, "a", 2.0), (3, "b", 4.0)], 0)]
    assert os.listdir(tmp_path) == ["x.parquet"] and os.stat(tmp_path / "x.parquet").st_mode & 0o044


def test_outputs_together_equal_outputs_alone():
    for seed in range(150):
        r = random.Random(seed)
        outs = {f"o{i}": rel(r, r.randint(0, 4)) for i in range(3)}
        rows = {}
        for ups, _ in script(r, 1):
            rows = {n: ups.get(n) or [] for n in SOURCES}
        rows = {n: rq.run(rq.source(n, SOURCES[n]["schema"]), **{n: v}) for n, v in rows.items()}
        used = {n: {s.name for s in q.plan().sources} for n, q in outs.items()}
        got = rq.run(App(**outs), "live", **{n: rows[n] for n in set().union(*used.values())})
        for n, q in outs.items():
            assert canon(got[n]) == canon(rq.run(q, "live", **{s: rows[s] for s in used[n]})), f"seed {seed} {n}"


def test_nothing_is_written_when_a_result_fails():
    sent = []
    twice = [{"s": "a", "ts": 1, "mid": 1.0}] * 2  # not unique per (s, ts)
    with pytest.raises(Exception, match="(?i)unique|duplicate"):
        rq.run(App(ok=TOTAL, bad=T.asof_join(Q, on=("id", "ts"), by="s")), to={"ok": rq.Send(sent.append, "replace")}, t=ROWS, q=twice)
    assert not sent


def test_a_failed_write_leaves_sql_as_it_was():
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE t (s, v CHECK (v < 5))")
    x = App(o=TOTAL).start(to={"o": rq.SqlTable(db, "t")})
    x.stage(t=ROWS)
    x.cycle()
    x.stage(t=[{"id": 9, "s": "a", "v": 100.0}, {"id": 9, "s": "c", "v": 1.0}])
    x.cycle()
    assert "o" in x.behind and sorted(db.execute("SELECT * FROM t")) == [("a", 3.0), ("b", 4.0)]
    x.stage(t=[{"id": 9, "s": "a", "v": -100.0}])
    x.cycle()
    assert not x.behind and sorted(db.execute("SELECT * FROM t")) == [("a", 3.0), ("b", 4.0), ("c", 1.0)]
