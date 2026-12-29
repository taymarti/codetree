"""RFQ markouts: average price move in our favour in the five minutes after each RFQ we won."""
import relq as rq
from relq import F64, I64, STR, col

rfqs = rq.source("rfqs", {"id": I64, "client": STR, "sym": STR, "ts": I64, "side": I64, "px": F64, "status": STR})
quotes = rq.source("quotes", {"sym": STR, "ts": I64, "bid": F64, "ask": F64})

mids = quotes.select("sym", "ts", mid=(col.bid + col.ask) / 2)

marks = (
    rfqs.filter(col.status == "DONE")
    .with_columns(ts5=col.ts + 300)
    .asof_join(mids.select("sym", "ts", m0=col.mid), on="ts", by="sym")
    .asof_join(mids.select("sym", "ts", m5=col.mid), on=("ts5", "ts"), by="sym")
    .with_columns(edge=col.side * (col.m5 - col.px))
)

by_client = marks.group_by("client").agg(n=rq.count(), marked=col.edge.count(), edge=col.edge.mean())

DATA = {
    "rfqs": [
        dict(id=1, client="A", sym="TY", ts=100, side=1, px=110.0, status="DONE"),
        dict(id=2, client="B", sym="TY", ts=200, side=-1, px=110.5, status="DONE"),
        dict(id=3, client="A", sym="FV", ts=150, side=1, px=107.0, status="LOST"),
        dict(id=4, client=None, sym="FV", ts=50, side=1, px=107.0, status="DONE"),
        dict(id=5, client="A", sym="US", ts=120, side=1, px=118.0, status="DONE"),
        dict(id=6, client="B", sym="TY", ts=900, side=1, px=111.0, status="DONE"),
    ],
    "quotes": [
        dict(sym="TY", ts=90, bid=109.75, ask=110.25), dict(sym="TY", ts=390, bid=110.25, ask=110.75),
        dict(sym="TY", ts=480, bid=110.0, ask=110.5), dict(sym="TY", ts=890, bid=110.75, ask=111.25),
        dict(sym="FV", ts=40, bid=106.75, ask=107.25), dict(sym="FV", ts=340, bid=107.0, ask=107.5),
    ],
}
