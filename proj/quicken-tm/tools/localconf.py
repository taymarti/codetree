"""Personal, machine-specific settings, read from config.local.json at the project root.

Account names and last-4 digits, statement and export folders and similar details are
personal, so they live in config.local.json, which git ignores. To set up a new machine,
copy config.example.json to config.local.json and fill it in.
"""
from __future__ import annotations

import json
from datetime import date
from decimal import Decimal
from functools import lru_cache
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LOCAL = ROOT / "config.local.json"
EXAMPLE = ROOT / "config.example.json"


@lru_cache(maxsize=1)
def conf() -> dict:
    if not LOCAL.exists():
        raise SystemExit(f"Missing {LOCAL}. Copy {EXAMPLE.name} to {LOCAL.name} and fill it in.")
    return json.loads(LOCAL.read_text(encoding="utf-8"))


def get(key: str, default=None):
    return conf().get(key, default)


def path(key: str) -> Path:
    return Path(conf()["paths"][key])


def accounts() -> dict[str, tuple[str, list[str]]]:
    """Quicken account name -> (ledger account, statement last-4s)."""
    return {name: (acct, list(last4s)) for name, (acct, last4s) in conf()["accounts"].items()}


def posted_late() -> dict[tuple[str, date, Decimal], date]:
    """(Quicken account, Quicken date, amount) -> date the bank actually posted it."""
    return {(a, date.fromisoformat(d), Decimal(amt)): date.fromisoformat(posted)
            for a, d, amt, posted in conf().get("posted_late", [])}
