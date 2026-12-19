"""Budget and forecast on both axes (category x waterfall tag), month by month.

    python tools/forecast.py [START YYYY-MM] [END YYYY-MM]     # default 2026-05 .. 2027-12

The budget for each month is the sum of four sources:
  1. payroll   payroll.csv template, applied to every paycheck date
               (biweekly through 2026, semi-monthly from 2027, plus events.csv "payroll" extras)
  2. bills     recurring.csv: active/check/estimate bills, monthly or in their annual month(s)
  3. events    events.csv: dated one-offs (bonus, bonus tax, employer match, Roth contributions)
  4. budget    budget.csv: the discretionary remainder per category (mostly I-Local / J-Non-Local)
Past months are compared with the books (actuals). Amounts are flows from the owner's point of
view: income +, spending and provisions -.
"""
from __future__ import annotations

import csv
import sys
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

from beancount import loader
from beancount.core import data

sys.path.insert(0, str(Path(__file__).resolve().parent))
import recurring  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
OV = ROOT / "ledger" / "overrides"
LEDGER = ROOT / "ledger" / "main.beancount"
FIRST_BIWEEKLY = date(2026, 7, 31)   # first full paycheck
SEMI_MONTHLY_FROM = date(2027, 1, 1)


def _rows(name):
    with (OV / name).open(encoding="utf-8-sig", newline="") as f:
        return [r for r in csv.DictReader(f) if r and not (next(iter(r.values())) or "").lstrip().startswith("#")]


def month_key(d: date) -> str:
    return d.strftime("%Y-%m")


def months(a: date, b: date):
    d = a.replace(day=1)
    while d <= b:
        yield d
        d = (d.replace(day=28) + timedelta(days=4)).replace(day=1)


def top(account: str) -> str:
    parts = account.split(":")
    if parts[0] in ("Income",):
        return "Income"
    if parts[0] == "Assets" and parts[1:2] == ["Retirement"]:
        return "Savings-And-Provisions"
    return parts[1] if len(parts) > 1 else parts[0]


def paydays(a: date, b: date):
    d = FIRST_BIWEEKLY
    while d < SEMI_MONTHLY_FROM:
        if a <= d <= b:
            yield d
        d += timedelta(days=14)
    for m in months(max(a, SEMI_MONTHLY_FROM), b):
        for day in (15, ((m.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)).day):
            p = m.replace(day=day)
            if a <= p <= b:
                yield p


def payroll_lines():
    gross_acct, gross_tag, gross = "Income:W2-Gross-Salary", "A-Income", Decimal(0)
    lines = []
    for r in _rows("payroll.csv"):
        amt = Decimal(r["amount"]) if r.get("amount") else None
        if r["line"] == "gross":
            gross_acct, gross_tag, gross = r["account"], r["tag"], amt
        elif r["line"] == "deduction" and amt:
            lines.append((r["account"], -amt, r["tag"]))
    resid = next((r for r in _rows("payroll.csv") if r["line"] == "residual"), None)
    if resid:  # template net vs actual deposit drift, as observed (6,815.83 - 6,791.97)
        lines.append((resid["account"], Decimal("-23.86"), resid["tag"]))
    return [(gross_acct, gross, gross_tag)] + lines


def build(start: date, end: date, smooth: str = "none") -> list[dict]:
    """smooth: "none" (cash timing) | "bills" (annual bills spread evenly over the year, like
    Quicken's smoothed budget) | "all" (annual bills and dated events such as the bonus, its tax,
    the match, the Roth contributions and the extra paycheck spread evenly: a monthly run-rate)."""
    rows = []

    def add(d, source, item, account, amount, tag):
        rows.append({"Month": month_key(d), "Source": source, "Item": item, "Account": account,
                     "Category": top(account), "Tag": tag, "Waterfall": (tag or "-")[:1], "Budget": float(amount)})

    pl = payroll_lines()
    def spread(d, source, item, account, amount, tag):
        for m in months(date(d.year, 1, 1), date(d.year, 12, 1)):
            if start <= m <= end:
                add(m, source, item + " (smoothed)", account, Decimal(amount) / 12, tag)

    for p in paydays(start, end):
        for acct, amt, tag in pl:
            add(p, "payroll", "paycheck", acct, amt, tag)
    for r in _rows("events.csv"):
        d = date.fromisoformat(r["date"])
        put = spread if smooth == "all" else add
        if smooth != "all" and not (start <= d <= end):
            continue
        if r["account"] == "payroll":
            for acct, amt, tag in pl:
                put(d, "event", r["item"], acct, amt, tag)
        else:
            put(d, "event", r["item"], r["account"], Decimal(r["amount"]), r["tag"])
    for b in recurring.load_registry():
        if b.status not in ("active", "check", "estimate"):
            continue
        acct = b.category if b.category.startswith("Assets") else "Expenses:" + b.category
        for m in months(start, end):
            if b.paid_through and m <= b.paid_through:
                continue
            if b.frequency == "annual":
                if smooth in ("bills", "all"):
                    add(m, "bill", b.name + " (smoothed)", acct, -b.amount / 12, b.tag)
                elif m.month == (b.months[0] if b.months else 0):
                    add(m, "bill", b.name, acct, -b.amount, b.tag)
            else:
                add(m, "bill", b.name, acct, -b.amount, b.tag)
    for r in _rows("budget.csv"):
        a = date.fromisoformat(r["start"]) if r.get("start") else start
        z = date.fromisoformat(r["end"]) if r.get("end") else end
        for m in months(max(a, start), min(z, end)):
            if Decimal(r["monthly"] or 0):
                add(m, "discretionary", r["category"], "Expenses:" + r["category"], -Decimal(r["monthly"]), r["tag"])
    return rows


def actuals(start: date, end: date) -> list[dict]:
    entries, _, _ = loader.load_file(str(LEDGER))
    out = []
    for t in entries:
        if not isinstance(t, data.Transaction) or not (start <= t.date <= end):
            continue
        for p in t.postings:
            if p.account.startswith(("Expenses", "Income")) or p.account.startswith("Assets:Retirement"):
                tag = (p.meta or {}).get("tag", "")
                out.append({"Month": month_key(t.date), "Account": p.account, "Category": top(p.account),
                            "Tag": tag, "Waterfall": (tag or "-")[:1], "Actual": -float(p.units.number)})
    return out


def summary(start: date, end: date):
    b, a = build(start, end), actuals(start, end)
    by = defaultdict(lambda: [0.0, 0.0])
    for r in b:
        by[(r["Month"], r["Category"], r["Tag"])][0] += r["Budget"]
    for r in a:
        by[(r["Month"], r["Category"], r["Tag"])][1] += r["Actual"]
    return b, a, [{"Month": m, "Category": c, "Tag": g, "Waterfall": (g or "-")[:1], "Budget": round(v[0], 2),
                   "Actual": round(v[1], 2), "Variance": round(v[1] - v[0], 2)} for (m, c, g), v in sorted(by.items())]


def main(a: str, z: str) -> None:
    start = date.fromisoformat(a + "-01")
    end = (date.fromisoformat(z + "-01").replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)
    b, _, grid = summary(start, end)
    cats = sorted({r["Category"] for r in b})
    ms = [month_key(m) for m in months(start, end)]
    tot = defaultdict(float)
    for r in b:
        tot[(r["Category"], r["Month"])] += r["Budget"]
    print(f"{'Budget by category':28s}" + "".join(f"{m[2:]:>9s}" for m in ms) + f"{'total':>11s}")
    for c in cats:
        vals = [tot[(c, m)] for m in ms]
        print(f"{c[:28]:28s}" + "".join(f"{v:9,.0f}" for v in vals) + f"{sum(vals):11,.0f}")
    net = [sum(tot[(c, m)] for c in cats) for m in ms]
    print(f"{'NET (savings + provisions)':28s}" + "".join(f"{v:9,.0f}" for v in net) + f"{sum(net):11,.0f}")


if __name__ == "__main__":
    main(*(sys.argv[1:3] if len(sys.argv) >= 3 else ("2026-05", "2027-12")))
