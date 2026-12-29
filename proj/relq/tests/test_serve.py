"""What clients see and may do."""
import json
import random
import threading
import time
import urllib.error
import urllib.request
from collections import Counter

import pytest

import relq as rq
from relq import F64, I64, STR, Api, Catalog, Client, Program, col, component, dataset, replay
from relq.datasets import KNOWN


@pytest.fixture(autouse=True)
def fresh():
    KNOWN.clear()


def program():
    mids = dataset("mids", {"sym": STR, "at": I64, "mid": F64}, key="sym", units={"mid": "price"}, doc="latest prices")
    knobs = rq.parameters("knobs", width=0.5, most=3)
    notes = dataset("notes", {"n": I64, "text": STR})
    made = dataset("made", {"n": I64, "v": I64})

    @component(reads={"notes": notes}, emits=[made])
    def double(ch, me):  # two steps in one event
        for r in ch.notes.added:
            me.emit(made, n=r["n"], v=2 * r["n"])
    q = knobs.on(mids).select("sym", "at", bid=col.mid - col.width, ask=col.mid + col.width)
    pair = notes.join(made, on="n", how="left").select("n", "v")
    return Program(components=[double], quotes=q, knobs=knobs, mids=mids, pair=pair), mids, knobs, notes


@pytest.fixture
def running():
    p, mids, knobs, notes = program()
    m = p.start()
    t = threading.Thread(target=m.run_live, daemon=True)
    t.start()
    api = Api(m, writable=[mids, knobs, notes])
    yield p, m, api
    api.close()
    m.close()
    t.join()


def test_parameters_everywhere():
    p, mids, knobs, _ = program()
    q = p.outputs["quotes"]
    data = [{"sym": "A", "at": 1, "mid": 10.0}]
    assert Catalog().bind(mids, data).run(q).to_pylist() == [{"sym": "A", "at": 1, "bid": 9.5, "ask": 10.5}]
    assert Catalog().bind(mids, data).bind(knobs, [{"one": 0, "width": 1.0, "most": 3}]).run(q).to_pylist()[0]["bid"] == 9.0
    assert p.simulate({"mids": data}).rows("quotes")[0]["bid"] == 9.5
    assert p.start(knobs=[{"one": 0, "width": 2.0, "most": 3}], mids=data).run().rows("quotes")[0]["bid"] == 8.0
    with pytest.raises(TypeError):
        rq.parameters("x", a=None)


def test_over_http(running):
    p, m, api = running
    c = Client(api.serve())
    about = c.describe()
    assert about["outputs"]["quotes"] == {"columns": {"sym": "str", "at": "i64", "bid": "f64", "ask": "f64"}, "key": ["sym"]}
    assert about["inputs"]["knobs"]["defaults"] == {"one": 0, "width": 0.5, "most": 3} and about["inputs"]["mids"]["units"] == {"mid": "price"}
    big = 2**62 + 1
    c.request("mids", [{"sym": "A", "at": big, "mid": 10.0}, {"sym": "B é&", "at": 2, "mid": float("inf")}])
    assert c.read("quotes", sym="A") == [{"sym": "A", "at": big, "bid": 9.5, "ask": 10.5}]
    assert c.read("quotes", sym="B é&")[0]["ask"] == float("inf")
    f = c.follow("quotes", sym="A")
    assert next(f)["first"]
    c.request("knobs", {**c.read("knobs")[0], "width": 1})
    x = next(f)
    assert x["added"] == [{"sym": "A", "at": big, "bid": 9.0, "ask": 11.0}] and x["removed"][0]["bid"] == 9.5
    c.request("mids", delete={"sym": "A"})
    assert next(f)["removed"][0]["bid"] == 9.0
    f.close()
    raw = json.load(c._open("read/quotes", _text="1"))
    assert raw["rows"][0]["at"] == "2" and raw["total"] == 1
    assert canon_replay(p, m)
    for go, what in [(lambda: c.read("nope"), "404: nothing called 'nope' to read"), (lambda: c.read("quotes", x=1), "400: quotes has no column"), (lambda: c.request("made", {"n": 1, "v": 1}), "404"),
                     (lambda: c.request("mids", {"sym": None, "at": 1, "mid": 1.0}), "400: mids: null in its key"), (lambda: c.request("mids", {"sym": "A"}), "404: no column"), (lambda: c.request("mids", {"sym": "A", "at": "x", "mid": 1}), "400")]:
        with pytest.raises(RuntimeError, match=what):
            go()
    assert m.error is None


def canon_replay(p, m):
    with m.busy:
        lines = list(m.record)
        want = m.rows("quotes")
    return replay(p, lines).rows("quotes") == want


def test_strangers(running):
    p, m, api = running
    url = api.serve()
    def ask(path="/describe", data=None, **headers):
        try:
            urllib.request.build_opener(urllib.request.ProxyHandler({})).open(urllib.request.Request(url + path, data, headers), timeout=5)
            return 200
        except urllib.error.HTTPError as e:
            return e.code
    assert ask() == 200
    assert ask(Host="evil.example") == 403  # a page elsewhere whose name now points here
    assert ask("/request/notes", b'{"rows": [{"n": 1, "text": ""}]}', **{"Content-Type": "text/plain"}) == 415  # what a browser sends without asking
    with pytest.raises(ValueError, match="who is asking"):
        api.serve(host="0.0.0.0")
    api.close()
    api = Api(m, writable=["knobs"], may=lambda who, action, name: action == "read" and name != "mids" or who == "boss")
    url = api.serve(user=lambda h: {"1": "boss", "2": "clerk"}.get(h.get("X-Key")))
    assert ask() == 401
    clerk, boss = Client(url, {"X-Key": "2"}), Client(url, {"X-Key": "1"})
    assert "mids" not in clerk.describe()["outputs"] and not clerk.describe()["inputs"] and boss.describe()["inputs"]
    for go in (lambda: clerk.read("mids"), lambda: clerk.request("knobs", {"one": 0, "width": 1.0, "most": 1})):
        with pytest.raises(RuntimeError, match="403"):
            go()
    boss.request("knobs", {"one": 0, "width": 1.0, "most": 1})
    api.close()


def test_followers_add_up_and_never_see_half_an_event(running):
    """Slow and fast clients both end with what the program has, and in every state they see, each note has
    its double."""
    p, m, api = running
    stop, wrong, ends = threading.Event(), [], []
    watch = api.follow("pair")
    tell = watch._tell
    watch._tell = lambda version, u: (wrong.extend(r for r in u.added if r["v"] is None and r not in u.removed), tell(version, u))

    def client(pause):
        have, f = Counter(), api.follow("pair")
        while True:
            x = f.next(0.2)
            if x is None:
                if stop.is_set():
                    break
                continue
            for r in x["added"]:
                have[tuple(r.items())] += 1
            for r in x["removed"]:
                have[tuple(r.items())] -= 1
            wrong.extend(t for t, k in have.items() if k < 0 or k and dict(t)["v"] is None)
            time.sleep(pause)
        ends.append(+have)
    ts = [threading.Thread(target=client, args=(pause,)) for pause in (0, 0.001, 0.05)]
    [t.start() for t in ts]
    r = random.Random(1)
    for i in range(300):
        m.post("notes", {"n": i, "text": str(r.random())})
    api.request("notes", {"n": 1000, "text": ""})
    stop.set()
    [t.join() for t in ts]
    want = Counter(tuple(x.items()) for x in m.rows("pair"))
    assert not wrong and all(e == want for e in ends) and want.total() == 301


def test_a_request_waits_for_what_it_causes(running):
    p, m, api = running
    for i in range(20):
        v = api.request("notes", {"n": i, "text": ""})["version"]
        got = api.read("pair", {"n": i})
        assert got["rows"] == [{"n": i, "v": 2 * i}] and got["version"] >= v
    m.stop()
    time.sleep(0.05)
    with pytest.raises(TimeoutError, match="not running"):
        api.request("notes", {"n": 1, "text": ""}, timeout=0.1)
