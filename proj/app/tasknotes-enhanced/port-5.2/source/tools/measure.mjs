// Measures card title / status icon / header sizes in the active leaf of the test Obsidian.
import { chromium } from "playwright-core";
const b = await chromium.connectOverCDP("http://127.0.0.1:9333");
const p = b.contexts()[0].pages().find((x) => x.url().startsWith("app://"));
console.log(JSON.stringify(await p.evaluate(() => {
  document.querySelectorAll(".modal-container .modal-close-button").forEach((x) => x.click());
  const c = app.workspace.activeLeaf.view.containerEl;
  const cs = (el, ...k) => el ? Object.fromEntries(k.map((x) => [x, getComputedStyle(el)[x]])) : null;
  const r = (el) => el ? Math.round(el.getBoundingClientRect().width) + "x" + Math.round(el.getBoundingClientRect().height) : null;
  const card = c.querySelector(".task-card");
  const dot = card?.querySelector(".task-card__status-dot");
  const svg = dot?.querySelector("svg");
  const title = card?.querySelector(".task-card__title");
  const hdr = c.querySelector(".kanban-view__column-header, .pivot-grid__col-header");
  return {
    cardClass: card?.className,
    title: cs(title, "fontSize", "fontWeight", "lineHeight"),
    dot: { ...cs(dot, "fontSize", "width", "height", "minWidth"), box: r(dot) },
    svg: r(svg),
    header: { ...cs(hdr, "backgroundColor", "justifyContent", "fontSize"), box: r(hdr) },
    headerTitle: cs(hdr?.querySelector(".kanban-view__column-title"), "fontSize", "fontWeight"),
    headerCount: hdr?.querySelector(".kanban-view__column-count")?.textContent,
    column: cs(c.querySelector(".kanban-view__column, .pivot-cell"), "backgroundColor", "borderRadius"),
    zoom: cs(c.querySelector(".kanban-view__card-wrapper"), "zoom"),
  };
}), null, 1));
await b.close();
