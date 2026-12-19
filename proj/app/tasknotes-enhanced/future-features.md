Compact rows + Fit columns: each row packs its lists leftward, so the k-th list of every row lands in the same grid column. With Fit columns on, that column is as wide as the widest list placed in it from any row (capped at Column Width), so a narrow list in one row gets widened by a wide one in another. Measured 2026-10-01: at Column Width 400, a one-word list came out 400px wide in the same column as a long-titled one, against 166px with Fit columns alone. Keeping it as is: the shared widths keep the packed lists in tidy columns and don't waste much space. (Its vertical counterpart in Compact cols, where lists stretched to the height of the list beside them, did waste a lot, and was fixed the same day by giving each column its own stack.)

Compact rows itself will probably be dropped. Reading packed lists left to right across a row isn't how people read lists; what they'd most likely want is Compact cols + Transpose, which reads each one top to bottom. Removing it means the `compactEmptyRowCells` option (main.ts, patchKanbanPivot.ts, `__pivotCompactRowCells` in types.ts, the "Compact rows" entry in OPTION_TOGGLES), the `compactRows` handling in renderTable (hidden column headers, packed cells, row drop zones, the spanning cell for an empty row), and the `"column"` hidden axis in populateCell, which only Compact rows uses.

## Terms: collapse vs fold

- **Collapse**: the ▾/▸ arrow on one header. Merges that coordinate's sub-columns (or sub-rows) into one; everything stays on screen.
- **Fold**: the ‹ / ^ on a header ("fold left" / "fold up"). Everything *before* that header — columns to its left, rows above it, earlier stacked sections — goes into one strip; click the strip to unfold. Judged by board-wide position, so it holds across stacked tables and Transpose, and hide-empty, Mask None and the counts apply to what's left showing.

## Vault automation (noted 2026-10-18, partly built)

Both of these act on task notes themselves rather than on how the pivot view draws them, so they'd live in their own module of this plugin and run whether or not a pivot view is open. Approach: watch the vault (`metadataCache.on("changed")`, plus a sweep on load) and act on the notes directly through Obsidian's API, rather than patching TaskNotes internals with monkey-around. Its services (`autoArchiveService`, `taskService`) are reachable on the live plugin instance but aren't public API, so a patch there breaks silently on a TaskNotes update. Watching the vault depends only on frontmatter.

**Delete by property values.** Like TaskNotes' auto-archive, but deleting: rules (property/value matches, e.g. `status = done` and `item = Errands`) in a JSON file, same style as `enumerations`. Safeguards worth building in: `app.fileManager.trashFile` (respects Obsidian's trash setting, so recoverable) rather than a hard delete; a delay before acting, like TaskNotes' `autoArchiveDelay`, so an accidental status flip can be undone; a log of what was removed.

**File by domain > focus (> person when focus = People).** TaskNotes' own `tasksFolder` setting takes a folder template, but it can't do this: its template variables are core fields only (title, status, priority, contexts, projects, due, scheduled; no custom `domain`/`focus`/`person`), and it's applied only at creation and on archive/unarchive, never when a property changes later. So: a rule tree in JSON, e.g. `TaskNotes/Tasks/{domain}/{focus}` with an override for `focus = People` → `.../{focus}/{person}`. Move with `app.fileManager.renameFile`, which rewrites links to the note. Re-file on any change to those properties; missing values go to a fallback folder.

Things to settle before building:
- Sync conflicts: the vault is on OneDrive and Obsidian on the phone has the plugin too. Two devices moving or trashing the same note can fight, so run automation on one device only (a per-device toggle, desktop by default).
- TaskNotes' "move archived tasks" option moves notes too. The organizer has to skip archived tasks (or the archive folder), or the two will move notes back and forth.
- Task identification is by tag here, so moving notes doesn't change which notes TaskNotes counts as tasks. That would need a rethink if it were ever switched to folder-based identification.
- Moving existing notes into the new structure: a one-off "re-file everything" command with a dry-run preview first.
