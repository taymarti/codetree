"""One query, three deployments: python examples/markouts_providers.py"""
import sqlite3
import time

import numpy as np
import pyarrow as pa
import pyarrow.compute as pc

import relq as rq
from relq import F64, I64, STR, col

rfqs = rq.source("rfqs", {"id": I64, "client": STR, "sym": STR, "ts": I64, "side": I64, "px": F64, "status": STR})
quotes = rq.source("quotes", {"sym": STR, "ts": I64, "bid": F64, "ask": F64})
mids = quotes.select("sym", "ts", mid=(col.bid + col.ask) / 2)

markouts = (
    rfqs.filter((col.status == "DONE") & (col.client == "ACME"))
    .asof_join(mids, on=(col.ts + 300, "ts"), by="sym", take={"m5": "mid"}, max_age=120)
    .with_columns(edge=col.side * (col.m5 - col.px))
    .group_by("sym").agg(n=rq.count(), marked=col.edge.count(), edge=col.edge.mean())
)

# --- made-up data: 200 symbols, a day of quotes, a day of RFQs ---
rng, syms, N, M = np.random.default_rng(0), np.array([f"S{i:03}" for i in range(200)]), 3_000_000, 50_000
QUOTES = pa.table({"sym": rng.choice(syms, N), "ts": np.sort(rng.integers(0, 86_400_000, N)), "bid": 100 + rng.integers(0, 99, N) / 8, "ask": 101 + rng.integers(0, 99, N) / 8})
QUOTES = QUOTES.group_by(["sym", "ts"]).aggregate([("bid", "max"), ("ask", "max")]).rename_columns(["sym", "ts", "bid", "ask"])
client = rng.choice(["ACME"] + [f"C{i}" for i in range(60)], M)
RFQS = pa.table({"id": np.arange(M), "client": client, "sym": np.where(client == "ACME", rng.choice(syms[:6], M), rng.choice(syms, M)),
                 "ts": np.where(client == "ACME", rng.integers(30_000_000, 40_000_000, M), rng.integers(0, 86_400_000, M)),
                 "side": rng.choice([-1, 1], M), "px": np.full(M, 107.0), "status": rng.choice(["DONE", "LOST"], M)})


def get_quotes(symbols, start, end):
    """A locked-down service: this function is all it offers."""
    keep = pc.and_(pc.is_in(QUOTES["sym"], pa.array(symbols)), pc.and_(pc.greater_equal(QUOTES["ts"], start), pc.less_equal(QUOTES["ts"], end)))
    return QUOTES.filter(keep)


db = sqlite3.connect(":memory:")
db.execute("CREATE TABLE rfq_history (rfq_id, client, sym, ts, side, px, status)")
db.executemany("INSERT INTO rfq_history VALUES (?,?,?,?,?,?,?)", zip(*(c.to_pylist() for c in RFQS.columns)))

service = rq.Function(get_quotes, symbols=rq.values("sym"), start=rq.lowest("ts"), end=rq.highest("ts"))
history = rq.Sql(db, "rfq_history", {"id": "rfq_id"})

if __name__ == "__main__":
    answers = []
    for name, where in {"everything in memory": dict(rfqs=RFQS, quotes=QUOTES), "memory + service": dict(rfqs=RFQS, quotes=service), "SQL + service": dict(rfqs=history, quotes=service)}.items():
        print(f"\n{name}")
        t = time.perf_counter()
        out = rq.run(markouts, "live", log=lambda m: print("  asked", m), **where)
        print(f"  {time.perf_counter() - t:.2f} s")
        answers.append(sorted(out.to_pylist(), key=lambda r: r["sym"]))
    print("\nsame answer:", answers[0] == answers[1] == answers[2], answers[0][:2])
    print(history.last)
