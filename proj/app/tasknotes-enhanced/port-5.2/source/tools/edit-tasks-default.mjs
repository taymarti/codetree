// One-off: scope tasks-default.base views to Initiative/Administration (Inbox: Capture),
// hiding completed and archived cards. Backs the file up first.
import fs from "node:fs";
const p = "C:/Users/tc-ma/OneDrive/Documents/TaskNotes/Views/tasks-default.base";
const src = fs.readFileSync(p, "utf8");
fs.writeFileSync("C:/Users/tc-ma/OneDrive/Documents/_Backups/tasks-default.base.2026-12-12.bak", src);
const nl = src.includes("\r\n") ? "\r\n" : "\n";
const L = (s) => s.split("\n").join(nl);
const PRI = L(`        - or:
            - priority == "initiative"
            - priority == "administration"`);
const NOTDONE = L(`        - or:
            - and:
                - recurrence.isEmpty()
                - status != "done"
            - and:
                - recurrence.isEmpty() == false
                - complete_instances.map(date(value).format("YYYY-MM-DD")).contains(today().format("YYYY-MM-DD")) != true`);
const i = src.indexOf(`${nl}views:${nl}`);
const head = src.slice(0, i), views = src.slice(i);
const parts = views.split(`${nl}  - type: `); // [ "\nviews:", "tasknotesTaskList\n    name: X ...", ...]
const out = parts.map((v, n) => {
  if (n === 0) return v;
  const name = /name: (.*)/.exec(v)[1].trim();
  const arch = `        - file.hasTag("archived") != true`;
  switch (name) {
    case "Inbox":
      return v.replace(L(`        - projects.isEmpty()
        - due.isEmpty()
        - scheduled.isEmpty()`), `        - priority == "capture"`);
    case "Archived":
      return v.replace(`        - file.hasTag("archived")${nl}`, `        - file.hasTag("archived")${nl}${PRI}${nl}`);
    case "Manual Order":
      return v.replace(`${arch}${nl}`, `${arch}${nl}${PRI}${nl}${NOTDONE}${nl}`);
    case "All Tasks":
      return v.replace(`    order:`, L(`    filters:
      and:
${arch}
${PRI}
${NOTDONE}
    order:`));
    default:
      if (!v.includes(arch)) throw new Error(`no archived filter in ${name}`);
      return v.replace(`${arch}${nl}`, `${arch}${nl}${PRI}${nl}`);
  }
});
const result = head + out.join(`${nl}  - type: `);
fs.writeFileSync(p, result);
console.log("updated", (result.match(/priority == "initiative"/g) || []).length, "views with Initiative/Administration;", (result.match(/priority == "capture"/g) || []).length, "with Capture");
