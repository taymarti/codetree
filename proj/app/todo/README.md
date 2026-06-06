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

## Layout

```
todo/                     # the Reflex package
  __init__.py             # exposes index() page + TodoState
  state.py                # TodoState: all data + events (fetch, cache, sync)
  todo.py                 # the UI (sidebar, board, cards, hover details)
  auth.py                 # MSAL token management (sign-in, cached token, exchange)
oauth_server.py           # tiny server on :3001 that handles the OAuth redirect
sync_to_calendar.py       # reads uncompleted_tasks.csv -> creates Outlook events
group_to_list.csv.csv     # CONFIG: group -> list mapping, order, and Graph IDs
rxconfig.py               # Reflex config
requirements.txt
start_all.sh              # launches the app (:3000/:8000) + OAuth server (:3001)
credentials.example.txt   # copy to credentials.txt and fill in (gitignored)
```

Generated at runtime (gitignored): `tasks_cache.json`, `tasks_by_list.csv`,
`uncompleted_tasks.csv`, `.msal_token_cache.bin`.

## Why `group_to_list.csv.csv` exists

Microsoft Graph's `GET /me/todo/lists` is **broken for personal accounts** — it
returns only the "Flagged Emails" system list instead of all of your lists. Graph
also has **no concept of To-Do's list groups**, and exposes **no list/task ordering**.

So the app does not enumerate lists from Graph. Instead, `group_to_list.csv.csv`
is a one-time capture (built from `GET /me/todo/lists/delta`, which *does* return
every list) that provides the structure Graph won't:

```
groupNo,groupName,listNo,displayName,id
```

`state.py` reads this file to know which lists exist, their group, their order, and
their Graph IDs, then fetches each list's tasks by ID (which works fine). If you add
new lists in To-Do, re-capture them via the delta endpoint and update this file.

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

Scopes used: `Tasks.Read Calendars.ReadWrite User.Read`.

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
