"""Datasets and bindings: who supplies which rows, and what is refused."""
import random
import sqlite3
from collections import Counter

import pytest
from gen import canon

import relq as rq
from relq import F64, I64, STR, col, count, datasets
from relq.datasets import KNOWN, Catalog, Gap, dataset

NOON = 1_200


@pytest.fixture(autouse=True)
def fresh():
    KNOWN.clear()


def quotes(**kw):
    return dataset("quotes", {"sym": STR, "ts": I64, "mid": F64}, time="ts", late=5, owner="rates data", **kw)


def rows(a, b, step=10, syms=("X", "Y")):
    return [{"sym": s, "ts": t, "mid": float(t % 97)} for t in range(a, b, step) for s in syms]


def db(data, table="QUOTE_HIST"):
    c = sqlite3.connect(":memory:")
    c.execute(f"create table {table}(TICKER text, TSTAMP integer, PX real)")
    c.executemany(f"insert into {table} values(?,?,?)", [(r["sym"], r["ts"], r["mid"]) for r in data])
    return rq.Sql(c, table, {"sym": "TICKER", "ts": "TSTAMP", "mid": "PX"})


def test_one_query_over_two_places_with_overlap():
    q, every = quotes(), rows(0, 2_000)
    sql = db([r for r in every if r["ts"] < NOON + 300])  # overlaps with what the plant has
    here = Catalog().bind(q, sql, "history", until=NOON).bind(q, [r for r in every if r["ts"] >= NOON - 300], "plant", since=NOON)
    bars = q.group_by("sym").agg(n=count(), total=col.mid.sum())
    log = []
    got = here.run(bars, log=log.append)
    assert canon(got) == canon(rq.run(bars, quotes=every))
    assert "ts < 1200" in "\n".join(log).replace('t."TSTAMP" < ?', "")  # the database was asked for its part only
    assert '"TSTAMP" <' in sql.last


def test_only_bindings_that_matter_are_read():
    q = quotes()
    def never():
        raise AssertionError("read although the query doesn't need it")
    here = Catalog().bind(q, rows(0, NOON), "history", until=NOON).bind(q, never, "plant", since=NOON)
    assert here.run(q.filter(col.ts < 1000)).num_rows == 200
    assert here.run(q.filter(col.ts.bucket(100) == 1100)).num_rows == 20
    with pytest.raises(AssertionError):
        here.run(q)


def test_a_bucket_needs_all_of_its_times():
    q = quotes()
    here = Catalog().bind(q, rows(0, 1150), "history", until=1150)
    assert here.run(q.filter(col.ts.bucket(100) <= 1000)).num_rows == 220
    with pytest.raises(Gap, match="from 1150 until 1200"):
        here.run(q.filter(col.ts.bucket(100) == 1100))
    with pytest.raises(Gap, match="from 1150 until 1200"):
        here.run(bars_of(q).filter(col.bar == 1100))


def test_a_gap_is_refused_before_anything_is_read_and_can_be_accepted():
    q, read = quotes(), []
    here = Catalog().bind(q, lambda: read.append(1) or rows(0, 1000), "history", until=1000).bind(q, lambda: read.append(1) or rows(NOON, 2000), "plant", since=NOON)
    n = q.agg(n=count())
    with pytest.raises(Gap, match=r"nothing covers it from 1000 until 1200\. Bindings: history \(before 1000\), plant \(from 1200 on\)"):
        here.run(n)
    assert not read
    assert here.run(q.filter(col.ts < 1000).agg(n=count())).to_pylist() == [{"n": 200}]
    log = []
    assert here.run(n, allow_partial=True, log=log.append).to_pylist() == [{"n": 200 + 160}]
    assert any(x.startswith("PARTIAL") for x in log)


def test_coverage_by_value():
    q = quotes()
    here = Catalog().bind(q, rows(0, 100, syms="AB"), "one", only={"sym": ["A", "B"]}).bind(q, rows(0, 100, syms="BC"), "two", only={"sym": ["B", "C"]}, until=50)
    assert Counter(r["sym"] for r in here.run(q.filter((col.ts < 50) & col.sym.is_in("ABC"))).to_pylist()) == {"A": 5, "B": 5, "C": 5}
    with pytest.raises(Gap, match=r"from 50 on, sym = 'C'"):
        here.run(q.filter(col.sym == "C"))
    with pytest.raises(Gap, match="other than"):
        here.run(q.filter(col.ts < 50))
    here.bind(q, rows(0, 100, syms="CZ") + [{"sym": None, "ts": 60, "mid": 1.0}], "rest")  # nobody claimed null, so it belongs here
    assert Counter(r["sym"] for r in here.run(q).to_pylist()) == {"A": 10, "B": 10, "C": 10, "Z": 10, None: 1}


def test_joins_narrow_what_is_needed():
    q = quotes()
    trades = dataset("trades", {"id": I64, "sym": STR, "at": I64}, key="id")
    here = Catalog().bind(q, rows(0, NOON), "history", until=NOON).bind(trades, [{"id": 1, "sym": "X", "at": 500}, {"id": 2, "sym": "Y", "at": 1500}])
    late = q.select("sym", "mid", at=col.ts)
    early = trades.filter(col.at < 1000)
    assert here.run(early.join(late, on=["sym", "at"])).num_rows == 1
    with pytest.raises(Gap):
        here.run(trades.join(late, on=["sym", "at"]))
    assert here.run(early.asof_join(q, on=("at", "ts"), by="sym")).num_rows == 1  # nothing after 1000 can match
    with pytest.raises(Gap):
        here.run(trades.asof_join(q, on=("at", "ts"), by="sym"))


def test_the_binding_translates():
    q = quotes(units={"mid": "price points"})
    raw = rq.source("ticks", {"RIC": STR, "ms": I64, "bid32": F64, "ask32": F64})
    via = raw.select(sym=col.RIC, ts=col.ms - 100, mid=(col.bid32 + col.ask32) / 64)
    data = [{"RIC": "TY", "ms": 1100, "bid32": 32.0, "ask32": 96.0}]
    here = Catalog().bind(q, {"ticks": data}, via=via)
    assert here.run(q).to_pylist() == [{"sym": "TY", "ts": 1000, "mid": 2.0}]
    with pytest.raises(TypeError, match="via has the columns"):
        Catalog().bind(q, {"ticks": data}, via=raw)
    with pytest.raises(TypeError, match="via reads"):
        Catalog().bind(q, {"tocks": data}, via=via)


def bars_of(q, width=100):
    return q.select("sym", "mid", bar=col.ts.bucket(width)).group_by("sym", "bar").agg(n=count(), total=col.mid.sum())


def test_a_derived_dataset_is_computed_read_or_both():
    q, every = quotes(), rows(0, 2_000)
    bars = dataset("bars", define=bars_of(q), time="bar", key=("sym", "bar"))
    here = Catalog().bind(q, every)
    want = canon(here.run(bars))
    assert len(want) == 40
    record = here.record(bars, until=1000)
    done = [r for r in here.run(bars).to_pylist() if r["bar"] < 1000]
    marked = [{**r, "n": -r["n"]} for r in done]  # to see where rows come from
    both = Catalog().bind(q, every).bind(bars, marked, "stored", record=record).compute(bars)
    got = both.run(bars).to_pylist()
    assert sorted(r["bar"] for r in got if r["n"] < 0) == sorted(r["bar"] for r in done) and len(got) == 40
    assert "computed, where (bar >= 1000)" in both.explain(bars)
    assert not any(x.startswith("quotes") for x in both.explain(bars.filter(col.bar < 500)).split("\n"))
    only = Catalog().bind(bars, done, "stored", record=record)
    with pytest.raises(Gap):
        only.run(bars)


def test_a_table_with_another_meaning_is_refused():
    q = quotes()
    bars = dataset("bars", define=bars_of(q), time="bar", key=("sym", "bar"))
    record, old = Catalog().record(bars), bars.meaning
    with pytest.raises(ValueError, match="vouches"):
        Catalog().bind(bars, [])
    wide = dataset("bars", define=bars_of(q, 200), time="bar", key=("sym", "bar"))
    with pytest.raises(ValueError, match="another definition"):
        Catalog().bind(wide, [], record=record)
    q2 = quotes(units={"mid": "yield"})  # the meaning of an input is part of the meaning
    assert dataset("bars", define=bars_of(q2), time="bar", key=("sym", "bar")).meaning != old
    quotes()
    again = dataset("bars", define=bars_of(quotes()), time="bar", key=("sym", "bar"))
    assert again.meaning == old
    Catalog().bind(again, [], vouched_by="ops")


def test_compare_finds_rows_that_differ():
    q = quotes()
    bars = dataset("bars", define=bars_of(q), time="bar", key=("sym", "bar"))
    here = Catalog().bind(q, rows(0, 500))
    good = here.run(bars).to_pylist()
    here.bind(bars, good, "table", vouched_by="me", until=500)
    assert here.compare(bars, "table", engine="pandas") == (Counter(), Counter())
    good[3]["n"] += 1
    a, b = here.compare(bars, "table", engine="pandas")
    assert len(a) == len(b) == 1


def test_keys_and_times():
    pos = dataset("positions", {"book": STR, "ts": I64, "qty": I64}, key="book", time="ts")
    with pytest.raises(ValueError, match="rows on both sides"):
        Catalog().bind(pos, [], until=5)
    with pytest.raises(ValueError, match="key columns"):
        Catalog().bind(pos, [], only={"ts": [1]})
    here = Catalog().bind(pos, [{"book": "A", "ts": 1, "qty": 1}], only={"book": ["A"]}).bind(pos, [{"book": "A", "ts": 2, "qty": 9}, {"book": "B", "ts": 2, "qty": 2}])
    assert canon(here.run(pos.select("book", "qty"))) == [("A", 1), ("B", 2)]


def test_history_then_live_in_one_running_app():
    q, every = quotes(), rows(0, 2_000)
    here = Catalog().bind(q, db([r for r in every if r["ts"] < 1500]), "history", until=NOON).bind(q, [], "plant", since=NOON, live=True)
    app = rq.App(bars=bars_of(q), done=bars_of(q))
    rt = here.start(app, "python", "pandas")
    rt.cycle()
    before = canon(rt.read("bars"))
    assert before == canon(rq.run(bars_of(q), quotes=[r for r in every if r["ts"] < NOON]))
    rt.stage(**{"quotes/plant": [r for r in every if r["ts"] >= NOON - 100]})  # the replay overlaps: no row counts twice
    rt.cycle()
    assert canon(rt.read("bars")) == canon(rq.run(bars_of(q), quotes=every))
    rt.close()


def test_live_needs_to_know_where_history_ends():
    q = quotes()
    here = Catalog().bind(q, [], "history").bind(q, [], "plant", live=True)
    with pytest.raises(ValueError, match="no until="):
        here.start(rq.App(q=q))


def test_errors():
    q = quotes()
    with pytest.raises(ValueError, match=r"nothing is bound to dataset 'quotes' \(owner: rates data\)"):
        Catalog().run(q)
    with pytest.raises(ValueError, match="already is"):
        Catalog().bind(q, [], "a").bind(q, [], "a")
    with pytest.raises(ValueError, match="no time column"):
        Catalog().bind(dataset("plain", {"a": I64}), [], since=3)
    loop = dataset("a", define=q.select("sym"))
    KNOWN["a"] = datasets.Dataset(loop.node, loop.select("sym"))
    with pytest.raises(ValueError, match="itself"):
        Catalog().run(KNOWN["a"])


def test_packages(monkeypatch):
    class Entry:
        def __init__(self, name, width):
            self.name, self.width = name, width
        def load(self):
            dataset("bars", define=bars_of(quotes(), self.width), key=("sym", "bar"))
    import importlib.metadata as m
    monkeypatch.setattr(m, "entry_points", lambda group: [Entry("one", 100), Entry("two", 100)])
    assert datasets.load_packages() == ["one", "two"]
    KNOWN.clear()
    monkeypatch.setattr(m, "entry_points", lambda group: [Entry("one", 100), Entry("two", 200)])
    with pytest.raises(ValueError, match="'bars' means different things in 'one' and 'two'"):
        datasets.load_packages()


def test_random_divisions_never_change_the_answer():
    """However rows are spread over places, with overlaps and rows outside what is claimed, the answer is
    that of one table, or a refusal that names a real gap."""
    refused = right = 0
    for seed in range(400):
        r = random.Random(seed)
        KNOWN.clear()
        q = quotes()
        other = dataset("other", {"id": I64, "sym": STR, "at": I64}, key="id")
        every = [{"sym": r.choice(["A", "B", "C", None]), "ts": r.randrange(100), "mid": float(r.randrange(9))} for _ in range(60)]
        most = [{"id": i, "sym": r.choice(["A", "B", None]), "at": r.choice([None, *range(100)])} for i in range(10)]
        here, parts = Catalog().bind(other, most), []
        for i in range(r.randint(1, 4)):
            lo, hi = r.choice([None, r.randrange(100)]), r.choice([None, r.randrange(100)])
            only = r.choice([None, r.sample(["A", "B", "C"], 2)])
            inside = lambda x: (lo is None or x["ts"] >= lo) and (hi is None or x["ts"] < hi) and (only is None or x["sym"] in only)  # noqa: E731,B023
            here.bind(q, [x for x in every if inside(x) or r.random() < 0.3], f"p{i}", since=lo, until=hi, only=only and {"sym": only})
            parts.append(inside)
        e = q
        if r.random() < 0.8:
            a = r.randrange(100)
            e = e.filter((col.ts >= a) & (col.ts < a + r.randrange(1, 60)))
        if r.random() < 0.5:
            e = e.filter(col.sym.is_in(r.sample(["A", "B", "C"], r.randint(1, 2))))
        shape = r.randrange(6)
        if shape == 1:
            e = e.select("sym", bar=col.ts.bucket(7) + 3).group_by("sym", "bar").agg(n=count()).filter(col.bar >= r.randrange(100))
        elif shape == 2:
            e = other.filter(col.at < r.randrange(100)).join(e.select("sym", "mid", at=col.ts), on=["sym", "at"], how=r.choice(["inner", "left"]))
        elif shape == 3:
            e = other.asof_join(e.select("sym", "ts", "mid").group_by("sym", "ts").agg(m=col.mid.max()), on=("at", "ts"), by="sym")
        elif shape == 4:
            e = e.union(q.filter(col.ts == r.randrange(100)))
        elif shape == 5:
            e = e.group_by("sym").agg(n=count()).filter(col.sym == "A")
        try:
            got = here.run(e)
        except Gap:
            refused += 1
            uncovered = [x for x in every if not any(p(x) for p in parts)]
            covered = [x for x in every if any(p(x) for p in parts)]
            assert uncovered or len(covered) < 5_000
            continue
        right += 1
        assert canon(got) == canon(rq.run(e, **{s.name: {"quotes": every, "other": most}[s.name] for s in e.plan().sources})), seed
    assert refused > 50 and right > 50


def test_final_rows_do_not_wait_for_history():
    q, every = quotes(), rows(0, 2_000)
    here = Catalog().bind(q, [r for r in every if r["ts"] < NOON], "history", until=NOON).bind(q, [], "plant", since=NOON, live=True)
    app = rq.App(done=bars_of(q).final())
    for engine in ("pandas", "live"):
        rt = here.start(app, "python", engine)
        rt.stage(**{"quotes/plant": [r for r in every if r["ts"] >= NOON]})
        rt.cycle()
        rt.cycle()
        assert sorted({r["bar"] for r in rt.read("done").to_pylist()}) == list(range(0, 1900, 100))  # the newest quote is at 1990, and 5 may be late
        rt.close()


def test_on_deephaven():
    """History in one table and today in another, on one server: Deephaven drives the app by itself."""
    pytest.importorskip("deephaven_server")
    from test_feeds import Ticking
    from test_native import settle

    from relq.backends.deephaven_ import start
    from relq.backends.deephaven_server import DeephavenServer
    start()
    q, every = quotes(), rows(0, 2_000)
    here, live = DeephavenServer(), Ticking({"sym": STR, "ts": I64, "mid": F64})
    from relq.data import to_arrow
    from deephaven.arrow import to_table
    past = to_table(to_arrow([r for r in every if r["ts"] < NOON + 100], q.node.schema))
    cat = Catalog().bind(q, here.table(past), "history", until=NOON).bind(q, here.table(live.table, live.names), "plant", since=NOON)
    assert [b.live for b in cat.bindings["quotes"]] == [False, True]
    rt = cat.start(rq.App(bars=bars_of(q), done=bars_of(q).final()))
    assert type(rt).__name__ == "DeephavenDriven"
    live.send([r for r in every if r["ts"] >= NOON - 100], ())
    assert settle(lambda: canon(rt.read("bars")) == canon(rq.run(bars_of(q), quotes=every)))
    assert sorted({r["bar"] for r in rt.read("done").to_pylist()}) == list(range(0, 1900, 100))
    rt.close()


def test_all_uses_of_a_dataset_count():
    """Read directly and through a derived dataset: what each needs has to be covered."""
    q = quotes()
    bars = dataset("bars", define=bars_of(q), time="bar", key=("sym", "bar"))
    here = Catalog().bind(q, rows(0, 1000), "late", since=500)
    direct = q.filter(col.ts >= 600).select("sym", bar=col.ts)
    assert here.run(direct.join(bars.filter(col.bar >= 500), on=["sym", "bar"])).num_rows == 8
    with pytest.raises(Gap, match="before 500"):
        here.run(direct.select("sym").union(bars.select("sym")))
