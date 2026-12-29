"""Markouts and bars that are written once, when no later quote can change them."""
import sys

import relq as rq
from relq import F64, I64, STR, col

rfqs = rq.source("rfqs", {"id": I64, "sym": STR, "ts": I64, "side": I64, "px": F64}, time="ts", late=0)
quotes = rq.source("quotes", {"sym": STR, "ts": I64, "mid": F64}, time="ts", late=2)  # seconds, here

marks = (rfqs.asof_join(quotes, on=(col.ts + 300, "ts"), by="sym", take={"m5": "mid"})
         .select("id", "ts", edge=col.side * (col.m5 - col.px)))
bars = quotes.select("sym", "mid", bar=col.ts.bucket(60)).group_by("sym", "bar").agg(high=col.mid.max(), low=col.mid.min(), n=rq.count())

app = rq.App(marks=marks.final(), bars=bars.final(), running=marks.agg(n=rq.count(), edge=col.edge.mean()))
app.on_late(lambda source, rows, rt: print(f"   too late for {source}: {rows}"))


def log(name):
    return rq.Send(lambda t: [print(f"   {name}: {r}") for r in t.to_pylist()], "append")


if __name__ == "__main__":
    print(marks.final().explain(), "\n")
    rt = app.start(*(sys.argv[1:] or ["python", "live"]), to={"marks": log("mark"), "bars": log("bar ")})
    rt.stage(rfqs=[dict(id=1, sym="TY", ts=100, side=1, px=110.0)])
    for ts, mid in ((95, 110.0), (130, 110.25), (125, 1.0), (399, 110.5), (401, 111.0), (400, 110.75), (404, 111.5)):
        print(f"quote at {ts}")
        rt.stage(quotes=[dict(sym="TY", ts=ts, mid=mid)])
        rt.cycle()
    print("end of day")
    rt.advance(rfqs=None, quotes=None)
    rt.cycle()
    rt.close()
