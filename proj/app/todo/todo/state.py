import reflex as rx
import requests
import csv
import os
import re
from datetime import datetime
from todo.auth import get_cached_token, get_user_info

GRAPH_API_BASE = "https://graph.microsoft.com/v1.0"


def _fmt_dt(iso: str, with_time: bool = False) -> str:
    """Format a Graph dateTime as MM/DD/YYYY (optionally with time), or ''."""
    if not iso:
        return ""
    try:
        dt = datetime.fromisoformat(iso.replace("Z", "").split(".")[0])
        if with_time:
            return dt.strftime("%m/%d/%Y %I:%M %p")
        return dt.strftime("%m/%d/%Y")
    except Exception:
        try:
            y, m, d = iso.split("T")[0].split("-")
            return f"{m}/{d}/{y}"
        except Exception:
            return ""


def _annotate_task(t: dict) -> dict:
    """Add display fields (title_html + hover details) to a raw Graph task."""
    title = t.get("title", "")
    t["title_html"] = re.sub(
        r'(#\w+)',
        r'<a href="#" style="color:#4cc2ff;text-decoration:none">\1</a>',
        title,
    )
    t["due_display"] = _fmt_dt((t.get("dueDateTime") or {}).get("dateTime", ""))
    t["reminder_display"] = _fmt_dt((t.get("reminderDateTime") or {}).get("dateTime", ""), with_time=True)
    imp = (t.get("importance") or "normal")
    t["importance_display"] = imp[:1].upper() + imp[1:]
    t["notes"] = ((t.get("body") or {}).get("content", "") or "").strip()
    # Sub-tasks (To-Do checklist items / steps), as a ☐/☑ checklist string.
    items = t.get("checklistItems") or []
    t["subtask_count"] = len(items)
    t["subtasks_display"] = "\n".join(
        ("☑ " if c.get("isChecked") else "☐ ") + (c.get("displayName") or "")
        for c in items
    )
    return t


# System/smart lists we never fetch tasks for or surface as "Unknown".
SKIP_LISTS = {"tasks", "flagged emails", "important", "my day", "planned"}
UNKNOWN_GROUP = "Unknown"


def _norm_list_name(name: str) -> str:
    """Lowercased name with any leading emoji/symbol prefix removed (for matching).

    e.g. "🖥 General Admin [C]" and "General Admin [C]" both -> "general admin [c]".
    """
    return re.sub(r"^[^\w]+", "", name or "").strip().lower()


def _fetch_lists_via_delta(headers) -> list:
    """Enumerate ALL To-Do lists via the delta endpoint and return [(name, id)].

    The plain /me/todo/lists endpoint only returns system lists for consumer
    accounts (a known Graph bug); the delta endpoint returns the full set.
    """
    out = []
    url = f"{GRAPH_API_BASE}/me/todo/lists/delta"
    for _ in range(50):  # safety bound on pagination
        r = requests.get(url, headers=headers)
        if r.status_code != 200:
            break
        data = r.json()
        for lst in data.get("value", []):
            if lst.get("id") and lst.get("displayName"):
                out.append((lst["displayName"], lst["id"]))
        url = data.get("@odata.nextLink")
        if not url:
            break
    return out


def _run_calendar_sync():
    """Run the calendar sync from uncompleted_tasks.csv. Returns (count, error).

    Blocking I/O — call via ``asyncio.to_thread`` from a background event.
    """
    try:
        import sys
        base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        if base_dir not in sys.path:
            sys.path.insert(0, base_dir)
        import sync_to_calendar as cal

        token = get_cached_token()
        if not token:
            return 0, "No authentication token"
        count = cal.sync_tasks_to_calendar(token, dry_run=False)
        return count, None
    except Exception as e:
        return 0, str(e)


def _esc(s: str) -> str:
    """Minimal HTML escaping for email content."""
    return (s or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _build_layout_html(groups: list, user: str) -> str:
    """Build a clean HTML email body from [(group, [(list_name, [titles])])]."""
    parts = [
        '<div style="font-family:Segoe UI,Arial,sans-serif;color:#1f1f1f;max-width:760px">',
    ]
    for group, lists in groups:
        parts.append(f'<h2 style="margin:24px 0 8px;font-size:20px;color:#0f172a">{_esc(group)}</h2>')
        if not lists:
            parts.append('<div style="color:#94a3b8;font-size:13px">(no lists)</div>')
        for list_name, titles in lists:
            parts.append(
                '<div style="margin:10px 0 4px;font-weight:600;font-size:15px;color:#0f172a">'
                f'{_esc(list_name)} <span style="color:#94a3b8;font-weight:400">({len(titles)})</span></div>'
            )
            if titles:
                parts.append('<ul style="margin:4px 0 12px;padding-left:22px">')
                for t in titles:
                    parts.append(f'<li style="margin:2px 0;font-size:13px;color:#334155">{_esc(t)}</li>')
                parts.append("</ul>")
            else:
                parts.append('<div style="color:#cbd5e1;font-size:12px;margin-bottom:10px">empty</div>')
    parts.append("</div>")
    return "".join(parts)


def _send_layout_email(html: str, subject: str, recipient: str):
    """Send the layout email via Microsoft Graph /me/sendMail. Returns (ok, error)."""
    try:
        token = get_cached_token()
        if not token:
            return False, "No authentication token"
        if not recipient:
            return False, "No recipient address"
        payload = {
            "message": {
                "subject": subject,
                "body": {"contentType": "HTML", "content": html},
                "toRecipients": [{"emailAddress": {"address": recipient}}],
            },
            "saveToSentItems": True,
        }
        resp = requests.post(
            f"{GRAPH_API_BASE}/me/sendMail",
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
            json=payload,
        )
        if resp.status_code in (200, 202):
            return True, None
        return False, f"HTTP {resp.status_code}: {resp.text[:200]}"
    except Exception as e:
        return False, str(e)


class TodoState(rx.State):
    tasks: list[dict] = []
    lists_with_tasks: dict[str, list[dict]] = {}
    loading: bool = False
    is_force_refreshing: bool = False
    lists_queried: int = 0
    total_lists_to_query: int = 0
    error: str = ""
    is_syncing: bool = False
    sync_status: str = ""
    is_emailing: bool = False
    email_status: str = ""
    hide_empty: bool = True
    transposed: bool = True
    fit_cards: bool = True
    collapsed_lists: list[str] = []
    auth_status: str = ""
    user_id: str = ""
    selected_groups: list[str] = []
    list_metadata: dict[str, dict] = {}
    all_groups: list[str] = []

    @rx.event(background=True)
    async def check_auth_on_startup(self):
        """Check if user is already authenticated from cached token."""
        try:
            token = get_cached_token()
            if token:
                user = get_user_info(token)
                if user:
                    async with self:
                        self.auth_status = "authenticated"
                        self.user_id = user
                        print(f"[Auth] User already authenticated: {user}")
                else:
                    async with self:
                        self.auth_status = "unauthenticated"
            else:
                async with self:
                    self.auth_status = "unauthenticated"
        except Exception as e:
            print(f"[Auth] Startup check failed: {e}")
            async with self:
                self.auth_status = "unauthenticated"

    def toggle_group(self, name: str):
        if name in self.selected_groups:
            self.selected_groups.remove(name)
        else:
            self.selected_groups.append(name)

    def set_hide_empty(self, value: bool):
        self.hide_empty = value

    def toggle_transpose(self):
        self.transposed = not self.transposed

    def toggle_fit_cards(self):
        self.fit_cards = not self.fit_cards

    def toggle_list_collapsed(self, name: str):
        if name in self.collapsed_lists:
            self.collapsed_lists.remove(name)
        else:
            self.collapsed_lists.append(name)

    @rx.event(background=True)
    async def sync_calendar(self):
        """Sync the current uncompleted_tasks.csv to the Outlook calendar."""
        if self.auth_status != "authenticated":
            return
        async with self:
            self.is_syncing = True
            self.sync_status = "Syncing to calendar..."
        import asyncio
        count, err = await asyncio.to_thread(_run_calendar_sync)
        async with self:
            self.is_syncing = False
            self.sync_status = (
                f"Sync failed: {err}" if err else f"Calendar synced: {count} event(s)"
            )

    @rx.event(background=True)
    async def email_current_view(self):
        """Email the currently-shown groups/lists/tasks to the signed-in user."""
        if self.auth_status != "authenticated":
            return
        async with self:
            self.is_emailing = True
            self.email_status = "Sending email..."
            # Gather the current view (same ordering as the board).
            recipient = self.user_id
            groups = []
            for group in self.all_groups:
                if group not in self.selected_groups:
                    continue
                names = [l for l, m in self.list_metadata.items() if m.get("groupName") == group]
                names.sort(key=lambda l: self.list_metadata.get(l, {}).get("listNo", 999))
                non_empty = [l for l in names if self.lists_with_tasks.get(l)]
                ordered = non_empty if self.hide_empty else non_empty + [l for l in names if not self.lists_with_tasks.get(l)]
                lists = [(l, [t.get("title", "") for t in self.lists_with_tasks.get(l, [])]) for l in ordered]
                groups.append((group, lists))

        if not groups:
            async with self:
                self.is_emailing = False
                self.email_status = "Select at least one group to email."
            return

        from datetime import datetime as _dt
        subject = f"To-Do board — {_dt.now().strftime('%b %d, %Y')}"
        html = _build_layout_html(groups, recipient)

        import asyncio
        ok, err = await asyncio.to_thread(_send_layout_email, html, subject, recipient)
        async with self:
            self.is_emailing = False
            self.email_status = f"Emailed to {recipient}" if ok else f"Email failed: {err}"

    def force_refresh_tasks(self):
        """Clear cache and force refresh from Graph."""
        base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        for fname in ("tasks_by_list.csv", "tasks_cache.json"):
            fpath = os.path.join(base_dir, fname)
            if os.path.exists(fpath):
                os.remove(fpath)
        self.is_force_refreshing = True
        self.loading = True
        self.selected_groups = []
        self.lists_with_tasks = {}
        self.all_groups = []
        self.lists_queried = 0
        self.total_lists_to_query = 0
        # Chain to the background loader. `load_tasks` is a background event,
        # so it must be returned as an event to be scheduled — calling
        # ``self.load_tasks()`` directly creates a coroutine that never runs.
        return TodoState.load_tasks

    @rx.var(cache=True)
    def group_lists_map(self) -> dict[str, list[str]]:
        result = {}
        for group in self.all_groups:
            lists = [l for l, m in self.list_metadata.items() if m.get('groupName') == group]
            lists = sorted(lists, key=lambda l: self.list_metadata.get(l, {}).get('listNo', 999))
            # Partition preserving order: non-empty lists first, then empty ones.
            non_empty = [l for l in lists if self.lists_with_tasks.get(l)]
            if self.hide_empty:
                result[group] = non_empty
            else:
                empty = [l for l in lists if not self.lists_with_tasks.get(l)]
                result[group] = non_empty + empty
        return result

    @rx.event(background=True)
    async def load_tasks(self):
        if self.auth_status != "authenticated":
            return

        async with self:
            self.loading = True
            self.error = ""
            was_force = self.is_force_refreshing

        base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        cache_path = os.path.join(base_dir, "tasks_cache.json")

        # Fast path: "Fetch Tasks" restores the last snapshot instantly from the
        # local cache. "Force Refresh" (was_force) always skips it and re-queries
        # Graph. Any cache problem falls through to a live fetch.
        if not was_force and os.path.exists(cache_path):
            try:
                import json
                with open(cache_path) as f:
                    data = json.load(f)
                lwt = data.get("lists_with_tasks", {})
                # Backfill display fields so older caches still get hover details.
                for _tasks in lwt.values():
                    for _t in _tasks:
                        _annotate_task(_t)
                async with self:
                    self.tasks = data.get("tasks", [])
                    self.lists_with_tasks = lwt
                    self.list_metadata = data.get("list_metadata", {})
                    self.all_groups = data.get("all_groups", [])
                    self.loading = False
                return
            except Exception:
                pass

        try:
            import json
            import re
            token = get_cached_token()
            headers = {"Authorization": f"Bearer {token}"}

            # Source the lists + grouping from the curated group_to_list config.
            # The live /me/todo/lists endpoint only returns system lists for this
            # consumer account (a known Graph bug), so the config holds the saved
            # list IDs. We also delta-enumerate every live list to (a) backfill
            # missing IDs in the config by matching names ignoring an emoji prefix,
            # and (b) surface any lists not in the config under an "Unknown" group.
            group_path = os.path.join(base_dir, "group_to_list.csv.csv")
            id_to_name = {}
            list_metadata = {}
            groups_order = {}

            # Read config rows.
            rows, fieldnames = [], None
            if os.path.exists(group_path):
                with open(group_path, newline="") as f:
                    reader = csv.DictReader(f)
                    fieldnames = reader.fieldnames
                    rows = list(reader)

            # Enumerate all live lists via delta (works around the /lists bug).
            delta_lists = _fetch_lists_via_delta(headers)
            by_norm = {}
            for dn, did in delta_lists:
                by_norm.setdefault(_norm_list_name(dn), []).append(did)

            # Backfill any config rows missing an id, matching on the emoji-stripped
            # name; write the file back if we filled anything in.
            filled = 0
            for row in rows:
                if not (row.get("id") or "").strip():
                    cands = by_norm.get(_norm_list_name(row.get("displayName", "")), [])
                    if len(cands) == 1:
                        row["id"] = cands[0]
                        filled += 1
                    else:
                        print(f"[Lists] No unique match to backfill id for "
                              f"{row.get('displayName')!r} (candidates: {len(cands)})")
            if filled and fieldnames:
                with open(group_path, "w", newline="") as f:
                    w = csv.DictWriter(f, fieldnames=fieldnames)
                    w.writeheader()
                    w.writerows(rows)
                print(f"[Lists] Backfilled {filled} missing list id(s) in group_to_list.csv.csv")

            # Build the configured lists + grouping.
            configured_ids = set()
            configured_norms = set()
            for row in rows:
                lid = (row.get("id") or "").strip()
                ln = row["displayName"]
                if lid:
                    id_to_name[lid] = ln
                    configured_ids.add(lid)
                list_metadata[ln] = {"groupName": row["groupName"], "listNo": int(row.get("listNo") or 999)}
                groups_order[int(row.get("groupNo") or 999)] = row["groupName"]
                configured_norms.add(_norm_list_name(ln))

            # Any live list not designated in the config goes into "Unknown".
            unknown_no = 0
            for dn, did in delta_lists:
                if did in configured_ids or _norm_list_name(dn) in configured_norms:
                    continue
                if dn.strip().lower() in SKIP_LISTS:
                    continue
                id_to_name[did] = dn
                list_metadata[dn] = {"groupName": UNKNOWN_GROUP, "listNo": unknown_no}
                configured_norms.add(_norm_list_name(dn))
                unknown_no += 1
            if unknown_no:
                groups_order[max(groups_order or {0: ""}) + 1] = UNKNOWN_GROUP

            # Fall back to the live list endpoint only if there's no config at all.
            if not id_to_name:
                lists_resp = requests.get(f"{GRAPH_API_BASE}/me/todo/lists", headers=headers)
                for lst in lists_resp.json().get("value", []):
                    id_to_name[lst["id"]] = lst["displayName"]

            async with self:
                self.total_lists_to_query = len(id_to_name)
                self.lists_queried = 0

            lists_with_tasks = {}
            all_tasks = []
            skip = SKIP_LISTS

            for idx, (list_id, name) in enumerate(id_to_name.items(), 1):
                if name.lower() not in skip:
                    tasks_resp = requests.get(f"{GRAPH_API_BASE}/me/todo/lists/{list_id}/tasks", headers=headers, params={"$top": 100, "$expand": "checklistItems"})
                    tasks = tasks_resp.json().get("value", []) if tasks_resp.status_code == 200 else []
                    active = [_annotate_task(t) for t in tasks if t.get("status") != "completed"]
                    lists_with_tasks[name] = active
                    all_tasks.extend(active)

                async with self:
                    self.lists_queried = idx

            csv_path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tasks_by_list.csv")
            with open(csv_path, 'w', newline='') as f:
                w = csv.writer(f)
                w.writerow(['List Name', 'Task Title', 'Status', 'Importance', 'Due Date'])
                for list_name, tasks in lists_with_tasks.items():
                    for task in tasks:
                        due = task.get("dueDateTime", {}).get("dateTime", "").split("T")[0] if task.get("dueDateTime") else ""
                        w.writerow([list_name, task.get("title", ""), task.get("status", ""), task.get("importance", ""), due])

            # Export uncompleted tasks (with dates/notes) for the calendar sync.
            uncompleted_path = os.path.join(base_dir, "uncompleted_tasks.csv")
            with open(uncompleted_path, 'w', newline='') as f:
                w = csv.writer(f)
                w.writerow(['task_name', 'task_notes', 'task_reminder_date_time', 'task_due_date_time', 'list_name', 'task_id'])
                for list_name, tasks in lists_with_tasks.items():
                    for task in tasks:
                        notes = (task.get("body") or {}).get("content", "")
                        reminder = (task.get("reminderDateTime") or {}).get("dateTime", "")
                        due_dt = (task.get("dueDateTime") or {}).get("dateTime", "")
                        w.writerow([task.get("title", ""), notes, reminder, due_dt, list_name, task.get("id", "")])

            # Ensure every configured list shows up even if it has no active tasks.
            for ln in list_metadata:
                lists_with_tasks.setdefault(ln, [])
            all_groups = [groups_order[i] for i in sorted(groups_order)]

            # Snapshot the full display state so "Fetch Tasks" can restore it instantly.
            try:
                with open(cache_path, 'w') as f:
                    json.dump({
                        "tasks": all_tasks,
                        "lists_with_tasks": lists_with_tasks,
                        "list_metadata": list_metadata,
                        "all_groups": all_groups,
                    }, f)
            except Exception:
                pass

            async with self:
                self.tasks = all_tasks
                self.lists_with_tasks = lists_with_tasks
                self.list_metadata = list_metadata
                self.all_groups = all_groups
                self.loading = False
                self.is_force_refreshing = False

            # A force refresh also pushes the freshly-exported tasks to the calendar.
            if was_force:
                yield TodoState.sync_calendar
        except Exception as e:
            import traceback
            print(f"[load_tasks] failed: {e}")
            traceback.print_exc()
            async with self:
                self.error = str(e)
                self.loading = False
                self.is_force_refreshing = False
