"""The event manager: order, settings, services, timers, recording, replay."""
import json
import random
import threading
import time
from collections import Counter

import pytest
from gen import canon

import relq as rq
from relq import F64, I64, STR, Program, col, component, contents, dataset, replay, service
from relq.datasets import KNOWN
from relq.events import Event


@pytest.fixture(autouse=True)
def fresh():
    KNOWN.clear()


SEC = 1_000_000_000


def pick(have, *rels):
    names = {s.name for r in rels for s in r.plan().sources}
    return {n: have.get(n, []) for n in names}


# --- timers -------------------------------------------------------------------------------------------

def alert_program(**kw):
    quotes = dataset("quotes", {"sym": STR, "ts": I64, "mid": F64}, time="ts", late=0)
    alerts = dataset("alerts", {"sym": STR, "at": I64, "state": STR})

    @component(reads={"seen": quotes.group_by("sym").agg(last=col.ts.max())}, emits=[alerts], state={"open": []})
    def stale(change, me):
        for r in change.seen.added:
            if r["sym"] in me.state.open:
                me.state.open.remove(r["sym"])
                me.emit(alerts, sym=r["sym"], at=me.now, state="back")
            me.at(r["last"] + 30, r["sym"])
        for sym in change.timers:
            me.state.open.append(sym)
            me.emit(alerts, sym=sym, at=me.now, state="stale")
    return Program(components=[stale], alerts=alerts, **kw)


def test_alerts_match_a_direct_calculation():
    p = alert_program()
    for seed in range(20):
        r = random.Random(seed)
        ticks = sorted({(r.randrange(400), r.choice("ABC")) for _ in range(40)})
        m = p.simulate({"quotes": [{"sym": s, "ts": t, "mid": 1.0} for t, s in ticks]}, engine=r.choice(["live", "pandas"]))
        want = []
        for s in "ABC":
            ts = [t for t, x in ticks if x == s]
            for a, b in zip(ts, ts[1:] + [None]):
                if b is None or b - a > 30:  # a quote after exactly 30 is still in time
                    want += [(s, a + 30, "stale")] + ([(s, b, "back")] if b else [])
        assert canon(m.read("alerts")) == sorted(want)
        assert replay(p, m.record).rows("alerts") == m.rows("alerts")


def test_rows_come_before_timers_of_the_same_time():
    m = alert_program().start(now=0)
    row = lambda t: {"sym": "A", "ts": t, "mid": 1.0}  # noqa: E731
    m.post("quotes", row(0), at=0)
    m.run(until=10)  # now the timer for 30 waits, and is older than the row for 30
    m.post("quotes", row(30), at=30)
    m.run(until=59)
    assert m.rows("alerts") == []


def test_a_timer_can_be_moved_and_cancelled():
    tick, out = dataset("tick", {"at": I64, "what": STR}, time="at"), dataset("out", {"at": I64, "key": STR})

    @component(reads={"tick": tick}, emits=[out], start=True)
    def f(change, me):
        if change.started:
            me.at(7, "begin")
        for r in change.tick.added:
            me.at(100, "x") if r["what"] == "set" else me.at(r["at"] + 1, "x") if r["what"] == "move" else me.cancel("x")
        for k in change.timers:
            me.emit(out, at=me.now, key=k)
    p = Program(components=[f], out=out)
    go = lambda *w: [(r["at"], r["key"]) for r in p.simulate({"tick": [{"at": t, "what": x} for t, x in w]}).rows("out")]  # noqa: E731
    assert go((1, "set")) == [(7, "begin"), (100, "x")]
    assert go((1, "set"), (20, "move")) == [(7, "begin"), (21, "x")]
    assert go((1, "set"), (20, "cancel")) == [(7, "begin")]


# --- order --------------------------------------------------------------------------------------------

def two_signals(trades):
    """Two signals feed one portfolio, and one of them waits for a third component."""
    px = dataset("px", {"sym": STR, "p": I64}, key="sym")
    raw, sig, pos = dataset("raw", {"sym": STR, "v": I64}, key="sym"), dataset("sig", {"who": STR, "sym": STR, "v": I64}, key=("who", "sym")), dataset("pos", {"n": I64, "sym": STR, "qty": I64})
    want = sig.group_by("sym").agg(v=col.v.sum())

    @component(reads={"px": px}, emits=[raw])
    def smooth(ch, me):
        for r in ch.px.added:
            me.emit(raw, sym=r["sym"], v=r["p"] // 2)

    @component(reads={"px": px}, emits=[sig])
    def fast(ch, me):
        for r in ch.px.added:
            me.emit(sig, who="fast", sym=r["sym"], v=r["p"])

    @component(reads={"raw": raw}, emits=[sig])
    def slow(ch, me):
        for r in ch.raw.added:
            me.emit(sig, who="slow", sym=r["sym"], v=-2 * r["v"])

    @component(reads={"want": want}, emits=[pos], state={"have": {}})
    def book(ch, me):
        for r in ch.want.added:
            d = r["v"] - me.state.have.get(r["sym"], 0)
            if d:
                me.state.have[r["sym"]] = r["v"]
                me.emit(pos, n=me.count("order"), sym=r["sym"], qty=d)
    return [smooth, fast, slow, book], pos


def test_registration_order_does_not_matter():
    parts, pos = two_signals(None)
    r, seen = random.Random(1), set()
    data = [("AB"[r.randrange(2)], r.randrange(50)) for _ in range(150)]
    for i in range(6):
        r.shuffle(parts)
        p = Program(components=parts, pos=pos)
        assert p.ranks(p.relations()) == {"smooth": 1, "fast": 1, "slow": 2, "book": 3}
        m = p.start(engine=["live", "pandas", "polars"][i % 3])
        for t, (s, v) in enumerate(data):
            m.post("px", {"sym": s, "p": v}, at=t)
        m.run()
        seen.add(json.dumps(m.record))
        # The two signals are even at every even price, so only odd ones trade: it never acts on half of them.
        assert all(abs(x["qty"]) <= 1 for x in m.rows("pos"))
    assert len(seen) == 1


def test_loops_need_to_be_declared():
    a, b = dataset("a", {"k": I64, "v": I64}, key="k"), dataset("b", {"k": I64, "v": I64}, key="k")
    go = dataset("go", {"v": I64})

    def f(ch, me):
        for r in ch.go.added:
            me.emit(a, k=0, v=r["v"])
        for r in ch.b.added:
            if r["v"]:
                me.emit(a, k=0, v=r["v"] - 1)

    def g(ch, me):
        for r in ch.a.added:
            me.emit(b, k=0, v=r["v"])
    second = component(g, reads={"a": a}, emits=[b])
    with pytest.raises(ValueError, match=r"wait for each other: f <- \(b\) <- g <- \(a\) <- f"):
        Program(components=[component(f, reads={"go": go, "b": b}, emits=[a]), second], a=a).start()
    p = Program(components=[component(f, reads={"go": go, "b": b}, emits=[a], feedback=[b]), second], a=a, limit=50)
    m = p.start()
    m.post(go, {"v": 5})
    assert m.run().rows("a") == [{"k": 0, "v": 0}]
    assert sum(1 for x in m.record if x.get("inside")) == 12
    m.post(go, {"v": 500})
    with pytest.raises(RuntimeError, match="more than 50 steps"):
        m.run()
    with pytest.raises(RuntimeError, match="has stopped"):
        m.post(go, {"v": 1}) or m.run()


def follow_ups(**settings):
    ev = dataset("ev", {"name": STR, "n": I64, "at": I64}, time="at")
    more = dataset("more", {"name": STR, "n": I64})

    @component(reads={"every": ev.select("name", "n").union(more.select("name", "n"))}, emits=[more])
    def chain(ch, me):
        for r in ch.every.added:
            if r["n"] < 2:
                me.emit(more, name=r["name"], n=r["n"] + 1)
    return Program(components=[chain], more=more, **settings)


def test_feedback_setting():
    a, b = {"name": "A", "n": 0, "at": 1}, {"name": "B", "n": 0, "at": 1}
    def seq(p, **kw):
        m = p.simulate({"ev": [a, b]}, **kw)
        assert replay(p, m.record).record == m.record
        return ["".join(f"{r['name']}{r['n']}" for n in ("ev", "more") for r in x.get("up", {}).get(n, [])) for x in m.record if x["by"] != "start"]
    assert seq(follow_ups(), together=False) == ["A0", "A1", "A2", "B0", "B1", "B2"]
    assert seq(follow_ups(feedback="next_step"), together=False) == ["A0", "B0", "A1", "B1", "A2", "B2"]
    assert seq(follow_ups()) == ["A0B0", "A1B1", "A2B2"]
    with pytest.raises(ValueError, match="have before_next_tick, next_step"):
        follow_ups(feedback="whenever")


# --- services -----------------------------------------------------------------------------------------

class Broker:
    """Fills a resting quote when a later mid crosses it."""

    def __init__(self, mids, delay):
        self.watch, self.delay, self.rest, self.got = {"mids": mids}, delay, {}, []

    def receive(self, change, me):
        for r in change.mids.added:  # the market moves before anything sent now arrives
            q = self.rest.get(r["sym"])
            if q and not q["bid"] < r["mid"] < q["ask"]:
                buy = r["mid"] <= q["bid"]
                del self.rest[r["sym"]]
                me.reply("fills", {"id": me.count(), "sym": r["sym"], "side": 1 if buy else -1, "px": q["bid"] if buy else q["ask"]}, delay=self.delay)
        for r in change.commands.removed:
            self.rest.pop(r["sym"], None)
        for r in change.commands.added:
            self.rest[r["sym"]] = r
            self.got.append((me.now, r))


def market_maker(**settings):
    mids = dataset("mids", {"sym": STR, "at": I64, "mid": F64}, key="sym", time="at")
    fills = dataset("fills", {"id": I64, "sym": STR, "side": I64, "px": F64})
    halts = dataset("halts", {"sym": STR, "why": STR}, key="sym")
    pos = fills.group_by("sym").agg(pos=col.side.sum())
    held = mids.join(pos, on="sym", how="left").with_columns(pos=col.pos.fill_null(0))
    working = held.join(halts, on="sym", how="left").filter(col.why.is_null()).select("sym", bid=col.mid - 0.001 * col.pos - 0.05, ask=col.mid - 0.001 * col.pos + 0.05)

    @component(reads={"pos": pos}, emits=[halts])
    def limit(ch, me):
        for r in ch.pos.added:
            if abs(r["pos"]) >= 3:
                me.emit(halts, sym=r["sym"], why="position limit")
    p = Program(components=[limit], services=[service("broker", takes=working, gives=[fills])], pos=pos, halts=halts, **settings)
    return p, mids


def walk(r, n=300):
    px, out = {s: 100.0 for s in "ABC"}, []
    for t in range(n):
        s = r.choice("ABC")
        px[s] += r.choice([-0.06, -0.06, 0.06])
        out.append({"sym": s, "at": t * 10, "mid": px[s]})
    return out


@pytest.mark.parametrize("settings,leaks", [({}, False), ({"send": "each_step"}, True), ({"feedback": "next_step"}, True)])
def test_nothing_leaves_for_a_symbol_at_its_limit(settings, leaks):
    p, mids = market_maker(**settings)
    late = halted = 0
    for seed in range(8):
        b = Broker(mids, 0)
        m = p.simulate({"mids": walk(random.Random(seed))}, {"broker": b}, engine="pandas" if seed == 0 else "live")
        at = {}
        for x in m.record:
            for r in x.get("up", {}).get("fills", []):
                at[r["sym"]] = at.get(r["sym"], 0) + r["side"]
                if abs(at[r["sym"]]) >= 3:
                    halted += 1
            if "to" in x:
                late += sum(abs(at.get(r["sym"], 0)) >= 3 for r in x["add"].get("commands", []))
        assert replay(p, m.record).record == m.record
        assert {r["sym"] for r in m.rows("halts")} == {r["sym"] for r in m.rows("pos") if abs(r["pos"]) >= 3}
    assert halted
    assert bool(late) == leaks


def test_every_relation_can_be_recomputed_from_the_record():
    p, mids = market_maker()
    m = p.simulate({"mids": walk(random.Random(5))}, {"broker": Broker(mids, 15)})
    rels = p.relations()
    outside = [x["n"] for x in m.record if not x.get("inside") and "to" not in x]
    for upto in (m.lines, outside[len(outside) // 2], outside[len(outside) // 3]):
        half = replay(p, m.record, upto=upto, check=False)
        for n, q in rels.items():
            assert canon(rq.run(q, "polars", **pick(contents(m.record, upto=upto), q))) == canon(half.rt.read(half.output_of[n])), (n, upto)


def test_replay_notices_a_difference():
    p, mids = market_maker()
    m = p.simulate({"mids": walk(random.Random(5))}, {"broker": Broker(mids, 0)})
    changed = json.loads(json.dumps(m.record))
    i = next(i for i, x in enumerate(changed) if "to" in x and i > 50)
    next(iter(changed[i]["add"].values()))[0]["bid"] += 1
    with pytest.raises(rq.Diverged, match=f"line {i}"):
        replay(p, changed)
    other, _ = market_maker(send="each_step")
    with pytest.raises(rq.Diverged):
        replay(other, m.record)


def test_a_service_that_replies_from_a_thread_in_real_time():
    asks, answers = dataset("asks", {"id": I64}), dataset("answers", {"id": I64, "text": STR})
    clicks = dataset("clicks", {"n": I64})

    class Slow:
        def receive(self, change, me):
            for r in change.commands.added:
                threading.Timer(0.02, lambda r=r: me.reply(answers, {"id": r["id"], "text": "done"})).start()

    @component(reads={"clicks": clicks, "answers": answers}, emits=[asks], state={"late": 0})
    def ask(ch, me):
        for r in ch.clicks.added:
            me.emit(asks, id=r["n"])
            me.after(SEC // 100 if r["n"] == 1 else SEC, r["n"])
        for r in ch.answers.added:
            me.cancel(r["id"])
        me.state.late += len(ch.timers)
    p = Program(components=[ask], services=[service("slow", takes=asks, gives=[answers])], answers=answers)
    m = p.start(services={"slow": Slow})
    t = threading.Thread(target=m.run_live)
    t.start()
    for n in range(5):
        m.post(clicks, {"n": n})
    end = time.monotonic() + 5
    while len(m.rows("answers")) < 5 and time.monotonic() < end:
        time.sleep(0.01)
    m.stop()
    t.join()
    assert len(m.rows("answers")) == 5 and m.me["ask"].state.late == 1
    at = [x["at"] for x in m.record]
    assert at == sorted(at) and abs(at[0] - time.time_ns()) < 60 * SEC
    again = replay(p, m.record)
    assert again.rows("answers") == m.rows("answers") and again.me["ask"].state == m.me["ask"].state


def test_needs_become_topics():
    follow, extra = dataset("follow", {"sym": STR}, key="sym"), dataset("extra", {"sym": STR}, key="sym")
    q = dataset("q", {"sym": STR, "p": F64}, key="sym")
    feed = service("feed", topics={"sym": STR}, gives=[q])
    noop = component(lambda ch, me: None, name="noop", reads={"q": q}, needs={feed: extra})
    p = Program(components=[noop], services=[feed], needs={feed: follow}, q=q)

    class Feed:
        log = []
        def receive(self, ch, me):
            self.log += [("+", r["sym"]) for r in ch.topics.added] + [("-", r["sym"]) for r in ch.topics.removed]
    f = Feed()
    m = p.start(services={"feed": f})
    m.post(follow, [{"sym": "A"}, {"sym": "B"}])
    m.post(extra, {"sym": "B"})
    m.post(follow, delete=[{"sym": "A"}, {"sym": "B"}])
    m.post(extra, delete={"sym": "B"})
    m.run()
    assert f.log == [("+", "A"), ("+", "B"), ("-", "A"), ("-", "B")]
    with pytest.raises(TypeError, match="needs topics of feed"):
        Program(services=[feed], needs={feed: q})


# --- refusals -----------------------------------------------------------------------------------------

def test_errors_are_clear():
    a, b = dataset("a", {"k": I64, "x": F64}, key="k"), dataset("b", {"n": I64})
    def run(f, **kw):
        m = Program(components=[component(f, name="c", reads={"b": b}, emits=[a], **kw)], a=a).start()
        m.post(b, {"n": 1})
        return m.run()
    for f, what in [
        (lambda ch, me: me.emit(b, n=1), "may not write to 'b'"),
        (lambda ch, me: me.emit(a, k=1), "needs exactly"),
        (lambda ch, me: me.emit(a, k=None, x=1.0), "null in the key"),
        (lambda ch, me: me.emit(a, k="1", x=1.0), "is i64, not '1'"),
        (lambda ch, me: me.emit(a, k=True, x=1.0), "is i64, not True"),
        (lambda ch, me: me.rows("a"), "declare it to read it"),
        (lambda ch, me: setattr(me.state, "z", 1), "declare it in state="),
        (lambda ch, me: me.at(5, (1, 2)), "text or an integer"),
    ]:
        with pytest.raises((ValueError, TypeError, KeyError, AttributeError), match=what):
            run(f)
    assert run(lambda ch, me: me.emit(a, k=1, x=2)).rows("a") == [{"k": 1, "x": 2.0}]
    m = Program(components=[component(lambda ch, me: None, name="c", reads={"b": b}, emits=[a])], a=a).start()
    for bad, what in [(lambda: m.post(a, {"k": 1, "x": 1.0}), "written by the program itself"), (lambda: m.post("zz", {}), "no dataset"), (lambda: m.post(b, {"m": 1}), "no column")]:
        with pytest.raises((ValueError, KeyError), match=what):
            bad()
    s = service("s", takes=b, gives=[a])
    with pytest.raises(TypeError, match="nobody fills service 's'"):
        Program(services=[s], a=a).start()
    with pytest.raises(ValueError, match="only service s may"):
        Program(services=[s], components=[component(lambda c, m: None, name="c", reads={"b": b}, emits=[a])])
    with pytest.raises(ValueError, match="can't run components"):
        Program(a=a).start("deephaven")
    with pytest.raises(TypeError, match="plain JSON"):
        component(lambda c, m: None, name="c", state={"x": object()})


def test_an_error_stops_the_program_before_anything_is_sent():
    go, out, back = dataset("go", {"n": I64}), dataset("out", {"n": I64}), dataset("back", {"n": I64})

    class Outside:
        got, told = [], []
        def receive(self, ch, me):
            self.got += ch.commands.added
        def failed(self, error, me):
            self.told.append(str(error))

    @component(reads={"go": go}, emits=[out])
    def f(ch, me):
        me.emit(out, n=ch.go.added[0]["n"])

    @component(reads={"out": out}, emits=[])
    def check(ch, me):
        if ch.out.added[0]["n"] == 2:
            raise ArithmeticError("two")
    p = Program(components=[f, check], services=[service("s", takes=out, gives=[back])], out=out)
    s = Outside()
    m = p.start(services={"s": s})
    m.post(go, {"n": 1})
    m.post(go, {"n": 2})
    m.post(go, {"n": 3})
    with pytest.raises(ArithmeticError):
        m.run()
    assert s.got == [{"n": 1}] and s.told == ["two"]


def test_random_programs():
    """Any mix of parts gives one record, whatever the order of registration and the engine, and a replay
    gives it again."""
    for seed in range(40):
        r = random.Random(seed)
        KNOWN.clear()
        src = [dataset(f"in{i}", {"at": I64, "k": I64, "v": I64}, key="k", time="at") for i in range(2)]
        mid = [dataset(f"d{i}", {"k": I64, "v": I64}, key=r.choice(["k", None])) for i in range(4)]
        back = dataset("back", {"k": I64, "v": I64})
        comps = []
        for i, d in enumerate(mid):
            pool = [x.select("k", "v") for x in src + mid[:i] + ([back] if r.random() < 0.4 else [])]
            reads = {f"r{j}": r.choice(pool).group_by("k").agg(v=col.v.sum()) for j in range(r.randint(1, 3))}
            mod, wait = r.randint(2, 4), r.choice([0, 0, 3])
            def f(ch, me, d=d, mod=mod, wait=wait, reads=tuple(reads)):
                for n in reads:
                    for x in getattr(ch, n).added:
                        me.state.n += 1
                        if x["v"] is not None and x["v"] % mod == 0:
                            me.emit(d, k=x["k"], v=(x["v"] // mod + len(me.rows(n, k=x["k"]))) % 97)
                        elif wait:
                            me.after(wait, x["k"])
                for k in ch.timers:
                    me.emit(d, k=k, v=me.state.n % 13)
            comps.append(component(f, name=f"c{i}", reads=reads, emits=[d], state={"n": 0}))

        class Echo:
            def receive(self, ch, me):
                for x in ch.commands.added:
                    if x["v"] % 5 == 0 and me.count() < 50:
                        me.reply(back, {"k": x["k"], "v": x["v"] + 1}, delay=x["v"] % 3)
        s = service("echo", takes=mid[-1].select("k", "v"), gives=[back])
        settings = dict(feedback=r.choice(["before_next_tick", "next_step"]), send=r.choice(["settled", "each_step"]))
        data = {f"in{i}": [{"at": r.randrange(40), "k": r.randrange(3), "v": r.randrange(30)} for _ in range(20)] for i in range(2)}
        seen = {}
        for engine in ("live", "pandas", "live"):
            r.shuffle(comps)
            p = Program(components=comps, services=[s], **settings, **{d.name: d.select("k", "v") for d in mid})
            here = {n: v for n, v in data.items() if n in p.outside(p.relations())}
            m = p.simulate(here, {"echo": Echo}, engine=engine)
            seen[json.dumps(m.record)] = 1
            assert replay(p, m.record).record == m.record, seed
            have = contents(m.record)
            for n, q in p.relations().items():
                assert canon(rq.run(q, **pick(have, q))) == canon(m.rt.read(m.output_of[n])), (seed, n)
        assert len(seen) == 1, seed


def test_state_survives_outside_order():
    """Events given to run() must be in order, and `until` stops in between."""
    p = alert_program()
    m = p.start()
    ev = lambda t: Event(t, up={"quotes": [{"sym": "A", "ts": t, "mid": 1.0}]})  # noqa: E731
    m.run([ev(0)], until=29)
    assert m.rows("alerts") == [] and m.now == 29
    m.run(until=30)
    assert len(m.rows("alerts")) == 1
    with pytest.raises(ValueError, match="out of order"):
        m.run([ev(50), ev(40)])
    assert Counter(x["by"] for x in m.record)["timer"] == 1


def test_simulate_takes_datasets_or_their_names():
    ev = dataset("ev2", {"k": STR, "at": I64, "seen": I64}, time="at")
    p = Program(ev=ev)
    rows = [{"k": "a", "at": 1, "seen": 9}, {"k": "b", "at": 5, "seen": 6}]
    runs = [p.simulate({k: rows}, arrives={k: "seen"}) for k in (ev, "ev2")]
    assert [[x["at"] for x in m.record if x.get("up")] for m in runs] == [[6, 9], [6, 9]]
    assert runs[0].rows("ev") == runs[1].rows("ev") != []
