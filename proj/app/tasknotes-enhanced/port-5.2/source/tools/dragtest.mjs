// Synthetic drag test (no drop, so nothing is written): dragstart on a card,
// dragover a pivot header and a cell, then dragend. Reports whether the drop
// targets accept the drag and whether the view's drag state clears.
import { chromium } from "playwright-core";
const b = await chromium.connectOverCDP("http://127.0.0.1:9222");
const p = b.contexts()[0].pages()[0];
console.log(JSON.stringify(await p.evaluate(async () => {
  const leaf = app.workspace.activeLeaf;
  const c = leaf.view.containerEl;
  const card = c.querySelector(".pivot-board .kanban-view__card-wrapper");
  const header = c.querySelector(".pivot-grid__row-header, .pivot-grid__col-header");
  const cell = [...c.querySelectorAll(".pivot-board .kanban-view__swimlane-column")].find((x) => !x.contains(card));
  const dt = new DataTransfer();
  const ev = (el, type) => { const e = new DragEvent(type, { bubbles: true, cancelable: true, dataTransfer: dt, clientX: 10, clientY: 10 }); el.dispatchEvent(e); return { prevented: e.defaultPrevented, dropEffect: dt.dropEffect }; };
  const view = [...Object.values(leaf.view)].find((v) => v && typeof v === "object" && "draggedTaskPath" in v)
    ?? leaf.view.controller?.view ?? null;
  const out = { hasCard: !!card, hasHeader: !!header, hasCell: !!cell };
  out.start = ev(card, "dragstart");
  out.draggedAfterStart = view ? view.draggedTaskPath : "(view not found)";
  out.overHeader = ev(header, "dragover");
  out.overCell = ev(cell, "dragover");
  out.bodyInvalid = document.body.classList.contains("tn-drag-invalid");
  ev(card, "dragend");
  await new Promise((r) => setTimeout(r, 300));
  out.draggedAfterEnd = view ? view.draggedTaskPath : "(view not found)";
  out.returnedClass = card.classList.contains("kanban-view__card--returned");
  return out;
}), null, 2));
await b.close();
