// Evaluates a JS file (expression body) in the test Obsidian (port 9333) and prints the result.
// usage: node tools/ev.mjs <file.js>
import fs from "node:fs";
import { chromium } from "playwright-core";
const code = fs.readFileSync(process.argv[2], "utf8");
const b = await chromium.connectOverCDP("http://127.0.0.1:9333");
const p = b.contexts()[0].pages().find((x) => x.url().startsWith("app://"));
const r = await p.evaluate(`(async () => { ${code} })()`);
console.log(typeof r === "string" ? r : JSON.stringify(r, null, 1));
await b.close();
