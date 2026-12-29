"""Markouts and bars from ticking Deephaven tables into a database, as it would run in a persistent query.

In a persistent query, replace `plant_tables` by your own, such as
    quotes = here.table(db.live_table("Market", "Quotes").where("Date = today()"), {"sym": "Symbol", "ts": "Timestamp", "mid": "Mid"})
From outside the server, use DeephavenServer(Session("host", 10000)) and table names; the rest is the same.
"""
import sqlite3
import threading
import time

import relq as rq
from relq import F64, I64, STR, col
from relq.backends.deephaven_server import DeephavenServer

SEC = 1_000_000_000

# --- the program ---
rfqs = rq.source("rfqs", {"id": I64, "sym": STR, "ts": I64, "side": I64, "px": F64}, time="ts", late=SEC // 2)
quotes = rq.source("quotes", {"sym": STR, "ts": I64, "mid": F64}, time="ts", late=SEC // 2)
marks = rfqs.asof_join(quotes, on=(col.ts + 2 * SEC, "ts"), by="sym", take={"m": "mid"}).select("id", "sym", "ts", edge=col.side * (col.m - col.px))
bars = quotes.select("sym", "mid", bar=col.ts.bucket(SEC)).group_by("sym", "bar").agg(high=col.mid.max(), low=col.mid.min(), n=rq.count())
app = rq.App(marks=marks.final(), bars=bars.final())


def plant_tables():
    """Made-up ticks: 5 symbols, 100 quotes a second."""
    from deephaven import time_table
    q = time_table("PT0.01s").update(["Symbol = `S` + (ii % 5)", "Mid = 100 + (ii * 31 % 99) / 8.0"])
    r = time_table("PT0.2s").update(["Id = ii", "Symbol = `S` + (ii % 5)", "Side = ii % 2 = 0 ? 1 : -1", "Price = 106.0"])
    return q, r


if __name__ == "__main__":
    from relq.backends.deephaven_ import start
    start()  # not needed in a persistent query
    here = DeephavenServer()
    q, r = plant_tables()
    db = sqlite3.connect("file:marks?mode=memory&cache=shared", uri=True, check_same_thread=False)
    db.execute("CREATE TABLE marks (id PRIMARY KEY, sym, ts, edge)")
    db.execute("CREATE TABLE bars (sym, bar, high, low, n, PRIMARY KEY (sym, bar))")
    rt = app.start("python", "live", keep=False,
                   quotes=here.table(q, {"sym": "Symbol", "ts": "Timestamp", "mid": "Mid"}),
                   rfqs=here.table(r, {"id": "Id", "sym": "Symbol", "ts": "Timestamp", "side": "Side", "px": "Price"}),
                   to={"marks": rq.SqlTable(db, "marks", mode="append"), "bars": rq.SqlTable(db, "bars")})
    threading.Thread(target=rt.run, daemon=True).start()
    for _ in range(4):
        time.sleep(2)
        print(db.execute("SELECT count(*), avg(edge) FROM marks").fetchone(), db.execute("SELECT count(*), sum(n) FROM bars").fetchone(), "problems:", rt.failed, rt.behind, rt.lost)
    rt.close()
