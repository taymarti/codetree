# tasknotes-enhanced (laptop working copy)

Laptop build environment for the TaskNotes Pivot plugin, set up on 2026-12-12 while the AIO was out of reach.

**The TypeScript source is on the Dell AIO.** This copy was rebuilt from the AIO's deployed 11/8/2026 build
(`.obsidian/plugins/tasknotes-enhanced/main.js`), de-minified with Prettier into `src/main.js`. Treat it as
a stopgap. Port the patches below into the AIO source, then retire this folder or replace `src/` with the real source.

## Build and deploy

```powershell
npm install
node build.mjs                    # src/ -> dist/
node deploy.mjs                   # dist/ -> .obsidian-laptop/plugins/tasknotes-enhanced
node deploy.mjs .obsidian         # AIO config folder, once the AIO runs TaskNotes 5.2
```

`deploy.mjs` copies main.js, manifest.json and styles.css only (never data.json) and refuses to run while Obsidian is open.

- `original-build/` holds the untouched AIO build.
- `tools/api-diff.mjs` and `tools/field-diff.mjs` diff TaskNotes beta and 5.2 Kanban members against the bundle.
- `tools/probe.mjs` and `tools/dragtest.mjs` check a running Obsidian started with `--remote-debugging-port=9222`.

## TaskNotes 5.0 beta.5 → 5.2.0 compatibility patches

All patches are in the `yo()` monkey-patch of the stock Kanban view, in `src/main.js`. They are harmless on the beta.

1. **`setupContainer`**: removes the new 5.2 column navigator (`kanban-view__column-nav`) that 5.2 inserts above the board.
2. **`registerBoardListeners`**: made a no-op again, as it was in the beta. The 5.2 version adds capture-phase dragover listeners on the board. They force `dropEffect = "none"` anywhere outside a stock column, which blocks dropping cards on pivot row and column headers, and they draw stock drop markers in pivot cells.
3. **`updateBoardLayout` / `updateColumnNavigator`**: no-ops. On every render and resize, 5.2 sets each `.kanban-view__column-header-cell` to a single column width, which breaks the pivot's spanning headers.
4. **`render`**: when a drag is active, calls only the stock render, which defers the render via `pendingRender`. Without this, the pivot rebuilds mid-drag and detaches the dragged card. The pivot's move callback also sets `taskDropAccepted`, so 5.2's dragend doesn't play the "card returned" animation or restore the pre-drag scroll after a successful drop.

## 2026-12-12 styling and layout changes (laptop)

- **Scroll pane.** The board is now a flex column: the controls bar sits on top and `.pivot-scroll` is the only scroller (in `ht()`). Cells scroll inside the pane below the bar, and the frozen header band and row index stick to the pane's edges. Scroll position is kept across rebuilds.
- **Hide controls.** The phone-only "Controls / Hide controls" toggle is now shown on desktop too. It is open by default on desktop and closed on phones, and quick filters stay visible while it is collapsed.
- **5.2 Kanban look.** Each column and its header are tinted 5% with the outermost status or priority colour on the column's path (`pvTint`). Header cells use the secondary background. Column headers are left-aligned with a "(count)", and card titles use stock 14px regular instead of the old 15px semibold override.
- **Status icon.** Sized at 1.29× the card text through `--tn-status-glyph` and `--tn-compact-status-size`, so it scales with the text in every card layout.
- **Card layout (5.2 regressions).** 5.2 makes the card title a subgrid with the icons in a fixed column, which overrode the pivot's inline title-plus-icons rules and squeezed titles. The inline layout is pinned back with higher specificity. Compact cards also get stock's default padding (4px 8px, which keeps the status icon off the colour bar), radius, a 24px icon box with an 18px glyph, 12px details, and the priority dot kept on the first line at every width. Icons and the menu align to the first line. `tools/cardstyle.mjs`, `whichrule.mjs` and `ev.mjs` compare stock and pivot cards and find overridden rules.
- **Startup.** A pivot base restored at startup is rebuilt once the view type registers, instead of showing "Unknown view type: tasknotesPivot".
- **Testing.** `tools/shot.mjs`, `measure.mjs` and `testdeploy.mjs` drive an isolated Obsidian (`--user-data-dir` plus `--remote-debugging-port=9333`) on a scratch copy of the vault, so the real vault and a running Obsidian are never touched.

The API surface the plugin uses did not change between versions: `tasknotesKanban` registration, `readViewOptions`, `render`, `getVisibleProperties`, `setCurrentVisibleTaskPaths`, `createRenderedTaskWrapper`, and the field mapper, status, priority, cache and subtask services.
