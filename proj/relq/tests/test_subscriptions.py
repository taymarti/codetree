"""Moments, sessions, effective facts, and subscriptions with a life cycle."""
import random
import threading
import time
from collections import Counter

import pytest
from gen import canon

import relq as rq
from relq import F64, I64, STR, Catalog, Program, col, component, dataset, replay
from relq.datasets import KNOWN
from relq.events import Event


@pytest.fixture(autouse=True)
def fresh():
    KNOWN.clear()


H = 3600


def test_sessions_open_and_close():
    hours = rq.Sessions("hours")
    p = Program(open=hours.open)
    day = [{"calendar": "NY", "session": "mon", "opens": 8 * H, "closes": 17 * H}, {"calendar": "NY", "session": "tue", "opens": 32 * H, "closes": 41 * H}, {"calendar": "LN", "session": "mon", "opens": 3 * H, "closes": 11 * H}]
    m = p.start(now=0)
    m.post("hours", day)
    for t, want in [(2 * H, ""), (3 * H, "LN"), (8 * H - 1, "LN"), (8 * H, "LN NY"), (11 * H, "NY"), (17 * H, ""), (32 * H, "NY"), (99 * H, "")]:
        m.run(until=t)
        assert " ".join(r["calendar"] for r in m.rows("open")) == want, t
        assert canon(Catalog().bind(hours.dataset, day).run(hours.open, now=t)) == canon(m.read("open"))  # research, without the runtime
    m = p.start(now=0)
    m.post("hours", day)
    m.run(until=9 * H)
    m.post("hours", {**day[0], "closes": 10 * H})  # an early close is announced
    m.run(until=10 * H)
    assert [r["calendar"] for r in m.rows("open")] == ["LN"]
    m.post("hours", delete={"calendar": "LN", "session": "mon"})
    m.run(until=10 * H + 1)
    assert m.rows("open") == []
    assert replay(p, m.record).record == m.record
    with pytest.raises(ValueError, match="say what time it is"):
        Catalog().bind(hours.dataset, day).run(hours.open)


def test_effective_facts():
    alias = dataset("alias", {"alias": STR, "since": I64, "sym": STR}, key=("alias", "since"))
    now = rq.effective("alias_now", alias, "alias", "since")
    p = Program(now=now)
    m = p.start(now=0)
    m.post(alias, [{"alias": "10Y", "since": 5, "sym": "OLD"}, {"alias": "10Y", "since": 50, "sym": "NEW"}, {"alias": "2Y", "since": 7, "sym": "TWO"}])
    out = []
    for t in (4, 5, 7, 49, 50):
        m.run(until=t)
        out.append([r["sym"] for r in m.rows("now")])
    assert out == [[], ["OLD"], ["OLD", "TWO"], ["OLD", "TWO"], ["NEW", "TWO"]]


# --- the seam between history and live ------------------------------------------------------------------

class Market:
    """A made-up vendor. Live rows come from a thread, history lags behind, and both have hiccups."""

    def __init__(self, seed, syms="AB", n=150):
        self.r, self.lock, self.subs, self.rows, self.t = random.Random(seed), threading.Lock(), {}, {s: [] for s in syms}, 0
        self.n, self.fail, self.unsubscribed, self.count = n, 0, [], 0

    def subscribe(self, topic, push):
        with self.lock:
            if self.fail:
                self.fail -= 1
                raise ConnectionError("busy")
            assert topic["sym"] not in self.subs
            self.subs[topic["sym"]] = push

    def unsubscribe(self, topic):
        with self.lock:
            self.unsubscribed.append(topic["sym"])
            del self.subs[topic["sym"]]

    def tick(self):
        with self.lock:
            s, self.count = self.r.choice(sorted(self.rows)), self.count + 1  # `mid` tells rows apart
            self.t += self.r.choice([0, 0, 1])  # equal times
            row = {"sym": s, "ts": self.t, "mid": float(self.count)}
            self.rows[s].append(row)
            if s in self.subs:
                self.subs[s]("quotes", [row])

    def history(self, topic, after):
        time.sleep(self.r.random() * 0.01)
        with self.lock:
            got = [r for r in self.rows[topic["sym"]] if r["ts"] >= after.get("quotes", -1)]
        time.sleep(self.r.random() * 0.01)
        return {"quotes": got}


def feed_program():
    quotes = dataset("quotes", {"sym": STR, "ts": I64, "mid": F64}, time="ts")
    want = dataset("want", {"sym": STR}, key="sym")
    prices = rq.feed("prices", topics={"sym": STR}, gives=[quotes])
    p = Program(services=[prices], needs={prices: want}, quotes=quotes, status=prices.status, ready=prices.ready,
                shown=quotes.group_by("sym").agg(n=rq.count()).join(prices.ready, on="sym"))
    return p, want


def until(good, seconds=10):
    end = time.monotonic() + seconds
    while not (ok := good()) and time.monotonic() < end:
        time.sleep(0.002)
    return ok


@pytest.mark.parametrize("seed", range(8))
def test_no_gap_and_no_repeat(seed):
    p, want = feed_program()
    mk = Market(seed)
    if seed % 3 == 2:
        mk.fail = 2
    m = p.start(services={"prices": rq.Subscriptions(mk, mk.history, retry=2_000_000)})
    partial = []
    m.listen(lambda now, ch: partial.extend(x for x in ch.get("shown", rq.app.Update("", [], [])).added if x["n"] == 0))
    loop = threading.Thread(target=m.run_live, daemon=True)
    loop.start()
    going = threading.Event()

    def ticks():
        for _ in range(mk.n):
            mk.tick()
            time.sleep(0.0004)
        going.set()
    t = threading.Thread(target=ticks, daemon=True)
    for _ in range(20):
        mk.tick()
    t.start()
    r = random.Random(seed)
    on = set()
    for _ in range(6):  # come and go while rows keep coming
        s = r.choice("AB")
        on ^= {s}
        m.post(want, {"sym": s}) if s in on else m.post(want, delete={"sym": s})
        time.sleep(r.random() * 0.03)
    for s in set("AB") - on:
        m.post(want, {"sym": s})
    t.join()
    good = lambda: canon(m.read("quotes")) == sorted((x["sym"], x["ts"], x["mid"]) for xs in mk.rows.values() for x in xs)  # noqa: E731
    assert until(good), (m.error, m.rows("status"), Counter((x["sym"], x["ts"], x["mid"]) for xs in mk.rows.values() for x in xs) - Counter(canon(m.read("quotes"))), Counter(canon(m.read("quotes"))) - Counter((x["sym"], x["ts"], x["mid"]) for xs in mk.rows.values() for x in xs))
    assert until(lambda: [r["state"] for r in m.rows("status")] == ["live", "live"])
    m.stop()
    loop.join()
    m.close()
    assert good() and m.error is None and not partial
    assert canon(replay(p, m.record).read("quotes")) == canon(m.read("quotes"))


def test_history_that_lags_is_asked_again():
    p, want = feed_program()
    asked = []

    class Live:
        def subscribe(self, topic, push):
            push("quotes", {"sym": "A", "ts": 9, "mid": 1.0})
        def unsubscribe(self, topic):
            pass

    def history(topic, after):
        asked.append(1)
        now = time.time_ns()
        return {"quotes": [{"sym": "A", "ts": 1, "mid": 0.0}]}, now if len(asked) == 3 else now - 10**12
    m = p.start(services={"prices": rq.Subscriptions(Live(), history, retry=1_000_000)})
    m.post(want, {"sym": "A"})
    loop = threading.Thread(target=m.run_live, daemon=True)
    loop.start()
    assert until(lambda: m.rows("ready"))
    m.close()
    loop.join()
    assert len(asked) == 3 and len(m.rows("quotes")) == 2


def test_linger():
    p, want = feed_program()
    mk = Market(1)
    m = p.start(services={"prices": rq.Subscriptions(mk, mk.history, linger=10, workers=0)}, now=0)
    m.post(want, {"sym": "A"}, at=1)
    m.post(want, delete={"sym": "A"}, at=5)
    m.post(want, {"sym": "A"}, at=8)
    m.run(until=100)
    assert not mk.unsubscribed and m.rows("ready")
    m.post(want, delete={"sym": "A"})
    m.run(until=109)
    assert not mk.unsubscribed
    m.run(until=110)
    assert mk.unsubscribed == ["A"] and not m.rows("status")


# --- the roll after hours ---------------------------------------------------------------------------------

def roll_program(only_universe=False):
    """Hold some of whatever the alias stands for. After hours the alias moves on while the old one is held."""
    alias = dataset("alias", {"alias": STR, "since": I64, "sym": STR}, key=("alias", "since"))
    intent = dataset("intent", {"alias": STR, "qty": I64}, key="alias")
    quotes = dataset("quotes", {"sym": STR, "ts": I64, "mid": F64}, key="sym", time="ts")
    orders, fills = dataset("orders", {"id": I64, "sym": STR, "qty": I64}), dataset("fills", {"id": I64, "sym": STR, "qty": I64})
    hours = rq.Sessions("hours")
    follow = rq.effective("alias_now", alias, "alias", "since")
    want = intent.join(follow, on="alias").group_by("sym").agg(qty=col.qty.sum())
    net = lambda *xs: xs[0].union(*xs[1:]).group_by("sym").agg(qty=col.q.sum()).filter(col.qty != 0)  # noqa: E731
    held = net(fills.select("sym", q=col.qty))
    todo = net(want.select("sym", q=col.qty), orders.select("sym", q=-col.qty))
    out = net(orders.select("sym", q=col.qty), fills.select("sym", q=-col.qty))
    prices = rq.feed("prices", topics={"sym": STR}, gives=[quotes])
    can = todo.join(prices.ready, on="sym").join(quotes, on="sym").with_columns(cal="NY").join(hours.open.select(cal=col.calendar), on="cal").select("sym", "qty")

    @component(reads={"can": can}, emits=[orders], needs={} if only_universe else {prices: held.select("sym").union(todo.select("sym"), out.select("sym"))})
    def execution(ch, me):
        for r in ch.can.added:
            me.emit(orders, id=me.count(), sym=r["sym"], qty=r["qty"])
    broker = rq.service("broker", takes=orders, gives=[fills])
    return Program(components=[execution], services=[prices, broker], needs={prices: want.select("sym")}, held=held, todo=todo, status=prices.status)


class Fills:
    def receive(self, ch, me):
        for r in ch.commands.added:
            me.reply("fills", {k: r[k] for k in ("id", "sym", "qty")}, delay=2)


D = 24 * H
ROLL = {
    "alias": [{"alias": "10Y", "since": 0, "sym": "OLD"}, {"alias": "10Y", "since": 18 * H, "sym": "NEW"}],
    "hours": [{"calendar": "NY", "session": "1", "opens": 8 * H, "closes": 17 * H}, {"calendar": "NY", "session": "2", "opens": D + 8 * H, "closes": D + 17 * H}],
    "intent": [{"alias": "10Y", "qty": 5}],
}


def roll_quotes():
    out = [{"sym": "OLD", "ts": t, "mid": 99.5} for t in range(8 * H, 17 * H, 600)]
    return out + [{"sym": s, "ts": t + i, "mid": 100.0 + i} for t in range(D + 7 * H, D + 10 * H, 600) for i, s in enumerate(["OLD", "NEW"])]


def test_roll_after_hours():
    for engine in ("live", "pandas"):
        p = roll_program()
        feed = rq.Playback({"quotes": (roll_quotes(), "ts")}, delay=120)
        m = p.simulate(ROLL, {"prices": feed, "broker": Fills}, engine=engine, until=2 * D)
        assert m.rows("held") == [{"sym": "NEW", "qty": 5}] and not m.rows("todo")
        sent = [(x["at"], r["sym"], r["qty"]) for x in m.record if x.get("to") == "broker" for r in x["add"]["commands"]]
        assert sent == [(8 * H, "OLD", 5), (D + 8 * H, "OLD", -5), (D + 8 * H, "NEW", 5)] or sent == [(8 * H, "OLD", 5), (D + 8 * H, "NEW", 5), (D + 8 * H, "OLD", -5)], sent
        gone = [x["at"] for x in m.record if x.get("to") == "prices" and x["gone"]]
        assert gone == [D + 8 * H + 2]  # not at 18:00, but once the sale has filled
        assert replay(p, m.record).record == m.record
    m = roll_program(only_universe=True).simulate(ROLL, {"prices": rq.Playback({"quotes": (roll_quotes(), "ts")}, delay=120), "broker": Fills}, until=2 * D)
    assert m.rows("held") == [{"sym": "NEW", "qty": 5}, {"sym": "OLD", "qty": 5}]  # what goes wrong without it


@pytest.mark.parametrize("saved", [False, True])
@pytest.mark.parametrize("key", [None, "sym"])
def test_playback_fills_in_what_happened_during_a_restart(tmp_path, key, saved):
    """Also when nothing comes afterwards that would hide the loss."""
    quotes = dataset("quotes", {"sym": STR, "ts": I64, "mid": F64}, key=key, time="ts")
    want = dataset("want", {"sym": STR}, key="sym")
    prices = rq.feed("prices", topics={"sym": STR}, gives=[quotes])
    p = Program(services=[prices], needs={prices: want}, quotes=quotes, status=prices.status)
    data = [{"sym": s, "ts": t, "mid": float(t)} for t in range(0, 50, 10) for s in "AB"]
    whole = p.start(services={"prices": rq.Playback({"quotes": (data, "ts")})}, now=0)
    whole.post(want, {"sym": "A"}, at=5)
    whole.run(until=99)
    for down, up in [(5, 25), (12, 45), (12, 12), (39, 99), (60, 70)]:
        path = tmp_path / f"{down}-{up}"
        m = p.start(services={"prices": rq.Playback({"quotes": (data, "ts")})}, store=rq.Store(path), now=0)
        m.post(want, {"sym": "A"}, at=5)
        m.run(until=down)
        if saved:
            m.checkpoint()
        m.record.close()
        m = p.start(services={"prices": rq.Playback({"quotes": (data, "ts")})}, store=rq.Store(path), now=up)
        m.run(until=max(up, 99))
        assert m.rows("quotes") == whole.rows("quotes") and m.rows("status") == whole.rows("status"), (down, up)


def test_playback_matches_plain_history():
    """With one topic for everything and no delay, a feed gives what a dataset would."""
    p, want = feed_program()
    data = [{"sym": s, "ts": t, "mid": float(t)} for t in range(30) for s in "AB"]
    m = p.start(services={"prices": rq.Playback({"quotes": (data, "ts")}, delay=3)}, now=0)
    m.run([Event(5, up={"want": [{"sym": "A"}]}), Event(20, up={"want": [{"sym": "B"}]}), Event(25, gone={"want": [{"sym": "A"}]})], until=22)
    assert Counter(r["sym"] for r in m.rows("quotes")) == {"A": 23}  # B still warms up
    m.run(until=99)
    assert Counter(r["sym"] for r in m.rows("quotes")) == {"A": 25, "B": 30}  # A left at 25
