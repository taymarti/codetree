# Microsoft To-Do board (Reflex)

A [Reflex](https://reflex.dev) web app that pulls your Microsoft To-Do lists/tasks
via Microsoft Graph and shows them as a multi-list, grouped board with a
Microsoft-To-Do-style dark UI. It can also push tasks with dates to your Outlook
calendar.

## What it does

- Signs in with a personal Microsoft account (MSAL) and reads To-Do via Graph.
- Displays lists organized into **groups**, with several view options:
  - select which groups to show
  - **Rows ↔ Columns** (transpose the board)
  - **Fixed height ↔ Fit to content** card sizing
  - **collapse** individual cards, and **hide empty lists**
  - hover a task for details (due date, reminder, importance, notes, sub-tasks)
- Caches a full snapshot so **Fetch Tasks** is instant; **Force Refresh** re-queries
  Graph and then syncs dated tasks to your calendar.
- **Export for LLM** flattens the cached snapshot to a CSV in a OneDrive folder,
  for an AI assistant to read directly.

## Layout

```
todo/                     # the Reflex package
  __init__.py             # exposes index() page + TodoState
  state.py                # TodoState: all data + events (fetch, cache, sync)
  todo.py                 # the UI (sidebar, board, cards, hover details)
  auth.py                 # MSAL token management (sign-in, cached token, exchange)
oauth_server.py           # tiny server on :3001 that handles the OAuth redirect
sync_to_calendar.py       # reads uncompleted_tasks.csv -> creates Outlook events
export_tasks_xlsx.py      # exports open tasks to a detailed .xlsx workbook
onenote_export.py         # OneNote notebook -> Markdown + manifest, for Copilot grounding
grounding_watcher.py      # continuously re-exports To-Do/OneNote deltas to M365 Export
screenshot_to_group_config.py  # OCRs a To-Do sidebar screenshot into group_to_list.csv
group_to_list.csv         # CONFIG (optional): group -> list mapping, order, IDs
rxconfig.py               # Reflex config
requirements.txt
start_all.sh              # launches the app (:3000/:8000) + OAuth server (:3001)
credentials.example.txt   # copy to credentials.txt and fill in (gitignored)
```

Generated at runtime (gitignored): `tasks_cache.json`, `uncompleted_tasks.csv`,
`.msal_token_cache.bin`.

## Groups, and why `group_to_list.csv` exists

Microsoft Graph's `GET /me/todo/lists` is **broken for personal accounts** — it
returns only the "Flagged Emails" system list instead of all of your lists. Graph
also has **no concept of To-Do's list groups**, and exposes **no list/task ordering**.

So the app enumerates lists via `GET /me/todo/lists/delta`, which *does* return
every list, and then fetches each list's tasks by ID (which works fine).

Grouping and ordering are the part Graph can't supply. `group_to_list.csv` is an
optional one-time capture that provides them:

```
groupNo,groupName,groupNameNormalized,listNo,displayName,displayNameNormalized,id
```

`displayName` only has to get close: on every load, state.py matches each row
against the live list enumeration by name with any emoji/icon prefix ignored
(`displayNameNormalized`, and the matching `groupNameNormalized`, are exactly
that stripped form — kept as real columns in case something else wants them,
though matching itself is done on the fly). Once matched, the row's `id` is
filled in *and* its `displayName` is overwritten with the live list's exact
current name, emoji and all — so a screenshot's necessarily emoji-stripped
guess (OCR can't read them reliably) never lingers as what's actually shown in
the UI, and a list renamed in To-Do picks up the new name on the next load
too. Both changes are written back to the CSV, so it self-heals in place.

**Without that file, every list is placed in a single "All Lists" group, ordered
by name** — which is the current state, since the old mapping went stale. Drop a
fresh `group_to_list.csv` next to `rxconfig.py` and real groups come back; any
list the file doesn't cover is swept into an "Unknown" group so nothing vanishes.
A list in the file whose ID is no longer live has been deleted in To-Do, and is
dropped. (The historical `group_to_list.csv.csv` spelling is still accepted.)

A row's `listNo` can be `-1` for a list that has no group of its own in the
native UI (e.g. "Capture", a personal inbox list) but should still render
under a specific group — see `SPECIAL_LIST_OVERRIDES` below.

### Rebuilding it from a screenshot

`screenshot_to_group_config.py` OCRs a screenshot of the To-Do sidebar (the
native app's group/list panel — see `groups_and_lists_screenshot.png` for the
expected look) and writes `group_to_list.csv` from it, so you never have to
hand-transcribe the mapping. The panel can render in several side-by-side
columns purely to fit the screen; the script reads it as the one long list it
actually is, using indentation to tell group headers (first level) from list
names (second level) and discarding icons, chevrons, and the little unread-count
badges.

```bash
.venv/bin/python screenshot_to_group_config.py [image.png] [--dry-run]
```

Requires the `tesseract-ocr` system package (`apt install tesseract-ocr` /
`brew install tesseract`) in addition to the pip requirements below.

This is OCR-driven, not a real parser, so **always review the printed tree
against the screenshot before trusting it** — a decorative icon glued onto the
front of a word occasionally survives as a stray character or two (flagged
inline as `<-- CHECK: ...`), and OCR misreads on the word itself (a "Retums"
for "Returns") won't be caught automatically; state.py's own reconciliation
matches ignoring an emoji/icon *prefix* only, so a misspelling elsewhere in
the name will still fail to match and needs a manual fix in the CSV. Use
`--dry-run` to preview without writing. Re-running after a fresh screenshot
carries over any `id` already resolved for a list whose name hasn't changed,
so you don't lose prior backfills.

`SPECIAL_LIST_OVERRIDES` in the script handles the rare list that renders at
group indentation with nothing indented under it (indistinguishable from an
empty group by pixel position alone) but is really an ordinary list — e.g.
"Capture", To-Do's personal inbox list. It's a small dict of
normalized-name → target-group; add an entry there if another one turns up.

## How tasks are fetched

Every refresh is a **full query**, never a delta against a previous sync: each
list's `/tasks` collection is paged through to the end via `@odata.nextLink`, and
only tasks that aren't completed are kept. The one cached thing is the rendered
snapshot in `tasks_cache.json` (see **Fetch Tasks** below); it carries a version
stamp, so a snapshot from an older build is discarded rather than restored.

## Keeping the M365 Export folder fresh automatically

`grounding_watcher.py` runs forever (a plain polling loop, `Ctrl+C` to stop),
re-exporting only what changed in To-Do and OneNote since the last cycle:

```bash
.venv/bin/python grounding_watcher.py [--interval SECONDS] [--notebook NAME] [--once]
```

Every cycle is narrated to the console: when it starts checking each side, what
it detects and how it's handling it (e.g. "detected task X just completed --
backfilling to OneNote"), a per-cycle summary of what changed, and an explicit
"waiting Ns until the next check (~HH:MM:SS)" between cycles -- nothing happens
silently.

There's no push mechanism available here -- Graph's change-notification
webhooks need a public HTTPS endpoint, which a local desktop process behind
NAT doesn't have -- so this polls (every 5 minutes by default). What "delta"
actually means differs by source, since Graph doesn't offer the same
primitives for both:

- **To-Do** genuinely supports delta queries per list
  (`/todo/lists/{id}/tasks/delta`). The first call for a list returns
  everything and a `deltaLink`; every call after that returns only what
  changed -- often nothing. Bootstrap and incremental update are the same
  code path for this reason.
- **OneNote has no delta API.** The substitute is polling each page's cheap
  `lastModifiedDateTime` (metadata only, no content fetch) and diffing
  against what was recorded last cycle -- a new or genuinely-changed page is
  the only kind that triggers the expensive part (content + resource
  downloads + Markdown conversion).

It's a standalone process, not a thread inside the Reflex app, so it keeps
running whether or not the Todo board is open -- deliberately, since Reflex's
dev server restarts itself on file changes (including ones this project
writes at runtime), which would make a daemon tied to it fragile.

State (delta links, last-seen task/page snapshots) persists to
`.grounding_watcher_state/*.json` next to the script, so restarting the
watcher doesn't force a full re-export -- only a first-ever run does that,
since there's nothing to diff against yet. A write into the Copilot
Grounding folder that fails (a transient OneDrive-sync lock, or a file open
elsewhere) is retried on every future cycle until it succeeds, rather than
silently dropped.

### Side effects on every To-Do delta cycle

Beyond exporting, each cycle also does three things, in order, before the
M365 Export CSV/manifest get (re)written:

1. **Export filter** -- a list not explicitly mapped in `group_to_list.csv`
   (swept into "Unknown"/"All Lists") is still tracked and still
   participates in 2 and 3 below, just never written to
   `todo_tasks_export.csv`.
2. **Calendar sync** -- every new or updated *active* task goes through
   `sync_to_calendar.py`'s own event logic (the same code the Todo board's
   own **Sync to Calendar** button uses).
3. **OneNote backfill** -- a task the watcher had already seen tracked as
   active, now observed completed (and completed on/after
   `ONENOTE_BACKFILL_CUTOFF` in the script -- a second guard against
   backfilling historical completions the very first time a list's delta
   bootstraps), gets a new OneNote page: title = task title, body = notes +
   a ☐/☑ subtask checklist. Its list is matched against existing section
   names ignoring emoji (substring match either way); no match creates a
   new section -- named after the list, emoji stripped -- under section
   group `(19) Other`, or at the notebook's top level if even that group
   can't be found (move it by hand in that case). A title collision in the
   target section gets " 2", " 3", etc. Verified live end to end, including
   both the existing-section and create-new-section paths, and the
   duplicate-title suffix.

Because this runs before the OneNote poll in the same cycle, a page just
backfilled from a completed task is picked up as an ordinary new page by
that same cycle's OneNote export -- no special-casing needed there.

Known gap: a OneNote page *moved* to a different section without its content
changing might not update its `lastModifiedDateTime`, in which case the move
itself won't be noticed.

## Setup

```bash
cd proj/app/todo
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

cp credentials.example.txt credentials.txt   # then fill in your Azure app values
```

`credentials.txt` (gitignored) holds your Azure app registration values:

```
AZURE_CLIENT_ID=...
AZURE_TENANT_ID=consumers        # personal Microsoft accounts
AZURE_CLIENT_SECRET=...          # only if your app is a confidential client
```

Scopes used (see `GRAPH_SCOPES` in `todo/auth.py`, the single source of truth —
`oauth_server.py`'s sign-in link derives its scope string from the same list):
`Tasks.ReadWrite Calendars.ReadWrite User.Read Mail.Send Notes.ReadWrite`.
Nothing shipped here currently writes to To-Do tasks themselves (the watcher
only reads them, via delta, to drive the calendar sync and OneNote backfill);
`Tasks.ReadWrite` over `.Read` is just what's actually granted on the Entra
app registration today.

`Notes.ReadWrite` is for `onenote_export.py` and `grounding_watcher.py`'s
OneNote backfill (creating pages/sections for completed tasks needs write
access, not just `Notes.Read`) — after adding/changing a scope in the Entra
app registration's API permissions, delete `.msal_token_cache.bin` and sign
in again so it actually gets consented to; a cached token from before won't
silently pick it up.

## Run

```bash
./start_all.sh
```

Then open http://localhost:3000, click **Fetch Tasks**, and select groups in the
sidebar. First time you'll sign in via the link on the page (handled by the OAuth
server on :3001); after that a cached token keeps you signed in.

- **Fetch Tasks** — instant; restores the last cached snapshot (falls back to Graph
  if there's no cache).
- **Force Refresh** — re-queries Graph for every list, then syncs dated tasks to your
  Outlook calendar.
- **Export for LLM** — writes `todo_tasks_export.csv` to the OneDrive M365 Export
  folder (`LLM_EXPORT_DIR_WINDOWS` in state.py; translated to `/mnt/c/...` under WSL --
  the same folder `onenote_export.py` writes to), one row per (group, list, task,
  subtask) from the last cached snapshot — a task with no subtasks still gets one
  row, with the subtask columns blank. Raw Graph
  enums and ISO timestamps throughout, since it's meant for an LLM to read rather
  than a person, though it's still one fact per row and headed, so it's easy enough
  to eyeball.
