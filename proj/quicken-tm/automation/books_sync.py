"""Nightly books sync (no UI; runs while the desktop is locked).

Picks up the newest Quicken QIF export (made by hand with quicken_export.py),
and if it is new since the last sync: sync_quicken.py -> bean-check ->
export_tables.py in the quicken-tm project (this folder's parent). Always rewrites
the finance summary JSON (paths.summary_out), stamped with whether a new export was
found, so a briefing can say "no new Quicken export" on days without one.

Scheduled by setup_books_sync.ps1 (daily 3:00 AM). Log: logs/books-<date>.log
"""
import datetime as dt
import glob
import json
import logging
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)  # the quicken-tm project root
# Personal paths live in the gitignored config.local.json (copy config.example.json).
with open(os.path.join(REPO, "config.local.json"), encoding="utf-8") as _f:
    _PATHS = json.load(_f)["paths"]
EXPORT_DIR = _PATHS["export_dir"]
PY = os.path.join(REPO, ".venv", "Scripts", "python.exe")
BEAN_CHECK = os.path.join(REPO, ".venv", "Scripts", "bean-check.exe")
SUMMARY = _PATHS["summary_out"]
STATE = os.path.join(HERE, "books_state.json")

os.makedirs(os.path.join(HERE, "logs"), exist_ok=True)
logging.basicConfig(filename=os.path.join(HERE, "logs", f"books-{dt.date.today()}.log"), level=logging.INFO,
                    format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("books")
log.addHandler(logging.StreamHandler(sys.stdout))


def run(cmd):
    r = subprocess.run(cmd, cwd=REPO, capture_output=True, text=True, timeout=600)
    log.info("%s exit %s: %s %s", os.path.basename(cmd[1] if cmd[0] == PY else cmd[0]), r.returncode,
             r.stdout.strip()[-800:], r.stderr.strip()[-800:])
    return r.returncode


def main():
    files = sorted(glob.glob(os.path.join(EXPORT_DIR, "*.[qQ][iI][fF]")), key=os.path.getmtime)
    if not files:
        log.warning("no QIF exports found")
        return
    newest = files[-1]
    mtime = os.path.getmtime(newest)
    try:
        state = json.load(open(STATE, encoding="utf-8"))
    except Exception:  # noqa: BLE001
        state = {}
    is_new = state.get("last_qif") != os.path.basename(newest) or state.get("last_mtime") != mtime
    status = {"ok": True, "steps": {}}
    if is_new:
        log.info("new export: %s", newest)
        for name, cmd in [("sync", [PY, os.path.join(REPO, "tools", "sync_quicken.py"), newest]),
                          ("bean-check", [BEAN_CHECK, os.path.join(REPO, "ledger", "main.beancount")]),
                          ("export_tables", [PY, os.path.join(REPO, "tools", "export_tables.py")])]:
            rc = run(cmd)
            status["steps"][name] = rc
            if rc != 0:
                status["ok"] = False
                if name == "sync":
                    break
        if status["ok"]:
            state = {"last_qif": os.path.basename(newest), "last_mtime": mtime,
                     "synced_at": dt.datetime.now().isoformat(timespec="minutes")}
            json.dump(state, open(STATE, "w", encoding="utf-8"), indent=1)
    else:
        log.info("no new export since %s (%s)", state.get("synced_at"), os.path.basename(newest))
    status["summary_rc"] = run([PY, os.path.join(REPO, "tools", "finance_summary.py"), SUMMARY])
    try:
        d = json.load(open(SUMMARY, encoding="utf-8"))
        d["quicken_export"] = {
            "file": os.path.basename(newest),
            "exported_at": dt.datetime.fromtimestamp(mtime).isoformat(timespec="minutes"),
            "age_hours": round((dt.datetime.now().timestamp() - mtime) / 3600, 1),
            "new_since_last_sync": is_new,
            "books_synced_at": state.get("synced_at"),
            "sync_ok": status["ok"], "steps": status["steps"],
        }
        json.dump(d, open(SUMMARY, "w", encoding="utf-8"), indent=1)
    except Exception as e:  # noqa: BLE001
        log.warning("could not stamp summary: %s", e)


if __name__ == "__main__":
    main()
