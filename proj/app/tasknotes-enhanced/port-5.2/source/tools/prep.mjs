// Prepares the isolated test Obsidian: dark theme, close the trust modal, big window.
import { chromium } from "playwright-core";
const b = await chromium.connectOverCDP("http://127.0.0.1:9333");
const p = b.contexts()[0].pages()[0];
console.log(await p.evaluate(() => {
  try {
    const w = require("@electron/remote").getCurrentWindow();
    w.setBounds({ x: 0, y: 0, width: 1920, height: 1040 });
  } catch (e) { try { require("electron").remote.getCurrentWindow().setBounds({ x: 0, y: 0, width: 1920, height: 1040 }); } catch {} }
  document.querySelectorAll(".modal-container .modal-close-button").forEach((x) => x.click());
  app.changeTheme?.("obsidian");
  app.workspace.leftSplit?.collapse?.();
  return { w: innerWidth, h: innerHeight, theme: document.body.className.match(/theme-\w+/)?.[0] };
}));
await b.close();
