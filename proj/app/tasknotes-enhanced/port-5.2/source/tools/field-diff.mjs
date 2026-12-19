// Every `this.<name>` the beta Kanban/BasesViewBase uses that the bundle also references,
// with whether 5.2's Kanban/BasesViewBase still uses it.
import fs from "node:fs";
import path from "node:path";
const [betaRoot, newRoot, bundlePath] = process.argv.slice(2);
const files = ["src/bases/KanbanView.ts", "src/bases/BasesViewBase.ts"];
const thisNames = (root) => {
  const s = new Set();
  for (const f of files) {
    const src = fs.readFileSync(path.join(root, f), "utf8");
    for (const m of src.matchAll(/this\.([A-Za-z_$][\w$]*)/g)) s.add(m[1]);
  }
  return s;
};
const beta = thisNames(betaRoot), next = thisNames(newRoot);
const bundle = fs.readFileSync(bundlePath, "utf8");
const used = new Set([...bundle.matchAll(/\.([A-Za-z_$][\w$]*)/g)].map((m) => m[1]));
const out = [...beta].filter((n) => used.has(n)).sort();
for (const n of out) if (!next.has(n)) console.log("GONE in 5.2:", n);
console.log(`${out.length} shared names checked`);
// also new-in-5.2 names, for reference
console.log("NEW in 5.2:", [...next].filter((n) => !beta.has(n)).sort().join(" "));
