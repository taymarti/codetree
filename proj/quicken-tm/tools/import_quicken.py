"""One-time migration: Quicken QIF + reconciliation fixes + statement PDFs -> Beancount.

    python tools/import_quicken.py [SOURCE_DIR]

Writes ledger/quicken/{accounts,transactions,fixes,statements}.beancount. Those
files are generated; re-running overwrites them. New activity goes in
ledger/YYYY.beancount, which this script never touches.
"""
from __future__ import annotations

import csv
import re
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import localconf  # noqa: E402
import qif as qiflib  # noqa: E402
import statements as stmtlib  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "ledger" / "quicken"
OPEN_DATE = date(2026, 1, 1)
CURRENCY = "USD"

# Quicken account name -> (ledger account, statement last4s), from config.local.json
ACCOUNTS = localconf.accounts()
UNCATEGORIZED = "Expenses:Uncategorized"
OPENING = "Equity:Opening-Balances"
# Card payments that bounced: the payment and its return both post to the card,
# with this account as the other side, so the pair nets to zero here.
IN_TRANSIT = "Assets:Clearing:Card-Payments"
TRANSFER_DAYS = 5
# Checking -> card payment lines, e.g. "Payment To <Bank> Card Ending IN 1234" (group 1 = last 4)
CARD_PAYMENT = localconf.get("card_payment", {"regex": r"Payment To \w+ Card Ending IN (\d{4})", "payee": "Card payment"})
# Applied to legs Quicken left uncategorized: (payee regex, account). First match wins.
RULES = [
    (r"payment thank you|automatic payment|returned (ach card )?payment", IN_TRANSIT),
    (r"payroll", "Income:Salary"),
]
# Quicken entries dated on a statement's closing day that the bank posted on the
# next statement: (Quicken account, Quicken date, amount) -> posting date.
POSTED_LATE = localconf.posted_late()  # from config.local.json


# ---------------------------------------------------------------- naming

def component(s: str) -> str:
    s = re.sub(r"^\d+\s*-\s*", "", s.strip())  # "005 - Food" -> "Food"
    s = s.replace("&", "And").replace("401(k)", "401k")
    s = re.sub(r"[^A-Za-z0-9]+", "-", s).strip("-")
    return (s[:1].upper() + s[1:]) or "Unnamed"


def category_account(name: str, cats: dict[str, qiflib.Category]) -> str:
    if not name:
        return UNCATEGORIZED
    top = name.split(":")[0]
    cat = cats.get(name) or cats.get(top)
    root = "Income" if cat and cat.income else "Expenses"
    parts = name.split(":")
    if parts[0].endswith("(Business)"):
        parts = ["Business", parts[0].removesuffix("(Business)")] + parts[1:]
    return ":".join([root] + [component(p) for p in parts])


def rule_account(payee: str | None) -> str | None:
    return next((acct for pat, acct in RULES if re.search(pat, payee or "", re.I)), None)


def tag(s: str | None) -> str | None:
    return component(s) if s else None


def q(s: str | None) -> str:
    return '"' + (s or "").replace("\\", "\\\\").replace('"', '\\"') + '"'


# ---------------------------------------------------------------- model

@dataclass
class Posting:
    account: str
    amount: Decimal | None  # None = let Beancount infer
    meta: dict[str, str] = field(default_factory=dict)


@dataclass
class Entry:
    date: date
    flag: str
    payee: str | None
    narration: str | None
    postings: list[Posting]
    tags: set[str] = field(default_factory=set)
    meta: dict[str, str] = field(default_factory=dict)

    def render(self) -> str:
        head = f"{self.date} {self.flag} {q(self.payee)} {q(self.narration)}"
        if self.tags:
            head += " " + " ".join("#" + t for t in sorted(self.tags))
        lines = [head]
        lines += [f"  {k}: {q(v)}" for k, v in self.meta.items()]
        for p in self.postings:
            amt = f"  {p.amount:>10} {CURRENCY}" if p.amount is not None else ""
            lines.append(f"  {p.account:<52}{amt}".rstrip())
            lines += [f"    {k}: {q(v)}" for k, v in p.meta.items()]
        return "\n".join(lines)


# ---------------------------------------------------------------- QIF -> entries

def convert_qif(data: qiflib.Qif, deletes: list[dict]) -> tuple[list[Entry], list[str]]:
    log: list[str] = []
    txns = [t for t in data.txns if t.amount != 0 or any(s.amount for s in t.splits)]

    # Fixes CSV: drop Quicken-only entries that aren't on any statement.
    for d in deletes:
        hits = [t for t in txns if t.account == d["Account"] and t.date == d["date"] and t.amount == d["amount"]]
        if not hits:
            raise SystemExit(f"DELETE not found in QIF: {d}")
        named = [t for t in hits if (t.payee or "").lower() == d["Description"].lower()]
        victim = (named or hits)[0]
        txns.remove(victim)
        log.append(f"deleted {victim.account} {victim.date} {victim.amount} {victim.payee!r} (QIF line {victim.line})")

    # A transfer is exported from both accounts, sometimes with each side on its
    # own posting date. Emit it once: the first side seen wins, and a mirror on
    # the other account within TRANSFER_DAYS is skipped.
    covered: list[tuple[date, str, str, Decimal]] = []
    entries = []
    for t in sorted(txns, key=lambda t: (t.date, t.line)):
        own = ACCOUNTS[t.account][0]
        flag = "*" if t.cleared in ("X", "*", "c") else "!"
        legs = []
        is_mirror = False
        for s in t.splits:
            if s.category.startswith("["):
                other = s.category.strip("[]")
                if other == t.account:  # self-transfer: Quicken's way of adding a balance with no category
                    legs.append(Posting(UNCATEGORIZED, -s.amount, {"note": "review: no category in Quicken"}))
                    flag = "!"
                    continue
                mirror = next((c for c in covered if c[1:] == (t.account, other, s.amount)
                               and abs((t.date - c[0]).days) <= TRANSFER_DAYS), None)
                if mirror and len(t.splits) == 1:
                    covered.remove(mirror)
                    is_mirror = True
                    if mirror[0] != t.date:
                        log.append(f"transfer {other} {mirror[0]} = {t.account} {t.date} {s.amount} (dates differ)")
                    break
                covered.append((t.date, other, t.account, -s.amount))
                legs.append(Posting(ACCOUNTS[other][0], -s.amount))
            else:
                meta = {"memo": s.memo} if s.memo and len(t.splits) > 1 else {}
                acct = category_account(s.category, data.categories)
                if acct == UNCATEGORIZED and len(t.splits) == 1:
                    acct = rule_account(t.payee) or acct
                legs.append(Posting(acct, -s.amount, meta))
        if is_mirror:
            continue
        e = Entry(t.date, flag, t.payee, t.memo, [Posting(own, t.amount)] + legs)
        e.tags = {x for x in (tag(s.tag) for s in t.splits) if x}
        if posted := POSTED_LATE.get((t.account, t.date, t.amount)):
            e.meta["txn-date"] = str(t.date)
            e.date = posted
        if t.number:
            e.meta["check"] = t.number
        e.meta["qif-line"] = str(t.line)
        entries.append(e)
    return entries, log


# ---------------------------------------------------------------- fixes CSV

def load_fixes(path: Path) -> list[dict]:
    rows = []
    with path.open(newline="", encoding="utf-8-sig") as f:
        for r in csv.DictReader(f):
            r["date"] = date.fromisoformat(r["Date"])
            r["amount"] = Decimal(r["Amount"])
            rows.append(r)
    return rows


def payee_guesser(entries: list[Entry]):
    """Map raw statement descriptions to the category Quicken used most for that payee."""
    by_word: dict[str, Counter] = defaultdict(Counter)
    for e in entries:
        if not e.payee or len(e.postings) != 2:
            continue
        acct = e.postings[1].account
        if acct.startswith(("Expenses", "Income")) and acct != UNCATEGORIZED:
            by_word[_key(e.payee)][acct] += 1
    def guess(desc: str) -> str:
        c = by_word.get(_key(desc))
        return c.most_common(1)[0][0] if c else UNCATEGORIZED
    return guess


def _key(s: str) -> str:
    # First alphabetic word of the payee: "AMORE PIZZA CAFE SPRINGFIELD" -> "amore"
    s = re.sub(r"^(SQ|TST|SP|DD|PY)\s*\*\s*", "", s, flags=re.I)
    words = re.findall(r"[a-z]{3,}", s.lower())
    return words[0] if words else ""


def statement_for(source: str, stmts: list[stmtlib.Statement]) -> stmtlib.Statement | None:
    return next((s for s in stmts if Path(s.file).stem.rstrip("-") == source.rstrip("-")), None)


def fix_entries(adds: list[dict], stmts: list[stmtlib.Statement], guess) -> list[Entry]:
    entries = []
    adds = list(adds)
    opened = {a["Account"]: a["date"] for a in adds if a["Action"] == "ADD OPENING BALANCE"}

    # Checking -> card payments appear on both statements: pair them into one transfer.
    for chk in [a for a in adds if (m := re.search(CARD_PAYMENT["regex"], a["Description"], re.I))]:
        last4 = re.search(CARD_PAYMENT["regex"], chk["Description"], re.I).group(1)
        card_name = next(n for n, (_, l4) in ACCOUNTS.items() if last4 in l4)
        mate = next((a for a in adds if a["Account"] == card_name and a["date"] == chk["date"]
                     and a["amount"] == -chk["amount"]), None)
        if not mate:
            continue
        adds.remove(chk)
        adds.remove(mate)
        entries.append(Entry(chk["date"], "*", CARD_PAYMENT["payee"], "Card payment", [
            Posting(ACCOUNTS[chk["Account"]][0], chk["amount"], {"source": chk["Source"]}),
            Posting(ACCOUNTS[card_name][0], mate["amount"], {"source": mate["Source"]}),
        ], meta={"fix": "statement"}))

    for a in adds:
        acct = ACCOUNTS[a["Account"]][0]
        desc = a["Description"]
        when = a["date"]
        meta = {"fix": "statement", "source": a["Source"]}
        # A charge dated before its statement's period posted late. Book it on the
        # first day of that period so statement balance assertions line up.
        st = statement_for(a["Source"], stmts)
        if st and when < st.opening:
            meta["txn-date"] = str(when)
            when = st.opening
        if a["Action"] == "ADD OPENING BALANCE":
            other, flag, payee, narr = OPENING, "*", None, "Opening balance"
            meta = {"fix": "opening", "source": a["Source"]}
        elif rule_account(desc) == IN_TRANSIT:
            other, flag, payee, narr = IN_TRANSIT, "*", desc, "Card payment / return"
            # A return dated before the books open reverses a payment that is
            # already inside the opening balance.
            if a["amount"] < 0 and a["date"] < opened.get(a["Account"], date.min):
                other, narr = OPENING, "Returned payment (payment is in the opening balance)"
        else:
            other, flag, payee, narr = guess(desc), "!", desc, None
        entries.append(Entry(when, flag, payee, narr, [Posting(acct, a["amount"]), Posting(other, None)], meta=meta))
    return entries


# ---------------------------------------------------------------- statements -> balance assertions

def balance_directives(stmts: list[stmtlib.Statement], start: dict[str, date]) -> list[str]:
    out = []
    for s in stmts:
        name = next((n for n, (_, l4) in ACCOUNTS.items() if s.last4 in l4), None)
        if not name or s.closing < start.get(name, date.max):
            continue
        acct = ACCOUNTS[name][0]
        amount = s.balance if s.kind == "checking" else -s.balance
        out.append(f"; {s.file}: {s.opening} to {s.closing}\n"
                   f"{s.closing + timedelta(days=1)} balance {acct:<40} {amount:>10} {CURRENCY}")
    return out


# ---------------------------------------------------------------- main

def main(src: Path) -> None:
    qif_path = next(src.glob("*.QIF"))
    fixes_path = src / localconf.get("fixes_csv", "Quicken_Fixes.csv")
    data = qiflib.parse(qif_path)
    fixes = load_fixes(fixes_path)
    stmts = stmtlib.read_all(src)

    unknown = set(data.accounts) - set(ACCOUNTS)
    if unknown:
        raise SystemExit(f"Add these Quicken accounts to ACCOUNTS: {sorted(unknown)}")

    deletes = [f for f in fixes if f["Action"] == "DELETE"]
    entries, log = convert_qif(data, deletes)
    guess = payee_guesser(entries)
    fixes_out = fix_entries([f for f in fixes if f["Action"] != "DELETE"], stmts, guess)

    # Assert statement balances from each account's opening-balance statement onward.
    start = {f["Account"]: f["date"] for f in fixes if f["Action"] == "ADD OPENING BALANCE"}

    used = {p.account for e in entries + fixes_out for p in e.postings}
    used |= {a for a, _ in ACCOUNTS.values()}
    header = f"; Generated by tools/import_quicken.py from {qif_path.name} and {fixes_path.name}. Do not edit.\n\n"

    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "accounts.beancount").write_text(
        header + "\n".join(f"{OPEN_DATE} open {a}" + (f" {CURRENCY}" if not a.startswith(("Expenses", "Income", "Equity")) else "")
                           for a in sorted(used)) + "\n", encoding="utf-8")
    (OUT / "transactions.beancount").write_text(
        header + "\n\n".join(e.render() for e in entries) + "\n", encoding="utf-8")
    (OUT / "fixes.beancount").write_text(
        header + "; Corrections from reconciling Quicken against statements.\n"
        + "".join(f"; {l}\n" for l in log) + "\n"
        + "\n\n".join(e.render() for e in sorted(fixes_out, key=lambda e: e.date)) + "\n", encoding="utf-8")
    (OUT / "statements.beancount").write_text(
        header + "; Closing balance from each statement PDF, asserted the morning after the closing date.\n\n"
        + "\n\n".join(balance_directives(stmts, start)) + "\n", encoding="utf-8")

    print(f"{len(entries)} QIF transactions, {len(deletes)} deleted, {len(fixes_out)} fix entries, "
          f"{len(stmts)} statements -> {OUT}")


if __name__ == "__main__":
    main(Path(sys.argv[1]) if len(sys.argv) > 1 else localconf.path("statements_dir"))
