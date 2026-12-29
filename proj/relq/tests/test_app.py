"""One app, several runtimes: they must agree on every value and every notification."""
import os
import random

import pytest
from gen import canon, rel, script

import relq as rq
from relq import F64, I64, STR, App, col

RUNTIMES = [("python", "pandas"), ("python", "polars"), ("python", "live"), ("deephaven", None)]


def start(app, rt):
    if rt[0] == "deephaven":
        pytest.importorskip("deephaven_server")
    return app.start(rt[0], *filter(None, rt[1:]))


def rounded(rows):
    f = lambda v: float(f"{v:.10g}") + 0.0 if isinstance(v, float) else v  # noqa: E731
    return sorted(repr(tuple(f(v) for v in r.values())) for r in rows)


@pytest.mark.parametrize("rt", RUNTIMES[1:], ids=lambda r: r[1] or r[0])
def test_runtimes_agree(rt):
    for seed in range(int(os.environ.get("RELQ_APP", 60))):
        r = random.Random(seed)
        outs = {f"o{i}": rel(r, r.randint(1, 3)) for i in range(r.randint(1, 3))}
        late = rel(r, 2)
        heard = {0: [], 1: []}
        rts = []
        for k, which in enumerate((RUNTIMES[0], rt)):
            app = App(**outs)
            for o in outs:
                app.listen(o, lambda u, _, k=k: heard[k].append((u.output, rounded(u.added), rounded(u.removed))))
            rts.append(start(app, which))
        for i, (ups, dels) in enumerate(script(r, 6)):
            if i == 3:
                [x.add("late", late) for x in rts]
            for x in rts:
                x.stage(deletes={n: v for n, v in dels.items() if n in x.sources}, **{n: v for n, v in ups.items() if n in x.sources})
            if i % 2:  # two stage calls land in one cycle every other time
                continue
            moved = [x.cycle() for x in rts]
            assert moved[0].keys() == moved[1].keys(), f"seed {seed} cycle {i}"
            assert sorted(heard[0]) == sorted(heard[1]), f"seed {seed} cycle {i}"
            for o in rts[0].outputs:
                assert canon(rts[0].read(o)) == canon(rts[1].read(o)), f"seed {seed} cycle {i} {o}"
        [x.close() for x in rts]


Q = rq.source("q", {"s": STR, "v": I64})
SUM, MAX = Q.group_by("s").agg(v=col.v.sum()), Q.group_by("s").agg(m=col.v.max())


@pytest.fixture(params=RUNTIMES, ids=lambda r: r[1] or r[0])
def rt(request):
    return lambda app: start(app, request.param)


def test_a_cycle_is_atomic(rt):
    x = rt(App(d=SUM.join(MAX, on="s")))
    x.stage(q=[{"s": "a", "v": 1}])
    x.cycle()
    x.stage(q=[{"s": "a", "v": 2}])
    x.stage(q=[{"s": "a", "v": 3}])
    u = x.cycle()["d"]
    assert (u.removed, u.added) == ([{"s": "a", "v": 1, "m": 1}], [{"s": "a", "v": 6, "m": 3}])


def test_no_change_no_news(rt):
    heard = []
    x = rt(App(m=MAX).listen("m", lambda u, _: heard.append(u)))
    x.stage(q=[{"s": "a", "v": 3}])
    x.cycle()
    x.stage(q=[{"s": "a", "v": 1}])
    assert x.cycle() == {} and len(heard) == 1


def test_listener_rows_arrive_next_cycle(rt):
    x = rt(App(m=MAX, s=SUM).listen("m", lambda u, r: r.stage(q=[{"s": "echo", "v": 1}]) if u.added[0]["s"] == "a" else None))
    x.stage(q=[{"s": "a", "v": 3}])
    x.cycle()
    assert canon(x.read("s")) == [("a", 3)]
    x.cycle()
    assert canon(x.read("s")) == [("a", 3), ("echo", 1)]


def test_a_failing_listener_does_not_stop_the_app(rt, caplog):
    x = rt(App(m=MAX).listen("m", lambda u, r: 1 / 0))
    x.stage(q=[{"s": "a", "v": 3}])
    x.cycle()
    assert isinstance(x.listener_errors[0], ZeroDivisionError) and canon(x.read("m")) == [("a", 3)]
    assert "a listener of m failed" in caplog.text


@pytest.mark.parametrize("engine", ["pandas", "live"])
def test_a_failure_stays_in_its_branch(engine):
    k = rq.source("k", {"s": STR, "t": I64, "p": F64})
    x = App(bad=Q.asof_join(k, on=("v", "t"), by="s").group_by("s").agg(n=rq.count()), ok=k.group_by("s").agg(n=rq.count())).start("python", engine)
    x.stage(q=[{"s": "a", "v": 3}], k=[{"s": "a", "t": 1, "p": 1.0}] * 2)  # not unique per (s, t)
    x.cycle()
    x.stage(k=[{"s": "a", "t": 2, "p": 1.0}])
    x.cycle()
    assert canon(x.read("ok")) == [("a", 3)]
    with pytest.raises(RuntimeError):
        x.read("bad")
