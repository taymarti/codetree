"""Time as data: moments that have passed, sessions that are open, facts that take effect.

A relation has no idea what time it is. So that it can depend on time without a handler, a dataset says
which moments have passed:

    due = rq.moments("due", deadlines.select("task", at=col.deadline))   # rows appear when their time comes
    overdue = due.join(open_tasks, on="task")

The event manager fills such datasets by itself. In a one-off query, say what time it is:
catalog.run(overdue, now=...).
"""
from __future__ import annotations

from .datasets import Dataset, dataset
from .dsl import Rel, col
from .ir import F64, I64
from .program import service


class Keeper:
    """Fills one dataset of moments. Rows for one time come as one event."""

    def __init__(self):
        self.waiting: dict[int, list] = {}

    def receive(self, change, me):
        gives = next(iter(me._part.gives))
        soon = []
        for r in change.commands.removed:
            w = self.waiting.get(r["at"], [])
            if r in w:
                w.remove(r)
                if not w:
                    del self.waiting[r["at"]]
                    me.cancel(r["at"])
            else:
                soon.append((r, False))
        for r in change.commands.added:
            if r["at"] is None:
                continue
            if r["at"] <= me.now:
                soon.append((r, True))
            else:
                self.waiting.setdefault(r["at"], []).append(r)
                me.at(r["at"], r["at"])
        for t in change.timers:
            soon += [(r, True) for r in self.waiting.pop(t, [])]
        if soon:
            me.reply(gives, [r for r, on in soon if on], delete=[r for r, on in soon if not on and r["at"] is not None])

    def resume(self, change, unsure, me):
        """After a restart: moments that are not in the dataset yet, some of which may have passed."""
        have = {tuple(r.items()) for r in me.given(next(iter(me._part.gives)))}
        want = {tuple(r.items()) for r in change.commands.added}
        change.commands.added = [dict(t) for t in sorted(want - have, key=str)]
        change.commands.removed = [dict(t) for t in sorted(have - want, key=str)]
        self.receive(change, me)


def moments(name: str, instants: Rel) -> Dataset:
    """A dataset with the rows of `instants` whose time, column `at`, has come. All columns together
    identify a row, so none may be f64."""
    if instants.schema.get("at") != I64 or F64 in instants.schema.values():
        raise TypeError(f"moments({name!r}) takes a relation with an i64 column `at` and no f64 columns, not {dict(instants.schema)}")
    d = dataset(name, dict(instants.schema), key=tuple(instants.schema), time="at")
    d.instants = instants
    d.service = service(f"{name}_keeper", takes=instants.distinct(), gives=[d], default=Keeper)
    return d


class Sessions:
    """When things are open: a dataset of sessions, and the ones that are open now.

        hours = rq.Sessions("hours")
        hours.dataset      calendar, session, opens, closes
        hours.open         the rows of it that are open at this moment
    """

    def __init__(self, name: str = "sessions"):
        self.dataset = dataset(name, {"calendar": "str", "session": "str", "opens": I64, "closes": I64}, key=("calendar", "session"))
        self.opened = moments(f"{name}_opened", self.dataset.select("calendar", "session", at=col.opens))
        self.closed = moments(f"{name}_closed", self.dataset.select("calendar", "session", at=col.closes))
        cols = {"calendar", "session"}
        on = (self.dataset.join(self.opened, on=["calendar", "session", ("opens", "at")])
              .join(self.closed.select(*sorted(cols), closes=col.at, shut=1), on=["calendar", "session", "closes"], how="left"))
        self.open = on.filter(col.shut.is_null()).select("calendar", "session", "opens", "closes")

    def holds(self, rel: Rel, calendar: str = "calendar") -> Rel:
        """The rows of `rel` whose calendar is open now."""
        some = self.open.group_by("calendar").agg(_open=col.opens.max())
        return rel.join(some, on=[(calendar, "calendar")]).select(*rel.schema)


def effective(name: str, facts: Rel, by, at: str) -> Rel:
    """For each `by`, the latest row of `facts` that has taken effect: what an alias stands for today,
    the rate in force. `at` is the column that says from when. (by, at) must be unique."""
    by = [by] if isinstance(by, str) else list(by)
    came = moments(name, facts.select(*by, at=col(at)))
    last = came.group_by(*by).agg(**{at: col.at.max()})
    return facts.join(last, on=[*by, at])
