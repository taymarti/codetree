"""Beancount plugin: the books' own categorization layer on top of the Quicken feed.

Quicken is only the bank-download feed. Every categorization decision lives in
ledger/overrides/*.csv and is applied here at load time, so re-generating the
Quicken files (import_quicken.py / nightly sync_quicken.py) never loses a decision.
Fava, bean-check, export_tables.py and finance_summary.py all see the result.

Two axes per expense/income posting:
  * category  = the posting's account (what the money was for)
  * tag       = posting metadata `tag:` (how the cost behaves; the cash-flow waterfall
                A-Income ... M-Overage, optionally with a secondary suffix such as
                "-Networking", "-Entertaining", "-Vacation").
The transaction's #tags are set to the union of its postings' tags, so Fava filters work.

Order of application, per transaction:
  1. payroll.csv      employer payroll deposits -> gross-pay model (gross, taxes, 401k).
  2. transactions.csv one-off decisions for a specific transaction (date + payee + amount).
  3. rules.csv        payee rules, first match wins (optionally limited by amount / current account).
  4. existing tag     a Quicken tag on the transaction, when it has exactly one waterfall tag.
  5. category_tags.csv default tag for the posting's category (longest prefix wins).
Rows with flag "!" mark the transaction for review (Fava shows it with "!"; the dashboard
review queue lists it) and put the reason in `review:` metadata.

Enable in main.beancount:
    option "insert_pythonpath" "True"
    plugin "books_overrides"
"""
from __future__ import annotations

import csv
import re
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from pathlib import Path

from beancount.core import data
from beancount.core.amount import Amount

__plugins__ = ["apply_overrides"]

HERE = Path(__file__).resolve().parent / "overrides"
TOUCHABLE = ("Expenses", "Income")
CLEARING = "Assets:Clearing:Card-Payments"  # one-off decisions may also re-point this leg (e.g. payment came from a brokerage account)
OPEN_DATE = date(2026, 1, 1)
WATERFALL = re.compile(r"^[A-M]-")


@dataclass
class Rule:
    payee: re.Pattern
    account_from: re.Pattern
    min_amount: Decimal | None
    max_amount: Decimal | None
    set_account: str
    set_tag: str
    flag: str
    narration: str
    note: str
    date_from: date | None = None
    date_to: date | None = None
    hits: int = 0


@dataclass
class OneOff:
    day: date
    payee: re.Pattern
    amount: Decimal
    set_account: str
    set_tag: str
    flag: str
    narration: str
    note: str
    hits: int = 0


@dataclass
class Config:
    rules: list[Rule] = field(default_factory=list)
    oneoffs: list[OneOff] = field(default_factory=list)
    cat_tags: list[tuple[str, str]] = field(default_factory=list)
    payroll_payee: re.Pattern | None = None
    payroll_lines: list[tuple[str, Decimal, str]] = field(default_factory=list)
    payroll_min_net: Decimal = Decimal("6000")
    payroll_gross: tuple[str, str] = ("Income:W2-Gross-Salary", "A-Income")
    payroll_gross_amount: Decimal | None = None        # fixed gross; None = net + deductions
    payroll_residual: tuple[str, str] | None = None     # where net-vs-template drift goes


def _rows(name: str):
    p = HERE / name
    if not p.exists():
        return []
    with p.open(encoding="utf-8-sig", newline="") as f:
        return [{k.strip(): (v or "").strip() for k, v in r.items() if k}
                for r in csv.DictReader(f) if any((v or "").strip() for v in r.values())
                and not (next(iter(r.values())) or "").lstrip().startswith("#")]


def _dec(s: str) -> Decimal | None:
    return Decimal(s.replace(",", "").replace("$", "")) if s else None


def _day(s: str) -> date | None:
    return date.fromisoformat(s) if s else None


def load_config() -> Config:
    c = Config()
    for r in _rows("rules.csv"):
        c.rules.append(Rule(
            payee=re.compile(r["payee_regex"] or ".*", re.I),
            account_from=re.compile(r.get("account_from") or r"^Expenses:Uncategorized$"),
            min_amount=_dec(r.get("min_amount", "")), max_amount=_dec(r.get("max_amount", "")),
            set_account=r.get("set_account", ""), set_tag=r.get("set_tag", ""),
            flag=r.get("flag", ""), narration=r.get("narration", ""), note=r.get("note", ""),
            date_from=_day(r.get("date_from", "")), date_to=_day(r.get("date_to", ""))))
    for r in _rows("transactions.csv"):
        c.oneoffs.append(OneOff(
            day=date.fromisoformat(r["date"]), payee=re.compile(r["payee_regex"], re.I),
            amount=_dec(r["amount"]), set_account=r.get("set_account", ""), set_tag=r.get("set_tag", ""),
            flag=r.get("flag", ""), narration=r.get("narration", ""), note=r.get("note", "")))
    for r in _rows("category_tags.csv"):
        c.cat_tags.append((r["account_prefix"], r["tag"]))
    c.cat_tags.sort(key=lambda x: -len(x[0]))
    for r in _rows("payroll.csv"):
        kind = r["line"]
        if kind == "match":
            c.payroll_payee = re.compile(r["account"], re.I)
            c.payroll_min_net = _dec(r["amount"]) or c.payroll_min_net
        elif kind == "gross":
            c.payroll_gross = (r["account"], r["tag"])
            c.payroll_gross_amount = _dec(r.get("amount", ""))
        elif kind == "residual":
            c.payroll_residual = (r["account"], r["tag"])
        else:
            c.payroll_lines.append((r["account"], _dec(r["amount"]), r["tag"]))
    return c


def _text(t: data.Transaction) -> str:
    return f"{t.payee or ''} {t.narration or ''}".strip()


def _ptag(p: data.Posting) -> str:
    return (p.meta or {}).get("tag", "")


def _with(p: data.Posting, account: str | None = None, tag: str | None = None, **meta) -> data.Posting:
    m = dict(p.meta or {})
    if tag:
        m["tag"] = tag
    m.update({k: v for k, v in meta.items() if v})
    return p._replace(account=account or p.account, meta=m)


def _payroll(t: data.Transaction, c: Config, review: list[str]) -> data.Transaction | None:
    if not (c.payroll_payee and c.payroll_lines and c.payroll_payee.search(_text(t))):
        return None
    cash = [p for p in t.postings if p.account.startswith("Assets")]
    if len(cash) != 1:
        return None
    net = cash[0].units.number
    if net < c.payroll_min_net:
        review.append(f"payroll deposit {net} is below the template net; left as net pay")
        return None
    cur = cash[0].units.currency
    lines = [(a, amt, g) for a, amt, g in c.payroll_lines if amt]  # zero lines (e.g. 401(k) paused) are skipped
    deductions = sum(a for _, a, _ in lines)
    gross_acct, gross_tag = c.payroll_gross
    gross = c.payroll_gross_amount if c.payroll_gross_amount is not None else net + deductions
    residual = gross - deductions - net  # other withholdings not in the template (e.g. state disability/PFL, benefits)
    meta = lambda: {"filename": t.meta.get("filename", "<overrides>"), "lineno": t.meta.get("lineno", 0)}
    posts = [cash[0],
             data.Posting(gross_acct, Amount(-gross, cur), None, None, None,
                          {**meta(), "tag": gross_tag, "rule": "payroll template", "memo": "W-2 gross pay (template)"})]
    for acct, amt, tag in lines:
        posts.append(data.Posting(acct, Amount(amt, cur), None, None, None, {**meta(), "tag": tag, "rule": "payroll template"}))
    if residual:
        if not c.payroll_residual or abs(residual) > Decimal("100"):
            review.append(f"payroll differs from template by {residual}")
        acct, tag = c.payroll_residual or ("Expenses:Uncategorized", "")
        posts.append(data.Posting(acct, Amount(residual, cur), None, None, None,
                                  {**meta(), "tag": tag, "rule": "payroll template",
                                   "memo": "net deposit vs template (other withholdings)"}))
    return t._replace(postings=posts, narration=t.narration or "Payroll (gross model)")


def _amount_ok(r, amt: Decimal) -> bool:
    a = abs(amt)
    return (r.min_amount is None or a >= r.min_amount) and (r.max_amount is None or a <= r.max_amount)


def _watch_inputs(options_map) -> None:
    """Register the CSVs (and this module) as ledger inputs, so Beancount's load cache and
    Fava's file watcher both notice when a decision changes."""
    try:
        from beancount.loader import compute_input_hash
    except ImportError:
        return
    inc = list(options_map.get("include") or [])
    for f in sorted(HERE.glob("*.csv")) + [Path(__file__).resolve()]:
        if str(f) not in inc:
            inc.append(str(f))
    options_map["include"] = inc
    options_map["input_hash"] = compute_input_hash(inc)


def apply_overrides(entries, options_map, config_str=None):
    _watch_inputs(options_map)
    c = load_config()
    errors, out, used = [], [], set()
    for e in entries:
        if not isinstance(e, data.Transaction):
            out.append(e)
            continue
        t, review, narr = e, [], None
        t = _payroll(t, c, review) or t

        # one-off decisions: match the whole transaction
        txt = _text(t)
        one = next((o for o in c.oneoffs if o.day == t.date and o.payee.search(txt)
                    and any((p.account.startswith(TOUCHABLE) or p.account == CLEARING) and abs(p.units.number) == abs(o.amount)
                            for p in t.postings)), None)
        quicken_tags = [g for g in t.tags if WATERFALL.match(g)]
        posts = []
        for p in t.postings:
            if one and p.account == CLEARING and abs(p.units.number) == abs(one.amount):
                one.hits += 1
                posts.append(_with(p, one.set_account or None, None, override=one.note))
                narr = one.narration or narr
                continue
            if not p.account.startswith(TOUCHABLE):
                posts.append(p)
                continue
            amt = p.units.number
            if one and abs(amt) == abs(one.amount) and not _ptag(p):
                one.hits += 1
                p = _with(p, one.set_account or None, one.set_tag or None, override=one.note)
                if one.flag == "!":
                    review.append(one.note or "one-off override")
                narr = one.narration or narr
            elif not _ptag(p):
                for r in c.rules:
                    if (r.account_from.search(p.account) and r.payee.search(txt) and _amount_ok(r, amt)
                            and (r.date_from is None or t.date >= r.date_from)
                            and (r.date_to is None or t.date <= r.date_to)):
                        r.hits += 1
                        p = _with(p, r.set_account or None, r.set_tag or None, rule=r.note or r.payee.pattern)
                        if r.flag == "!":
                            review.append(r.note or f"rule {r.payee.pattern}")
                        narr = r.narration or narr
                        break
            if not _ptag(p) and len(quicken_tags) == 1:
                p = _with(p, tag=quicken_tags[0])
            if not _ptag(p):
                tag = next((g for pre, g in c.cat_tags if p.account.startswith(pre)), "")
                if tag:
                    p = _with(p, tag=tag, tag_source="category default")
            if p.account == "Expenses:Uncategorized":
                review.append("uncategorized")
            used.add(p.account)
            posts.append(p)

        tags = (set(t.tags) - set(quicken_tags)) | {_ptag(p) for p in posts if _ptag(p)}
        meta = dict(t.meta)
        if review:
            meta["review"] = "; ".join(dict.fromkeys(review))
        t = t._replace(postings=posts, tags=frozenset(tags), meta=meta,
                       flag="!" if review else t.flag,
                       narration=narr if (narr and not t.narration) else t.narration)
        used.update(p.account for p in t.postings)
        out.append(t)

    opened = {e.account for e in out if isinstance(e, data.Open)}
    opens = [data.Open({"filename": "<books_overrides>", "lineno": 0}, OPEN_DATE, a,
                       None if a.startswith(("Expenses", "Income", "Equity")) else ["USD"], None)
             for a in sorted(used - opened)]
    return opens + out, errors
