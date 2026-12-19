// Copies the built plugin into the vault's plugin folder(s).
// usage: node deploy.mjs [configFolder ...]   (default: .obsidian-laptop)
// Never touches data.json. Refuses to run while Obsidian is open.
import fs from "node:fs";
import path from "node:path";
import { execSync } from "node:child_process";

const VAULT = "C:/Users/tc-ma/OneDrive/Documents";
const FILES = ["main.js", "manifest.json", "styles.css"];
const targets = process.argv.slice(2).length ? process.argv.slice(2) : [".obsidian-laptop"];

const running = execSync('tasklist /FI "IMAGENAME eq Obsidian.exe" /NH').toString();
if (/Obsidian\.exe/i.test(running) && !process.env.ALLOW_RUNNING) {
  console.error("Obsidian is running. Close it first (or set ALLOW_RUNNING=1 and reload the plugin).");
  process.exit(1);
}
for (const cfg of targets) {
  const dest = path.join(VAULT, cfg, "plugins", "tasknotes-enhanced");
  fs.mkdirSync(dest, { recursive: true });
  for (const f of FILES) fs.copyFileSync(path.join("dist", f), path.join(dest, f));
  console.log(`deployed to ${dest}`);
}
