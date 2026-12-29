"""A simulated market. It fills the broker's side of a Flow from quotes, in simulated or real time."""
from __future__ import annotations

from relq import Rel, col, lit

from .flow import DONE, Flow


class Paper:
    """
    quotes    a relation with one row per instrument: *by, bid, ask, and optionally bid_size, ask_size
    out       how long an order, change or cancel takes to get there
    back      how long a report or fill takes to get back
    fee       fee(order, qty, px) -> money per fill
    reject    reject(order) -> a reason, or None
    stale     no fills at a quote older than this

    What it assumes. Quotes move first; what was sent on seeing one can't trade against anything before it
    arrives. An order that meets a price trades at that price, one that rests trades at its own price once
    the other side reaches it. Each quote trades at most its size, best price first, then oldest first. What
    is left of an order at the market waits for the next quote. It doesn't model the queue at a price, or how
    the market reacts to being traded with, so results for resting orders are on the optimistic side.
    """

    def __init__(self, flow: Flow, quotes: Rel, out: int = 0, back: int = 0, fee=None, reject=None, stale: int | None = None):
        self.flow, self.by, self.out, self.back, self.fee, self.reject, self.stale = flow, list(flow.by), out, back, fee, reject, stale
        have = quotes.schema
        size = lambda c: col(c) if c in have else lit(2**62)  # noqa: E731
        self.watch = {"quotes": quotes.select(*self.by, "bid", "ask", bid_size=size("bid_size"), ask_size=size("ask_size"))}
        self.quote: dict[tuple, dict] = {}
        self.book: dict[tuple, dict] = {}  # instrument -> {id: order at the market}
        self.known: dict[str, int] = {}  # reports so far, by order
        self.late: list = []  # on their way: (time, number, old, new)
        self.n = 0

    def _at(self, r):
        return tuple(r[c] for c in self.by)

    def _say(self, me, id, state, why=None):
        self.known[id] = self.known.get(id, 0) + 1
        self.reports.append({"id": id, "n": self.known[id], "state": state, "why": why, "at": me.now})

    def receive(self, change, me):
        self.reports, self.fills = [], []
        for k, (old, new) in change.quotes.by(*self.by).items():
            k = k if isinstance(k, tuple) else (k,)
            self.quote.pop(k, None)
            if new:
                self.quote[k] = {**new, "at": me.now}
                self._trade(k, me)
        self._arrive(me)
        for i, (old, new) in change.commands.by("id").items():
            self.n += 1
            self.late.append((me.now + self.out, self.n, old, new))
            if self.out:
                me.at(me.now + self.out, "arrive")
        self._arrive(me)
        if self.reports or self.fills:
            me.reply(delay=self.back, **{self.flow.reports.name: self.reports, self.flow.fills.name: self.fills})

    def _arrive(self, me):
        due = [x for x in self.late if x[0] <= me.now]
        self.late = [x for x in self.late if x[0] > me.now]
        for _, _, old, new in due:
            self._command(old, new, me)
        if self.late:
            me.at(min(x[0] for x in self.late), "arrive")

    def _command(self, old, new, me):
        o = new or old
        k, i = self._at(o), o["id"]
        there = self.book.get(k, {}).get(i)
        if new is None or not new["live"]:
            if there:
                del self.book[k][i]
                self._say(me, i, "canceled")
            elif old is None or i not in self.known:  # canceled before it was sent
                self._say(me, i, "canceled", "never sent")
            return  # otherwise it is over already, and its last report says how
        if i in self.known and not there:
            return
        why = f"{o['qty']} is not a quantity" if not new["qty"] else self.reject and self.reject(new)
        if there and not why:  # a change goes to the back of the queue
            done = there["done"]
            if (new["qty"] > 0) != (there["qty"] > 0) or abs(new["qty"]) <= abs(done):
                del self.book[k][i]
                self._say(me, i, "canceled", "nothing left after the change")
                return
        elif there:
            return
        else:
            done = 0
            if why:
                self._say(me, i, "rejected", why)
                return
            self._say(me, i, "accepted")
        self.n += 1
        self.book.setdefault(k, {})[i] = {**new, "done": done, "since": self.n, "new": True}
        self._trade(k, me)

    def _trade(self, k, me):
        q, book = self.quote.get(k), self.book.get(k, {})
        if not q or self.stale is not None and me.now - q["at"] > self.stale:
            return
        for side, px, size in ((1, "ask", "ask_size"), (-1, "bid", "bid_size")):
            mine = [o for o in book.values() if (o["qty"] > 0) == (side > 0) and q[px] is not None and (o["px"] is None or side * (o["px"] - q[px]) >= 0)]
            mine.sort(key=lambda o: (0 if o["px"] is None else 1, 0 if o["px"] is None else -side * o["px"], o["since"]))
            for o in mine:
                n = min(q[size] or 0, abs(o["qty"] - o["done"]))
                if n <= 0:
                    continue
                q[size] -= n
                at = q[px] if o["px"] is None or o["new"] else o["px"]
                o["done"] += side * n
                fee = float(self.fee(o, side * n, at)) if self.fee else 0.0
                self.fills.append({"fill": f"{o['id']}/{abs(o['done'])}", "id": o["id"], **{c: o[c] for c in self.by}, "qty": side * n, "px": at, "fee": fee, "at": me.now})
                if o["done"] == o["qty"]:
                    del book[o["id"]]
                    self._say(me, o["id"], "filled")
        for o in book.values():
            o["new"] = False

    def resume(self, change, unsure, me):
        """The market itself was gone too, so it is put together again from what it had said. Orders that
        were on their way arrive once more."""
        self.quote = {self._at(r): {**r, "at": me.now} for r in me.rows("quotes")}
        over, done = set(), {}
        for r in me.given(self.flow.reports):
            self.known[r["id"]] = max(r["n"], self.known.get(r["id"], 0))
            if r["state"] in DONE:
                over.add(r["id"])
        for f in me.given(self.flow.fills):
            done[f["id"]] = done.get(f["id"], 0) + f["qty"]
        again = []
        for o in change.commands.added:
            if o["id"] in over:
                continue
            if o["id"] in self.known or o["id"] in done:
                self.n += 1
                self.known.setdefault(o["id"], 0)
                self.book.setdefault(self._at(o), {})[o["id"]] = {**o, "done": done.get(o["id"], 0), "since": self.n, "new": False}
                if o["live"]:
                    continue
            again.append(o)
        change.commands.added = again
        self.receive(change, me)
