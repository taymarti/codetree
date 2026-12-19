"""
Tables for the React app (web/). Each is a plain, client-friendly projection of
the Parquet files from tools/export_tables.py, published under a web_* name.

The app reads them whole (they are small) and does period filtering and grouping
in the browser, so every toggle is instant. After a new export, the app's
Refresh button runs reload_web() through a console session.
"""
import os

from deephaven import parquet

# Set by deephaven/run_server.py (a file:/// URI to deephaven/data); "/data" is the old Docker mount.
DATA = os.environ.get("BOOKS_DATA", "/data")


def reload_web():
    """Re-read the Parquet projection into the web_* globals (in memory: .select() makes sizes known to clients)."""
    g = globals()
    g["web_postings"] = parquet.read(f"{DATA}/postings.parquet").view([
        "Date", "Month", "TxnId", "Flag", "Payee", "Narration", "Account", "Root", "Group", "Category",
        "Amount", "Tag", "Review", "Memo",
    ]).select()
    g["web_budget"] = parquet.read(f"{DATA}/budget_by_view.parquet").select()
    g["web_forecast"] = parquet.read(f"{DATA}/forecast_monthly.parquet").select()
    g["web_recurring"] = parquet.read(f"{DATA}/recurring.parquet").select()
    g["web_checks"] = parquet.read(f"{DATA}/statement_checks.parquet").select()


reload_web()
