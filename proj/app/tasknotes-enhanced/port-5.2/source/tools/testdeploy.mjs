// Copies dist/ into the scratch test vault and reloads the plugin in the test Obsidian (port 9333).
import fs from "node:fs";
import { chromium } from "playwright-core";
const dest = "C:/Users/tc-ma/AppData/Local/Temp/claude/cb2739dee7736248/f72d890a-98bf-4e31-90bf-5f75c866b5dc/scratchpad/testvault/.obsidian/plugins/tasknotes-enhanced";
for (const f of ["main.js", "manifest.json", "styles.css"]) fs.copyFileSync(`dist/${f}`, `${dest}/${f}`);
const b = await chromium.connectOverCDP("http://127.0.0.1:9333");
const p = b.contexts()[0].pages().find((x) => x.url().startsWith("app://"));
await p.evaluate(async () => {
  document.querySelectorAll(".modal-container .modal-close-button").forEach((x) => x.click());
  await app.plugins.disablePlugin("tasknotes-enhanced");
  await app.plugins.enablePlugin("tasknotes-enhanced");
  // Rebuild open Bases views so the re-registered view type is used.
  for (const leaf of app.workspace.getLeavesOfType("bases")) await leaf.rebuildView?.();
});
console.log("reloaded");
await b.close();
