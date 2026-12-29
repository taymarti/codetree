"""Two components that most strategies need. Both only read relations and write datasets."""
from __future__ import annotations

import json

from relq import I64, STR, Rel, col, component, count, dataset

from .flow import Flow


def asks(name: str, flow: Flow):
    """A dataset for orders that nobody has checked yet. Same columns as orders."""
    return dataset(name, flow.columns, key="id")


def refusals(name: str):
    return dataset(name, {"id": STR, "n": I64, "why": STR, "at": I64}, key=("id", "n"))


def gate(name: str, requests: Rel, flow: Flow, limits: Rel, refused: Rel, halted: Rel | None = None):
    """Passes orders on from `requests` to flow.orders, if no position can get past its limit even if all
    open orders fill. Orders of one `group` pass together or not at all. Cancels always pass.

    limits    *by, most (largest position either way), largest (largest single order; may be null)
    halted    *by: nothing new for these
    refused   gets id, n, why, at. The order is then never sent

    Whatever isn't in `limits` can't be traded."""
    by, ids = list(flow.by), "id"
    limits = limits.select(*by, "most", "largest")
    reads = {"requests": requests, "exposure": flow.exposure, "orders": flow.orders, "open": flow.open, "limits": limits}
    if halted is not None:
        reads["halted"] = halted.select(*by)

    def handle(change, me):
        groups: dict = {}
        for i, (old, new) in change.requests.by(ids).items():
            if new is None:
                continue  # a request that is withdrawn doesn't cancel anything; live=False does
            groups.setdefault(("group", new["group"]) if new["group"] is not None else ("id", i), []).append(new)
        more: dict = {}  # what this very call lets through
        for legs in groups.values():
            stop = [r for r in legs if not r["live"]]
            for r in stop:
                if me.row("orders", id=r["id"]) is not None:
                    me.emit(flow.orders, r)
            legs = [r for r in legs if r["live"]]
            trial = {k: list(v) for k, v in more.items()}
            why = next((w for r in legs if (w := _wrong(me, by, r, trial, halted is not None))), None)
            for r in legs:
                if why is None:
                    me.emit(flow.orders, r)
                else:
                    me.emit(refused, id=r["id"], n=me.count("refused"), why=why, at=me.now)
            if why is None:
                more = trial
    return component(handle, name=name, reads=reads, emits=[flow.orders, refused])


def _wrong(me, by, r, more, halts) -> str | None:
    key = {c: r[c] for c in by}
    what = "/".join(str(v) for v in key.values())
    limit = me.row("limits", **key)
    if limit is None:
        return f"no limit is set for {what}"
    if halts and me.rows("halted", **key):
        return f"{what} is halted"
    if r["qty"] == 0:
        return f"{what}: quantity is 0"
    if limit["largest"] is not None and abs(r["qty"]) > limit["largest"]:
        return f"{what}: {abs(r['qty'])} is more than {limit['largest']} in one order"
    e = me.row("exposure", **key) or {"most": 0, "least": 0}
    up, down = more.setdefault(tuple(key.values()), [0, 0])
    before = me.row("open", id=r["id"])  # changing an order frees what it took. Until it is confirmed, count the larger
    add = r["qty"]
    if before is not None:
        have = before["qty"]
        if (have > 0) != (r["qty"] > 0):
            return f"{what}: an order can't change sides"
        add = max(0, r["qty"] - have) if have > 0 else min(0, r["qty"] - have)
    elif me.row("orders", id=r["id"]) is not None:
        return f"{what}: order {r['id']} is over"
    if add > 0:
        up += add
        if e["most"] + up > limit["most"]:
            return f"{what}: could reach {e['most'] + up}, the limit is {limit['most']}"
    else:
        down += add
        if e["least"] + down < -limit["most"]:
            return f"{what}: could reach {e['least'] + down}, the limit is {-limit['most']}"
    more[tuple(key.values())] = [up, down]
    return None


def pursue(name: str, targets: Rel, flow: Flow, out: Rel, allowed: Rel | None = None, price: Rel | None = None, together: bool = False, retry: int = 1_000_000_000, tries: int = 3, also: dict | None = None):
    """Orders that bring positions to `targets` (*by, qty). What has no target is brought to 0.

    out        the dataset to write orders to: requests for a gate, or flow.orders
    allowed    *by: what may be traded now, for instance because its prices are there and its market is open
    price      *by, buy, sell: limit prices. Without it, orders are at the market
    together   orders written at the same time form one group
    retry      after a rejection wait this long; after `tries` in a row, until the target changes
    also       values for the extra columns of the flow

    At most one order per instrument works at a time in the right direction. If what is open would go too
    far, it is canceled, and a new order waits until that is confirmed or it has traded."""
    by, also = list(flow.by), dict(also or {})
    if also.keys() != flow.also.keys():
        raise TypeError(f"{name}: also= has to give {sorted(flow.also)}")
    sent = flow.open.group_by(*by).agg(q=col.left.sum())
    gap = (targets.select(*by, q=col.qty).union(flow.position.select(*by, q=-col.qty), sent.select(*by, q=-col.q))
           .group_by(*by).agg(qty=col.q.sum()).filter(col.qty != 0))
    if allowed is not None:
        gap = gap.join(allowed.select(*by).distinct(), on=by)
    failed = flow.reports.filter(col.state == "rejected").join(flow.orders.select("id", *by), on="id").group_by(*by).agg(n=col.n.max(), k=count())
    reads = {"gap": gap, "open": flow.open, "targets": targets.select(*by, "qty"), "failed": failed}
    if price is not None:
        reads["price"] = price.select(*by, "buy", "sell")

    def handle(change, me):
        key = lambda r: json.dumps([r[c] for c in by])  # noqa: E731
        look = {}
        for r in change.targets.added + change.targets.removed:
            me.state.bad.pop(key(r), None)
            look[key(r)] = r
        for r in change.failed.added:
            k = key(r)
            n = me.state.bad.get(k, 0) + 1
            me.state.bad[k] = n
            if n < tries:
                me.after(retry, k)
        for r in [*change.gap.added, *change.open.removed, *change.open.added]:
            look[key(r)] = r
        for k in change.timers:
            look[k] = dict(zip(by, json.loads(k)))
        group = None
        for k in sorted(look):
            where = {c: look[k][c] for c in by}
            g = me.row("gap", **where)
            if g is None or me.state.bad.get(k) and k not in change.timers:
                continue
            working = me.rows("open", **where)
            if any(not o["live"] for o in working):
                continue  # until the cancel is through, nobody knows what is left
            against = [o for o in working if (o["left"] > 0) != (g["qty"] > 0)]
            if against:
                for o in against:
                    me.emit(out, {c: o[c] for c in ("id", *by, "qty", "px", "group", *also)} | {"live": False})
                continue
            px = None
            if price is not None:
                p = me.row("price", **where)
                if p is None:
                    continue
                px = p["buy"] if g["qty"] > 0 else p["sell"]
            i = f"{name}-{me.count('order')}"
            group = group or (f"{name}-g{me.count('group')}" if together else None)
            me.emit(out, {"id": i, **where, "qty": g["qty"], "px": px, "group": group, "live": True, **also})
    # A gate writes the orders after this has asked for them, and so it sees them after the fact.
    later = [flow.orders] if out.node != flow.orders.node else []
    return component(handle, name=name, reads=reads, emits=[out], state={"bad": {}}, feedback=later)
