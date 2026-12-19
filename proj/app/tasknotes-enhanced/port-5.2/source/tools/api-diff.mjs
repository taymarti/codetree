// Lists TaskNotes Kanban/BasesViewBase members (beta) that the bundle touches,
// and whether each still exists in 5.2.
// usage: node tools/api-diff.mjs <betaSrcRoot> <newSrcRoot> <bundle.js>
import fs from "node:fs";
import path from "node:path";

const [betaRoot, newRoot, bundlePath] = process.argv.slice(2);
const files = ["src/bases/KanbanView.ts", "src/bases/BasesViewBase.ts"];

function members(root) {
  const set = new Map();
  for (const f of files) {
    const p = path.join(root, f);
    if (!fs.existsSync(p)) continue;
    const src = fs.readFileSync(p, "utf8");
    const re = /^\s{1,8}(?:(?:private|protected|public|static|readonly|async|override|abstract|get|set)\s+)*([A-Za-z_$][\w$]*)\s*(?:[(<]|[?!]?\s*[:=])/gm;
    let m;
    while ((m = re.exec(src))) {
      if (["if", "for", "while", "switch", "return", "catch", "const", "let", "var", "constructor", "super", "function", "new", "await", "case", "default", "throw", "else", "try"].includes(m[1])) continue;
      if (!set.has(m[1])) set.set(m[1], f);
    }
  }
  return set;
}

const beta = members(betaRoot);
const next = members(newRoot);
const bundle = fs.readFileSync(bundlePath, "utf8");
const rows = [];
for (const [name, file] of beta) {
  const re = new RegExp(`[.\\s"']${name.replace(/\$/g, "\\$")}\\b`, "g");
  const uses = (bundle.match(re) || []).length;
  if (!uses) continue;
  rows.push({ name, file: path.basename(file), uses, in52: next.has(name) });
}
rows.sort((a, b) => Number(a.in52) - Number(b.in52) || a.name.localeCompare(b.name));
for (const r of rows) console.log(`${r.in52 ? "ok     " : "MISSING"}  ${r.name.padEnd(36)} ${String(r.uses).padStart(3)}  ${r.file}`);
