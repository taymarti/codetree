"""An ordinary app in a Deephaven worker: Deephaven steps it, and the results are ordinary live tables.

In a persistent query, leave out the first block: the tables come from `db.live_table(...)`.
"""
import time

from relq.backends.deephaven_ import start

start()  # a Deephaven worker inside this process, standing in for the real one

from deephaven import dtypes as dt  # noqa: E402
from deephaven import new_table  # noqa: E402
from deephaven.column import datetime_col, double_col, string_col  # noqa: E402
from deephaven.stream import blink_to_append_only  # noqa: E402
from deephaven.stream.table_publisher import table_publisher  # noqa: E402

blink, publisher = table_publisher("quotes", {"Symbol": dt.string, "Timestamp": dt.Instant, "Bid": dt.double, "Ask": dt.double})
quote_table = blink_to_append_only(blink)

# --- the app ---------------------------------------------------------------------------------------
import relq as rq  # noqa: E402
from relq import F64, I64, STR, col  # noqa: E402
from relq.backends.deephaven_server import DeephavenServer  # noqa: E402

SEC = 1_000_000_000
quotes = rq.source("quotes", {"sym": STR, "ts": I64, "bid": F64, "ask": F64}, time="ts", late=2 * SEC)
mids = quotes.select("sym", "ts", mid=(col.bid + col.ask) / 2)
bars = mids.select("sym", "mid", bar=col.ts.bucket(60 * SEC)).group_by("sym", "bar").agg(high=col.mid.max(), low=col.mid.min(), n=rq.count())
board = mids.group_by("sym").agg(high=col.mid.max(), low=col.mid.min(), last=col.ts.max())

# --- where it runs ---------------------------------------------------------------------------------
here = DeephavenServer()
rt = rq.App(bars=bars.final(), board=board).start(
    quotes=here.table(quote_table, {"sym": "Symbol", "ts": "Timestamp", "bid": "Bid", "ask": "Ask"}),
    to={"bars": here.sink("bars_1m", {"sym": "Symbol", "bar": "Minute"}, times=["bar"], scope=globals()),
        "board": here.sink("board", times=["last"], scope=globals())},
)

if __name__ == "__main__":
    t0 = 1_766_707_200 * SEC
    for sec, sym, bid in ((5, "TY", 100.0), (20, "TY", 100.5), (65, "TY", 101.0), (59, "TY", 103.0), (64, "TY", 102.0)):
        publisher.add(new_table([string_col("Symbol", [sym]), datetime_col("Timestamp", [t0 + sec * SEC]), double_col("Bid", [bid]), double_col("Ask", [bid + 1])]))
        time.sleep(1.2)
        print(f"quote at {sec:2} s: ", rt.read("bars").to_pylist(), "| high so far", rt.read("board")["high"].to_pylist())
    print(bars_1m.to_string())  # noqa: F821
    print("steps of the plan as Deephaven tables have readable names; for instance:", [c.name for c in rt.tables["bars"].columns])
    rt.close()
