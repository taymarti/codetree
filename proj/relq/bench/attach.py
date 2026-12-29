"""What the Deephaven bridge costs: inside Deephaven's cycle, and until the Rust result is ready."""
import statistics as st
import time

import relq as rq
from relq import F64, I64, STR, col
from relq.attach import attach
from relq.backends.deephaven_ import start

start()
import jpy  # noqa: E402
from deephaven import dtypes as dt, empty_table  # noqa: E402
from deephaven.execution_context import ExecutionContext, get_exec_ctx  # noqa: E402
from deephaven.stream import blink_to_append_only  # noqa: E402
from deephaven.stream.table_publisher import table_publisher  # noqa: E402

S = {"sym": STR, "ts": I64, "px": F64, "qty": I64}
q = rq.source("t", S).group_by("sym").agg(n=rq.count(), px=col.px.max(), qty=col.qty.sum())


def row(a0, n):
    # a0 is read from scope, so Deephaven compiles these formulas once
    return empty_table(n).update(["sym=`S`+((ii+(long)a0)%200)", "ts=ii+(long)a0", "px=((ii+(long)a0)*7919%1000)/8.0", "qty=ii%100"])


big = row(0, 5_000_000)
t = time.perf_counter()
v = attach(q, t=big)
v.wait(120)
print(f"RES load 5M rows (string, long, double, long) and aggregate: {5 / (time.perf_counter() - t):.1f}M rows/s")
v.close()
G = jpy.get_type("io.deephaven.engine.updategraph.impl.EventDrivenUpdateGraph")
for kind in ("append-only", "keyed"):
    for n in (1, 1000):
        g = G.newBuilder(f"{kind}{n}").build()
        with ExecutionContext(j_exec_ctx=get_exec_ctx().j_exec_ctx.withUpdateGraph(g)):
            b, p = table_publisher("t", {"sym": dt.string, "ts": dt.int64, "px": dt.double, "qty": dt.int64})
            src = blink_to_append_only(b) if kind == "append-only" else b.last_by("sym")
            v = attach(q, t=src)
            rows = [row(i * n, n) for i in range(500)]
            for k in range(8):
                if k == 6:
                    v.wait(); v.engine.timings()
                for r in rows:
                    p.add(r); g.requestRefresh()
                    v.engine.wait(5.0)
            java, lag, run = v.engine.timings()
            p50, p99 = lambda x: st.median(x) / 1e3, lambda x: sorted(x)[int(len(x) * .99)] / 1e3  # noqa: E731
            print(f"RES {kind:11} {n:4} rows/cycle: in Deephaven's cycle p50 {p50(java):6.1f} us p99 {p99(java):6.1f} | then to result p50 {p50(lag):6.1f} p99 {p99(lag):6.1f} (engine {p50(run):.1f})")
            v.close()
