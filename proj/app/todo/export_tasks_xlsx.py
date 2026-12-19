#!/usr/bin/env python
"""Export every uncompleted To-Do task to a detailed .xlsx workbook.

Runs the same full (non-delta) Graph query the board uses -- every list is paged
to the end and only tasks that aren't completed are kept -- then writes three
sheets:

  Tasks     one row per open task, with dates as real Excel dates
  Subtasks  one row per checklist item, so steps can be filtered on their own
  By List   per-list counts, plus a Summary block of overall totals

Usage:
    .venv/bin/python export_tasks_xlsx.py [-o OUT.xlsx] [--cached] [--group-config]
"""
import argparse
import csv
import json
import os
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime

import pytz
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE_DIR)

from todo import state  # noqa: E402
from todo.auth import get_cached_token  # noqa: E402

LOCAL_TZ = pytz.timezone("US/Eastern")  # what sync_to_calendar treats as local

HEADER_FILL = PatternFill("solid", fgColor="1F3864")
HEADER_FONT = Font(color="FFFFFF", bold=True)
DATE_FMT = "yyyy-mm-dd"
DATETIME_FMT = "yyyy-mm-dd hh:mm"


_FRACTION = re.compile(r"\.\d+")


def _parse_utc(iso: str):
    """Parse a Graph UTC timestamp into a tz-aware datetime, or None.

    Graph sends 7-digit fractional seconds ("...27.4448502Z"), which
    datetime.fromisoformat rejects before Python 3.11 -- so drop sub-second
    precision (which no column here shows anyway) before parsing.
    """
    if not iso:
        return None
    text = _FRACTION.sub("", iso.strip()).replace("Z", "+00:00").replace("z", "+00:00")
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    return dt if dt.tzinfo else pytz.UTC.localize(dt)


def _as_local(iso: str):
    """A genuine UTC instant (created/modified) shown in local time."""
    dt = _parse_utc(iso)
    return dt.astimezone(LOCAL_TZ).replace(tzinfo=None) if dt else None


def _as_wall_clock(iso: str):
    """A To-Do due/reminder value, kept at face value.

    To-Do hands these back as UTC-labelled wall-clock times; converting them
    would shift a midnight due date onto the previous day, so take them as-is --
    the same thing the board's own _fmt_dt does.
    """
    dt = _parse_utc(iso)
    return dt.replace(tzinfo=None) if dt else None


def _due_date(iso: str):
    """Due dates are day-granular in To-Do -- return a date, not a datetime."""
    dt = _as_wall_clock(iso)
    return dt.date() if dt else None


def _plain_notes(task: dict) -> str:
    body = task.get("body") or {}
    text = (body.get("content") or "").strip()
    if (body.get("contentType") or "").lower() == "html":
        text = re.sub(r"<br\s*/?>", "\n", text)
        text = re.sub(r"<[^>]+>", "", text)
    return text.replace("\r\n", "\n").strip()


def _recurrence(task: dict) -> str:
    """Flatten a recurrence pattern into something readable, or ''."""
    rec = task.get("recurrence") or {}
    pat = rec.get("pattern") or {}
    if not pat:
        return ""
    kind = pat.get("type", "")
    interval = pat.get("interval", "")
    days = ", ".join(pat.get("daysOfWeek") or [])
    out = f"{kind} (every {interval})" if interval else kind
    return f"{out} on {days}" if days else out


def collect_tasks(use_cache: bool, use_group_config: bool):
    """Return (rows, source) where rows are (group, list_name, task) triples."""
    cache_path = os.path.join(BASE_DIR, "tasks_cache.json")
    token = None if use_cache else get_cached_token()

    if not token:
        if not os.path.exists(cache_path):
            sys.exit("No Graph token and no tasks_cache.json -- sign in via the app first.")
        with open(cache_path) as f:
            data = json.load(f)
        meta = data.get("list_metadata", {})
        rows = [
            (meta.get(ln, {}).get("groupName", state.DEFAULT_GROUP), ln, t)
            for ln, tasks in data.get("lists_with_tasks", {}).items()
            for t in tasks
        ]
        return rows, f"cached snapshot ({os.path.basename(cache_path)})"

    headers = {"Authorization": f"Bearer {token}"}
    config_rows = []
    if use_group_config:
        path = next(
            (p for p in (os.path.join(BASE_DIR, n) for n in state.GROUP_CONFIG_NAMES)
             if os.path.exists(p)),
            None,
        )
        if path:
            with open(path, newline="") as f:
                config_rows = list(csv.DictReader(f))
            print(f"[Export] Using group config {os.path.basename(path)}")

    delta_lists = state._fetch_lists_via_delta(headers)
    id_to_name, list_metadata, _ = state._build_lists_and_groups(config_rows, delta_lists)
    to_fetch = [(lid, n) for lid, n in id_to_name.items() if n.lower() not in state.SKIP_LISTS]
    print(f"[Export] Querying {len(to_fetch)} lists in full...")

    rows = []
    with ThreadPoolExecutor(max_workers=12) as ex:
        for name, tasks in ex.map(lambda p: state._fetch_list_tasks(p[0], p[1], headers), to_fetch):
            group = list_metadata.get(name, {}).get("groupName", state.DEFAULT_GROUP)
            rows.extend((group, name, t) for t in tasks)
    return rows, "live Microsoft Graph query"


TASK_COLUMNS = [
    ("Group", 18), ("List", 30), ("Task", 60), ("Status", 12), ("Importance", 12),
    ("Due Date", 12), ("Reminder", 17), ("Reminder On", 12), ("Overdue", 9),
    ("Days To Due", 12), ("Subtasks", 10), ("Done", 7), ("Subtask Detail", 40),
    ("Notes", 60), ("Categories", 18), ("Recurrence", 20), ("Attachments", 12),
    ("Created", 17), ("Last Modified", 17), ("Task ID", 30),
]


def _style_header(ws, widths):
    for i, (title, width) in enumerate(widths, 1):
        cell = ws.cell(row=1, column=i, value=title)
        cell.fill, cell.font = HEADER_FILL, HEADER_FONT
        cell.alignment = Alignment(vertical="center", horizontal="left")
        ws.column_dimensions[get_column_letter(i)].width = width
    ws.freeze_panes = "A2"
    ws.row_dimensions[1].height = 20


def build_workbook(rows, source, out_path):
    today = datetime.now(LOCAL_TZ).date()
    wb = Workbook()

    # ---- Tasks -------------------------------------------------------------
    ws = wb.active
    ws.title = "Tasks"
    _style_header(ws, TASK_COLUMNS)

    # Group, then list, then soonest due date (undated tasks last), then title.
    def sort_key(r):
        due = _due_date((r[2].get("dueDateTime") or {}).get("dateTime", ""))
        return (r[0].lower(), r[1].lower(), due is None, due or date.max, r[2].get("title", "").lower())

    for group, list_name, t in sorted(rows, key=sort_key):
        due = _due_date((t.get("dueDateTime") or {}).get("dateTime", ""))
        reminder = _as_wall_clock((t.get("reminderDateTime") or {}).get("dateTime", ""))
        items = t.get("checklistItems") or []
        done = sum(1 for c in items if c.get("isChecked"))
        ws.append([
            group,
            list_name,
            t.get("title", ""),
            t.get("status", ""),
            (t.get("importance") or "normal").capitalize(),
            due,
            reminder,
            "Yes" if t.get("isReminderOn") else "",
            "Yes" if due and due < today else "",
            (due - today).days if due else None,
            len(items) or None,
            done if items else None,  # a real 0, not a blank, when there are steps
            "\n".join(("[x] " if c.get("isChecked") else "[ ] ") + (c.get("displayName") or "")
                      for c in items),
            _plain_notes(t),
            ", ".join(t.get("categories") or []),
            _recurrence(t),
            "Yes" if t.get("hasAttachments") else "",
            _as_local(t.get("createdDateTime", "")),
            _as_local(t.get("lastModifiedDateTime", "")),
            t.get("id", ""),
        ])

    n = ws.max_row
    for row in ws.iter_rows(min_row=2, max_row=n):
        row[5].number_format = DATE_FMT                       # Due Date
        for idx in (6, 17, 18):                               # Reminder, Created, Modified
            row[idx].number_format = DATETIME_FMT
        for idx in (12, 13):                                  # Subtask Detail, Notes
            row[idx].alignment = Alignment(wrap_text=True, vertical="top")
        row[2].alignment = Alignment(wrap_text=True, vertical="top")
    if n > 1:
        ws.auto_filter.ref = f"A1:{get_column_letter(len(TASK_COLUMNS))}{n}"

    # ---- Subtasks ----------------------------------------------------------
    ws2 = wb.create_sheet("Subtasks")
    sub_cols = [("Group", 18), ("List", 30), ("Parent Task", 50), ("Subtask", 50),
                ("Checked", 10), ("Created", 17)]
    _style_header(ws2, sub_cols)
    for group, list_name, t in sorted(rows, key=sort_key):
        for c in t.get("checklistItems") or []:
            ws2.append([group, list_name, t.get("title", ""), c.get("displayName") or "",
                        "Yes" if c.get("isChecked") else "No",
                        _as_local(c.get("createdDateTime", ""))])
    for row in ws2.iter_rows(min_row=2, max_row=ws2.max_row):
        row[5].number_format = DATETIME_FMT
    if ws2.max_row > 1:
        ws2.auto_filter.ref = f"A1:F{ws2.max_row}"

    # ---- By List (+ summary) ----------------------------------------------
    ws3 = wb.create_sheet("By List")
    _style_header(ws3, [("Group", 18), ("List", 34), ("Open Tasks", 12),
                        ("With Due Date", 14), ("Overdue", 10), ("With Notes", 12),
                        ("With Subtasks", 14)])
    per_list = {}
    for group, list_name, t in rows:
        s = per_list.setdefault((group, list_name), dict.fromkeys(
            ("total", "dated", "overdue", "notes", "subs"), 0))
        due = _due_date((t.get("dueDateTime") or {}).get("dateTime", ""))
        s["total"] += 1
        s["dated"] += 1 if due else 0
        s["overdue"] += 1 if due and due < today else 0
        s["notes"] += 1 if _plain_notes(t) else 0
        s["subs"] += 1 if t.get("checklistItems") else 0
    for (group, list_name), s in sorted(per_list.items(), key=lambda kv: -kv[1]["total"]):
        ws3.append([group, list_name, s["total"], s["dated"], s["overdue"], s["notes"], s["subs"]])
    if ws3.max_row > 1:
        ws3.auto_filter.ref = f"A1:G{ws3.max_row}"

    start = ws3.max_row + 3
    ws3.cell(row=start, column=1, value="Summary").font = Font(bold=True, size=12)
    totals = [
        ("Exported", datetime.now(LOCAL_TZ).strftime("%Y-%m-%d %H:%M %Z")),
        ("Source", source),
        ("Open tasks", len(rows)),
        ("Lists with open tasks", len(per_list)),
        ("Groups", len({g for g, _, _ in rows})),
        ("With a due date", sum(s["dated"] for s in per_list.values())),
        ("Overdue", sum(s["overdue"] for s in per_list.values())),
        ("With notes", sum(s["notes"] for s in per_list.values())),
        ("With subtasks", sum(s["subs"] for s in per_list.values())),
        ("Subtask rows", ws2.max_row - 1),
    ]
    for i, (label, value) in enumerate(totals, start + 1):
        ws3.cell(row=i, column=1, value=label).font = Font(bold=True)
        ws3.cell(row=i, column=2, value=value)

    wb.save(out_path)
    return n - 1, ws2.max_row - 1, len(per_list)


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("-o", "--out", default=os.path.join(BASE_DIR, "uncompleted_tasks.xlsx"),
                    help="output .xlsx path (default: uncompleted_tasks.xlsx here)")
    ap.add_argument("--cached", action="store_true",
                    help="use tasks_cache.json instead of querying Graph")
    ap.add_argument("--group-config", action="store_true",
                    help="apply group_to_list.csv if present (default: one default group)")
    args = ap.parse_args()

    rows, source = collect_tasks(args.cached, args.group_config)
    tasks, subs, lists = build_workbook(rows, source, args.out)
    print(f"[Export] {tasks} open tasks / {subs} subtasks across {lists} lists")
    print(f"[Export] Wrote {args.out}")


if __name__ == "__main__":
    main()
