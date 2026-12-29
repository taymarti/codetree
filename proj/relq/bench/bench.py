"""Cost of one small tick against accumulated state, for the plan in examples/tca.py."""
import pathlib
import statistics
import sys
import time

import numpy as np
import pyarrow as pa

sys.path.insert(0, str(pathlib.Path(__file__).parents[1] / "examples"))
from tca import tca  # noqa: E402

import relq as rq  # noqa: E402

SYMS = np.array([f"S{i:03d}" for i in range(200)])
N = int(sys.argv[1]) if len(sys.argv) > 1 else 200_000
rng = np.random.default_rng(0)


def batch(t0, n):
    ts = np.arange(t0, t0 + n)
    px = 100 + rng.integers(-64, 64, n) / 64
    q = pa.table({"sym": rng.choice(SYMS, n), "ts": ts, "bid": px, "ask": px + 1 / 64})
    m = max(n // 4, 1)
    t = pa.table({"sym": rng.choice(SYMS, m), "ts": np.sort(rng.integers(t0, t0 + n, m)), "side": rng.choice([-1, 1], m),
                  "px": 100 + rng.integers(-64, 64, m) / 64, "qty": rng.integers(1, 100, m)})
    return {"quotes": q, "trades": t}


print(f"{N:,} quotes + {N // 4:,} trades loaded, then ticks of 100 quotes + 25 trades; tick + snapshot")
for be, reps in [("live", 200), ("deephaven", 50), ("polars", 5), ("pandas", 1)]:
    if be == "pandas" and N > 50_000:
        print("pandas     skipped (the reference as-of join is quadratic per key)")
        continue
    with rq.open_session(tca, be) as s:
        t = time.perf_counter()
        s.tick(batch(0, N))
        s.snapshot()
        load, times = time.perf_counter() - t, []
        for i in range(reps):
            b = batch(N + 100 * i, 100)
            t = time.perf_counter()
            s.tick(b)
            s.snapshot()
            times.append(time.perf_counter() - t)
        print(f"{be:10} load {load:7.2f} s   tick p50 {statistics.median(times) * 1e3:9.2f} ms   max {max(times) * 1e3:9.2f} ms", flush=True)
