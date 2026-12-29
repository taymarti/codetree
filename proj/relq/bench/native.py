"""Who steps? The same bars over a burst of quotes: python bench/native.py"""
import os
import sys
import threading
import time

import numpy as np
import pyarrow as pa

import relq as rq
from relq import F64, I64, STR, App, col
from relq.backends.deephaven_ import start
from relq.backends.deephaven_server import DeephavenServer

start(heap="4g")
import jpy  # noqa: E402
from deephaven import dtypes as dt  # noqa: E402
from deephaven.arrow import to_table  # noqa: E402
from deephaven.execution_context import get_exec_ctx  # noqa: E402
from deephaven.stream import blink_to_append_only  # noqa: E402
from deephaven.stream.table_publisher import table_publisher  # noqa: E402
from deephaven.table_listener import listen  # noqa: E402

jpy.cast(get_exec_ctx().update_graph.j_update_graph, jpy.get_type("io.deephaven.engine.updategraph.impl.PeriodicUpdateGraph")).setTargetCycleDurationMillis(50)
SEC = 1_000_000_000
quotes = rq.source("quotes", {"sym": STR, "ts": I64, "mid": F64}, time="ts", late=2 * SEC)
plain = rq.source("quotes", {"sym": STR, "ts": I64, "mid": F64})
bars = lambda q: q.select("sym", "mid", bar=col.ts.bucket(60 * SEC)).group_by("sym", "bar").agg(high=col.mid.max(), low=col.mid.min(), n=rq.count())  # noqa: E731


def data(n):
    g = np.random.default_rng(1)
    return pa.table({"sym": pa.array([f"S{i}" for i in g.integers(0, 300, n)]), "ts": np.arange(n) * (3600 * SEC // n), "mid": 100 + g.integers(0, 99, n) / 8})


def native(app, n):
    blink, pub = table_publisher("q", {"sym": dt.string, "ts": dt.int64, "mid": dt.double})
    x = app.start(quotes=DeephavenServer().table(blink_to_append_only(blink)))
    whole, done, steps = x.tables["bars"].view(["n"]).sum_by(), threading.Event(), [0]

    def on(u, _):
        steps[0] += 1
        now = [v for cs in (u.added(), u.modified()) for c in cs.values() for v in c.tolist()]
        if now and now[-1] >= n * 0.96:
            done.set()
    h = listen(whole, on)
    t = data(n)
    parts = [to_table(t.slice(i, 10_000)) for i in range(0, n, 10_000)]
    t0 = time.perf_counter()
    for p in parts:
        pub.add(p)
    assert done.wait(60)
    took = time.perf_counter() - t0
    h.stop()
    x.close()
    return took, steps[0]


def stepped(engine, n, batch):
    x = App(bars=bars(plain)).start(*engine)
    t = data(n)
    t0 = time.perf_counter()
    for i in range(0, n, batch):
        x.stage(quotes=t.slice(i, batch))
        x.cycle()
    took = time.perf_counter() - t0
    x.close()
    return took, -(-n // batch)


native(App(bars=bars(plain)), 100_000)
for name, f, n in (("Deephaven steps itself", lambda n: native(App(bars=bars(plain)), n), 2_000_000), ("the same, bars.final()", lambda n: native(App(bars=bars(quotes).final()), n), 2_000_000),
                   ("relq steps Deephaven, 1 quote a step", lambda n: stepped(("deephaven-stepped",), n, 1), 5_000), ("relq steps Deephaven, 100 a step", lambda n: stepped(("deephaven-stepped",), n, 100), 200_000),
                   ("relq steps its Rust engine, 1 a step", lambda n: stepped(("python", "live"), n, 1), 20_000), ("relq steps its Rust engine, 100 a step", lambda n: stepped(("python", "live"), n, 100), 500_000)):
    took, steps = f(n)
    print(f"{name:42} {n / took:12,.0f} quotes/s in {steps:,} steps", flush=True)
sys.stdout.flush()
os._exit(0)
