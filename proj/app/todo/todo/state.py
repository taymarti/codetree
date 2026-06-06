import reflex as rx
import requests
import csv
import os
import re
from datetime import datetime
from todo.auth import get_cached_token, get_user_info, get_auth_url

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
    hide_empty: bool = False
    transposed: bool = False
    fit_cards: bool = False
    collapsed_lists: list[str] = []
    auth_status: str = ""
    user_id: str = ""
    auth_url: str = "https://login.microsoftonline.com/consumers/oauth2/v2.0/authorize?client_id=588272a0-a5a2-409a-b938-3e8f94d13a36&redirect_uri=http%3A%2F%2Flocalhost%3A3001%2Fcallback&response_type=code&scope=Tasks.Read%20Calendars.ReadWrite%20User.Read"
    selected_groups: list[str] = []
    list_to_group: dict[str, str] = {}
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

            # Source the lists (id -> name) and their grouping from the curated
            # group_to_list config. The live /me/todo/lists endpoint only returns
            # system lists for this consumer account (a known Graph bug), so we
            # rely on the saved list IDs — captured once via a delta query — and
            # only fall back to the live endpoint if the config is missing.
            group_path = os.path.join(base_dir, "group_to_list.csv.csv")
            id_to_name = {}
            list_metadata = {}
            groups_order = {}
            if os.path.exists(group_path):
                with open(group_path) as f:
                    for row in csv.DictReader(f):
                        ln = row['displayName']
                        id_to_name[row['id']] = ln
                        list_metadata[ln] = {'groupName': row['groupName'], 'listNo': int(row['listNo'])}
                        groups_order[int(row['groupNo'])] = row['groupName']
            else:
                lists_resp = requests.get(f"{GRAPH_API_BASE}/me/todo/lists", headers=headers)
                for lst in lists_resp.json().get("value", []):
                    id_to_name[lst['id']] = lst['displayName']

            async with self:
                self.total_lists_to_query = len(id_to_name)
                self.lists_queried = 0

            lists_with_tasks = {}
            all_tasks = []
            skip = {'tasks', 'flagged emails', 'important', 'my day', 'planned'}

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
            async with self:
                self.error = str(e)
                self.loading = False
                self.is_force_refreshing = False
