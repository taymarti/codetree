"""How many events a second the event manager handles, and where a program's time goes.

    python bench/events.py [events]
"""
import sys
import time

import relq as rq
from relq import F64, I64, STR, Program, col, component, dataset
from relq_trading import Flow, Paper, gate, pursue
from relq_trading.parts import asks, refusals

N = int(sys.argv[1]) if len(sys.argv) > 1 else 20_000
quotes = dataset("quotes", {"sym": STR, "ts": I64, "bid": F64, "ask": F64}, key="sym", time="ts")
rows = [{"sym": f"S{i * 7 % 50}", "ts": i, "bid": 99 + (i * i % 200) / 100, "ask": 101 + (i * i % 200) / 100} for i in range(N)]
mid = quotes.select("sym", mid=(col.bid + col.ask) / 2)
seen = dataset("seen", {"sym": STR, "n": I64}, key="sym")


@component(reads={"mid": mid}, emits=[seen], state={"n": 0})
def note(ch, me):
    me.state.n += 1
    me.emit(seen, sym=ch.mid.added[0]["sym"], n=me.state.n)


def desk():
    flow, limits = Flow(), dataset("limits", {"sym": STR, "most": I64, "largest": I64}, key="sym")
    want, no = asks("asks", flow), refusals("refused")
    level = quotes.select("sym", up=col.bid > 100.0)
    targets = level.select("sym", qty=rq.if_else(col.up, 5, -5))
    p = Program(components=[pursue("work", targets, flow, want), gate("risk", want, flow, limits, no)], services=[flow.service()], position=flow.position, pnl=flow.pnl(mid))
    return p, {"broker": Paper(flow, quotes, out=3, back=2)}, {"limits": [{"sym": f"S{i}", "most": 20, "largest": 20} for i in range(50)]}


def go(name, p, services=None, more=None, engine="live", n=N, **kw):
    t = time.perf_counter()
    m = p.simulate({"quotes": rows[:n], **(more or {})}, services, engine=engine, **kw)
    s = time.perf_counter() - t
    print(f"{name:44} {len(rows[:n]) / s:9,.0f} quotes/s   {m.events:7,} events, {m.steps:7,} steps, {s / m.steps * 1e6:5.0f} us a step")


go("relations only", Program(mid=mid))
go("one component that writes a row per quote", Program(components=[note], seen=seen))
go("the same on pandas, the reference", Program(components=[note], seen=seen), engine="pandas", n=300)
p, s, more = desk()
go("a trading desk: orders, limits, broker, profit", p, s, more)
