"""The trading library, on a market with delays, small sizes and rejections."""
import json
import random

import pytest
from gen import canon
from test_recover import Cut, Flaky

import relq as rq
from relq import F64, I64, STR, Program, col, component, contents, dataset, replay
from relq.datasets import KNOWN
from relq.events import Event
from relq_trading import DONE, Flow, Paper, gate, pursue
from relq_trading.parts import asks, refusals


@pytest.fixture(autouse=True)
def fresh():
    KNOWN.clear()


def desk(together=False, tries=3, halts=False, price=False):
    flow = Flow()
    quotes = dataset("quotes", {"sym": STR, "ts": I64, "bid": F64, "ask": F64, "bid_size": I64, "ask_size": I64}, key="sym", time="ts")
    targets = dataset("targets", {"sym": STR, "at": I64, "qty": I64}, key="sym", time="at")
    limits = dataset("limits", {"sym": STR, "most": I64, "largest": I64}, key="sym")
    halted = dataset("halted", {"sym": STR}, key="sym")
    want, no = asks("asks", flow), refusals("refused")
    prices = quotes.select("sym", buy=col.bid, sell=col.ask) if price else None
    p = Program(components=[pursue("work", targets, flow, want, allowed=quotes.select("sym"), price=prices, together=together, retry=20, tries=tries), gate("risk", want, flow, limits, no, halted=halted if halts else None)],
                services=[flow.service()], position=flow.position, open=flow.open, exposure=flow.exposure, refused=no, orders=flow.orders, state=flow.state, fills=flow.fills, reports=flow.reports, asks=want,
                pnl=flow.pnl(quotes.select("sym", mid=(col.bid + col.ask) / 2)))
    return p, flow, quotes


def market(r, n=80, syms="AB", big=None):
    px, out = {s: 100 for s in syms}, []
    for t in range(n):
        s = r.choice(syms)
        px[s] += r.choice([-1, 0, 1])
        out.append({"sym": s, "ts": t * 3, "bid": px[s] - 1.0, "ask": px[s] + 1.0, "bid_size": big or r.randint(0, 4), "ask_size": big or r.randint(0, 4)})
    return out


def check(m, flow, limit=None):
    """What has to hold whatever happens."""
    orders = {r["id"]: r for r in m.rows("orders")}
    fills, reports = m.rows("fills"), m.rows("reports")
    for i, o in orders.items():
        mine = [f for f in fills if f["id"] == i]
        said = [x["state"] for x in reports if x["id"] == i]
        assert sum(f["qty"] for f in mine) * (1 if o["qty"] > 0 else -1) <= abs(o["qty"]) and all((f["qty"] > 0) == (o["qty"] > 0) for f in mine)
        assert said[:1] in ([], ["accepted"], ["rejected"], ["canceled"]) and all(s not in DONE for s in said[:-1])
        if o["px"] is not None:
            assert all((f["px"] - o["px"]) * (1 if o["qty"] > 0 else -1) <= 0 for f in mine)
        if said[-1:] == ["filled"]:
            assert sum(f["qty"] for f in mine) == o["qty"]
    have = contents(m.record if isinstance(m.record, list) else m.record.lines())
    if limit is not None:  # at every moment, not just the end
        pos = {}
        for x in m.record if isinstance(m.record, list) else m.record.lines():
            for f in x.get("up", {}).get("orders_fills", []):
                pos[f["sym"]] = pos.get(f["sym"], 0) + f["qty"]
                assert abs(pos[f["sym"]]) <= limit, x
    return orders, fills, have


LIMITS = [{"sym": s, "most": 6, "largest": 5} for s in "AB"]


def test_positions_reach_targets_and_never_pass_limits():
    reached = canceled = refused = 0
    for seed in range(24):
        r = random.Random(seed)
        KNOWN.clear()
        p, flow, quotes = desk(price=seed % 4 == 3)
        bad = r.random() < 0.3
        rej = (lambda o, n=[0]: n.__setitem__(0, n[0] + 1) or ("busy" if n[0] % 3 == 0 else None)) if bad else None
        broker = Paper(flow, quotes, out=r.choice([0, 2, 7]), back=r.choice([0, 1, 9]), fee=lambda o, q, px: 0.01 * abs(q), reject=rej)
        ts = [{"sym": r.choice("AB"), "at": r.randrange(150), "qty": r.randint(*((-9, 9) if seed % 2 else (-2, 2)))} for _ in range(8)]
        q = market(r) + [{"sym": s, "ts": 300 + 30 * i, "bid": 99.0, "ask": 101.0, "bid_size": 100, "ask_size": 100} for i in range(12) for s in "AB"]
        m = p.simulate({"quotes": q, "targets": ts, "limits": LIMITS}, {"broker": broker}, engine=r.choice(["live", "live", "pandas"]))
        orders, fills, have = check(m, flow, limit=6)
        assert all(abs(o["qty"]) <= 5 for o in orders.values())
        want = {t["sym"]: t["qty"] for t in sorted(ts, key=lambda t: t["at"])}
        pos = {x["sym"]: x["qty"] for x in m.rows("position")}
        for s, w in want.items():
            if abs(w) <= 5 and not bad and seed % 4 != 3 and not any(o["sym"] == s for o in m.rows("open")):
                if not any(o["id"].startswith("work") and o["sym"] == s for o in [a for a in m.rows("asks") if a["id"] in {x["id"] for x in m.rows("refused")}]):
                    assert pos.get(s, 0) == w, (seed, s)
                    reached += 1
        canceled += sum(x["state"] == "canceled" for x in m.rows("state"))
        refused += len(m.rows("refused"))
        cash = {s: 0.0 for s in "AB"}
        for f in fills:
            cash[f["sym"]] -= f["qty"] * f["px"] + 0.01 * abs(f["qty"])
        for x in m.rows("pnl"):
            last = [y for y in q if y["sym"] == x["sym"]][-1]
            assert x["pnl"] == pytest.approx(cash[x["sym"]] + x["qty"] * (last["bid"] + last["ask"]) / 2)
        for n, rel in p.relations().items():  # every one of these relations also works in research
            assert canon(rq.run(rel, "polars", **{s.name: have.get(s.name, []) for s in rel.plan().sources})) == canon(m.rt.read(m.output_of[n])), n
        assert replay(p, m.record).record == m.record
    assert reached > 15 and canceled and refused


def one(p, flow, quotes, events, **kw):
    m = p.start(services={"broker": Paper(flow, quotes, **kw)}, now=0)
    m.post("limits", LIMITS)
    m.run(Event(t, up={n: [r]}) for t, n, r in events)
    return m


def q(sym, ts, bid, ask, size=100):
    return ts, "quotes", {"sym": sym, "ts": ts, "bid": bid, "ask": ask, "bid_size": size, "ask_size": size}


def t(sym, at, qty):
    return at, "targets", {"sym": sym, "at": at, "qty": qty}


def by_hand(flow, quotes, **paper):
    """Orders asked for by hand, through a gate."""
    limits, want, no = dataset("limits", {"sym": STR, "most": I64, "largest": I64}, key="sym"), asks("asks", flow), refusals("refused")
    p = Program(components=[gate("risk", want, flow, limits, no)], services=[flow.service()], fills=flow.fills, refused=no, open=flow.open, reports=flow.reports, orders=flow.orders)
    m = p.start(services={"broker": Paper(flow, quotes, **paper)}, now=0)
    m.post("limits", LIMITS)
    m.post("quotes", q("A", 0, 99., 101., 3)[2])

    def ask(i, qty, live=True, px=None, at=None):
        m.post("asks", {"id": i, "sym": "A", "qty": qty, "px": px, "group": None, "live": live}, at=at)
        m.run(until=at)
    return m, ask


def test_the_gate_counts_orders_that_are_still_open():
    p, flow, quotes = desk()
    m, ask = by_hand(flow, quotes, out=50)
    ask("1", 4, at=1)
    ask("2", 3, at=2)  # 7 if both fill
    ask("3", 2, at=3)
    ask("4", -5, at=4)  # -5 at worst, if only this one fills
    ask("5", -2, at=5)
    assert [(r["id"], r["why"]) for r in m.rows("refused")] == [("2", "A: could reach 7, the limit is 6"), ("5", "A: could reach -7, the limit is -6")]
    ask("3", 2, live=False, at=6)
    ask("6", 2, at=7)  # 3 is on its way out, but may still fill
    assert [r["id"] for r in m.rows("refused")] == ["2", "5", "6"]
    ask("1", 5, at=8)  # asking for more of the same order
    assert m.rows("refused")[0]["why"] == "A: could reach 7, the limit is 6" and [o["qty"] for o in m.rows("orders")] == [4, 2, -5]


def test_a_quote_trades_no_more_than_its_size():
    p, flow, quotes = desk()
    m, ask = by_hand(flow, quotes)
    ask("1", 2, at=1)
    ask("2", 2, at=2)
    ask("3", 1, px=100.0, at=3)
    assert [(f["id"], f["qty"]) for f in m.rows("fills")] == [("1", 2), ("2", 1)]
    m.post("quotes", q("A", 5, 98., 100., 1)[2], at=5)
    m.run()
    assert [(f["id"], f["qty"], f["px"]) for f in m.rows("fills")][2:] == [("2", 1, 100.0)]  # at the market goes first
    m.post("quotes", q("A", 6, 97., 99., 9)[2], at=6)
    m.run()
    assert [(f["id"], f["qty"], f["px"]) for f in m.rows("fills")][-1] == ("3", 1, 100.0)  # it rested at 100


def test_partial_fills_and_a_change_of_mind():
    p, flow, quotes = desk()
    m = one(p, flow, quotes, [q("A", 1, 99., 101., 2), t("A", 2, 5), q("A", 10, 100., 102., 1), t("A", 12, -1), q("A", 20, 98., 100., 9)], out=3, back=1)
    assert [(f["qty"], f["px"], f["at"]) for f in m.rows("fills")] == [(2, 101.0, 5), (1, 102.0, 10), (-1, 100.0, 19), (-3, 98.0, 20)]  # canceled at 15, known at 16, and the new one arrives at 19
    assert [(x["id"], x["state"]) for x in m.rows("state")] == [("work-1", "canceled"), ("work-2", "filled")]
    assert m.rows("position")[0]["qty"] == -1


def test_profit_of_what_is_closed_needs_no_price():
    p, flow, quotes = desk()
    m = one(p, flow, quotes, [q("A", 1, 99., 101.), q("B", 1, 9., 11.), t("A", 2, 2), t("B", 2, 1), q("A", 3, 104., 106.), t("A", 4, 0)])
    m.run([Event(9, gone={"quotes": [{"sym": "A"}, {"sym": "B"}]})])
    assert [(r["sym"], r["pnl"]) for r in m.rows("pnl")] == [("A", 2 * 104.0 - 2 * 101.0), ("B", None)]


def test_a_group_passes_together_or_not_at_all():
    for size, passes in ((5, True), (6, False)):
        KNOWN.clear()
        p, flow, quotes = desk(together=True)
        m = p.start(services={"broker": Paper(flow, quotes)}, now=0)
        m.post("limits", LIMITS)
        m.post("quotes", [q("A", 0, 99., 101.)[2], q("B", 0, 99., 101.)[2]])
        m.post("targets", [t("A", 0, 3)[2], t("B", 0, size)[2]])
        m.run()
        assert len(m.rows("position")) == (2 if passes else 0)
        assert [x["why"] for x in m.rows("refused")] == ([] if passes else ["B: 6 is more than 5 in one order"] * 2)


def test_rejections_are_tried_again_a_few_times():
    p, flow, quotes = desk(tries=3)
    seen = []
    m = one(p, flow, quotes, [q("A", 1, 99., 101.), t("A", 2, 5)], reject=lambda o: seen.append(o) or "closed")
    assert len(seen) == 3 and [x["at"] for x in m.rows("reports")] == [2, 22, 42]
    m.run([Event(100, up={"targets": [t("A", 100, 4)[2]]})])
    assert len(seen) == 6


def test_halts_and_missing_limits():
    p, flow, quotes = desk(halts=True)
    m = p.start(services={"broker": Paper(flow, quotes)}, now=0)
    m.post("quotes", [q(s, 0, 99., 101.)[2] for s in "ABC"])
    m.post("limits", LIMITS)
    m.post("halted", {"sym": "A"})
    m.post("targets", [t(s, 0, 1)[2] for s in "ABC"])
    m.run()
    assert [x["why"] for x in m.rows("refused")] == ["A is halted", "no limit is set for C"] and [x["sym"] for x in m.rows("position")] == ["B"]


def test_an_order_can_be_changed():
    KNOWN.clear()
    flow, quotes = Flow(by={"venue": STR, "sym": STR}), dataset("quotes", {"venue": STR, "sym": STR, "bid": F64, "ask": F64}, key=("venue", "sym"))
    hand = dataset("hand", {"id": STR, "qty": I64, "px": F64, "live": rq.BOOL}, key="id")

    @component(reads={"hand": hand}, emits=[flow.orders])
    def pass_on(ch, me):
        for r in ch.hand.added:
            me.emit(flow.orders, venue="X", sym="A", group=None, **r)
    p = Program(components=[pass_on], services=[flow.service()], fills=flow.fills, state=flow.state, reports=flow.reports)
    m = p.start(services={"broker": Paper(flow, quotes)}, now=0)
    m.post(quotes, {"venue": "X", "sym": "A", "bid": 99.0, "ask": 101.0})
    m.post(hand, {"id": "1", "qty": 5, "px": 100.0, "live": True}, at=1)
    m.post(hand, {"id": "1", "qty": 7, "px": 100.5, "live": True}, at=2)
    m.post(quotes, {"venue": "X", "sym": "A", "bid": 99.0, "ask": 100.2}, at=3)
    m.post(hand, {"id": "2", "qty": -1, "px": 100.4, "live": True}, at=4)
    m.post(hand, {"id": "2", "qty": -1, "px": 99.0, "live": True}, at=5)
    m.run()
    assert [(f["id"], f["qty"], f["px"], f["at"]) for f in m.rows("fills")] == [("1", 7, 100.5, 3), ("2", -1, 99.0, 5)]


def test_stale_quotes_do_not_fill():
    p, flow, quotes = desk()
    m = one(p, flow, quotes, [q("A", 1, 99., 101.), t("A", 50, 2), q("A", 60, 99., 105.)], stale=10)
    assert [(f["at"], f["px"]) for f in m.rows("fills")] == [(60, 105.0)]


def test_restarts(tmp_path):
    """Cut off anywhere, with the simulated market inside the program: the limits hold, nothing is traded
    twice, and the target is reached."""
    r = random.Random(3)
    qs = market(r, 25, "A") + [{"sym": "A", "ts": 100 + 30 * i, "bid": 99.0, "ask": 101.0, "bid_size": 9, "ask_size": 9} for i in range(8)]
    ts = [{"sym": "A", "at": 5, "qty": 5}, {"sym": "A", "at": 30, "qty": -4}, {"sym": "A", "at": 60, "qty": 3}]
    ev = [Event(0, up={"limits": LIMITS})] + sorted([Event(x["ts"], up={"quotes": [x]}) for x in qs] + [Event(x["at"], up={"targets": [x]}) for x in ts], key=lambda e: e.at)
    done = 0
    for at in range(2, 90, 2):
        KNOWN.clear()
        p, flow, quotes = desk()
        cuts, path = at, tmp_path / str(at)
        while True:
            store = Flaky(path, cuts, at % 2)
            try:
                m = p.start(services={"broker": Paper(flow, quotes, out=2, back=3)}, store=store, now=0, every=11)
                had = sum(1 for x in store.lines() if x.get("by") == "outside")
                m.run([Event(max(e.at, m.now), up=json.loads(json.dumps(e.up))) for e in ev[had:]])
                break
            except Cut:
                store.store.close()
                cuts = 10**9
                done += 1
        check(m, flow, limit=6)
        assert m.rows("position")[0]["qty"] == 3 and not m.rows("open"), at
        ids = [f["fill"] for x in store.lines() for f in x.get("up", {}).get("orders_fills", [])]
        assert len(ids) == len(set(ids))
        store.store.close()
    assert done > 20
