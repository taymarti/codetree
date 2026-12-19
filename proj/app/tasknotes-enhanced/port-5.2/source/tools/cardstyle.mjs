// Dumps computed styles of the first task card (and its key parts) in a base, for stock-vs-pivot comparison.
// usage: node tools/cardstyle.mjs <base path> [view name] > out.json
import { chromium } from "playwright-core";
import fs from "node:fs";
const [base, outFile, viewName] = process.argv.slice(2);
const b = await chromium.connectOverCDP("http://127.0.0.1:9333");
const p = b.contexts()[0].pages().find((x) => x.url().startsWith("app://"));
await p.setViewportSize({ width: 1900, height: 1000 });
await p.evaluate(async ([base, viewName]) => {
  document.querySelectorAll(".modal-container .modal-close-button").forEach((x) => x.click());
  const f = app.vault.getAbstractFileByPath(base);
  const leaf = app.workspace.getLeaf(false);
  await leaf.openFile(f);
  await new Promise((r) => setTimeout(r, 2500));
  if (viewName) {
    const v = leaf.view;
    try { v.controller?.selectView?.(viewName); } catch {}
    await new Promise((r) => setTimeout(r, 2500));
  }
}, [base, viewName]);
await p.waitForTimeout(1500);
const out = await p.evaluate(() => {
  const c = app.workspace.activeLeaf.view.containerEl;
  const card = c.querySelector(".kanban-view__card-wrapper > .task-card") || c.querySelector(".task-card");
  const K = ["display", "gridTemplateColumns", "gap", "columnGap", "rowGap", "padding", "paddingLeft", "margin", "marginLeft", "width", "height", "fontSize", "fontWeight", "lineHeight", "borderLeft", "borderRadius", "boxShadow", "background", "color", "alignItems", "position", "overflow", "minHeight"];
  const dump = (el) => {
    if (!el) return null;
    const s = getComputedStyle(el), r = el.getBoundingClientRect(), cr = card.getBoundingClientRect();
    const o = { cls: el.className?.baseVal ?? el.className, box: [Math.round(r.left - cr.left), Math.round(r.top - cr.top), Math.round(r.width), Math.round(r.height)] };
    for (const k of K) o[k] = s[k];
    for (const ps of ["::before", "::after"]) { const be = getComputedStyle(el, ps); if (be.content && be.content !== "none") o[ps] = { content: be.content, w: be.width, h: be.height, l: be.left, t: be.top, b: be.bottom, bg: be.backgroundColor, pos: be.position, r: be.borderRadius }; }
    return o;
  };
  const parts = [card, ...card.querySelectorAll(":scope > *, :scope > * > *, .task-card__status-dot, .task-card__title, .task-card__title-text, .task-card__metadata, .task-card__priority-dot, .task-card__context-menu")];
  return { cardClass: card.className, wrapper: dump(card.parentElement), parts: [...new Set(parts)].map(dump) };
});
fs.writeFileSync(outFile, JSON.stringify(out, null, 1));
await b.close();
