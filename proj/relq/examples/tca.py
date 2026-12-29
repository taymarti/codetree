"""Slippage to the prevailing mid by symbol, on any backend: python examples/tca.py live"""
import sys

import relq as rq
from relq import F64, I64, STR, col

trades = rq.source("trades", {"sym": STR, "ts": I64, "side": I64, "px": F64, "qty": I64})
quotes = rq.source("quotes", {"sym": STR, "ts": I64, "bid": F64, "ask": F64}, key=("sym", "ts"))

mids = quotes.select("sym", "ts", mid=(col.bid + col.ask) / 2)
tca = (
    trades.asof_join(mids, on="ts", by="sym")
    .with_columns(slip=col.side * (col.px - col.mid) * col.qty)
    .group_by("sym")
    .agg(n=rq.count(), qty=col.qty.sum(), vwap_num=(col.px * col.qty).sum(), slip=col.slip.sum())
    .select("sym", "n", "slip", vwap=col.vwap_num / col.qty)
)

if __name__ == "__main__":
    with rq.open_session(tca, sys.argv[1] if len(sys.argv) > 1 else "live") as s:
        s.tick({
            "quotes": {"sym": ["TY", "TY", "FV"], "ts": [1, 5, 2], "bid": [110.0, 110.5, 107.0], "ask": [110.25, 110.75, 107.25]},
            "trades": {"sym": ["TY", "TY", "FV"], "ts": [3, 6, 1], "side": [1, -1, 1], "px": [110.25, 110.5, 107.25], "qty": [10, 20, 5]},
        })
        print(s.snapshot().to_pandas().sort_values("sym").to_string(index=False))
        s.tick({"quotes": [{"sym": "TY", "ts": 2, "bid": 110.25, "ask": 110.5}]})  # late quote re-marks the first trade
        print(s.snapshot().to_pandas().sort_values("sym").to_string(index=False))
