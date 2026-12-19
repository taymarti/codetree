// Connects to a running Obsidian (started with --remote-debugging-port=9222),
// opens the pivot base, and reports console errors plus a screenshot.
// usage: node tools/probe.mjs <outDir> [js-to-eval]
import { chromium } from "playwright-core";
import fs from "node:fs";

const out = process.argv[2];
fs.mkdirSync(out, { recursive: true });
const browser = await chromium.connectOverCDP("http://127.0.0.1:9222");
const page = browser.contexts()[0].pages().find((p) => !p.url().startsWith("devtools")) ?? browser.contexts()[0].pages()[0];
const logs = [];
page.on("console", (m) => { if (["error", "warning"].includes(m.type())) logs.push(`[${m.type()}] ${m.text()}`); });
page.on("pageerror", (e) => logs.push(`[pageerror] ${e.stack || e}`));

await page.waitForFunction(() => !!window.app?.plugins?.plugins?.["tasknotes"], null, { timeout: 60000 });
const info = await page.evaluate(async () => {
  const pm = app.plugins;
  const tn = pm.plugins["tasknotes"], te = pm.plugins["tasknotes-enhanced"];
  const f = app.vault.getAbstractFileByPath("TaskNotes/Views/pivot.base");
  const leaf = app.workspace.getLeaf("tab");
  await leaf.openFile(f);
  await new Promise((r) => setTimeout(r, 6000));
  const c = leaf.view.containerEl;
  return {
    tasknotes: tn?.manifest.version, enhanced: !!te, enhancedVersion: te?.manifest.version,
    pivotBoards: c.querySelectorAll(".pivot-board").length,
    gridHeaders: c.querySelectorAll(".pivot-grid__col-header").length,
    cards: c.querySelectorAll(".task-card").length,
    columnNav: [...c.querySelectorAll(".kanban-view__column-nav")].map((n) => ({ hidden: n.hidden, w: n.offsetWidth })),
    headerWidths: [...c.querySelectorAll(".pivot-grid__col-header")].slice(0, 6).map((h) => h.style.width || ""),
    errorText: c.querySelector(".kanban-view__error, .tn-bases-error")?.textContent ?? null,
  };
});
console.log(JSON.stringify(info, null, 2));
if (process.argv[3]) console.log(JSON.stringify(await page.evaluate(process.argv[3]), null, 2));
await page.screenshot({ path: `${out}/pivot.png` });
await new Promise((r) => setTimeout(r, 1500));
console.log(logs.filter((l) => /pivot|enhanced|tasknotes/i.test(l)).slice(0, 40).join("\n") || "(no related console errors)");
await browser.close();
