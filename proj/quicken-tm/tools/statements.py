"""Read closing balances from bank/card statement PDFs.

Supports the three layouts in the archive: Chase checking, Chase credit card and
Capital One. Each statement yields (last4, closing date, balance as printed);
the caller maps last4 to a ledger account and fixes the sign.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

import pdfplumber

MONEY = r"(-?)\s*\$\s*([\d,]+\.\d\d)"


@dataclass
class Statement:
    file: str
    last4: str
    kind: str  # "checking" | "card"
    opening: date
    closing: date
    balance: Decimal  # as printed: checking = cash, card = amount owed (negative = credit)


def _money(sign: str, digits: str) -> Decimal:
    v = Decimal(digits.replace(",", ""))
    return -v if sign else v


def read(path: Path) -> Statement:
    with pdfplumber.open(path) as pdf:
        text = "\n".join((p.extract_text() or "") for p in pdf.pages[:2])

    if m := re.search(r"Opening/Closing Date (\d\d/\d\d/\d\d) - (\d\d/\d\d/\d\d)", text):
        opening, closing = (datetime.strptime(s, "%m/%d/%y").date() for s in m.groups())
        bal = re.search(r"New Balance " + MONEY, text)
        last4 = re.search(r"-statements-(\d{4})-", path.name).group(1)
        return Statement(path.name, last4, "card", opening, closing, _money(*bal.groups()))

    if m := re.search(r"(\w+ \d\d?, \d{4})\s*through\s*(\w+ \d\d?, \d{4})", text):
        opening, closing = (datetime.strptime(s, "%B %d, %Y").date() for s in m.groups())
        bal = re.search(r"Ending Balance " + MONEY, text)
        last4 = re.search(r"-statements-(\d{4})-", path.name).group(1)
        return Statement(path.name, last4, "checking", opening, closing, _money(*bal.groups()))

    if m := re.search(r"(\w{3} \d\d, \d{4}) - (\w{3} \d\d, \d{4}) \| \d+ days in Billing Cycle", text):
        opening, closing = (datetime.strptime(s, "%b %d, %Y").date() for s in m.groups())
        bal = re.search(r"New Balance = " + MONEY, text)
        last4 = re.search(r"ending in (\d{4})", text).group(1)
        return Statement(path.name, last4, "card", opening, closing, _money(*bal.groups()))

    raise ValueError(f"{path.name}: unrecognized statement layout")


def read_all(folder: Path) -> list[Statement]:
    return sorted((read(p) for p in folder.glob("*.pdf")), key=lambda s: (s.last4, s.closing))


if __name__ == "__main__":
    import sys

    for s in read_all(Path(sys.argv[1])):
        print(f"{s.last4} {s.kind:8} {s.opening} -> {s.closing} {s.balance:>10}  {s.file}")
