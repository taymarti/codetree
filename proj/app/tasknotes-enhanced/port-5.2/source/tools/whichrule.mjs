// Lists CSS rules (with source sheet) that match an element in the active pivot and set the given properties.
// usage: node tools/whichrule.mjs "<selector inside view>" prop1,prop2
import { chromium } from "playwright-core";
const [sel, props] = process.argv.slice(2);
const b = await chromium.connectOverCDP("http://127.0.0.1:9333");
const p = b.contexts()[0].pages().find((x) => x.url().startsWith("app://"));
const out = await p.evaluate(([sel, props]) => {
  const el = app.workspace.activeLeaf.view.containerEl.querySelector(sel);
  if (!el) return "no element";
  const P = props.split(",");
  const res = [];
  const walk = (rules, src) => {
    for (const r of rules) {
      if (r.cssRules && !r.selectorText) { walk(r.cssRules, src); continue; }
      if (!r.selectorText) continue;
      let m = false;
      try { m = el.matches(r.selectorText); } catch {}
      if (!m) continue;
      const decl = r.style.cssText.split(";").map((d) => d.trim()).filter((d) => P.some((k) => d.startsWith(k)));
      if (decl.length) res.push(`${r.selectorText.slice(0, 170)}  =>  ${decl.join("; ")}`);
    }
  };
  for (const s of document.styleSheets) {
    const src = s.ownerNode?.id || s.href || s.ownerNode?.getAttribute?.("data-plugin") || "inline";
    try { walk(s.cssRules, src); } catch {}
  }
  res.push("inline style: " + el.getAttribute("style"));
  return res;
}, [sel, props]);
console.log(Array.isArray(out) ? out.join("\n") : out);
await b.close();
