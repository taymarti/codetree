import reflex as rx
import requests
import csv
import os
import re
import time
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
    # First uncompleted sub-task (for the task-row summary line), or a
    # "done" message once every sub-task is checked off. Blank if there
    # are no sub-tasks at all.
    next_up = next((c for c in items if not c.get("isChecked")), None)
    if not items:
        t["next_subtask_display"] = ""
    elif next_up is not None:
        t["next_subtask_display"] = next_up.get("displayName") or ""
    else:
        t["next_subtask_display"] = "All project sub-tasks completed"
    return t


# System/smart lists we never fetch tasks for or surface as "Unknown".
SKIP_LISTS = {"tasks", "flagged emails", "important", "my day", "planned"}
UNKNOWN_GROUP = "Unknown"

# The group -> list config, newest name first. Either spelling is accepted.
GROUP_CONFIG_NAMES = ("group_to_list.csv", "group_to_list.csv.csv")

# With no config present, every list lands in this one group (ordered by name)
# rather than being scattered under "Unknown". Drop a fresh group_to_list.csv
# next to this package to go back to real groups.
DEFAULT_GROUP = "All Lists"

# Bumped whenever the cached snapshot's shape or grouping changes, so a stale
# snapshot written by an older build is ignored instead of restored.
CACHE_VERSION = 2


def _safe_int(v, default: int = 999) -> int:
    """Parse an int, falling back to a default (e.g. for a half-saved CSV row)."""
    try:
        return int(str(v).strip())
    except (ValueError, TypeError, AttributeError):
        return default


def _norm_list_name(name: str) -> str:
    """Lowercased name with any leading emoji/symbol prefix removed.

    Used (a) to match a config row against a live Graph list ignoring an
    emoji/icon prefix OCR can't reliably read, and (b) as the persisted
    *Normalized columns in group_to_list.csv, for whatever else might want a
    plain-text name later.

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


def _fetch_list_tasks(list_id: str, name: str, headers: dict):
    """Fetch + annotate the active tasks for one list. Returns (name, [tasks]).

    This is a *full* query, not a delta: every page of /tasks is walked via
    @odata.nextLink (the first page alone caps out at $top), and only tasks that
    aren't completed are kept. Blocking — meant to run in a thread pool. Each
    page retries once on throttling (429); whatever was collected before a
    failure is still returned.
    """
    active = []
    url = f"{GRAPH_API_BASE}/me/todo/lists/{list_id}/tasks"
    params = {"$top": 100, "$expand": "checklistItems"}
    try:
        for _ in range(100):  # safety bound on pagination
            resp = None
            for _ in range(2):
                resp = requests.get(url, headers=headers, params=params, timeout=30)
                if resp.status_code == 429:
                    time.sleep(float(resp.headers.get("Retry-After", 1)) or 1)
                    continue
                break
            if resp is None or resp.status_code != 200:
                break
            data = resp.json()
            active.extend(
                _annotate_task(t)
                for t in data.get("value", [])
                if t.get("status") != "completed"
            )
            url = data.get("@odata.nextLink")
            if not url:
                break
            # nextLink already carries $top/$expand/$skiptoken — don't re-add them.
            params = None
        return name, active
    except Exception:
        return name, active


def _build_lists_and_groups(rows: list, delta_lists: list):
    """Resolve the live lists into (id_to_name, list_metadata, all_groups).

    ``rows`` are the group_to_list config rows (possibly empty) and
    ``delta_lists`` the [(name, id)] set enumerated live from Graph. Config rows
    supply the group + ordering; lists the config doesn't cover are swept into a
    single catch-all group ordered by name -- "Unknown" alongside a config, or
    DEFAULT_GROUP when there is no config at all (i.e. the group -> list mapping
    is being rebuilt), so the board still renders every list.

    Config rows whose stored id is no longer live were deleted in To-Do and are
    dropped -- but only when the delta actually returned lists, so a failed
    enumeration doesn't hide everything.
    """
    id_to_name = {}
    list_metadata = {}
    groups_order = {}

    live_ids = {did for _, did in delta_lists}
    configured_ids = set()
    configured_norms = set()
    dropped = 0
    for row in rows:
        lid = (row.get("id") or "").strip()
        ln = row["displayName"]
        if lid and live_ids and lid not in live_ids:
            dropped += 1
            continue  # deleted in To-Do
        if lid:
            id_to_name[lid] = ln
            configured_ids.add(lid)
        list_metadata[ln] = {"groupName": row["groupName"], "listNo": _safe_int(row.get("listNo"))}
        groups_order[_safe_int(row.get("groupNo"))] = row["groupName"]
        configured_norms.add(_norm_list_name(ln))
    if dropped:
        print(f"[Lists] Skipped {dropped} list(s) no longer in To-Do (deleted)")

    catch_all = UNKNOWN_GROUP if rows else DEFAULT_GROUP
    catch_all_no = 0
    for dn, did in sorted(delta_lists, key=lambda p: _norm_list_name(p[0])):
        if did in configured_ids or _norm_list_name(dn) in configured_norms:
            continue
        if dn.strip().lower() in SKIP_LISTS:
            continue
        id_to_name[did] = dn
        list_metadata[dn] = {"groupName": catch_all, "listNo": catch_all_no}
        configured_norms.add(_norm_list_name(dn))
        catch_all_no += 1
    if catch_all_no:
        groups_order[max(groups_order or {0: ""}) + 1] = catch_all
        print(f"[Lists] {catch_all_no} list(s) grouped under {catch_all!r}")

    all_groups = [groups_order[i] for i in sorted(groups_order)]
    return id_to_name, list_metadata, all_groups


def resolve_lists(headers: dict, base_dir: str):
    """Load group_to_list.csv, reconcile it against the live list enumeration,
    and return (id_to_name, list_metadata, all_groups) -- the same resolution
    load_tasks does, pulled out so grounding_watcher.py can reuse it exactly
    rather than re-implement (and risk drifting from) this logic.

    Reconciling means: if a row's stored id is still live, adopt that list's
    exact current name (replacing an OCR approximation, or picking up a
    rename); otherwise try to (re-)resolve by name ignoring an emoji/icon
    prefix. Either way the *Normalized columns are kept in sync, and the CSV
    is written back if anything changed. Falls back to the raw /me/todo/lists
    endpoint (system lists only, for this account) if there's no config at
    all.
    """
    group_path = next(
        (p for p in (os.path.join(base_dir, n) for n in GROUP_CONFIG_NAMES)
         if os.path.exists(p)),
        os.path.join(base_dir, GROUP_CONFIG_NAMES[0]),
    )
    rows, fieldnames = [], None
    if os.path.exists(group_path):
        with open(group_path, newline="") as f:
            reader = csv.DictReader(f)
            fieldnames = reader.fieldnames
            rows = list(reader)

    delta_lists = _fetch_lists_via_delta(headers)
    live_by_id = dict(((did, dn) for dn, did in delta_lists))
    by_norm = {}
    for dn, did in delta_lists:
        by_norm.setdefault(_norm_list_name(dn), []).append((did, dn))

    filled = renamed = 0
    for row in rows:
        lid = (row.get("id") or "").strip()
        live_name = live_by_id.get(lid)
        if live_name is None:
            cands = by_norm.get(_norm_list_name(row.get("displayName", "")), [])
            if len(cands) == 1:
                lid, live_name = cands[0]
                row["id"] = lid
                filled += 1
            elif not lid:
                print(f"[Lists] No unique match to backfill id for "
                      f"{row.get('displayName')!r} (candidates: {len(cands)})")
        if live_name is not None and row.get("displayName") != live_name:
            row["displayName"] = live_name
            renamed += 1
        row["groupNameNormalized"] = _norm_list_name(row.get("groupName", ""))
        row["displayNameNormalized"] = _norm_list_name(row.get("displayName", ""))

    extra_cols = ["groupNameNormalized", "displayNameNormalized"]
    missing_cols = fieldnames and not set(extra_cols).issubset(fieldnames)
    if (filled or renamed or missing_cols) and fieldnames:
        out_fields = list(fieldnames) + [c for c in extra_cols if c not in fieldnames]
        with open(group_path, "w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=out_fields)
            w.writeheader()
            w.writerows(rows)
        print(f"[Lists] Backfilled {filled} id(s), refreshed {renamed} name(s) "
              f"in {os.path.basename(group_path)}")

    id_to_name, list_metadata, all_groups = _build_lists_and_groups(rows, delta_lists)

    if not id_to_name:
        lists_resp = requests.get(f"{GRAPH_API_BASE}/me/todo/lists", headers=headers)
        for lst in lists_resp.json().get("value", []):
            id_to_name[lst["id"]] = lst["displayName"]

    return id_to_name, list_metadata, all_groups


def _load_sync_tasks():
    """Load (token, tasks-to-sync) for the calendar sync. Blocking."""
    import sys
    base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    if base_dir not in sys.path:
        sys.path.insert(0, base_dir)
    import sync_to_calendar as cal
    token = get_cached_token()
    if not token:
        return None, []
    return token, cal.load_tasks_from_csv()


def _sync_one_task(token, task):
    """Create/update the calendar event for a single task. Returns (ok, message)."""
    import sync_to_calendar as cal
    try:
        success, message, _ = cal.create_or_update_event(token, task, dry_run=False)
        return success, message
    except Exception as e:
        return False, str(e)


def _send_screenshot_email(content_b64: str, recipient: str, mime: str = "image/png"):
    """Email a screenshot (base64) of the board via Graph /me/sendMail."""
    try:
        token = get_cached_token()
        if not token:
            return False, "No authentication token"
        if not recipient:
            return False, "No recipient address"
        ext = "jpg" if "jpeg" in mime else "png"
        subject = f"To-Do board — {datetime.now().strftime('%b %d, %Y')}"
        payload = {
            "message": {
                "subject": subject,
                "body": {"contentType": "HTML", "content": "<p>Your To-Do board snapshot is attached.</p>"},
                "toRecipients": [{"emailAddress": {"address": recipient}}],
                "attachments": [{
                    "@odata.type": "#microsoft.graph.fileAttachment",
                    "name": f"todo-board.{ext}",
                    "contentType": mime,
                    "contentBytes": content_b64,
                }],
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


# Where the LLM-facing task export lands -- the same "M365 Export" OneDrive
# folder onenote_export.py writes to, so everything meant for an AI assistant
# to read lives in one place. Given as the real Windows path since that's the
# meaningful identity of the location (a OneDrive-synced folder); translated
# at write time for whatever OS this process is actually running on.
LLM_EXPORT_DIR_WINDOWS = r"C:\Users\tc-ma\OneDrive\Documents\M365 Export"
LLM_EXPORT_FILENAME = "todo_tasks_export.csv"


def _resolve_windows_path(path: str) -> str:
    """Translate a Windows path for the OS this process actually runs on.

    Under WSL, Windows drives are mounted at /mnt/<drive-letter>/... -- this
    dev setup runs there, so that's the translation actually exercised. Left
    as a no-op on native Windows (or anything else) rather than guessing.
    """
    m = re.match(r"^([A-Za-z]):\\(.*)$", path)
    if os.name != "nt" and m:
        drive, rest = m.group(1).lower(), m.group(2).replace("\\", "/")
        return f"/mnt/{drive}/{rest}"
    return path


LLM_EXPORT_HEADER = [
    "group", "list", "task_title", "task_status", "task_importance",
    "task_due_date", "task_reminder_date", "task_notes",
    "subtask_title", "subtask_done",
]


def _strip_emoji_prefix(name: str) -> str:
    """Drop a leading emoji/symbol run, keeping the rest of the text and its
    casing intact -- for display, unlike _norm_list_name's lowercased form,
    which is for matching."""
    return re.sub(r"^[^\w]+", "", name or "").strip()


def build_llm_export_rows(list_metadata: dict, lists_with_tasks: dict) -> list:
    """Flatten a {list_name: [task, ...]} view to one row per (group, list,
    task, subtask), header included.

    A task with no checklist items still gets exactly one row, with the
    subtask columns left blank -- every task appears at least once, and a
    task with N subtasks appears N times. Built for an LLM to consume (hence
    raw Graph enums/ISO timestamps rather than the UI's display-formatted
    versions), but with a header row and one row per fact so it's still
    straightforward to audit by eye. No Graph identifiers (task_id) -- an
    LLM has no use for an opaque id, only the human-readable fields -- and
    the list name has its emoji/icon prefix stripped for the same reason,
    while the *group* name is left as-is (group_to_list.csv's own group
    labels are plain text already, not raw Graph list names).

    A completed task never appears here -- both callers (tasks_cache.json's
    own full fetch, and grounding_watcher.py's delta-maintained store) are
    already supposed to only ever hand this active tasks, but the check is
    repeated here too so that guarantee holds regardless of what upstream
    does.

    Pulled out of _export_tasks_for_llm so grounding_watcher.py can reuse the
    exact same row-shaping logic against its own live, delta-maintained task
    store, without needing tasks_cache.json to exist.
    """
    out_rows = [LLM_EXPORT_HEADER]
    for list_name, tasks in lists_with_tasks.items():
        group = list_metadata.get(list_name, {}).get("groupName", "")
        display_list = _strip_emoji_prefix(list_name)
        for t in tasks:
            if t.get("status") == "completed":
                continue
            base = [
                group,
                display_list,
                t.get("title", ""),
                t.get("status", ""),
                t.get("importance", ""),
                (t.get("dueDateTime") or {}).get("dateTime", ""),
                (t.get("reminderDateTime") or {}).get("dateTime", ""),
                t.get("notes", "") or (t.get("body") or {}).get("content", ""),
            ]
            items = t.get("checklistItems") or []
            if not items:
                out_rows.append(base + ["", ""])
            else:
                for c in items:
                    out_rows.append(base + [c.get("displayName", ""), str(bool(c.get("isChecked")))])
    return out_rows


def write_csv_rows(rows: list, out_dir: str, out_filename: str) -> str:
    os.makedirs(out_dir, exist_ok=True)
    out_path = os.path.join(out_dir, out_filename)
    with open(out_path, "w", newline="", encoding="utf-8") as f:
        csv.writer(f).writerows(rows)
    return out_path


def _export_tasks_for_llm(cache_path: str, out_dir: str, out_filename: str) -> tuple[str, int]:
    """Read tasks_cache.json and write the flattened LLM export CSV from it.
    Blocking -- meant to run in a thread. See build_llm_export_rows for the
    actual row shape.
    """
    import json
    with open(cache_path) as f:
        data = json.load(f)
    rows = build_llm_export_rows(data.get("list_metadata", {}), data.get("lists_with_tasks", {}))
    out_path = write_csv_rows(rows, out_dir, out_filename)
    return out_path, len(rows) - 1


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
    is_exporting: bool = False
    export_status: str = ""
    is_onenote_exporting: bool = False
    onenote_export_status: str = ""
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
        token, tasks = await asyncio.to_thread(_load_sync_tasks)
        if not token:
            async with self:
                self.is_syncing = False
                self.sync_status = "Sync failed: not signed in"
            return
        total = len(tasks)
        ok = 0
        for i, task in enumerate(tasks, 1):
            # Each event create/update runs off the event loop; update the count
            # as we go so the status reflects real progress.
            success, _ = await asyncio.to_thread(_sync_one_task, token, task)
            ok += 1 if success else 0
            async with self:
                self.sync_status = f"Syncing to calendar: {i} / {total}"
        failed = total - ok
        async with self:
            self.is_syncing = False
            self.sync_status = (
                f"Calendar synced: {ok} event(s)" + (f", {failed} failed" if failed else "")
            )

    def begin_email(self):
        """Flip UI into 'capturing' state before the browser snapshots the board."""
        self.is_emailing = True
        self.email_status = "Capturing screenshot..."

    @rx.event(background=True)
    async def email_screenshot(self, data_url: str):
        """Receive the html2canvas PNG data URL from the browser and email it."""
        if self.auth_status != "authenticated":
            async with self:
                self.is_emailing = False
                self.email_status = "Not signed in"
            return
        if not data_url or "," not in data_url:
            async with self:
                self.is_emailing = False
                self.email_status = "Could not capture the board"
            return

        recipient = self.user_id
        header, content_b64 = data_url.split(",", 1)
        mime = "image/jpeg" if "jpeg" in header else "image/png"
        import asyncio
        ok, err = await asyncio.to_thread(_send_screenshot_email, content_b64, recipient, mime)
        async with self:
            self.is_emailing = False
            self.email_status = f"Emailed to {recipient}" if ok else f"Email failed: {err}"

    @rx.event(background=True)
    async def export_for_llm(self):
        """Flatten tasks_cache.json to a CSV in the OneDrive M365 Export
        folder, one row per (group, list, task, subtask), for an LLM to read."""
        async with self:
            self.is_exporting = True
            self.export_status = "Exporting..."
        base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        cache_path = os.path.join(base_dir, "tasks_cache.json")
        if not os.path.exists(cache_path):
            async with self:
                self.is_exporting = False
                self.export_status = "Export failed: no cached tasks yet -- Fetch Tasks first"
            return
        import asyncio
        try:
            out_dir = _resolve_windows_path(LLM_EXPORT_DIR_WINDOWS)
            path, n = await asyncio.to_thread(
                _export_tasks_for_llm, cache_path, out_dir, LLM_EXPORT_FILENAME
            )
            async with self:
                self.is_exporting = False
                self.export_status = f"Exported {n} row(s) to {path}"
        except Exception as e:
            async with self:
                self.is_exporting = False
                self.export_status = f"Export failed: {e}"

    @rx.event(background=True)
    async def export_onenote_notebook(self):
        """Export the 'Primary' OneNote notebook to Markdown + a metadata
        manifest for Copilot grounding (see onenote_export.py -- this just
        drives its plan/per-page functions one page at a time so the UI can
        show live progress, the same way sync_calendar does)."""
        async with self:
            self.is_onenote_exporting = True
            self.onenote_export_status = "Finding notebook..."

        base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        import sys
        if base_dir not in sys.path:
            sys.path.insert(0, base_dir)
        import onenote_export as onenote

        token = get_cached_token()
        if not token:
            async with self:
                self.is_onenote_exporting = False
                self.onenote_export_status = "Export failed: not signed in"
            return
        headers = {"Authorization": f"Bearer {token}"}

        import asyncio
        try:
            out_dir, notebook, plan = await asyncio.to_thread(
                onenote.plan_export, headers, onenote.DEFAULT_NOTEBOOK, None
            )
            nb_folder = onenote._safe_filename(notebook["displayName"], "Notebook")
            manifest_rows = []
            resource_count = 0
            for i, (section_path, section, page) in enumerate(plan, 1):
                async with self:
                    self.onenote_export_status = f"Exporting {i} / {len(plan)}: {page.get('title') or 'Untitled'}"
                row, n_resources = await asyncio.to_thread(
                    onenote.export_one_page, headers, out_dir, nb_folder, section_path, section, page
                )
                row["notebook"] = notebook["displayName"]
                manifest_rows.append(row)
                resource_count += n_resources
            await asyncio.to_thread(onenote.write_manifest, out_dir, manifest_rows)
            async with self:
                self.is_onenote_exporting = False
                self.onenote_export_status = (
                    f"Exported {len(plan)} page(s), {resource_count} resource(s), to {out_dir}"
                )
        except Exception as e:
            async with self:
                self.is_onenote_exporting = False
                self.onenote_export_status = f"Export failed: {e}"

    def force_refresh_tasks(self):
        """Clear cache and force refresh from Graph."""
        base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        for fname in ("tasks_cache.json",):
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
                if data.get("version") != CACHE_VERSION:
                    raise ValueError("stale cache")  # re-query Graph instead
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

            # Source the lists + grouping from the curated group_to_list config,
            # reconciled against the live list enumeration (see resolve_lists).
            id_to_name, list_metadata, all_groups = resolve_lists(headers, base_dir)

            lists_with_tasks = {}
            all_tasks = []
            to_fetch = [(lid, name) for lid, name in id_to_name.items() if name.lower() not in SKIP_LISTS]

            async with self:
                self.total_lists_to_query = len(to_fetch)
                self.lists_queried = 0

            # Fetch every list concurrently in a thread pool so the event loop
            # stays responsive (and a reload can't wedge on a blocked worker).
            # Progress is bumped as each query returns.
            import asyncio
            from concurrent.futures import ThreadPoolExecutor

            loop = asyncio.get_running_loop()
            done = 0
            with ThreadPoolExecutor(max_workers=12) as ex:
                futures = [
                    loop.run_in_executor(ex, _fetch_list_tasks, lid, name, headers)
                    for lid, name in to_fetch
                ]
                for fut in asyncio.as_completed(futures):
                    name, active = await fut
                    lists_with_tasks[name] = active
                    all_tasks.extend(active)
                    done += 1
                    async with self:
                        self.lists_queried = done

            # Export uncompleted tasks (with dates/notes) for the calendar sync.
            # (tasks_by_list.csv used to be written here too, but everything in
            # it is a subset of this file, so it was dropped.)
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

            # Snapshot the full display state so "Fetch Tasks" can restore it instantly.
            try:
                with open(cache_path, 'w') as f:
                    json.dump({
                        "version": CACHE_VERSION,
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
