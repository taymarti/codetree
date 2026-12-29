"""Hand-written cases for the rules in ir.py, checked on every installed backend."""
import math

import pytest
from gen import canon

import relq as rq
from relq import F64, I64, STR, col, if_else, lit

MODS = {"pandas": "pandas", "polars": "relq_polars", "live": "relq_live", "deephaven": "deephaven_server"}


@pytest.fixture(params=list(MODS))
def be(request):
    pytest.importorskip(MODS[request.param])
    return request.param


def rows(t):
    return canon(t)


T = rq.source("t", {"k": STR, "x": F64, "n": I64})


def test_null_group_and_all_null_sum(be):
    d = {"k": ["a", None, None, "a"], "x": [None, 1.0, 2.0, math.nan], "n": [1, 2, None, 3]}
    q = T.group_by("k").agg(s=col.x.sum(), m=col.n.mean(), c=col.x.count(), r=rq.count())
    assert rows(rq.run(q, be, t=d)) == [(None, 3.0, 2.0, 2, 2), ("a", None, 2.0, 0, 2)]


def test_null_keys_never_join(be):
    r = rq.source("r", {"j": STR, "y": I64})
    q = T.select("k").join(r, on=("k", "j"), how="left")
    assert rows(rq.run(q, be, t={"k": [None, "a"], "x": [1, 1], "n": [1, 1]}, r={"j": [None, "a"], "y": [7, 8]})) \
        == [(None, None), ("a", 8)]


def test_empty_global_aggregate_has_no_rows(be):
    assert rq.run(T.agg(n=rq.count()), be, t={"k": [], "x": [], "n": []}).num_rows == 0


def test_float_edges(be):
    q = T.select(d=col.x / col.n, lt=lit(0.0) < col.x / -4, kleene=(col.n > 0) | (col.x > 0), i=if_else(col.x > 0, 1, 2))
    got = rows(rq.run(q, be, t={"k": ["", "", ""], "x": [0.0, 1.0, None], "n": [0, 0, 1]}))
    assert got == [(None, None, True, 2), (None, False, False, 2), (math.inf, False, True, 1)]


def test_i64_width_and_wraparound(be):
    q = T.select(one=if_else(col.n > 0, 1, 0)).with_columns(big=col.one * 2_000_000_000 + 2_000_000_000, wrap=col.one * (2**63 - 1) + 3)
    assert rows(rq.run(q, be, t={"k": [""], "x": [0], "n": [1]})) == [(1, 4_000_000_000, -(2**63) + 2)]


def test_late_quote_rematches():
    pytest.importorskip("relq_live")
    q = rq.source("q", {"s": STR, "qt": I64, "mid": F64}, key=("s", "qt"))
    t = rq.source("tr", {"s": STR, "ts": I64})
    with rq.open_session(t.asof_join(q, on=("ts", "qt"), by="s"), "live") as s:
        s.tick({"tr": [{"s": "TY", "ts": 5}], "q": [{"s": "TY", "qt": 1, "mid": 1.0}]})
        s.tick({"q": [{"s": "TY", "qt": 4, "mid": 2.0}]})
        assert s.delta().to_pylist() == [{"s": "TY", "ts": 5, "mid": 1.0, "__weight": -1}, {"s": "TY", "ts": 5, "mid": 2.0, "__weight": 1}]
        s.tick(deletes={"q": [{"s": "TY", "qt": 4}]})
        assert rows(s.snapshot()) == [("TY", 5, 1.0)]


def test_type_errors():
    for bad in (lambda: T.filter(col.k > "a"), lambda: T.filter(col.x), lambda: T.group_by("x"), lambda: T.select(z=lit(None))):
        with pytest.raises(TypeError):
            bad()
    with pytest.raises(KeyError):
        T.select("nope")
