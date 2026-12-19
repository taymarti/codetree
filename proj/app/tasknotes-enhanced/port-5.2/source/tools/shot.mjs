// Opens a base in the isolated test Obsidian (CDP port 9333) and screenshots it.
// usage: node tools/shot.mjs <basePath> <outPng> [viewName] [js-after-open]
import { chromium } from "playwright-core";
const [basePath, out, viewName, js] = process.argv.slice(2);
const b = await chromium.connectOverCDP("http://127.0.0.1:9333");
const p = b.contexts()[0].pages().find((x) => x.url().startsWith("app://")) ?? b.contexts()[0].pages()[0];
const logs = [];
p.on("console", (m) => { if (m.type() === "error") logs.push(m.text()); });
p.on("pageerror", (e) => logs.push(String(e)));
await p.evaluate(() => {
  try { const w = require("electron").remote?.getCurrentWindow?.() ?? require("@electron/remote").getCurrentWindow(); w.restore(); w.show(); } catch {}
});
await p.bringToFront();
await p.setViewportSize({ width: 1900, height: 1000 });
await p.waitForFunction(() => !!window.app?.plugins?.plugins?.["tasknotes-enhanced"], null, { timeout: 90000 });
await p.evaluate(async ([basePath, viewName]) => {
  const f = app.vault.getAbstractFileByPath(basePath);
  const leaf = app.workspace.getLeaf(false);
  await leaf.openFile(f);
  await new Promise((r) => setTimeout(r, 2500));
  if (viewName) {
    const ctl = leaf.view.controller ?? leaf.view;
    try { ctl.selectView?.(viewName); } catch {}
  }
  await new Promise((r) => setTimeout(r, 4000));
}, [basePath, viewName]);
if (js) console.log(JSON.stringify(await p.evaluate(js), null, 2));
await p.screenshot({ path: out });
console.log(logs.slice(0, 15).join("\n") || "(no console errors)");
await b.close();
