"""Write a compact JSON summary of the books (for a nightly briefing).

    python tools/finance_summary.py [OUT_JSON]

Balances, month-to-date spending by category, recent transactions, the review
queue size and any failing statement assertions, read from ledger/main.beancount.
Default output: paths.summary_out in config.local.json.
"""
from __future__ import annotations

import json
import sys
from collections import defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path

from beancount import loader
from beancount.core import data

sys.path.insert(0, str(Path(__file__).resolve().parent))
import forecast  # noqa: E402
import localconf  # noqa: E402
import recurring  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
LEDGER = ROOT / "ledger" / "main.beancount"


def _budget(today) -> dict:
    """Month-to-date budget vs actual by category and by tag (flows: income +, spending -)."""
    try:
        m0 = today.replace(day=1)
        m1 = (m0.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)
        _, _, grid = forecast.summary(m0, m1)
    except Exception as exc:
        return {"error": f"{type(exc).__name__}: {exc}"}
    frac = round(today.day / m1.day, 2)
    cat, tag = defaultdict(lambda: [0.0, 0.0]), defaultdict(lambda: [0.0, 0.0])
    for r in grid:
        cat[r["Category"]][0] += r["Budget"]; cat[r["Category"]][1] += r["Actual"]
        tag[r["Tag"] or "-"][0] += r["Budget"]; tag[r["Tag"] or "-"][1] += r["Actual"]
    fmt = lambda d: {k: {"budget": round(v[0], 2), "actual_mtd": round(v[1], 2)} for k, v in sorted(d.items())}
    return {"month": m0.strftime("%Y-%m"), "month_elapsed": frac, "by_category": fmt(cat), "by_tag": fmt(tag)}


def _recurring(entries) -> dict:
    """This month's bill check (registry vs books) for the binder."""
    try:
        r = recurring.check(entries)
    except Exception as exc:  # never let the bill check break the summary
        return {"error": f"{type(exc).__name__}: {exc}"}
    slim = lambda rows: [{k: x[k] for k in ("bill", "expected", "actual", "date", "card", "note")} for x in rows]
    return {"month": r["month"], **{k: slim(v) for k, v in r["this_month"].items()},
            "unlisted": r["unlisted"], "monthly_forecast_by_tag": r["monthly_forecast_by_tag"],
            "monthly_forecast_total": r["monthly_forecast_total"]}


def main(out: Path) -> None:
    entries, errors, _ = loader.load_file(str(LEDGER))
    today = date.today()
    m0 = today.replace(day=1)
    bal, mtd, recent, unc, failed = defaultdict(float), defaultdict(float), [], 0, []
    mtd_tag, flagged = defaultdict(float), 0
    last_txn = None
    for e in entries:
        if isinstance(e, data.Transaction):
            last_txn = max(last_txn or e.date, e.date)
            for p in e.postings:
                amt = float(p.units.number)
                if p.account.startswith(("Assets", "Liabilities")):
                    bal[p.account] += amt
                if p.account.startswith(("Expenses", "Income")) and e.date >= m0:
                    mtd[p.account] += amt
                if (p.meta or {}).get("tag") and e.date >= m0:
                    mtd_tag[p.meta["tag"]] -= amt  # flow: income +, outflows -
                if p.account == "Expenses:Uncategorized" and e.date >= today - timedelta(days=30):
                    unc += 1
            if e.flag == "!" and e.date >= today - timedelta(days=30):
                flagged += 1
            if e.date >= today - timedelta(days=4):
                own = e.postings[0]
                recent.append({"date": str(e.date), "payee": e.payee or "", "account": own.account,
                               "amount": float(own.units.number),
                               "category": ", ".join(p.account for p in e.postings[1:])})
        elif isinstance(e, data.Balance) and e.diff_amount:
            failed.append({"date": str(e.date), "account": e.account,
                           "statement": float(e.amount.number), "diff": float(e.diff_amount.number)})
    cash = {k: round(v, 2) for k, v in sorted(bal.items()) if abs(v) > 0.004}
    res = {
        "generated": datetime.now().isoformat(timespec="minutes"),
        "source": "ledger/main.beancount (quicken-tm)",
        "last_transaction": str(last_txn),
        "balances": cash,
        "net_cash_checking_minus_cards": round(sum(v for k, v in cash.items()
                                                   if k.startswith(localconf.get("checking_prefix", "Assets:Checking")) or k.startswith("Liabilities:C")), 2),
        "mtd_expenses_by_category": dict(sorted(((k, round(v, 2)) for k, v in mtd.items() if k.startswith("Expenses")),
                                                key=lambda kv: -kv[1])),
        "mtd_income": round(-sum(v for k, v in mtd.items() if k.startswith("Income")), 2),
        "mtd_spend": round(sum(v for k, v in mtd.items() if k.startswith("Expenses")), 2),
        "recent_transactions": sorted(recent, key=lambda r: r["date"], reverse=True)[:40],
        "uncategorized_last_30d": unc,
        "flagged_for_review_last_30d": flagged,
        "mtd_waterfall_by_tag": dict(sorted((k, round(v, 2)) for k, v in mtd_tag.items())),
        "failed_statement_checks": failed,
        "ledger_errors": [str(getattr(x, "message", x))[:200] for x in errors][:10],
        "recurring": _recurring(entries),
        "budget_this_month": _budget(today),
    }
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(res, indent=1), encoding="utf-8")
    print(f"finance summary -> {out}")


if __name__ == "__main__":
    main(Path(sys.argv[1]) if len(sys.argv) > 1 else localconf.path("summary_out"))
