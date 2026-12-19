"""Minimal QIF reader for Quicken for Windows exports.

quiffen parses these files too, but it drops the full category path and the
"/Tag" suffix on split lines, both of which we need, so this keeps every field
as written.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from pathlib import Path

ACCOUNT_SECTIONS = {"Bank", "CCard", "Cash", "Oth A", "Oth L", "Invst"}


@dataclass
class Split:
    category: str  # "Cat:Sub", "[Account]" for a transfer, or "" if blank
    tag: str | None
    amount: Decimal
    memo: str | None = None


@dataclass
class Txn:
    account: str
    date: date
    amount: Decimal
    payee: str | None = None
    memo: str | None = None
    cleared: str | None = None  # "X" reconciled, "*" cleared, None
    number: str | None = None
    splits: list[Split] = field(default_factory=list)
    line: int = 0


@dataclass
class Category:
    name: str
    income: bool
    description: str | None = None


@dataclass
class Qif:
    accounts: dict[str, str] = field(default_factory=dict)  # name -> QIF type
    categories: dict[str, Category] = field(default_factory=dict)
    tags: list[str] = field(default_factory=list)
    txns: list[Txn] = field(default_factory=list)


def parse_amount(s: str) -> Decimal:
    return Decimal(s.replace(",", "").strip() or "0")


def parse_date(s: str) -> date:
    # Quicken writes M/D'YY, with a space for single digits: "5/ 1'26".
    m = re.fullmatch(r"\s*(\d+)/\s*(\d+)['/]\s*(\d+)\s*", s)
    if not m:
        raise ValueError(f"unrecognized QIF date {s!r}")
    mo, d, y = map(int, m.groups())
    y += 2000 if y < 100 else 0
    return date(y, mo, d)


def split_category(s: str) -> tuple[str, str | None]:
    cat, _, tag = s.partition("/")
    return cat.strip(), (tag.strip() or None)


def _records(lines: list[str]):
    """Yield (section, record_lines, first_line_no) for each ^-terminated record."""
    section, rec, start = None, [], 0
    for i, raw in enumerate(lines, 1):
        line = raw.rstrip("\r\n")
        if line.startswith("!"):
            head = line.strip()
            if head.startswith("!Type:"):
                section = head[6:].strip()
            elif head == "!Account":
                section = "Account"
            # !Option / !Clear lines only toggle Quicken behavior.
            rec = []
            continue
        if line == "^":
            if rec:
                yield section, rec, start
            rec = []
            continue
        if line:
            if not rec:
                start = i
            rec.append(line)


def parse(path: str | Path, encoding: str = "cp1252") -> Qif:
    qif = Qif()
    current_account = None
    lines = Path(path).read_text(encoding=encoding).splitlines()
    for section, rec, lineno in _records(lines):
        if section == "Account":
            fields = {l[0]: l[1:] for l in rec}
            current_account = fields["N"]
            qif.accounts[current_account] = fields.get("T", "")
        elif section == "Cat":
            fields = {l[0]: l[1:] for l in rec}
            qif.categories[fields["N"]] = Category(fields["N"], "I" in fields, fields.get("D"))
        elif section == "Tag":
            qif.tags.append(rec[0][1:])
        elif section in ACCOUNT_SECTIONS:
            qif.txns.append(_txn(current_account, rec, lineno))
    return qif


def _txn(account: str, rec: list[str], lineno: int) -> Txn:
    t = Txn(account=account, date=date.min, amount=Decimal(0), line=lineno)
    category = None
    for line in rec:
        code, val = line[0], line[1:]
        if code == "D":
            t.date = parse_date(val)
        elif code == "T":
            t.amount = parse_amount(val)
        elif code == "P":
            t.payee = val.strip() or None
        elif code == "M":
            t.memo = val.strip() or None
        elif code == "C":
            t.cleared = val.strip() or None
        elif code == "N":
            t.number = val.strip() or None
        elif code == "L":
            category = val
        elif code == "S":
            cat, tag = split_category(val)
            t.splits.append(Split(cat, tag, Decimal(0)))
        elif code == "E" and t.splits:
            t.splits[-1].memo = val.strip() or None
        elif code == "$" and t.splits:
            t.splits[-1].amount = parse_amount(val)
    if not t.splits:
        cat, tag = split_category(category or "")
        t.splits = [Split(cat, tag, t.amount)]
    return t
