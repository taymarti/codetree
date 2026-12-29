"""The markout query with both tables on a Deephaven server, from outside and from inside it."""
import subprocess
import sys
import time
from pathlib import Path

import relq as rq
from relq import F64, I64, STR, col
from relq.backends.deephaven_server import DeephavenServer

rfqs = rq.source("rfqs", {"id": I64, "client": STR, "sym": STR, "ts": I64, "side": I64, "px": F64, "status": STR})
quotes = rq.source("quotes", {"sym": STR, "ts": I64, "bid": F64, "ask": F64})
mids = quotes.select("sym", "ts", mid=(col.bid + col.ask) / 2)
SEC = 1_000_000_000

markouts = (
    rfqs.filter((col.status == "DONE") & (col.client == "C7"))
    .asof_join(mids, on=(col.ts + 300 * SEC, "ts"), by="sym", take={"m5": "mid"}, max_age=120 * SEC)
    .with_columns(edge=col.side * (col.m5 - col.px))
    .group_by("sym").agg(n=rq.count(), marked=col.edge.count(), edge=col.edge.mean())
)

SETUP = """
from deephaven import empty_table
quote_table = empty_table(3_000_000).update(["Symbol = `S` + (ii * 7919 % 200)", "Timestamp = epochNanosToInstant(1766707200000000000L + ii * 28_000_000L)",
    "Bid = 100 + (ii * 31 % 99) / 8.0", "Ask = Bid + 0.125"])
rfq_table = empty_table(50_000).update(["Id = ii", "Client = `C` + (ii % 50)", "Symbol = `S` + (ii * 13 % 200)",
    "Timestamp = epochNanosToInstant(1766707200000000000L + ii * 1_600_000_000L)", "Side = ii % 2 == 0 ? 1 : -1", "Price = 106.0", "Status = ii % 3 == 0 ? `LOST` : `DONE`"])
"""
Q = {"sym": "Symbol", "ts": "Timestamp", "bid": "Bid", "ask": "Ask"}
R = {"id": "Id", "client": "Client", "sym": "Symbol", "ts": "Timestamp", "side": "Side", "px": "Price", "status": "Status"}


def go(name, log=None, **src):
    best, out = 9e9, None
    for _ in range(3):
        t = time.perf_counter()
        out = rq.run(markouts, "live", log=log, **src)
        best, log = min(best, time.perf_counter() - t), None
    print(f"{name:52} {best:6.3f} s")
    return sorted((r["sym"], r["n"], r["marked"], r["edge"] and round(r["edge"], 9)) for r in out.to_pylist())


if __name__ == "__main__":
    from pydeephaven import Session
    p = subprocess.Popen([sys.executable, Path(__file__).parents[1] / "tests/dh_server.py", "10399"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
    try:
        while not p.stdout.readline().startswith("ready"):
            pass
        s = Session("localhost", 10399)
        s.run_script(SETUP)
        whole, narrow = DeephavenServer(s), DeephavenServer(s, allows={"filter"})
        a = go("outside, server runs whole queries", print, rfqs=whole.table("rfq_table", R), quotes=whole.table("quote_table", Q))
        b = go("outside, server only filters", print, rfqs=narrow.table("rfq_table", R), quotes=narrow.table("quote_table", Q))
        c = go("outside, server only hands over tables", print, rfqs=DeephavenServer(s, allows=set()).table("rfq_table", R), quotes=DeephavenServer(s, allows=set()).table("quote_table", Q))
        s.close()
    finally:
        p.kill()
    from relq.backends.deephaven_ import start
    start()
    db = {}
    exec(SETUP, db)
    here = DeephavenServer()
    d = go("inside a worker", None, rfqs=here.table(db["rfq_table"], R), quotes=here.table(lambda: db["quote_table"], Q))
    print("same answer:", a == b == c == d, len(a), "rows", a[0])
