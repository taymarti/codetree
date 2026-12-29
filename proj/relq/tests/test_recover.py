"""Restarts: whatever point a program is cut off at, it ends up where it would have been."""
import json
import random

import pytest
from gen import canon
from test_subscriptions import D, H, ROLL, Fills, roll_program, roll_quotes

import relq as rq
from relq import F64, I64, STR, Program, Store, col, component, contents, dataset, replay, service
from relq.datasets import KNOWN
from relq.events import Event


@pytest.fixture(autouse=True)
def fresh():
    KNOWN.clear()


class Cut(BaseException):
    """The process is gone: nothing catches this."""


class Flaky:
    """A store that dies at a certain write, before or after writing it."""

    def __init__(self, path, at, after):
        self.store, self.left, self.after = Store(path), at, after
        self.load, self.save, self.lines = self.store.load, self.store.save, self.store.lines

    def append(self, line):
        self.left -= 1
        if self.left == 0 and not self.after:
            raise Cut
        self.store.append(line)
        if self.left == 0:
            raise Cut


class Exchange:
    """The world outside. It outlives the program, and fills orders whether or not anybody listens."""

    def __init__(self):
        self.orders, self.done, self.twice = {}, {}, 0

    def send(self, o):
        if o["id"] in self.orders:
            self.twice += 1
            return
        self.orders[o["id"]] = o
        self.done[o["id"]] = {"id": o["id"], "k": o["k"], "qty": o["qty"]}


class Link:
    """Our side of it. `resume` compares what was ordered and answered with what the exchange knows."""

    def __init__(self, exchange, lose=False):
        self.x, self.lose = exchange, lose

    def receive(self, change, me):
        for o in change.commands.added:
            self.x.send(o)
            me.reply("fills", self.x.done[o["id"]], delay=2)

    def resume(self, change, unsure, me):
        have = {r["id"] for r in me.given("fills")}
        doubt = {o["id"] for o in unsure.commands.added}
        for o in change.commands.added:
            if o["id"] not in self.x.orders:
                assert o["id"] in doubt, "only commands that were cut off can be missing out there"
                self.x.send(o)
            if o["id"] not in have:
                me.reply("fills", self.x.done[o["id"]], delay=2)


def trader(**settings):
    sig = dataset("sig", {"k": I64, "at": I64, "v": I64}, key="k", time="at")
    orders, fills = dataset("orders", {"id": I64, "k": I64, "qty": I64}), dataset("fills", {"id": I64, "k": I64, "qty": I64})
    level = dataset("level", {"k": I64, "v": I64}, key="k")
    pos = fills.group_by("k").agg(pos=col.qty.sum())
    sent = orders.group_by("k").agg(sent=col.qty.sum())
    gap = level.join(sent, on="k", how="left").select("k", qty=col.v - col.sent.fill_null(0)).filter(col.qty != 0)

    @component(reads={"sig": sig}, emits=[level], state={"seen": 0})
    def smooth(ch, me):
        for r in ch.sig.added:
            me.state.seen += 1
            me.emit(level, k=r["k"], v=(r["v"] + me.state.seen) % 11)
            me.after(5, r["k"])
        for k in ch.timers:  # lets go of it when nothing has happened for a while
            me.emit(level, k=k, v=0)

    @component(reads={"gap": gap}, emits=[orders])
    def trade(ch, me):
        for r in ch.gap.added:
            me.emit(orders, id=me.count("order"), k=r["k"], qty=r["qty"])

    @component(reads={"level": level}, emits=[orders], state={"sent": {}}, name="trade")
    def remember(ch, me):  # with next_step, a component can't see its own orders before it is called again
        for r in ch.level.added:
            if q := r["v"] - me.state.sent.get(str(r["k"]), 0):
                me.state.sent[str(r["k"])] = r["v"]
                me.emit(orders, id=me.count("order"), k=r["k"], qty=q)
    if settings.get("feedback") == "next_step":
        trade = remember
    return Program(components=[smooth, trade], services=[service("exchange", takes=orders, gives=[fills])], pos=pos, level=level, orders=orders, **settings)


def drive(p, x, data, store, every=None, engine="live"):
    """Feed what the log doesn't have yet. The world waits while we are down."""
    m = p.start(engine=engine, services={"exchange": Link(x)}, store=store, every=every, now=0)
    had = sum(len(l.get("up", {}).get("sig", [])) for l in store.lines())
    m.run(Event(r["at"], up={"sig": [r]}) for r in data[had:])
    return m


@pytest.mark.parametrize("settings", [{}, {"send": "each_step"}, {"feedback": "next_step"}])
def test_cut_off_anywhere(tmp_path, settings):
    r = random.Random(1)
    data = sorted(({"k": r.randrange(3), "at": r.randrange(60), "v": r.randrange(11)} for _ in range(25)), key=lambda r: r["at"])
    p, x = trader(**settings), Exchange()
    whole = drive(p, x, data, Store(tmp_path / "whole"))
    n, want = whole.lines, {o: canon(whole.read(o)) for o in p.outputs}
    assert n > 100 and not whole.rows("orders") == []
    for at in range(2, n + 1, 1 if not settings else 4):
        for after in (False, True):
            x, path, every, cuts = Exchange(), tmp_path / f"{at}{after}", r.choice([None, 3, 7]), at
            while True:
                store = Flaky(path, cuts, after)
                try:
                    m = drive(p, x, data, store, every, r.choice(["live", "live", "pandas"]))
                    break
                except Cut:
                    store.store.close()
                    cuts = r.choice([10**9, 10**9, 1, 2, 5, 30])  # sometimes again, soon after
            assert {o: canon(m.read(o)) for o in p.outputs} == want, (at, after)
            assert sorted(x.orders) == sorted(o["id"] for o in m.rows("orders")) and not x.twice
            assert canon(rq.run(p.outputs["pos"], fills=contents(store.lines())["fills"])) == want["pos"]
            store.store.close()


def test_a_service_without_resume_is_told_everything_again(tmp_path):
    want = dataset("want", {"sym": STR}, key="sym")
    q = dataset("q", {"sym": STR, "p": F64}, key="sym")
    p = Program(services=[service("sub", takes=want, gives=[q])], q=q)
    got = []

    class Sub:
        def receive(self, ch, me):
            got.append(([r["sym"] for r in ch.commands.added], [r["sym"] for r in ch.commands.removed]))
    s = Store(tmp_path)
    m = p.start(services={"sub": Sub}, store=s, now=0)
    m.post(want, [{"sym": "A"}, {"sym": "B"}])
    m.run()
    m.checkpoint()
    m.post(want, delete={"sym": "A"})
    m.post(want, {"sym": "C"})
    m.run()
    s.close()
    p.start(services={"sub": Sub}, store=Store(tmp_path), now=0)
    assert got == [(["A", "B"], []), ([], ["A"]), (["C"], []), (["B", "C"], [])]


def test_the_roll_survives_a_restart_overnight(tmp_path):
    """Down from the evening until after the open, on the day the alias moves."""
    def world(p, store, since=0):
        return p.start(services={"prices": rq.Playback({"quotes": (roll_quotes(), "ts")}, delay=120), "broker": Fills2(x)}, store=store, now=since, engine="live")

    class Fills2(Fills):
        def __init__(self, x):
            self.x = x
        def receive(self, ch, me):
            for r in ch.commands.added:
                self.x[r["id"]] = r
            super().receive(ch, me)
        def resume(self, ch, unsure, me):
            have = {r["id"] for r in me.given("fills")}
            ch.commands.added = [r for r in ch.commands.added if r["id"] not in have]
            self.receive(ch, me)
    for down, up in [(17 * H + 100, D + 9 * H), (18 * H + 1, D + 7 * H), (8 * H + 1, 8 * H + 1), (D + 8 * H + 1, D + 8 * H + 700), (D - 1, D)]:
        for how in ("checkpoint", "cut"):
            x, path = {}, tmp_path / f"{down}{how}"
            p = roll_program()
            s = Store(path)
            m = world(p, s)
            for n, rows in ROLL.items():
                m.post(n, rows)
            m.run(until=down)
            if how == "checkpoint":
                m.checkpoint()
            s.close()
            m = world(p, Store(path), up)
            m.run(until=2 * D)
            assert m.rows("held") == [{"sym": "NEW", "qty": 5}] and not m.rows("todo"), (down, up, how)
            assert [r["qty"] for r in x.values()] in ([5, 5, -5], [5, -5, 5])
            assert [(r["sym"], r["state"]) for r in m.rows("status")] == [("NEW", "live")]


def test_followed_tables_are_read_again(tmp_path):
    a, b = dataset("a", {"t": I64, "v": I64}, time="t"), dataset("b", {"k": I64, "v": I64}, key="k")
    out = dataset("out", {"what": STR, "v": I64})

    @component(reads={"a": a, "b": b}, emits=[out])
    def note(ch, me):
        for n in ("a", "b"):
            for r in getattr(ch, n).added:
                me.emit(out, what=n, v=r["v"])
            for r in getattr(ch, n).removed:
                me.emit(out, what="-" + n, v=r["v"])
    p = Program(components=[note], out=out)
    first = {"a": [{"t": 1, "v": 1}, {"t": 1, "v": 1}], "b": [{"k": 1, "v": 1}, {"k": 2, "v": 2}, {"k": 3, "v": 3}]}
    then = {"a": first["a"] + [{"t": 1, "v": 1}, {"t": 2, "v": 9}], "b": [{"k": 1, "v": 1}, {"k": 2, "v": 7}]}
    s = Store(tmp_path)
    p.start(store=s, now=0, **first).run().checkpoint()
    s.close()
    s = Store(tmp_path)
    m = p.start(store=s, now=0, **then).run()
    assert [(r["what"], r["v"]) for r in contents(m.record.lines())["out"]][5:] == [("a", 1), ("a", 9), ("b", 7), ("-b", 2), ("-b", 3)]
    s.close()
    with pytest.raises(ValueError, match="only grows, but 3 rows"):
        p.start(store=Store(tmp_path), now=0, a=[{"t": 2, "v": 9}], b=[])


def test_files(tmp_path):
    p = trader()
    s = Store(tmp_path)
    with pytest.raises(RuntimeError, match="in use"):
        Store(tmp_path)
    m = drive(p, Exchange(), [{"k": 1, "at": 1, "v": 4}], s)
    n = m.lines
    s.close()
    log = next(tmp_path.glob("log-*"))
    text = log.read_bytes()
    log.write_bytes(text + b'{"n": 99, "at"')  # cut off while writing
    s = Store(tmp_path)
    assert len(list(s.lines())) == n and log.read_bytes() == text
    m.checkpoint()
    s.append({"n": n, "at": 0, "by": "x"})
    assert [x["n"] for x in s.lines(n)] == [n] and len(list(s.lines())) == n + 1
    s.close()
    log.write_bytes(text.replace(b'"by"', b'"by', 1))
    with pytest.raises(ValueError, match="damaged"):
        list(Store(tmp_path).lines())


def test_a_changed_program(tmp_path):
    p = trader()
    s = Store(tmp_path)
    m = drive(p, x := Exchange(), [{"k": 1, "at": 1, "v": 4}], s)
    m.checkpoint()
    s.close()
    KNOWN.clear()
    new = trader()
    new.outputs["n"] = new.outputs["orders"].agg(n=rq.count())
    s = Store(tmp_path)
    with pytest.raises(ValueError, match="not the one that made this checkpoint"):
        new.start(store=s, services={"exchange": Link(x)})
    m = new.start(store=s, services={"exchange": Link(x)}, accept={"program"})
    assert m.rows("n") == [{"n": len(x.orders)}]
    m.post("sig", {"k": 2, "at": 2, "v": 1})
    m.run()
    s.close()
    s = Store(tmp_path)
    m = new.start(store=s, services={"exchange": Link(x)})  # the new one is at home now
    assert m.rows("n") == [{"n": len(x.orders)}]
    with pytest.raises(ValueError, match="lines were logged after"):
        trader().start(store=s, services={"exchange": Link(x)}, accept={"program"})


def test_the_record_is_plain_text(tmp_path):
    p = trader()
    s = Store(tmp_path)
    m = drive(p, Exchange(), [{"k": 1, "at": 1, "v": 4}], s)
    lines = list(s.lines())
    assert json.loads(json.dumps(lines)) == lines and replay(p, lines).rows("pos") == m.rows("pos")
