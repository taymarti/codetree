"""Run a program inside csp, Point72's engine for streams of events.

    out = run(program, {"quotes": ticks}, start, end, services=...)              # once, from edges or rows

    @csp.graph
    def mine():
        moved = node(program, {"quotes": from_kafka()}, services=...)            # as a part of a graph

csp supplies time, adapters and everything around the program. Inside, relq's event manager keeps its own
order of steps, because csp's differs: what a node feeds back comes in the next engine cycle, possibly after
another event of the same instant (feedback="next_step" in relq's words). So every setting means the same
here as anywhere else, and the record can be replayed without csp.

What ticks in one csp engine cycle is one event. Time is csp's, in nanoseconds since 1970.
"""
from __future__ import annotations

import ctypes
import signal
import sys
from datetime import datetime, timedelta, timezone


def _import_csp():
    """csp reports crashes with signal handlers of its own. A Java machine in the same process, such as
    Deephaven's, uses those signals in normal operation and dies without its own. So put back what was there."""
    if "csp" in sys.modules or not sys.platform.startswith("linux"):
        return
    libc, kept = ctypes.CDLL(None, use_errno=True), {}
    for s in (signal.SIGSEGV, signal.SIGBUS, signal.SIGFPE, signal.SIGILL, signal.SIGABRT):
        kept[s] = ctypes.create_string_buffer(256)  # larger than any struct sigaction
        libc.sigaction(int(s), None, kept[s])
    try:
        import csp  # noqa: F401
    finally:
        for s, old in kept.items():
            libc.sigaction(int(s), old, None)


_import_csp()

import csp  # noqa: E402
from csp import ts  # noqa: E402

from ..events import Event, EventManager  # noqa: E402

ZERO = datetime(1970, 1, 1)


def to_ns(t: datetime) -> int:
    d = t.replace(tzinfo=None) - ZERO
    return (d.days * 86_400 + d.seconds) * 1_000_000_000 + d.microseconds * 1000 + getattr(t, "nanosecond", 0)


def to_time(ns: int) -> datetime:
    """csp and Python times end at microseconds; rounded up, so that nothing happens early."""
    return ZERO + timedelta(microseconds=-(-ns // 1000))


@csp.node
def _program(made: object, names: object, data: {int: ts[object]}) -> ts[object]:
    with csp.alarms():
        again = csp.alarm(bool)
    with csp.state():
        s_m = None
    with csp.start():
        s_m = made()
        csp.schedule_alarm(again, timedelta(0), True)
    with csp.stop():
        if s_m is not None:
            s_m.close()
    if csp.ticked(data) or csp.ticked(again):
        now = to_ns(csp.now())
        moved: dict = {}
        s_m.listeners[:] = [lambda t, ch: [moved.setdefault(o, []).append(u) for o, u in ch.items()]]
        s_m._begin()
        while (e := s_m._pop(now - 1)) is not None:  # timers and replies that came due between two microseconds
            s_m.handle(e)
        up, gone = {}, {}
        for i, rows in data.tickeditems():
            d = rows if isinstance(rows, dict) and rows.keys() <= {"add", "delete"} else {"add": rows}
            one = lambda x: [x] if isinstance(x, dict) else x  # noqa: E731
            if d.get("add"):
                up[names[i]] = one(d["add"])
            if d.get("delete"):
                gone[names[i]] = one(d["delete"])
        if up or gone:
            s_m.handle(Event(now, "outside", up, gone))
        while (e := s_m._pop(now)) is not None:
            s_m.handle(e)
        if s_m.heap:
            csp.schedule_alarm(again, max(to_time(s_m.heap[0][0]) - csp.now(), timedelta(0)), True)
        if moved:
            return moved


def node(program, data: dict, services=None, engine: str = "live", keep: list | None = None, **options):
    """The program as a node. `data` has an edge per dataset, whose ticks are a row, a list of rows, or
    {"add": rows, "delete": keys}. Ticks {output: [Update, ...]}. The manager goes into `keep`."""
    inside = program.inside
    if bad := sorted(set(data) & inside.keys()):
        raise ValueError(f"the program writes {bad} itself")
    names = dict(enumerate(data))

    def made():
        m = EventManager(program, engine, services, now=0, **options)
        if keep is not None:
            keep.append(m)
        return m
    return _program(made, names, {i: data[n] for i, n in names.items()})


def run(program, data: dict, start: datetime, end: datetime, services=None, engine: str = "live", realtime: bool = False, **options) -> EventManager:
    """Run a program over edges, or over lists of (time, rows). Returns the event manager, to read from."""
    keep: list = []

    @csp.graph
    def whole():
        edges = {n: csp.curve(object, v) if isinstance(v, list) else v for n, v in data.items()}
        csp.add_graph_output("changes", node(program, edges, services, engine, keep, **options))

    csp.run(whole, starttime=start.astimezone(timezone.utc).replace(tzinfo=None) if start.tzinfo else start, endtime=end, realtime=realtime)
    return keep[0]
