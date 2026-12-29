"""Subscriptions: a service that supplies only the topics that somebody needs.

    feed = rq.feed("prices", topics={"sym": STR}, gives=[quotes])
    ready = feed.ready                      # topics whose data is complete up to now
    program = rq.Program(..., services=[feed], needs={feed: wanted})
    program.start(services={"prices": rq.Subscriptions(live, history)})

A topic has a life cycle, kept in the dataset `<name>_topics`:

    warming    asked for, history is on its way
    live       everything up to now is there, and new rows come as they happen
    failed     it couldn't be subscribed to; `why` says more, and it is tried again

The rows of the warm-up and the word that it is complete arrive as one event, so no relation ever sees half
of it. When nobody needs a topic any more it goes away after `linger`. Rows of datasets with a key then go
too; others stay, since rows once added are never taken back, and a later subscription goes on from there.
"""
from __future__ import annotations

import logging
import threading
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

from .datasets import dataset
from .dsl import col
from .program import Service, service


class FeedService(Service):
    status = None

    @property
    def ready(self):
        """The topics that are live."""
        return self.status.filter(col.state == "live").select(*self.topics)


def feed(name: str, topics: dict[str, str], gives, default=None) -> FeedService:
    """Declare a service with topics, whose life cycle is a dataset."""
    if bad := {"state", "why"} & topics.keys():
        raise ValueError(f"feed {name}: topics can't have columns called {sorted(bad)}")
    status = dataset(f"{name}_topics", {**topics, "state": "str", "why": "str"}, key=tuple(topics), doc=f"life cycle of the topics of {name}")
    s = service(name, topics=topics, gives=[*([gives] if hasattr(gives, "node") else gives), status], default=default)
    out = FeedService(s.name, s.takes, s.gives, s.topics, s.default)
    out.status = status
    return out


def _tuple(r):
    return tuple(sorted(r.items()))


class Topic:
    def __init__(self, row):
        self.row, self.state, self.round = row, "warming", 0
        self.buffer: list = []  # live rows that came before the history
        self.seen: dict[str, tuple] = {}  # dataset without a key -> (last time, rows at that time)
        self.keys: dict[str, dict] = {}  # dataset with a key -> its keys from this topic
        self.leaving = False


class Subscriptions:
    """Fills a feed from a live subscription and a history, and joins the two without gaps or repeats.

    live      an object with subscribe(topic, push) and unsubscribe(topic). It calls push(dataset, rows)
              or push(dataset, rows, delete=keys), from any thread. A topic is a dict of the topic columns.
    history   history(topic, after) -> {dataset: rows}, what there is up to now. `after` has, for datasets
              already partly here, the time to go on from. It may also return ({dataset: rows}, upto): the
              time it is complete to. If that is before the subscription began, it is asked again.
    times     {dataset: its time column}, for datasets that don't declare one
    workers   threads for `history`; 0 calls it directly

    The live subscription starts first and its rows wait until the history is there. Rows that both have
    are then counted once. That takes rows that are the same in both, and that can be told apart: if a vendor
    sends two rows that are equal in every column, just as a topic is joined, nothing says whether the live
    one is the one in the history, and it counts once. Keep a sequence number in the dataset if there is one.
    """

    def __init__(self, live, history=None, linger: int = 0, retry: int = 1_000_000_000, times: dict | None = None, workers: int = 4):
        self.live, self.history, self.linger, self.retry, self.times = live, history, linger, retry, dict(times or {})
        self.topics: dict[tuple, Topic] = {}
        self.old: dict[tuple, dict] = {}  # what stayed of topics that left
        self.pool = ThreadPoolExecutor(workers, "relq-feed") if workers else None
        self.lock, self.stopped = threading.RLock(), False

    # --- called by the event manager

    # `live` is never called while the lock is held: it may be waiting to push rows, holding one of its own.

    def receive(self, change, me):
        for r in change.topics.removed:
            k = _tuple(r)
            if t := self.topics.get(k):
                t.leaving = True
                if self.linger:
                    me.after(self.linger, f"leave {self._id(k)}")
                else:
                    self._leave(k, me)
        for r in change.topics.added:
            k = _tuple(r)
            if t := self.topics.get(k):
                t.leaving = False
                me.cancel(f"leave {self._id(k)}")
            else:
                self._begin(k, r, me)
        for key in change.timers:
            what, _, i = key.partition(" ")
            k = next((k for k in self.topics if self._id(k) == i), None)
            if k is None:
                continue
            t = self.topics[k]
            if what == "leave" and t.leaving:
                self._leave(k, me)
            elif what == "again" and t.state == "failed":
                with self.lock:
                    del self.topics[k]
                self._begin(k, t.row, me)
            elif what == "more":
                self._load(k, t, me)

    @staticmethod
    def _id(k):
        return repr(k)

    def _status(self, me):
        return next(n for n in me._part.gives if n == f"{me.name}_topics")

    def _begin(self, k, row, me, keys=None):
        with self.lock:
            t = self.topics[k] = Topic(row)
            t.began, t.keys = me._m._stamp(), keys or {}
            t.seen = {n: (at, list(map(tuple, rows))) for n, (at, rows) in self.old.pop(k, {}).items()}
            me.reply(self._status(me), {**row, "state": "warming", "why": None})
        try:
            self.live.subscribe(dict(row), lambda d, rows=(), delete=(): self._push(k, t, me, d, rows, delete))
        except Exception as e:
            self._fail(k, t, me, e)
            return
        self._load(k, t, me)

    def _load(self, k, t, me):
        if self.history is None:
            with self.lock:
                self._joined(k, t, me, {})
            return
        after = {n: at for n, (at, _) in t.seen.items()}

        def load():
            try:
                got = self.history(dict(t.row), after)
            except Exception as e:
                self._fail(k, t, me, e)
                return
            got, upto = got if isinstance(got, tuple) else (got, None)
            with self.lock:
                if self.topics.get(k) is not t or t.state != "warming":
                    return
                if upto is not None and upto < t.began:
                    me.after(self.retry, f"more {self._id(k)}")
                    return
                try:
                    self._joined(k, t, me, got)
                    return
                except Exception as e:
                    error = e
            self._fail(k, t, me, error)
        if self.stopped:
            return
        if self.pool:
            self.pool.submit(load)
        else:
            load()

    def _joined(self, k, t, me, got):
        """History is there: it, then what came live meanwhile, less what both have."""
        ups, dels, have = {}, {}, {}
        for n, rows in got.items():
            rows = rows.to_pylist() if hasattr(rows, "to_pylist") else [dict(r) for r in rows]
            ups[n] = self._new(n, t, rows, me)
            have[n] = Counter(map(_tuple, rows))
            if key := me._part.gives[n].key:  # rows from before a restart that are no longer there
                gone = t.keys.pop(n, {}).keys() - {tuple(r[c] for c in key) for r in rows}
                dels[n] = [dict(zip(key, x)) for x in sorted(gone)]
        for n, rows, delete in t.buffer:
            if me._part.gives[n].key is None:
                fresh = []
                for r in rows:
                    if have.get(n, {}).get(_tuple(r), 0):
                        have[n][_tuple(r)] -= 1
                    else:
                        fresh.append(r)
                if at := self.times.get(n) or me._part.gives[n].time:
                    self._mark(n, t, fresh, at)
                ups.setdefault(n, []).extend(fresh)
            else:  # the latest row of a key counts, whichever way it came
                key = me._part.gives[n].key
                gone = {tuple(d[c] for c in key) for d in delete}
                if gone:
                    ups[n] = [r for r in ups.get(n, []) if tuple(r[c] for c in key) not in gone]
                ups.setdefault(n, []).extend(rows)
        t.buffer, t.state = [], "live"
        self._keep(t, ups, {}, me)
        me.reply(delete={n: r for n, r in dels.items() if r}, **{n: r for n, r in ups.items() if r}, **{self._status(me): {**t.row, "state": "live", "why": None}})

    def _new(self, n, t, rows, me):
        """Leave out rows from before a break that are here already, and remember where we are."""
        s = me._part.gives[n]
        at = self.times.get(n) or s.time
        if s.key is not None or at is None:
            return rows
        last, there = t.seen.get(n, (None, []))
        if last is not None:
            left = Counter(there)
            out = []
            for r in rows:
                if r[at] < last:
                    continue
                if r[at] == last and left[k := _tuple(r)] > 0:
                    left[k] -= 1
                    continue
                out.append(r)
        else:
            out = rows
        self._mark(n, t, out, at)
        return out

    def _mark(self, n, t, rows, at):
        if rows:
            last, there = t.seen.get(n, (None, []))
            top = max(r[at] for r in rows)
            if last is None or top >= last:
                t.seen[n] = (top, (list(there) if top == last else []) + [_tuple(r) for r in rows if r[at] == top])

    def _keep(self, t, ups, dels, me):
        for n in {**ups, **dels}:
            if key := me._part.gives[n].key:
                have = t.keys.setdefault(n, {})
                for d in dels.get(n, ()):
                    have.pop(tuple(d[c] for c in key), None)
                for r in ups.get(n, ()):
                    have[tuple(r[c] for c in key)] = 1

    def _push(self, k, t, me, dataset, rows, delete):
        n = dataset if isinstance(dataset, str) else dataset.node.name
        rows, delete = [rows] if isinstance(rows, dict) else list(rows), [delete] if isinstance(delete, dict) else list(delete)
        with self.lock:
            if self.topics.get(k) is not t:
                return  # came after we left
            if t.state == "warming":
                t.buffer.append((n, rows, delete))
                return
            s = me._part.gives[n]
            if s.key is None and (at := self.times.get(n) or s.time):
                self._mark(n, t, rows, at)
            self._keep(t, {n: rows}, {n: delete}, me)
            me.reply(n, rows, delete=delete)

    def _fail(self, k, t, me, e):
        with self.lock:
            if self.topics.get(k) is not t or t.state == "failed":
                return
            self.old[k] = t.seen
            t.state, t.buffer = "failed", []
            me.reply(self._status(me), {**t.row, "state": "failed", "why": f"{type(e).__name__}: {e}"})
            me.after(self.retry, f"again {self._id(k)}")
        logging.getLogger("relq").warning("%s: topic %s failed: %s", me.name, t.row, e)
        try:
            self.live.unsubscribe(dict(t.row))
        except Exception:
            pass

    def _leave(self, k, me):
        with self.lock:
            t = self.topics.pop(k)
            if any(t.seen.values()):
                self.old[k] = t.seen
            for n, keys in t.keys.items():
                if keys:
                    me.reply(n, delete=[dict(zip(me._part.gives[n].key, x)) for x in sorted(keys)])
            me.reply(self._status(me), delete={c: t.row[c] for c in t.row})
        if t.state != "failed":
            self.live.unsubscribe(dict(t.row))

    def stop(self):
        self.stopped = True
        if self.pool:
            self.pool.shutdown(wait=False, cancel_futures=True)

    # --- across restarts

    def resume(self, change, unsure, me):
        """Subscribe to everything needed again, and fill in what happened meanwhile. Where each topic was is
        read off the rows that are here, by the topic's columns."""
        status, now, keys = self._status(me), {_tuple(r) for r in change.topics.added}, {}
        for n, s in me._part.gives.items():
            at = self.times.get(n) or s.time
            if n == status or s.key is None and at is None:
                continue
            if missing := [c for c in me._part.topics if c not in s.names]:
                raise ValueError(f"feed {me.name} can't go on after a restart: {n} doesn't say which topic a row belongs to (no column {missing})")
            parts: dict = {}
            for r in me.given(n):
                parts.setdefault(_tuple({c: r[c] for c in me._part.topics}), []).append(r)
            for k, rows in parts.items():
                if s.key is not None:
                    keys.setdefault(k, {})[n] = {tuple(r[c] for c in s.key): 1 for r in rows}
                else:
                    top = max(r[at] for r in rows)
                    self.old.setdefault(k, {})[n] = (top, [_tuple(r) for r in rows if r[at] == top])
        for k in keys.keys() - now:
            for n, ks in keys[k].items():
                me.reply(n, delete=[dict(zip(me._part.gives[n].key, x)) for x in sorted(ks)])
        for r in me.given(status):
            if _tuple(r := {c: r[c] for c in me._part.topics}) not in now:
                me.reply(status, delete=r)
        for r in change.topics.added:
            self._begin(_tuple(r), r, me, keys.get(_tuple(r)))


class Playback:
    """A feed in simulated time: rows of history, delivered at their time to those who subscribed, after a
    warm-up that takes `delay`.

    data   {dataset: (rows, time column)}. Topic columns are found by name in the rows.
    """

    def __init__(self, data: dict, delay: int = 0):
        self.delay, self.data = delay, {}
        for d, (rows, at) in data.items():
            n = d if isinstance(d, str) else d.node.name
            self.data[n] = (sorted(rows.to_pylist() if hasattr(rows, "to_pylist") else rows, key=lambda r: r[at]), at)
        self.on: dict[tuple, int] = {}
        self.sent: dict[tuple, dict[str, int]] = {}
        self.parts: dict[tuple, dict[str, list]] = {}

    def _rows(self, k):
        if k not in self.parts:
            self.parts[k] = {n: [r for r in rows if all(r[c] == v for c, v in k)] for n, (rows, _) in self.data.items()}
            self.sent.setdefault(k, {n: 0 for n in self.data})
        return self.parts[k]

    def _due(self, k, now, me):
        out = {}
        for n, rows in self._rows(k).items():
            i = j = self.sent[k][n]
            while j < len(rows) and rows[j][self.data[n][1]] <= now:
                j += 1
            if j > i:
                out[n], self.sent[k][n] = rows[i:j], j
        return out

    def _next(self, me):
        times = [rows[self.sent[k][n]][self.data[n][1]] for k, live in self.on.items() if live for n, rows in self._rows(k).items() if self.sent[k][n] < len(rows)]
        me.at(min(times), "next") if times else me.cancel("next")

    def receive(self, change, me):
        status = f"{me.name}_topics"
        for r in change.topics.removed:
            k = _tuple(r)
            self.on.pop(k, None)
            me.cancel(f"warm {k!r}")
            for n in self.data:
                if key := me._part.gives[n].key:
                    if keys := sorted({tuple(x[c] for c in key) for x in self._rows(k)[n][:self.sent[k][n]]}):
                        me.reply(n, delete=[dict(zip(key, x)) for x in keys])
                    self.sent[k][n] = 0
            me.reply(status, delete=r)
        for r in change.topics.added:
            k = _tuple(r)
            self._rows(k)
            self.on[k] = 0
            me.reply(status, {**r, "state": "warming", "why": None})
            me.after(self.delay, f"warm {k!r}")
        for key in change.timers:
            if key != "next":
                k = next(k for k in self.on if f"warm {k!r}" == key)
                self.on[k] = 1
                me.reply(**self._due(k, me.now, me), **{status: {**dict(k), "state": "live", "why": None}})
        if change.timers == ["next"]:
            out: dict = {}
            for k, live in self.on.items():
                for n, rows in (self._due(k, me.now, me) if live else {}).items():
                    out.setdefault(n, []).extend(rows)
            if out:
                me.reply(**out)
        self._next(me)

    def resume(self, change, unsure, me):
        """Topics that were live get what happened while we were away. The others start again."""
        status = f"{me.name}_topics"
        live = {_tuple({c: r[c] for c in me._part.topics}) for r in me.given(status) if r["state"] == "live"}
        for r in change.topics.added:
            if (k := _tuple(r)) in live:
                self.on[k] = 1
                for n, rows in self._rows(k).items():
                    if rows and me._part.gives[n].key is None:  # rows go out in order, so their number says how far it got
                        self.sent[k][n] = sum(all(x[c] == v for c, v in k) for x in me.given(n))
                me.reply(**self._due(k, me.now, me))
        change.topics.added = [r for r in change.topics.added if _tuple(r) not in live]
        self.receive(change, me)
