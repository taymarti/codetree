"""Orders as data.

An order is a row of a dataset with a key: writing it again with another price or quantity asks for a
change, and `live=False` asks to cancel. What the other side says comes back as reports and fills. What an
order is worth at any moment is then a relation, not an object with a state of its own.
"""
from __future__ import annotations

from relq import BOOL, F64, I64, STR, Rel, col, dataset, if_else, service

#: states after which nothing more can happen to an order
DONE = ("rejected", "canceled", "expired", "filled")


class Flow:
    """The datasets of one stream of orders, and relations over them.

    by     the columns that say what is traded, by default just `sym`
    also   more columns for orders, such as an account or a strategy

    orders    id, *by, qty (negative sells), px (null: at the market), group, live, *also
    reports   id, n, state, why, at        state: accepted, or one of DONE
    fills     fill, id, *by, qty, px, fee, at
    """

    def __init__(self, name: str = "orders", by: dict[str, str] | None = None, also: dict[str, str] | None = None):
        self.name, self.by, self.also = name, dict(by or {"sym": STR}), dict(also or {})
        b = self._b = list(self.by)
        self.columns = {"id": STR, **self.by, "qty": I64, "px": F64, "group": STR, "live": BOOL, **self.also}
        self.orders = dataset(name, self.columns, key="id")
        self.reports = dataset(f"{name}_reports", {"id": STR, "n": I64, "state": STR, "why": STR, "at": I64}, key=("id", "n"))
        self.fills = dataset(f"{name}_fills", {"fill": STR, "id": STR, **self.by, "qty": I64, "px": F64, "fee": F64, "at": I64}, key="fill")

        filled = self.fills.group_by("id").agg(filled=col.qty.sum(), paid=(col.qty * col.px).sum())
        over = self.reports.filter(col.state.is_in(DONE)).group_by("id").agg(over=col.n.max())
        #: every order with how far it got
        self.work = (self.orders.join(filled, on="id", how="left").join(over, on="id", how="left")
                     .with_columns(filled=col.filled.fill_null(0), over=~col.over.is_null()).with_columns(left=col.qty - col.filled))
        #: orders that can still trade, from the moment they are written. `left` is what remains
        self.open = self.work.filter(~col.over & (col.left != 0)).select("id", *b, "qty", "left", "px", "group", "live", *self.also)
        #: what is held, and the money it took: cash is negative after buying, and includes fees
        self.position = self.fills.group_by(*b).agg(qty=col.qty.sum(), cash=(0 - col.qty * col.px - col.fee).sum(), fees=col.fee.sum())
        sides = self.open.select(*b, pos=0, buys=if_else(col.left > 0, col.left, 0), sells=if_else(col.left < 0, col.left, 0))
        held = self.position.select(*b, pos=col.qty, buys=0, sells=0)
        #: the position now, and the most and least it can become if everything open fills
        self.exposure = (sides.union(held).group_by(*b).agg(pos=col.pos.sum(), buys=col.buys.sum(), sells=col.sells.sum())
                         .select(*b, "pos", most=col.pos + col.buys, least=col.pos + col.sells))
        last = self.reports.group_by("id").agg(n=col.n.max())
        #: the last thing that was said about each order
        self.state = self.reports.join(last, on=["id", "n"]).select("id", "state", "why", "at")

    def pnl(self, marks: Rel, price: str = "mid") -> Rel:
        """Profit so far of everything ever traded, at the prices in `marks`, which has one row per
        instrument. What is closed needs no price; what is held without one has a profit of null."""
        m = marks.select(*self._b, _px=col(price))
        value = if_else(col.qty == 0, 0.0, col.qty * col._px)
        return self.position.join(m, on=self._b, how="left").select(*self._b, "qty", "fees", pnl=col.cash + value)

    def service(self, name: str = "broker", default=None):
        """The protocol with whoever executes the orders. It is told of new, changed and canceled orders
        as rows added and removed, and replies with reports and fills."""
        return service(name, takes=self.orders, gives=[self.reports, self.fills], default=default)
