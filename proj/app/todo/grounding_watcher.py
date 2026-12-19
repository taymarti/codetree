#!/usr/bin/env python
"""Continuously watch To-Do and OneNote for changes, re-exporting deltas to
the M365 Export OneDrive folder.

Why polling, not push: Microsoft Graph change notifications (webhooks)
require a publicly reachable HTTPS endpoint, which a local desktop process
behind NAT doesn't have. Polling on a plain, un-hurried interval is the
realistic option here, so that's what this does -- a synchronous loop, not
asyncio, since there's nothing in a poll cycle that benefits from
concurrency and it matches the rest of this project's style.

Why a standalone process, not a thread inside the Reflex app: this needs to
keep running regardless of whether the Todo board UI is open, and Reflex's
dev server restarts itself on file changes (including the ones this project
writes at runtime) -- tying a long-running daemon's lifetime to that would be
fragile. Run this alongside the app (or on its own) and leave it running.

How the "delta" part actually works, since To-Do and OneNote don't offer the
same primitives:

- To-Do: Microsoft Graph genuinely supports delta queries per list
  (`/todo/lists/{id}/tasks/delta`). The first call for a list returns every
  current task and a deltaLink; every call after that, using the saved
  deltaLink, returns only what changed (added/edited tasks in full, removed
  ones flagged `@removed`) -- often nothing at all. Bootstrap and incremental
  update are the same code path here, which is why there's no separate
  "first run" branch for To-Do.
- OneNote: Graph has no delta endpoint for notebooks/sections/pages -- never
  has. The substitute is polling each page's cheap `lastModifiedDateTime`
  (from the metadata-only pages listing, no content fetch) and diffing
  against what was recorded last cycle; only a new or genuinely-changed page
  triggers the expensive part (content + resource downloads + Markdown
  conversion). A page present before but missing now is treated as deleted
  and its exported file removed.

Known gap: a OneNote page that's *moved* to a different section without its
content changing might not update its lastModifiedDateTime, in which case
this won't notice the move. Everything else (new/edited/deleted) is handled.

State (delta links, last-seen task/page snapshots) persists to
.grounding_watcher_state/*.json next to this script, so restarting the
watcher doesn't force a full re-export -- only a first-ever run does that,
unavoidably, since there's nothing to diff against yet.

Beyond exporting, each To-Do delta cycle also drives three side effects,
in this order, before the M365 Export CSV/manifest exports run:

1. Grounding export filter: a list not explicitly mapped in
   group_to_list.csv (i.e. swept into the "Unknown"/"All Lists" catch-all)
   is still tracked and still participates in 2 and 3 below, but never
   written to todo_tasks_export.csv.
2. Calendar sync: every new or updated *active* task (anything a delta
   response returns, by definition -- an unchanged task is simply absent)
   is pushed through sync_to_calendar.py's own event logic, the same code
   the Todo board's "Sync to Calendar" button uses.
3. OneNote backfill: a task that *this watcher had already seen tracked as
   active* and now observes marked completed (and completed on/after
   ONENOTE_BACKFILL_CUTOFF, as a second guard against backfilling historical
   completions on a fresh delta bootstrap) gets a new OneNote page. Its list
   name is matched against existing section names (ignoring emoji, via
   substring match either way); no match creates a new section -- named
   after the list, emoji stripped -- under ONENOTE_FALLBACK_SECTION_GROUP,
   or at the notebook's top level if even that section group can't be found.
   A title collision in the target section gets " 2", " 3", etc. Because
   this runs before poll_onenote in the same cycle, a freshly backfilled
   page is picked up as an ordinary "new page" by the very same cycle's
   OneNote export.

Usage:
    .venv/bin/python grounding_watcher.py [--interval SECONDS] [--notebook NAME] [--once]
"""
import argparse
import json
import os
import shutil
import sys
import time
import traceback

import requests

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE_DIR)

from todo.auth import get_cached_token  # noqa: E402
from todo.state import (  # noqa: E402
    DEFAULT_GROUP, GRAPH_API_BASE, SKIP_LISTS, UNKNOWN_GROUP, LLM_EXPORT_DIR_WINDOWS,
    LLM_EXPORT_FILENAME, _annotate_task, _norm_list_name, _resolve_windows_path,
    build_llm_export_rows, resolve_lists, write_csv_rows,
)
import onenote_export as onenote  # noqa: E402
import sync_to_calendar as cal  # noqa: E402

STATE_DIR = os.path.join(BASE_DIR, ".grounding_watcher_state")
TODO_STATE_PATH = os.path.join(STATE_DIR, "todo.json")
ONENOTE_STATE_PATH = os.path.join(STATE_DIR, "onenote.json")
DEFAULT_INTERVAL = 300  # 5 min -- delta calls are cheap, but there's no need to hurry

# A task completed before this is never backfilled to OneNote, even though it
# still (correctly) drops out of the exported CSV -- without this, the very
# first delta bootstrap of a list (which returns every current task,
# completed ones included) would backfill the user's entire historical
# archive of already-done tasks. Only a task this watcher had *already seen
# tracked as active* and then observed flip to completed is ever a
# candidate; this date is a second, independent guard against that scenario.
ONENOTE_BACKFILL_CUTOFF = "2026-09-19T00:00:00Z"

# Where a completed task backfills to when its list doesn't match any
# existing OneNote section by name.
ONENOTE_FALLBACK_SECTION_GROUP = "(19) Other"


def _load_json(path: str, default):
    if os.path.exists(path):
        try:
            with open(path) as f:
                return json.load(f)
        except Exception:
            print(f"[Watcher] WARNING: couldn't read {path}, starting fresh from here")
    return default


def _save_json(path: str, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(data, f)
    os.replace(tmp, path)  # avoid a half-written state file if killed mid-write


# ---------------------------------------------------------------------------
# To-Do: real Graph delta, per list
# ---------------------------------------------------------------------------

def _fetch_list_delta(list_id: str, headers: dict, delta_link: str = None):
    """Walk one list's /tasks/delta to completion.

    Returns (tasks, removed_ids, new_delta_link) where tasks is
    {task_id: annotated_task_dict} for anything added or changed. A stale
    saved deltaLink (Graph returns 410 Gone after long enough inactivity)
    transparently restarts fresh for this list -- the caller doesn't need to
    know that happened, since a fresh delta call returns everything current
    anyway, which is exactly the right recovery.
    """
    def walk(start_url):
        url, params = start_url, {"$expand": "checklistItems"}
        tasks, removed = {}, []
        for _ in range(500):  # safety bound
            resp = requests.get(url, headers=headers, params=params, timeout=30)
            if resp.status_code == 429:
                time.sleep(float(resp.headers.get("Retry-After", 1)) or 1)
                continue
            if resp.status_code == 410:
                return None
            if resp.status_code != 200:
                raise RuntimeError(f"HTTP {resp.status_code}: {resp.text[:200]}")
            data = resp.json()
            for t in data.get("value", []):
                if "@removed" in t:
                    removed.append(t["id"])
                else:
                    tasks[t["id"]] = _annotate_task(t)
            url = data.get("@odata.nextLink")
            if not url:
                return tasks, removed, data.get("@odata.deltaLink")
        raise RuntimeError("delta pagination didn't terminate")

    result = walk(delta_link or f"{GRAPH_API_BASE}/me/todo/lists/{list_id}/tasks/delta")
    if result is None:  # stale deltaLink -- restart fresh for this one list
        result = walk(f"{GRAPH_API_BASE}/me/todo/lists/{list_id}/tasks/delta")
    if result is None:
        raise RuntimeError("delta fetch failed even on a fresh start")
    return result


def _completed_recently(task: dict) -> bool:
    completed = (task.get("completedDateTime") or {}).get("dateTime", "")
    # Both sides are zero-padded ISO-ish strings ("2026-09-19T14:30:00.0000000"
    # vs "2026-09-19T00:00:00Z"); lexicographic comparison is safe up to the
    # point where the two formats start to differ, which is always after the
    # comparison has already been decided.
    return bool(completed) and completed >= ONENOTE_BACKFILL_CUTOFF


def _find_matching_section(headers: dict, notebook_id: str, list_name: str):
    """First section anywhere in the notebook whose name matches list_name,
    ignoring emoji/symbol prefixes on either side, via exact or substring
    match in either direction ("up to a substring match to avoid emoji
    issues," per the spec)."""
    norm_list = _norm_list_name(list_name)
    if not norm_list:
        return None
    for _section_path, section in onenote.walk_sections(headers, notebook_id):
        norm_section = _norm_list_name(section.get("displayName", ""))
        if norm_section and (norm_list == norm_section
                              or norm_list in norm_section or norm_section in norm_list):
            return section
    return None


def _unique_page_title(headers: dict, section_id: str, title: str) -> str:
    """title, or "title 2" / "title 3" / ... -- whichever isn't already a page
    title in this section (case-insensitive)."""
    existing = {(p.get("title") or "").strip().lower() for p in onenote.list_pages(headers, section_id)}
    if title.strip().lower() not in existing:
        return title
    n = 2
    while f"{title} {n}".strip().lower() in existing:
        n += 1
    return f"{title} {n}"


def _fetch_task_attachments(headers: dict, list_id: str, task_id: str) -> list:
    """A task's file attachments, content included. The listing endpoint
    only gives metadata (name/size/contentType) -- content needs a separate
    $value fetch per attachment, confirmed against the real API rather than
    assumed. Returns [{"name", "contentType", "content": bytes}, ...];
    best-effort, so one failed download doesn't lose the rest."""
    base = f"{GRAPH_API_BASE}/me/todo/lists/{list_id}/tasks/{task_id}/attachments"
    resp = requests.get(base, headers=headers, timeout=30)
    if resp.status_code != 200:
        return []
    out = []
    for meta in resp.json().get("value", []):
        try:
            content_resp = requests.get(f"{base}/{meta['id']}/$value", headers=headers, timeout=30)
            content_resp.raise_for_status()
            out.append({
                "name": meta.get("name") or "attachment",
                "contentType": meta.get("contentType") or "application/octet-stream",
                "content": content_resp.content,
            })
        except Exception as e:
            print(f"[Watcher][OneNote] couldn't download attachment {meta.get('name')!r}: {e}")
    return out


def _task_page_html(title: str, task: dict, attachments: list = None) -> tuple:
    """A OneNote page body for a backfilled task: notes, subtasks as a
    checklist, due date/importance, then any attachments -- images embedded
    inline, everything else as a named file link. Returns (html, parts),
    where parts is {part_name: (content_type, bytes)} for
    create_page_with_parts; empty when there are no attachments, in which
    case the plain create_page path is used instead.
    """
    import html as html_lib
    esc = html_lib.escape

    # No explicit heading here -- OneNote already displays the page's <title>
    # prominently on its own, and export_one_page (the shared export path,
    # used for every page including this one) always prepends "# {title}" to
    # what it writes, so an extra one here would just show up twice.
    body = []
    notes = (task.get("notes") or (task.get("body") or {}).get("content") or "").strip()
    for para in notes.split("\n"):
        para = para.strip()
        if para:
            body.append(f"<p>{esc(para)}</p>")

    items = task.get("checklistItems") or []
    if items:
        body.append("<p><b>Subtasks</b></p><ul>")
        for c in items:
            mark = "☑" if c.get("isChecked") else "☐"  # ☑ / ☐
            body.append(f"<li>{mark} {esc(c.get('displayName') or '')}</li>")
        body.append("</ul>")

    due = (task.get("dueDateTime") or {}).get("dateTime", "")
    if due:
        body.append(f"<p><i>Due: {esc(due)}</i></p>")
    importance = task.get("importance")
    if importance and importance != "normal":
        body.append(f"<p><i>Importance: {esc(importance)}</i></p>")

    parts = {}
    if attachments:
        body.append("<p><b>Attachments</b></p>")
        for i, a in enumerate(attachments):
            part_name = f"attachment{i}"
            parts[part_name] = (a["contentType"], a["content"])
            if a["contentType"].startswith("image/"):
                body.append(f'<img src="name:{part_name}" alt="{esc(a["name"])}" />')
            else:
                body.append(f'<p><object data-attachment="{esc(a["name"])}" '
                            f'type="{esc(a["contentType"])}" data="name:{part_name}" /></p>')

    html_content = (f"<!DOCTYPE html><html><head><title>{esc(title)}</title></head>"
                    f"<body>{''.join(body)}</body></html>")
    return html_content, parts


def backfill_task_to_onenote(headers: dict, notebook_id: str, list_id: str, list_name: str, task: dict):
    """Create a OneNote page for a just-completed task, per the placement
    algorithm: match the task's list to an existing section by name (ignoring
    emoji); if none matches, create a new section -- named after the list,
    emoji stripped -- under ONENOTE_FALLBACK_SECTION_GROUP, or at the
    notebook's top level if even that section group can't be found (rather
    than fail the backfill outright; the user relocates it by hand in that
    case). Includes the task's own file attachments/images, downloaded and
    embedded (images inline, everything else as a named attachment link).
    Returns the created page's dict.
    """
    section = _find_matching_section(headers, notebook_id, list_name)
    if section is None:
        new_name = onenote._strip_emoji_prefix(list_name) or "Untitled List"
        target_group = onenote.find_section_group(headers, notebook_id, ONENOTE_FALLBACK_SECTION_GROUP)
        if target_group:
            section = onenote.create_section(headers, "sectionGroups", target_group["id"], new_name)
            print(f"[Watcher][OneNote] created section {new_name!r} under "
                  f"{ONENOTE_FALLBACK_SECTION_GROUP!r} (no section matched list {list_name!r})")
        else:
            section = onenote.create_section(headers, "notebooks", notebook_id, new_name)
            print(f"[Watcher][OneNote] WARNING: couldn't find section group "
                  f"{ONENOTE_FALLBACK_SECTION_GROUP!r} -- created section {new_name!r} at the "
                  f"notebook's top level; move it into place by hand")

    title = task.get("title") or "Untitled Task"
    final_title = _unique_page_title(headers, section["id"], title)
    attachments = _fetch_task_attachments(headers, list_id, task["id"]) if task.get("hasAttachments") else []
    html_content, parts = _task_page_html(final_title, task, attachments)
    if parts:
        page = onenote.create_page_with_parts(headers, section["id"], html_content, parts)
    else:
        page = onenote.create_page(headers, section["id"], html_content)
    print(f"[Watcher][OneNote] backfilled completed task -> page {final_title!r} "
          f"in section {section.get('displayName')!r}"
          + (f" ({len(attachments)} attachment(s))" if attachments else ""))
    return page


def sync_task_to_calendar(token: str, task: dict, list_name: str):
    """Push one new/updated task to Outlook Calendar via the same logic
    sync_to_calendar.py / the Todo board's own Sync to Calendar button use --
    reused as-is rather than reimplemented, so behavior (date-range parsing
    in notes, all-day handling, dedup by task id) stays identical everywhere."""
    task_dict = {
        "task_name": task.get("title", ""),
        "task_notes": task.get("notes", "") or (task.get("body") or {}).get("content", ""),
        "task_reminder_date_time": (task.get("reminderDateTime") or {}).get("dateTime", ""),
        "task_due_date_time": (task.get("dueDateTime") or {}).get("dateTime", ""),
        "list_name": list_name,
        "task_id": task.get("id", ""),
    }
    if not (task_dict["task_due_date_time"] or task_dict["task_reminder_date_time"]):
        print(f"[Watcher][Calendar] skipping {task_dict['task_name']!r} -- no due/reminder date")
        return  # create_or_update_event requires one of these; nothing to do
    try:
        ok, message, _ = cal.create_or_update_event(token, task_dict, dry_run=False)
        print(f"[Watcher][Calendar] {'synced' if ok else 'sync failed'}: "
              f"{task_dict['task_name']!r} -- {message}")
    except Exception as e:
        print(f"[Watcher][Calendar] WARNING: sync failed for {task_dict['task_name']!r}: {e}")


def poll_todo(watcher_state: dict, headers: dict, token: str, base_dir: str, notebook_name: str) -> bool:
    """Delta-poll every configured list; re-render the LLM export CSV if
    anything actually changed. Returns whether it did."""
    id_to_name, list_metadata, _ = resolve_lists(headers, base_dir)
    to_fetch = {lid: name for lid, name in id_to_name.items() if name.lower() not in SKIP_LISTS}

    todo_state = watcher_state.setdefault("todo", {})
    delta_links = todo_state.setdefault("list_delta_links", {})
    tasks_by_id = todo_state.setdefault("tasks", {})       # task_id -> annotated task
    task_list_of = todo_state.setdefault("task_list", {})  # task_id -> owning list_id
    changed = False
    just_completed = []  # (list_name, list_id, task) -- for OneNote backfill
    active_changes = []  # (list_name, task) -- for calendar sync

    # A list deleted in To-Do since last cycle: drop its delta link and tasks.
    for lid in (set(delta_links) | set(task_list_of.values())) - set(to_fetch):
        delta_links.pop(lid, None)
        for tid in [t for t, owner in task_list_of.items() if owner == lid]:
            tasks_by_id.pop(tid, None)
            task_list_of.pop(tid, None)
            changed = True

    for lid, name in to_fetch.items():
        try:
            new_tasks, removed_ids, new_delta_link = _fetch_list_delta(lid, headers, delta_links.get(lid))
        except Exception as e:
            print(f"[Watcher][Todo] {name!r}: {e}")
            continue
        for tid, t in new_tasks.items():
            was_active = tid in tasks_by_id
            task_list_of[tid] = lid
            if t.get("status") == "completed":
                # Only a task *this watcher already had tracked as active* --
                # i.e. a real transition seen happen, not a historical
                # completed task surfacing on a first-ever delta bootstrap --
                # and completed recently enough is a backfill candidate.
                if was_active and _completed_recently(t):
                    just_completed.append((name, lid, t))
                tasks_by_id.pop(tid, None)  # the export only ever tracks active tasks
            else:
                # Everything delta returns is by definition new-or-changed
                # (an unchanged task is simply absent from the response), so
                # every active entry here is a "task update or new task."
                active_changes.append((name, t))
                tasks_by_id[tid] = t
            changed = True
        for tid in removed_ids:
            tasks_by_id.pop(tid, None)
            task_list_of.pop(tid, None)
            changed = True
        if new_delta_link:
            delta_links[lid] = new_delta_link

    # Special-case processing (calendar sync, OneNote backfill) happens here,
    # before the M365 Export CSV export below -- so a task just
    # completed this cycle has already produced its OneNote page by the time
    # poll_onenote runs right after this function returns, and picks that
    # page up as a normal "new page" on the very same cycle.
    for list_name, task in active_changes:
        print(f"[Watcher][Todo] detected new/updated task {task.get('title')!r} "
              f"on {list_name!r} -- checking for a calendar sync")
        sync_task_to_calendar(token, task, list_name)

    if just_completed:
        print(f"[Watcher][Todo] detected {len(just_completed)} task(s) just completed -- "
              f"backfilling to OneNote")
        try:
            notebook = onenote.find_notebook(headers, notebook_name)
        except Exception as e:
            notebook = None
            print(f"[Watcher][OneNote] couldn't backfill completed task(s) -- "
                  f"notebook lookup failed: {e}")
        for list_name, list_id, task in just_completed:
            if notebook is None:
                break
            print(f"[Watcher][OneNote] handling completed task {task.get('title')!r} "
                  f"(from {list_name!r})...")
            try:
                backfill_task_to_onenote(headers, notebook["id"], list_id, list_name, task)
            except Exception as e:
                print(f"[Watcher][OneNote] WARNING: backfill failed for "
                      f"{task.get('title')!r}: {e}")

    # Same reasoning as OneNote's manifest_dirty: a write into the OneDrive
    # folder can hit a transient lock while it's mid-sync, so track whether
    # the CSV is known stale separately from "did anything change this
    # cycle," and keep retrying on every subsequent cycle until it lands.
    if changed:
        todo_state["export_dirty"] = True
    if todo_state.get("export_dirty"):
        # Only a list explicitly mapped in group_to_list.csv (i.e. not swept
        # into the Unknown/All-Lists catch-all) is exported -- an unmapped
        # list's tasks are still tracked above (delta/backfill/calendar sync
        # all still apply to them), just never written to the grounding CSV.
        exportable = {name for name in to_fetch.values()
                      if list_metadata.get(name, {}).get("groupName") not in (UNKNOWN_GROUP, DEFAULT_GROUP)}
        lists_with_tasks = {name: [] for name in exportable}
        for tid, t in tasks_by_id.items():
            name = to_fetch.get(task_list_of.get(tid))
            if name in lists_with_tasks:
                lists_with_tasks[name].append(t)
        rows = build_llm_export_rows(list_metadata, lists_with_tasks)
        out_dir = _resolve_windows_path(LLM_EXPORT_DIR_WINDOWS)
        try:
            path = write_csv_rows(rows, out_dir, LLM_EXPORT_FILENAME)
            todo_state["export_dirty"] = False
            print(f"[Watcher][Todo] changed -> wrote {len(rows) - 1} row(s) to {path}")
        except Exception as e:
            print(f"[Watcher][Todo] WARNING: export write failed ({e}); will retry next cycle")
    return changed


# ---------------------------------------------------------------------------
# OneNote: no delta API -- poll cheap metadata, diff by lastModifiedDateTime
# ---------------------------------------------------------------------------

DELETE_AFTER_MISSING_CYCLES = 3  # see the note by missing_streaks below


def poll_onenote(watcher_state: dict, headers: dict, notebook_name: str, out_dir: str) -> bool:
    """Poll page metadata for one notebook; export only new/changed pages,
    remove files for pages confirmed deleted. Returns whether anything changed."""
    onenote_state = watcher_state.setdefault("onenote", {"pages": {}})
    pages_state = onenote_state.setdefault("pages", {})  # page_id -> manifest row (incl. last_modified)
    # A page absent from one cycle's listing isn't necessarily deleted -- Graph
    # can return an incomplete listing under load (observed directly: a
    # notebook enumeration returned 10 fewer pages than a moment before, for
    # one cycle, with nothing actually deleted). Require a page to be missing
    # for several *consecutive* cycles before treating it as a real deletion,
    # so one flaky listing doesn't delete real exported files.
    missing_streaks = onenote_state.setdefault("missing_streaks", {})  # page_id -> consecutive miss count

    try:
        out_dir, notebook, plan = onenote.plan_export(headers, notebook_name, out_dir)
    except Exception as e:
        print(f"[Watcher][OneNote] couldn't enumerate {notebook_name!r}: {e}")
        return False

    nb_folder = onenote._safe_filename(notebook["displayName"], "Notebook")
    seen_ids = set()
    changed = False

    for section_path, section, page in plan:
        pid = page["id"]
        title = page.get("title") or "Untitled"
        seen_ids.add(pid)
        missing_streaks.pop(pid, None)  # seen again -- any prior miss streak was a false alarm
        last_mod = page.get("lastModifiedDateTime", "")
        prev = pages_state.get(pid)
        if prev and prev.get("last_modified") == last_mod:
            continue  # unchanged -- skip the expensive content fetch entirely

        # Overwrite this page's own prior file in place rather than letting
        # export_one_page's usual dedup logic mistake "a file already exists
        # at the natural path" (namely, our own previous export of this same
        # page) for a title collision with some *other* page -- that would
        # otherwise pick up a needless "(2)" suffix on every single update.
        # A renamed page is the one exception: give it a fresh path (and
        # clean up the old file) so the filename doesn't go stale relative
        # to the new title, and so it can't collide with a different page
        # that already legitimately owns the new title's natural path.
        reuse_path = None
        if prev and prev.get("relative_path"):
            if prev.get("page_title") == title:
                reuse_path = prev["relative_path"]
            else:
                old_full = os.path.join(out_dir, prev["relative_path"])
                if os.path.exists(old_full):
                    os.remove(old_full)
                shutil.rmtree(os.path.splitext(old_full)[0] + "_resources", ignore_errors=True)

        if reuse_path:
            # Clear the old resources folder first so a removed/replaced
            # image doesn't linger as an orphan after re-export.
            old_resources = os.path.splitext(os.path.join(out_dir, reuse_path))[0] + "_resources"
            shutil.rmtree(old_resources, ignore_errors=True)

        try:
            row, _ = onenote.export_one_page(headers, out_dir, nb_folder, section_path, section, page,
                                              existing_relative_path=reuse_path)
        except Exception as e:
            print(f"[Watcher][OneNote] failed to export {page.get('title')!r}: {e}")
            continue
        row["notebook"] = notebook["displayName"]
        pages_state[pid] = row
        changed = True
        print(f"[Watcher][OneNote] {'updated' if prev else 'new'}: {row['page_title']}")

    for pid in list(pages_state):
        if pid in seen_ids:
            continue
        missing_streaks[pid] = missing_streaks.get(pid, 0) + 1
        title = pages_state[pid].get("page_title")
        if missing_streaks[pid] < DELETE_AFTER_MISSING_CYCLES:
            print(f"[Watcher][OneNote] {title!r} missing from this listing "
                  f"({missing_streaks[pid]}/{DELETE_AFTER_MISSING_CYCLES}) -- confirming before removing")
            continue
        info = pages_state.pop(pid)
        missing_streaks.pop(pid, None)
        md_path = os.path.join(out_dir, info.get("relative_path", ""))
        if os.path.exists(md_path):
            os.remove(md_path)
        shutil.rmtree(os.path.splitext(md_path)[0] + "_resources", ignore_errors=True)
        changed = True
        print(f"[Watcher][OneNote] removed (missing for {DELETE_AFTER_MISSING_CYCLES} consecutive "
              f"cycles, treating as deleted in OneNote): {title}")

    # The manifest write is tracked as its own "dirty" flag, separate from
    # `changed`, so a write failure (OneDrive holding a brief exclusive lock
    # on a file it's mid-syncing is the realistic case -- individual page
    # files in the same folder can write fine while this one is momentarily
    # locked) gets retried on every future cycle -- even a quiet one with no
    # other changes -- until it actually succeeds, instead of the manifest
    # silently drifting out of sync with pages_state forever.
    if changed:
        onenote_state["manifest_dirty"] = True
    if onenote_state.get("manifest_dirty"):
        try:
            onenote.write_manifest(out_dir, list(pages_state.values()))
            onenote_state["manifest_dirty"] = False
            print(f"[Watcher][OneNote] manifest updated -- {len(pages_state)} page(s) tracked")
        except Exception as e:
            print(f"[Watcher][OneNote] WARNING: manifest write failed ({e}); will retry next cycle")
    return changed


def run_cycle(state: dict, notebook_name: str) -> tuple:
    """One full poll cycle. Returns (todo_changed, onenote_changed). Each half
    is independently try/excepted so a To-Do failure doesn't skip OneNote."""
    token = get_cached_token()
    if not token:
        print("[Watcher] no Graph token -- sign in via the app; will retry next cycle")
        return False, False
    headers = {"Authorization": f"Bearer {token}"}

    todo_changed = onenote_changed = False
    print("[Watcher] checking To-Do for changes...")
    try:
        todo_changed = poll_todo(state, headers, token, BASE_DIR, notebook_name)
    except Exception:
        print("[Watcher] Todo poll cycle failed:")
        traceback.print_exc()
    print("[Watcher] checking OneNote for changes...")
    try:
        onenote_out_dir = _resolve_windows_path(onenote.EXPORT_DIR_WINDOWS)
        onenote_changed = poll_onenote(state, headers, notebook_name, onenote_out_dir)
    except Exception:
        print("[Watcher] OneNote poll cycle failed:")
        traceback.print_exc()

    _save_json(TODO_STATE_PATH, state["todo"] if "todo" in state else {})
    _save_json(ONENOTE_STATE_PATH, state["onenote"] if "onenote" in state else {})
    return todo_changed, onenote_changed


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--interval", type=int, default=DEFAULT_INTERVAL,
                    help=f"seconds between poll cycles (default: {DEFAULT_INTERVAL})")
    ap.add_argument("--notebook", default=onenote.DEFAULT_NOTEBOOK,
                    help=f"OneNote notebook to watch (default: {onenote.DEFAULT_NOTEBOOK!r})")
    ap.add_argument("--once", action="store_true",
                    help="run a single poll cycle and exit, instead of looping forever")
    args = ap.parse_args()

    state = {
        "todo": _load_json(TODO_STATE_PATH, {}),
        "onenote": _load_json(ONENOTE_STATE_PATH, {}),
    }

    print(f"[Watcher] starting -- polling every {args.interval}s "
          f"({'single cycle' if args.once else 'forever, Ctrl+C to stop'})")
    while True:
        now = time.strftime("%H:%M:%S")
        print(f"[Watcher] {now} starting poll cycle...")
        todo_changed, onenote_changed = run_cycle(state, args.notebook)
        now = time.strftime("%H:%M:%S")
        if todo_changed or onenote_changed:
            parts = []
            if todo_changed:
                parts.append("To-Do")
            if onenote_changed:
                parts.append("OneNote")
            print(f"[Watcher] {now} cycle complete -- changes found and handled in: {', '.join(parts)}")
        else:
            print(f"[Watcher] {now} cycle complete -- no changes")
        if args.once:
            break
        next_at = time.strftime("%H:%M:%S", time.localtime(time.time() + args.interval))
        print(f"[Watcher] waiting {args.interval}s until the next check (~{next_at})...")
        time.sleep(args.interval)


if __name__ == "__main__":
    main()
