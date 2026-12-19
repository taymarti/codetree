"""Flatten the Beancount ledger into Parquet tables for Deephaven.

    python tools/export_tables.py

The ledger stays the source of truth; these files are a read-only projection
written to deephaven/data/, which the Deephaven server (deephaven/run_server.py) reads.
Run it after every ledger change, then press Reload in the dashboard.
"""
from __future__ import annotations

import sys
from decimal import Decimal
from pathlib import Path

import pandas as pd
from beancount import loader
from beancount.core import data, realization

sys.path.insert(0, str(Path(__file__).resolve().parent))
import forecast  # noqa: E402
import recurring  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
LEDGER = ROOT / "ledger" / "main.beancount"
OUT = ROOT / "deephaven" / "data"


QUICKEN_ROWS = [  # Quicken-style row labels and order for the annual grid
    ("Income:W2-Gross-Salary", "W-2 Gross Salary"), ("Income:W2-Supplemental-Wages", "W-2 Supplemental Wages (bonus)"),
    ("Income:401k-Employer-Match", "401(k) Employer Match"), ("Income:Pre-Tax-Benefit", "Pre-Tax Benefit"),
    ("Income", "Other income"),
    ("Government-And-Taxes", "(A) Government & Taxes"), ("Savings-And-Provisions", "(B) Savings & Provisions"),
    ("Financial", "(C) Financial"), ("General-Admin-And-Compliance", "001 - General Admin & Compliance"),
    ("Housing", "002 - Housing"), ("Transportation", "003 - Transportation"), ("Healthcare", "004 - Healthcare"),
    ("Food", "005 - Food"), ("Fitness", "006 - Fitness"), ("Personal-Care", "007 - Personal Care"),
    ("Wardrobe", "008 - Wardrobe"), ("Entertainment", "009 - Entertainment"), ("Travel", "010 - Travel"),
    ("Education", "011 - Education"), ("Hobbies-And-Recreation", "012 - Hobbies & Recreation"),
]
MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


def _monthly(lines: "pd.DataFrame", view: str) -> "pd.DataFrame":
    """Income, spending and net per month for one forecast view, with the running total of net."""
    d = lines.assign(In=lines["Budget"].clip(lower=0), Out=lines["Budget"].clip(upper=0))
    m = d.groupby("Month", as_index=False).agg(Income=("In", "sum"), Spending=("Out", "sum"), Net=("Budget", "sum"))
    m = m.sort_values("Month").round(2)
    m["Cumulative"] = m["Net"].cumsum().round(2)
    m.insert(0, "View", view)
    return m


def _grid(lines: "pd.DataFrame", value: str, year: int) -> "pd.DataFrame":
    """Category x month grid for one year, Quicken annual-view style. Expenses shown positive."""
    d = lines[lines["Month"].str.startswith(str(year))].copy()
    def row_key(r):
        if r["Category"] == "Income":
            return r["Account"] if r["Account"] in dict(QUICKEN_ROWS) else "Income"
        return r["Category"]
    d["Row"] = d.apply(row_key, axis=1) if len(d) else []
    d["Mon"] = d["Month"].str[5:7].astype(int) if len(d) else []
    d["Value"] = d[value]
    labels, out = dict(QUICKEN_ROWS), []
    order = [k for k, _ in QUICKEN_ROWS] + sorted(set(d["Row"]) - set(labels)) if len(d) else []
    for k in order:
        sub = d[d["Row"] == k]
        if sub.empty:
            continue
        inc = k.startswith("Income")
        row = {"Section": "Personal Income" if inc else "Personal Expenses", "Line": labels.get(k, k)}
        for i, m in enumerate(MONTHS, 1):
            v = float(sub.loc[sub["Mon"] == i, "Value"].sum())
            row[m] = round(v if inc else -v, 2)
        row["Total"] = round(sum(row[m] for m in MONTHS), 2)
        out.append(row)
    g = pd.DataFrame(out)
    if not g.empty:
        inc, exp = g[g["Section"] == "Personal Income"], g[g["Section"] == "Personal Expenses"]
        for name, part, sign in (("Total income", inc, 1), ("Total expenses", exp, 1)):
            g.loc[len(g)] = {"Section": "Totals", "Line": name, **{m: round(part[m].sum(), 2) for m in MONTHS + ["Total"]}}
        g.loc[len(g)] = {"Section": "Totals", "Line": "Net (savings)",
                         **{m: round(inc[m].sum() - exp[m].sum(), 2) for m in MONTHS + ["Total"]}}
    return g


def main() -> None:
    entries, errors, options = loader.load_file(str(LEDGER))
    if errors:
        for e in errors:
            print(e.message, file=sys.stderr)
        raise SystemExit(f"{len(errors)} ledger errors; fix them before exporting")

    postings, checks = [], []
    for i, e in enumerate(entries):
        if isinstance(e, data.Transaction):
            for p in e.postings:
                parts = p.account.split(":")
                postings.append({
                    "Date": pd.Timestamp(e.date, tz="UTC"),  # tz-aware -> Instant in Deephaven
                    "Month": e.date.strftime("%Y-%m"),
                    "TxnId": i,
                    "Flag": e.flag,
                    "Payee": e.payee or "",
                    "Narration": e.narration or "",
                    "Account": p.account,
                    "Root": parts[0],
                    "Group": parts[1] if len(parts) > 1 else "",
                    "Category": ":".join(parts[1:]),
                    "Amount": float(p.units.number),
                    "Tags": ",".join(sorted(e.tags or ())),
                    "Tag": (p.meta or {}).get("tag", ""),
                    "Waterfall": ((p.meta or {}).get("tag", "") or "-")[:1],
                    "TagSource": "category default" if (p.meta or {}).get("tag_source") else
                                 ("rule" if (p.meta or {}).get("rule") or (p.meta or {}).get("override") else
                                  ("quicken" if (p.meta or {}).get("tag") else "")),
                    "Review": e.meta.get("review", ""),
                    "Source": e.meta.get("fix", "quicken"),
                    "Memo": (p.meta or {}).get("memo", ""),
                })
        elif isinstance(e, data.Balance):
            # The loader marks failed assertions with diff_amount; None means it held.
            diff = e.diff_amount.number if e.diff_amount else Decimal(0)
            checks.append({
                "Date": pd.Timestamp(e.date, tz="UTC"),
                "Account": e.account,
                "Statement": float(e.amount.number),
                "Ledger": float(e.amount.number + diff),
                "Diff": float(diff),
            })

    OUT.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(postings).to_parquet(OUT / "postings.parquet", index=False)
    pd.DataFrame(checks).to_parquet(OUT / "statement_checks.parquet", index=False)
    rec = pd.DataFrame(recurring.check(entries)["rows"]).rename(columns=str.title)
    rec["Expected"] = rec["Expected"].astype(float)
    rec["Actual"] = pd.to_numeric(rec["Actual"], errors="coerce")
    rec = rec.astype({c: "string" for c in rec.columns if c not in ("Expected", "Actual")})
    rec.to_parquet(OUT / "recurring.parquet", index=False)
    from datetime import date as _d
    fb, _, grid = forecast.summary(_d(2026, 5, 1), _d(2027, 12, 31))
    pd.DataFrame(grid).to_parquet(OUT / "budget_vs_actual.parquet", index=False)
    pd.DataFrame(fb).to_parquet(OUT / "forecast_lines.parquet", index=False)
    _, act, _ = forecast.summary(_d(2026, 5, 1), _d(2027, 12, 31))
    smoothed = {k: pd.DataFrame(forecast.build(_d(2026, 5, 1), _d(2027, 12, 31), smooth=k)) for k in ("bills", "all")}
    for year in (2026, 2027):
        _grid(pd.DataFrame(fb), "Budget", year).to_parquet(OUT / f"budget_grid_{year}.parquet", index=False)
        _grid(smoothed["bills"], "Budget", year).to_parquet(OUT / f"budget_grid_{year}_smoothed.parquet", index=False)
        _grid(smoothed["all"], "Budget", year).to_parquet(OUT / f"budget_grid_{year}_runrate.parquet", index=False)
    _grid(pd.DataFrame(act).rename(columns={"Actual": "Budget"}), "Budget", 2026).to_parquet(
        OUT / "actual_grid_2026.parquet", index=False)
    views = [(pd.DataFrame(act).rename(columns={"Actual": "Budget"}), "Actual"), (pd.DataFrame(fb), "Budget"),
             (smoothed["bills"], "Smoothed bills"), (smoothed["all"], "Run-rate")]
    pd.concat([_monthly(df, view) for df, view in views]).to_parquet(OUT / "forecast_monthly.parquet", index=False)
    # Budget per month x category x tag for each plan view (flows: income +, spending -), for the web app.
    pd.concat([
        df.groupby(["Month", "Category", "Tag"], as_index=False)["Budget"].sum().assign(View=view)
        for df, view in views[1:]
    ])[["View", "Month", "Category", "Tag", "Budget"]].round(2).to_parquet(OUT / "budget_by_view.parquet", index=False)
    print(f"{len(postings)} postings, {len(checks)} statement checks, {len(rec)} bill checks -> {OUT}")


if __name__ == "__main__":
    main()
