"""Going on after a stop: a log of everything that happened, and checkpoints so that it needn't be read whole.

    store = rq.Store("/data/apps/roll")
    m = program.start(services=..., store=store)     # the first time from nothing, later from where it was

What is kept
  * The log (events.py, promise 7) has a line for each outside event before anything reacts to it, for what
    components emit, and for each command before the service is called.
  * A checkpoint has the rows of every dataset, the clocks, and the state and timers of components. Relations
    aren't in it: they follow from the rows, so another engine may go on.

What a restart does
  1. Load the last checkpoint and run the log from there, with services silent. The program has to do again
     what the log says, or `Diverged` is raised. An event that was cut off half way is finished.
  2. Before anything new is sent, every service gets `resume(change, unsure, me)`:
       change   everything it had been told, as if new: all orders, all topics
       unsure   the last commands, if the program stopped at a point where they may or may not have arrived
     It has to compare that with the world outside and reply with what was missed. `me.given(dataset)` has
     what it had replied before. A service without `resume` gets `receive(change, me)`, which suits only those
     that may be told everything twice.
  3. Tables that the program follows are read again, and what differs from the rows it had comes as one
     event. A row that has disappeared from a table that only grows is an error.

Services keep nothing here. Whatever they need, they work out from `change`, `given` and the outside.
"""
from __future__ import annotations

import json
import logging
import os
from collections import Counter

FORMAT = 1


class Store:
    """Log and checkpoints as files in one directory. For one running program at a time.

    fsync=True survives a crash of the machine and not only of the process, and is much slower.
    Any object with `append(line)`, `save(checkpoint)`, `load()` and `lines()` will do in its place."""

    def __init__(self, path, fsync: bool = False):
        self.path, self.fsync, self.file = os.fspath(path), fsync, None
        os.makedirs(self.path, exist_ok=True)
        self._alone()

    def _alone(self):
        self.lock = open(os.path.join(self.path, "lock"), "a")
        try:
            import fcntl
            fcntl.flock(self.lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except ImportError:
            pass
        except OSError:
            raise RuntimeError(f"{self.path} is in use by another program") from None

    def _logs(self) -> list[str]:
        return sorted(f for f in os.listdir(self.path) if f.startswith("log-") and f.endswith(".jsonl"))

    def _sync(self, f):
        f.flush()
        if self.fsync:
            os.fsync(f.fileno())

    def append(self, line: dict):
        if self.file is None:
            self.file = open(os.path.join(self.path, f"log-{line['n']:012d}.jsonl"), "a", encoding="utf-8")
        self.file.write(json.dumps(line, separators=(",", ":")) + "\n")
        self._sync(self.file)

    def save(self, checkpoint: dict):
        """Replace the checkpoint in one move, and start a new part of the log."""
        tmp = os.path.join(self.path, "checkpoint.tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(checkpoint, f, separators=(",", ":"))
            self._sync(f)
        os.replace(tmp, os.path.join(self.path, "checkpoint.json"))
        if self.fsync:
            d = os.open(self.path, os.O_RDONLY)
            os.fsync(d)
            os.close(d)
        if self.file:
            self.file.close()
            self.file = None

    def lines(self, since: int = 0):
        """The log from line `since`. A last line that was cut off is left out, and removed."""
        logs = self._logs()
        for i, name in enumerate(logs):
            if i + 1 < len(logs) and int(logs[i + 1][4:-6]) <= since:
                continue
            path, good = os.path.join(self.path, name), 0
            with open(path, "rb") as f:
                for raw in f:
                    try:
                        if not raw.endswith(b"\n"):
                            raise ValueError
                        x = json.loads(raw)
                    except ValueError:
                        if i + 1 < len(logs) or f.read(1):
                            raise ValueError(f"{path} is damaged after byte {good}") from None
                        logging.getLogger("relq").warning("%s: the last line was cut off, and is dropped", path)
                        os.truncate(path, good)
                        break
                    good += len(raw)
                    if x["n"] >= since:
                        yield x

    def load(self):
        try:
            with open(os.path.join(self.path, "checkpoint.json"), encoding="utf-8") as f:
                cp = json.load(f)
        except FileNotFoundError:
            cp = None
        return cp, list(self.lines(cp["line"] if cp else 0))

    def close(self):
        if self.file:
            self.file.close()
            self.file = None
        self.lock.close()


def save(m) -> dict:
    """The state of a running program between two events, as plain data."""
    from .app import FIRST
    if m.error:
        raise RuntimeError("the program has stopped, and its state is not a good place to go on from") from m.error
    waiting = [{"by": e.inside, "at": e.at, "up": e.up, "gone": e.gone} for _, _, _, e in sorted(m.heap, key=lambda x: x[:3]) if e.inside]
    return {
        "format": FORMAT, "meaning": m.program.meaning, "line": m.lines, "now": m.now, "started": m.started,
        "rows": {n: m.rt._table(n).to_pylist() for n in m.rt.sources if not n.endswith("@clock")},
        "clocks": {n: t for n, t in m.rt.clock.items() if t != FIRST},
        "state": {n: dict(m.me[n].state) for n in m.parts},
        "timers": [[p, k, at] for (p, k), (at, _) in sorted(m.timers.items(), key=lambda x: x[1]) if p in m.parts],
        "counts": [[p, w, c] for (p, w), c in sorted(m.counts.items()) if p in m.parts],
        "waiting": waiting,
    }


def difference(name: str, s, old: list[dict], new: list[dict]):
    """What to change in rows we had so that they are those of a table read again."""
    if s.key is None:
        a, b = Counter(tuple(r.items()) for r in old), Counter(tuple(r.items()) for r in new)
        if gone := a - b:
            raise ValueError(f"{name} only grows, but {gone.total()} rows that were there before the restart are not in its table any more, such as {dict(next(iter(gone)))}")
        left, out = b - a, []
        for r in new:  # in the order of the table
            if left[t := tuple(r.items())] > 0:
                left[t] -= 1
                out.append(r)
        return out, []
    k = lambda r: tuple(r[c] for c in s.key)  # noqa: E731
    a, b = {k(r): r for r in old}, {k(r): r for r in new}
    return [r for i, r in b.items() if a.get(i) != r], [dict(zip(s.key, i)) for i in a if i not in b]
