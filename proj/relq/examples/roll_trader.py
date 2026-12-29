"""Hold 5 of whatever "10Y" stands for, and move to the new bond when the alias does.

The alias changes at 18:00, when the market is closed. The old bond is still held then, so its prices stay
subscribed overnight, and both legs of the roll go out together at the next open.

    python examples/roll_trader.py

Everything but the simulated market is what would run live: give `start` real services in place of
`Playback` and `Paper`, and a `Store` to survive restarts.
"""
import random

import relq as rq
from relq import F64, I64, STR, Program, col, contents, dataset
from relq_trading import Flow, Paper, gate, pursue
from relq_trading.parts import asks, refusals

H, DAY = 3600, 86_400  # seconds; the unit of time is up to the program

# What there is. Nothing here says where it comes from.
quotes = dataset("quotes", {"sym": STR, "ts": I64, "bid": F64, "ask": F64}, key="sym", time="ts", doc="latest prices", units={"bid": "price", "ask": "price"})
alias = dataset("alias", {"alias": STR, "since": I64, "sym": STR}, key=("alias", "since"), doc="what a name stands for, and from when")
wish = dataset("wish", {"alias": STR, "qty": I64}, key="alias", doc="how much of each name to hold")
limits = dataset("limits", {"sym": STR, "most": I64, "largest": I64}, key="sym")
hours = rq.Sessions("hours")
prices = rq.feed("prices", topics={"sym": STR}, gives=[quotes])

# What follows from it: relations, which run in research as they do here.
flow = Flow("orders")
today = rq.effective("alias_today", alias, "alias", "since")
targets = wish.join(today, on="alias").group_by("sym").agg(qty=col.qty.sum())
wanted = targets.select("sym").union(flow.position.filter(col.qty != 0).select("sym"), flow.open.select("sym")).distinct()
tradable = prices.ready.with_columns(calendar="NY").join(hours.open.select("calendar"), on="calendar").select("sym")
pnl = flow.pnl(quotes.select("sym", mid=(col.bid + col.ask) / 2))

# What remembers and decides.
requests, refused = asks("requests", flow), refusals("refused")
program = Program(
    components=[
        pursue("roll", targets, flow, requests, allowed=tradable, together=True),
        gate("risk", requests, flow, limits, refused),
    ],
    services=[prices, flow.service("broker")],
    needs={prices: wanted},
    position=flow.position, pnl=pnl, orders=flow.orders, fills=flow.fills, refused=refused, topics=prices.status,
)


def history(seed=1):
    r, out, px = random.Random(seed), [], {"OLD": 99.5, "NEW": 100.25}
    for day in (0, 1):
        for t in range(day * DAY + 7 * H, day * DAY + 17 * H, 60):
            for s in px:
                px[s] += r.choice([-1, 0, 1]) / 64
                out.append({"sym": s, "ts": t, "bid": px[s] - 1 / 128, "ask": px[s] + 1 / 128})
    return out


def clock(t):
    return f"day {t // DAY + 1} {t % DAY // H:02d}:{t % H // 60:02d}:{t % 60:02d}"


if __name__ == "__main__":
    data = {
        "alias": [{"alias": "10Y", "since": 0, "sym": "OLD"}, {"alias": "10Y", "since": 18 * H, "sym": "NEW"}],
        "wish": [{"alias": "10Y", "qty": 5}],
        "limits": [{"sym": s, "most": 10, "largest": 10} for s in ("OLD", "NEW")],
        "hours": [{"calendar": "NY", "session": f"day {d}", "opens": d * DAY + 8 * H, "closes": d * DAY + 17 * H} for d in (0, 1)],
    }
    m = program.simulate(data, {"prices": rq.Playback({"quotes": (history(), "ts")}, delay=120),
                                "broker": Paper(flow, quotes, out=1, back=1, fee=lambda order, qty, px: 0.01 * abs(qty))})
    for x in m.record:
        if x.get("to") == "prices":
            print(clock(x["at"]), "prices:", *(f"+{r['sym']}" for r in x["add"].get("topics", ())), *(f"-{r['sym']}" for r in x["gone"].get("topics", ())))
        for f in x.get("up", {}).get("orders_fills", ()):
            print(clock(x["at"]), f"filled {f['qty']:+d} {f['sym']} at {f['px']:.4f}")
    print("held:", {r["sym"]: r["qty"] for r in m.rows("position") if r["qty"]}, " profit:", round(sum(r["pnl"] for r in m.rows("pnl")), 4))

    # Research: the same relation, over what was recorded, without the program.
    have = contents(m.record)
    again = rq.run(pnl, "polars", **{s.name: have[s.name] for s in pnl.plan().sources})
    print("the same from the record alone:", round(sum(again.column("pnl").to_pylist()), 4))
