# Prompt: port the TaskNotes 5.2 fixes into tasknotes-enhanced

Paste everything below the line into Claude Code, started in the original project:
`\\wsl.localhost\ubuntu\home\taymarti\taymarti\codetree\proj\app\tasknotes-enhanced` (WSL: `~/taymarti/codetree/proj/app/tasknotes-enhanced`).

---

Port a set of TaskNotes 5.2 compatibility and styling fixes into this project (tasknotes-enhanced, the Obsidian plugin that adds the Pivot view on top of TaskNotes' Kanban view). The `src/` here was written for the TaskNotes 5.0 beta. TaskNotes 5.2.0 is now installed in the vault.

The fixes were first made in a separate working copy that was rebuilt from this project's compiled 11/8 build, not from `src/`. Reference material is in `C:\Users\tc-ma\OneDrive\Dev\tasknotes-enhanced-5.2-port\` (in WSL: `/mnt/c/Users/tc-ma/OneDrive/Dev/tasknotes-enhanced-5.2-port/`):
- `builds/before-11-08/`: the build of this project's current `src/` (main.js, styles.css).
- `builds/after-12-12/`: the build with every fix below. It is minified, so use it to confirm behaviour and CSS values, not as code to paste.
- `source/`: the whole laptop working copy (moved here 2026-12-19; `node_modules` left out, run `npm install` in it if you need to rebuild). Read `source/README.md` first: it lists every patch and where it lives.
  - `source/src/main.js` and `source/src/styles.css`: the de-minified working copy with all fixes (patches are in the `yo()` monkey-patch of the stock Kanban view). Diff against `src/` for the exact logic.
  - `source/original-build/`: the untouched 11/8 build it was rebuilt from (same as `builds/before-11-08`).
  - `source/tools/`: Playwright/CDP scripts (`shot`, `measure`, `testdeploy`, `dragtest`, `probe`, `cardstyle`, `whichrule`, `api-diff`, `field-diff`) that drive an isolated Obsidian on a scratch vault copy. Bring over the useful ones into this project's `tools/`.
  - `source/build.mjs` and `source/deploy.mjs`: esbuild build and a deploy script that refuses to run while Obsidian is open. Reuse the deploy guard if this project lacks one.

When the port is done and verified, tell me so I can delete `source/` (keep `builds/`).

Re-implement each fix in idiomatic TypeScript in `src/` and `styles.css`:

**TaskNotes 5.2 compatibility.** The TaskNotes API the plugin uses did not change. The stock Kanban view underneath the Pivot changed, so:
1. **Column navigator.** 5.2 adds a column navigator above the board. Hide or remove it in the Pivot.
2. **Header widths.** 5.2 forces every header cell to a single column width on each render and resize. That breaks Pivot headers that span several columns. Stop or undo it for Pivot headers.
3. **Drag listeners.** 5.2 adds board-wide drag listeners that block dropping cards on row and column headers. Make header and cell drops work again.
4. **Deferred renders.** 5.2 defers renders during a drag, so the Pivot rebuilt mid-drag and lost the dragged card. Don't re-render the Pivot while a drag is in progress; render once it ends.
5. **Startup.** A Pivot tab restored when Obsidian opens showed "Unknown view type". Register the view early enough, or re-attach it once TaskNotes has loaded.

**Layout and controls:**
6. **Hide-controls button** on desktop, not only on mobile. It starts expanded, and the views and quick filters stay visible when it is collapsed.
7. **Sticky headers.** The cells scroll in their own pane below the options bar. Frozen column headers and row labels sit at that pane's edges, so nothing scrolls under them or under the options bar.

**Match stock 5.2 Kanban card styling:**
8. **Columns.** Each column and its header are tinted with their priority or status colour. Headers are left-aligned with a "(70)"-style count.
9. **Card titles.** Stock 14px regular weight, not bold. They use the full card width with the icons following the last word. 5.2's title grid had put the icons in a fixed column, which squeezed titles into "Launderin-g".
10. **Card box.** 8px side padding, so the status icon doesn't touch the colour bar. Corner radius matches stock.
11. **Status icon.** A 24px box holding an 18px icon. It scales with text size (A−/A+ and compact cards) at that same 18:14 ratio.
12. **Alignment.** The priority dot and the ⋯ menu stay on the first line of the card.
13. **Card details** (project, progress) are 12px.

Then:
- Build. Test in a copy of the vault, never the live vault: the Pivot renders with no console errors; drag onto a cell, a row header and a column header works; restoring a Pivot tab at startup works; the hide-controls button and the A−/A+ sizes work.
- Check the result against `builds/after-12-12` side by side in that test copy.
- Commit. Deploy main.js and styles.css to `C:\Users\tc-ma\OneDrive\Documents\.obsidian\plugins\tasknotes-enhanced\` only while Obsidian is closed, and remind me to reload Obsidian.
- Write `future-features.md` or README notes for anything you could not reproduce.
