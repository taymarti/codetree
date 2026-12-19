"""Recurring bills: registry (ledger/overrides/recurring.csv) checked against the books.

    python tools/recurring.py [YYYY-MM]          # print the month's bill check (default: this month)

For each month from START on, every registry bill gets a status:
  paid      charged at the expected amount
  prepaid   covered by an earlier lump payment (registry paid_through)
  changed   charged, but the amount moved (within tolerance) -> price change / promo ending
  due       not charged yet; its day hasn't passed (+7 days grace)
  missing   not charged and its day has passed -> late, cancelled, or moved to another card
  resumed   a paused bill charged again          zombie   a cancelled bill charged again
  estimate rows (budget averages, e.g. Amazon Subscribe & Save) are compared as a monthly total:
  on track (75-125%) / over / under / to date (current month, still filling).
  Annual bills (frequency=annual, month=M) are only checked in their billing month.
Also lists **unlisted** recurring charges: payees billed at a steady amount in 2 of the
last 3 months that match no registry row (a subscription you may have forgotten).

Used by tools/finance_summary.py (binder) and tools/export_tables.py (dashboard).
"""
from __future__ import annotations

import csv
import re
import statistics
import sys
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

from beancount import loader
from beancount.core import data

ROOT = Path(__file__).resolve().parent.parent
LEDGER = ROOT / "ledger" / "main.beancount"
REGISTRY = ROOT / "ledger" / "overrides" / "recurring.csv"
START = date(2026, 9, 1)  # first month after the August cleanup
GRACE = 7


@dataclass
class Bill:
    name: str
    rx: re.Pattern
    amount: Decimal
    tol: Decimal
    day: int
    account: str
    category: str
    tag: str
    status: str
    source: str
    note: str
    paid_through: date | None = None
    frequency: str = "monthly"
    months: tuple[int, ...] = ()  # billing month(s) for annual bills, e.g. "9|10"

    def billed_in(self, m: date) -> bool:
        return self.frequency != "annual" or m.month in self.months


@dataclass
class Charge:
    day: date
    amount: Decimal
    text: str
    account: str
    used: bool = False


def load_registry(path: Path = REGISTRY) -> list[Bill]:
    out = []
    with path.open(encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f):
            if not r.get("name") or r["name"].lstrip().startswith("#"):
                continue
            out.append(Bill(r["name"], re.compile(r["payee_regex"], re.I), Decimal(r["amount"]),
                            Decimal(r.get("tolerance") or "0.5"), int(r.get("day") or 1), r.get("account", ""),
                            r.get("category", ""), r.get("tag", ""), r.get("status", "active"),
                            r.get("source", ""), r.get("note", ""),
                            date.fromisoformat(r["paid_through"]) if r.get("paid_through") else None,
                            (r.get("frequency") or "monthly").lower(),
                            tuple(int(x) for x in (r.get("month") or "").split("|") if x.strip())))
    return out


def load_charges(entries) -> list[Charge]:
    out = []
    for t in entries:
        if not isinstance(t, data.Transaction):
            continue
        own = next((p.account.split(":")[-1] for p in t.postings if p.account.startswith(("Assets", "Liabilities"))), "")
        text = f"{t.payee or ''} {t.narration or ''}".strip()
        for p in t.postings:
            if p.account.startswith("Expenses") or p.account.startswith("Assets:Retirement"):
                out.append(Charge(t.date, p.units.number, text, own))
    return out


def months(start: date, end: date):
    d = start.replace(day=1)
    while d <= end:
        yield d
        d = (d.replace(day=28) + timedelta(days=4)).replace(day=1)


def check(entries=None, today: date | None = None, start: date = START) -> dict:
    today = today or date.today()
    if entries is None:
        entries, _, _ = loader.load_file(str(LEDGER))
    bills, charges = load_registry(), load_charges(entries)
    rows, annual_paid = [], set()  # (bill, year) already settled for multi-month annual windows
    for m0 in months(start, today):
        m1 = (m0.replace(day=28) + timedelta(days=4)).replace(day=1)
        in_month = [c for c in charges if m0 <= c.day < m1]
        # closest-amount assignment, most specific (smallest tolerance) bills first;
        # "estimate" bills (budget averages) are settled afterwards as a group total.
        for b in sorted((b for b in bills if b.status != "estimate" and b.billed_in(m0)), key=lambda b: b.tol):
            cands = [c for c in in_month if not c.used and b.rx.search(c.text) and abs(c.amount - b.amount) <= b.tol]
            hit = min(cands, key=lambda c: abs(c.amount - b.amount), default=None)
            due_day = m0.replace(day=min(b.day, 28))
            row = {"month": m0.strftime("%Y-%m"), "bill": b.name, "expected": float(b.amount), "tag": b.tag,
                   "category": b.category, "card": b.account, "registry_status": b.status, "source": b.source,
                   "actual": None, "date": None, "charged_to": None, "status": None, "note": b.note,
                   "due": str(due_day)}
            if b.frequency == "annual" and (b.name, m0.year) in annual_paid and not hit:
                continue  # paid earlier in its billing window
            if hit:
                hit.used = True
                if b.frequency == "annual":
                    annual_paid.add((b.name, m0.year))
                row.update(actual=float(hit.amount), date=str(hit.day), charged_to=hit.account)
                row["status"] = {"cancelled": "zombie", "paused": "resumed"}.get(
                    b.status, "paid" if hit.amount == b.amount else "changed")
            elif b.status in ("cancelled", "paused"):
                continue
            elif b.paid_through and m0 <= b.paid_through:
                row["status"] = "prepaid"
            else:
                last_window = b.frequency == "annual" and b.months and m0.month < max(b.months)
                row["status"] = "due" if (last_window or today <= due_day + timedelta(days=GRACE)) else "missing"
            rows.append(row)
        groups_est = defaultdict(list)
        for b in bills:
            if b.status == "estimate" and b.billed_in(m0):
                groups_est[b.rx.pattern].append(b)
        for pat, bs in groups_est.items():
            hits = [c for c in in_month if not c.used and bs[0].rx.search(c.text) and c.amount > 0]
            for c in hits:
                c.used = True
            exp, act = sum(b.amount for b in bs), sum(c.amount for c in hits)
            ratio = (act / exp) if exp else Decimal(0)
            st = ("on track" if Decimal("0.75") <= ratio <= Decimal("1.25") else ("over" if ratio > 1 else "under"))
            if m0.year == today.year and m0.month == today.month and ratio < Decimal("0.75"):
                st = "to date"
            rows.append({"month": m0.strftime("%Y-%m"), "bill": (f"{bs[0].name.split(' S&S')[0]} Subscribe & Save ({len(bs)} estimates)" if len(bs) > 1 else bs[0].name),
                         "expected": float(exp), "tag": bs[0].tag, "category": bs[0].category, "card": bs[0].account,
                         "registry_status": "estimate", "source": bs[0].source, "actual": float(act),
                         "date": None, "charged_to": None, "status": st, "due": None,
                         "note": f"{len(hits)} charges vs a monthly estimate"})

    # unlisted recurring: steady charges in >= 2 of the last 3 months, no registry match
    def norm(s: str) -> str:
        s = re.sub(r"[\d#*]+", " ", s.lower())
        return " ".join(re.sub(r"[^a-z. ]", " ", s).split()[:2])
    recent0 = (today.replace(day=1) - timedelta(days=62)).replace(day=1)
    groups = defaultdict(list)
    for c in charges:
        if c.day >= recent0 and c.amount > 0 and not any(b.rx.search(c.text) for b in bills):
            groups[norm(c.text)].append(c)
    unlisted = []
    for k, cs in groups.items():
        ms = {c.day.strftime("%Y-%m") for c in cs}
        amts = [float(c.amount) for c in cs]
        if len(ms) >= 2 and len(cs) <= len(ms) + 1 and min(c.amount for c in cs) >= 5 and statistics.pstdev(amts) <= 0.05 * statistics.mean(amts):
            unlisted.append({"payee": k, "amount": round(statistics.mean(amts), 2), "months": sorted(ms),
                             "last": str(max(c.day for c in cs)), "card": cs[-1].account})

    active = [b for b in bills if b.status in ("active", "check", "estimate")]
    forecast = defaultdict(float)
    for b in active:  # monthly-equivalent: annual bills spread over 12 months
        forecast[b.tag] += float(b.amount) / (12 if b.frequency == "annual" else 1)
    cur = today.strftime("%Y-%m")
    this = [r for r in rows if r["month"] == cur]
    return {
        "month": cur,
        "rows": rows,
        "this_month": {s: [r for r in this if r["status"] == s] for s in
                       ("paid", "changed", "due", "missing", "prepaid", "zombie", "resumed", "over", "under", "on track", "to date")},
        "unlisted": sorted(unlisted, key=lambda u: -u["amount"]),
        "monthly_forecast_by_tag": {k: round(v, 2) for k, v in sorted(forecast.items())},
        "monthly_forecast_total": round(sum(forecast.values()), 2),
    }


def main(month: str | None) -> None:
    today = date.today() if not month else date.fromisoformat(month + "-28")
    res = check(today=today)
    print(f"Recurring bills, {res['month']}  (forecast ${res['monthly_forecast_total']:,.2f}/mo)")
    for r in [r for r in res["rows"] if r["month"] == res["month"]]:
        amt = f"${r['actual']:,.2f} on {r['date']}" if r["actual"] is not None else "-"
        print(f"  {r['status']:8s} {r['bill']:34s} exp ${r['expected']:>9,.2f}   {amt}")
    if res["unlisted"]:
        print("Unlisted recurring charges:")
        for u in res["unlisted"]:
            print(f"  {u['payee']:30s} ${u['amount']:,.2f}  {u['months']}  last {u['last']} ({u['card']})")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else None)
