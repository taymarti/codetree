"""A program inside csp does what it does without."""
import importlib.util
import json
import random
import subprocess
import sys
from datetime import datetime, timedelta

import pytest
from test_events import Broker, alert_program, follow_ups, market_maker, walk

from relq import replay
from relq.datasets import KNOWN

if importlib.util.find_spec("csp") is None:
    pytest.skip("csp is not installed", allow_module_level=True)
from relq.backends.csp_ import ZERO, run  # noqa: E402  isort: skip
import csp  # noqa: E402  after the line above, which protects a running Java machine

US = 1000
T = datetime(2026, 1, 5)
BASE = int((T - ZERO).total_seconds()) * 10**9


@pytest.fixture(autouse=True)
def fresh():
    KNOWN.clear()


def ticks(rows, at):
    out = {}
    for r in rows:
        out.setdefault(r[at], []).append(r)
    return [(ZERO + timedelta(microseconds=t // 1000), rs) for t, rs in sorted(out.items())]


def lines(m):
    return [json.dumps({k: v for k, v in x.items() if k != "n"}, sort_keys=True) for x in m.record if x["by" if "by" in x else "to"] != "start"]


@pytest.mark.parametrize("settings", [{}, {"send": "each_step"}, {"feedback": "next_step"}])
def test_market_maker(settings):
    for seed in range(3):
        KNOWN.clear()
        p, mids = market_maker(**settings)
        rows = [{**r, "at": BASE + r["at"] * US} for r in walk(random.Random(seed))]
        delay = [0, 15 * US, 700][seed]  # the last is less than csp can tell apart
        want = p.simulate({"mids": rows}, {"broker": Broker(mids, delay)})
        got = run(p, {"mids": ticks(rows, "at")}, T, T + timedelta(seconds=1), {"broker": Broker(mids, delay)})
        assert lines(got) == lines(want) and len(lines(got)) > 300
        assert replay(p, got.record).record == got.record


def test_timers():
    p = alert_program()
    r = random.Random(1)
    rows = [{"sym": r.choice("ABC"), "ts": BASE + US * t, "mid": 1.0} for t in sorted(r.sample(range(400), 40))]
    want = p.simulate({"quotes": rows})
    got = run(p, {"quotes": ticks(rows, "ts")}, T, T + timedelta(seconds=1))
    assert lines(got) == lines(want) and sum('"timer"' in x for x in lines(got)) > 10


def test_events_at_the_same_time_keep_relqs_order():
    a, b = {"name": "A", "n": 0, "at": BASE + US}, {"name": "B", "n": 0, "at": BASE + US}
    m = run(follow_ups(), {"ev": [(T + timedelta(microseconds=1), a), (T + timedelta(microseconds=1), b)]}, T, T + timedelta(seconds=1))
    seq = ["".join(f"{r['name']}{r['n']}" for n in ("ev", "more") for r in x.get("up", {}).get(n, [])) for x in m.record if x["by"] != "start"]
    assert seq == ["A0", "A1", "A2", "B0", "B1", "B2"]  # csp gives rows of one curve one cycle each


def test_as_part_of_a_graph():
    from relq.backends.csp_ import node
    p, mids = market_maker()
    rows = [{**r, "at": BASE + r["at"] * US} for r in walk(random.Random(0))]

    @csp.graph
    def whole():
        out = node(p, {"mids": csp.curve(object, ticks(rows, "at"))}, {"broker": Broker(mids, 0)})
        halts = csp.apply(csp.filter(csp.apply(out, lambda x: "halts" in x, bool), out), lambda x: x["halts"][0].added[0]["sym"], str)
        csp.add_graph_output("halted", halts)
    got = csp.run(whole, starttime=T, endtime=T + timedelta(seconds=1))["halted"]
    assert sorted(s for _, s in got) == ["A", "B", "C"]


def test_csp_leaves_signal_handlers_alone():
    """Java dies of a null check once csp has put its handler for signal 11 in place."""
    code = """
import ctypes, sys
libc = ctypes.CDLL(None)
def handler():
    b = ctypes.create_string_buffer(256); libc.sigaction(11, None, b); return b.raw[:8]
libc.signal(11, 1)
a = handler(); __import__(sys.argv[1]); print(handler() == a)
"""
    ask = lambda m: subprocess.run([sys.executable, "-c", code, m], capture_output=True, text=True).stdout.strip()  # noqa: E731
    assert ask("relq.backends.csp_") == "True"
    assert ask("csp") == "False"  # otherwise the protection isn't needed any more
