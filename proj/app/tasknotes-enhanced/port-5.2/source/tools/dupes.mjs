// Lists claude/duet task cards and groups likely duplicates by normalized title.
import fs from "node:fs";
import path from "node:path";
const root = "C:/Users/tc-ma/OneDrive/Documents/TaskNotes";
const files = [];
const walk = (d) => { for (const e of fs.readdirSync(d, { withFileTypes: true })) { const p = path.join(d, e.name); if (e.isDirectory()) walk(p); else if (e.name.endsWith(".md")) files.push(p); } };
walk(root);
const cards = [];
for (const f of files) {
  const t = fs.readFileSync(f, "utf8");
  const fm = /^---\r?\n([\s\S]*?)\r?\n---/.exec(t)?.[1];
  if (!fm || !/#?task\b/.test(fm)) continue;
  if (!/claude|duet/i.test(fm) && !/\((claude|duet)\)/i.test(path.basename(f))) continue;
  const get = (k) => (new RegExp(`^${k}:\\s*(.*)$`, "m").exec(fm)?.[1] ?? "").trim();
  const ctx = (/^contexts:\s*\n((?:\s+-.*\n?)*)/m.exec(fm)?.[1] ?? get("contexts")).replace(/\s+/g, " ").trim();
  const title = get("title") || path.basename(f, ".md");
  const norm = title.toLowerCase().replace(/\((claude|duet)\)/g, "").replace(/[^a-z0-9]+/g, " ").trim();
  cards.push({ f: path.relative(root, f), title, norm, status: get("status"), priority: get("priority"), ctx, archived: /archived/.test(fm), size: t.length, mtime: fs.statSync(f).mtime.toISOString().slice(0, 16) });
}
const groups = new Map();
for (const c of cards) { const k = c.norm; if (!groups.has(k)) groups.set(k, []); groups.get(k).push(c); }
console.log(`${cards.length} claude/duet cards`);
for (const [k, g] of groups) if (g.length > 1) { console.log(`\n== ${k}`); for (const c of g) console.log(JSON.stringify(c)); }
console.log("\n-- all titles --");
for (const c of cards) console.log(`${c.status.padEnd(8)} ${c.priority.padEnd(14)} ${c.archived ? "A" : " "} ${c.title}  [${c.ctx}]  ${c.f}`);
