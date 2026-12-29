"""A long stream through markouts, bars and a running total: time per cycle and rows held.

    python bench/final.py [quotes] [keep]
"""
import pathlib
import resource
import sys
import time

import numpy as np
import pyarrow as pa

sys.path.insert(0, str(pathlib.Path(__file__).parents[1] / "examples"))
from markouts_final import bars, marks  # noqa: E402

import relq as rq  # noqa: E402
from relq import col  # noqa: E402

N, keep = int(sys.argv[1]) if len(sys.argv) > 1 else 1_000_000, "keep" in sys.argv
SYMS = np.array([f"S{i:03d}" for i in range(200)])
rng, seen = np.random.default_rng(0), [0]
count = rq.Send(lambda t: seen.__setitem__(0, seen[0] + t.num_rows), "append")
app = rq.App(marks=marks.final(), bars=bars.final(), running=marks.agg(n=rq.count(), edge=col.edge.mean()))
rt = app.start("python", "live", to={"marks": count, "bars": count}, keep=keep)


def feed(t0, seconds, rate, cycles):
    """`rate` quotes and rate / 20 RFQs a second."""
    out = []
    for c in range(cycles):
        n, m = max(seconds * rate // cycles, 1), max(seconds * rate // cycles // 20, 1)
        lo, hi = t0 + c * seconds // cycles, max(t0 + (c + 1) * seconds // cycles, t0 + c * seconds // cycles + 1)
        q = pa.table({"sym": rng.choice(SYMS, n), "ts": np.sort(rng.integers(lo, hi, n)), "mid": 100 + rng.integers(0, 64, n) / 64}).group_by(["sym", "ts"]).aggregate([("mid", "max")]).rename_columns(["sym", "ts", "mid"])
        r = pa.table({"id": np.arange(m), "sym": rng.choice(SYMS, m), "ts": np.sort(rng.integers(lo, hi, m)), "side": rng.choice([-1, 1], m), "px": np.full(m, 100.0)})
        rt.stage(quotes=q, rfqs=r)
        t = time.perf_counter()
        rt.cycle()
        out.append(time.perf_counter() - t)
    return np.array(out) * 1e3


print("quotes so far   ms per cycle (median, 99%)   released   rows held   index entries   process MB")
rate, t0 = 100, 0
for step in range(5):
    secs = N // 5 // rate
    feed(t0, secs - 100, rate, max((secs - 100) // 10, 1))
    ms = feed(t0 + secs - 100, 100, rate, 100)  # one second at a time
    t0 += secs
    assert not rt.failed and not rt.behind, rt.failed
    held = [u.held() for u in rt.units.values()]
    print(f"{t0 * rate:13,}   {np.median(ms):12.2f} {np.quantile(ms, .99):8.2f} {seen[0]:18,} {sum(h['rows'] for h in held):11,} {sum(h['index'] for h in held):15,} {resource.getrusage(resource.RUSAGE_SELF).ru_maxrss // 1024:12,}")
print(rt.read("running").to_pylist())
