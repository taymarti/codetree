"""Quotes from a ticking Deephaven table in this process, through markouts and bars: how far behind the app is.

    python bench/feeds.py [quotes a second] [rows there at the start]
"""
import pathlib
import sys
import time

import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).parents[1] / "examples"))
import relq as rq  # noqa: E402
from relq import F64, I64, STR, col  # noqa: E402
from relq.backends.deephaven_ import start  # noqa: E402
from relq.backends.deephaven_server import DeephavenServer  # noqa: E402

RATE, START = int(sys.argv[1]) if len(sys.argv) > 1 else 10_000, int(sys.argv[2]) if len(sys.argv) > 2 else 1_000_000
MS = 1_000_000
rfqs = rq.source("rfqs", {"id": I64, "sym": STR, "ts": I64, "side": I64, "px": F64}, time="ts", late=100 * MS)
quotes = rq.source("quotes", {"id": I64, "sym": STR, "ts": I64, "bid": F64, "ask": F64}, time="ts", late=100 * MS)
last = quotes.group_by("sym", "ts").agg(mid=((col.bid + col.ask) / 2).max())
marks = rfqs.asof_join(last, on=(col.ts + 2000 * MS, "ts"), by="sym", take={"m": "mid"}).select("id", "ts", edge=col.side * (col.m - col.px))
bars = quotes.select("sym", mid=(col.bid + col.ask) / 2, bar=col.ts.bucket(1000 * MS)).group_by("sym", "bar").agg(high=col.mid.max(), n=rq.count())
lag, done = [], [0, 0]


def seen(update, _):
    lag.append((time.time_ns() - update.added[0]["ts"]) / 1e6)


if __name__ == "__main__":
    start(heap="4g")
    from deephaven import empty_table, merge, time_table
    old = empty_table(START).update([f"Timestamp = now() - (long)({START} - ii) * {10**9 // RATE}L"])
    now = time_table(f"PT{1 / RATE:.9f}s", blink_table=False)
    q = merge([old, now]).update(["Id = ii", "Symbol = `S` + (ii * 7919 % 200)", "Bid = 100 + (ii * 31 % 99) / 8.0", "Ask = Bid + 0.125", "Venue = `X`"])
    r = q.where("Id % 100 = 0").view(["Id", "Symbol", "Timestamp", "Side = Id % 200 = 0 ? 1 : -1", "Price = 106.0"])
    here = DeephavenServer()
    app = rq.App(marks=marks.final(), bars=bars.final(), newest=quotes.agg(ts=col.ts.max())).listen("newest", seen)
    names = {"id": "Id", "sym": "Symbol", "ts": "Timestamp"}
    t = time.perf_counter()
    rt = app.start("python", "live", keep=False, to={"marks": rq.Send(lambda t: done.__setitem__(0, done[0] + t.num_rows), "append"), "bars": rq.Send(lambda t: done.__setitem__(1, done[1] + t.num_rows), "append")},
                   quotes=here.table(q, names | {"bid": "Bid", "ask": "Ask"}), rfqs=here.table(r, names | {"side": "Side", "px": "Price"}))
    a = time.perf_counter()
    rt.cycle()
    print(f"{START:,} quotes at the start: copied in {a - t:.2f} s, first cycle {time.perf_counter() - a:.2f} s")
    lag.clear()
    end, took = time.monotonic() + 15, []
    while time.monotonic() < end:
        rt.wait(1)
        t = time.perf_counter()
        rt.cycle()
        took.append(time.perf_counter() - t)
    lag = np.array(lag[len(lag) // 3:])
    print(f"{RATE:,} quotes a second: {len(took)} cycles, median {np.median(took) * 1e3:.1f} ms each, {100 * sum(took) / 15:.0f}% busy")
    print(f"age of the newest quote when the app has processed it: median {np.median(lag):.0f} ms, 99% {np.quantile(lag, .99):.0f} ms")
    print("markouts and bars written:", done, " rows held:", {n: u.held() for n, u in rt.units.items()}, " problems:", rt.failed, rt.lost, dict(rt.late))
    rt.close()
