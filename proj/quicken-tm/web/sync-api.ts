/**
 * "Sync with Quicken" endpoint for the Books app, served by Vite itself (dev and preview).
 *
 *   POST /api/sync   start quicken_export.py --if-unlocked (One Step Update -> QIF export ->
 *                    books_sync.py -> export_tables.py); 409 if one is already running
 *   GET  /api/sync   { state, lines, startedAt, finishedAt, code }
 *   GET  /api/sync/logs   recent export and books-sync runs parsed from automation/logs
 *
 * It runs one fixed command and takes no parameters from the request. Vite listens on
 * 127.0.0.1 only, so this is reachable from this PC and, through `tailscale serve`, from
 * your own tailnet devices. The export drives the Quicken UI, so it needs an unlocked desktop;
 * the script exits 3 when the PC is locked, which is reported as state "locked".
 */
import { spawn } from 'node:child_process';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import type { IncomingMessage, ServerResponse } from 'node:http';
import type { Plugin } from 'vite';

// The Quicken export scripts (../automation); QUICKEN_AUTOMATION_DIR overrides it.
const AUTOMATION = process.env.QUICKEN_AUTOMATION_DIR ?? fileURLToPath(new URL('../automation', import.meta.url));

type State = 'idle' | 'running' | 'done' | 'failed' | 'locked';
const job: { state: State; lines: string[]; startedAt?: string; finishedAt?: string; code?: number | null } = {
  state: 'idle', lines: [],
};

function start(): boolean {
  if (job.state === 'running') return false;
  Object.assign(job, { state: 'running', lines: [], startedAt: new Date().toISOString(), finishedAt: undefined, code: undefined });
  const child = spawn('py', ['-3', 'quicken_export.py', '--if-unlocked'], { cwd: AUTOMATION, windowsHide: true });
  const take = (chunk: Buffer) => {
    for (const line of chunk.toString().split(/\r?\n/)) {
      // "2026-11-08 00:22:35,213 INFO QIF export (...)" -> "QIF export (...)"
      const msg = line.replace(/^\d{4}-\d\d-\d\d [\d:,]+ \w+ /, '').trim();
      if (msg && !msg.startsWith('Traceback') && !msg.startsWith('File ')) job.lines.push(msg);
    }
    job.lines = job.lines.slice(-12);
  };
  child.stdout.on('data', take);
  child.stderr.on('data', take);
  child.on('error', e => { job.lines.push(String(e)); finish(1); });
  child.on('close', code => finish(code));
  return true;
}

function finish(code: number | null) {
  if (job.state !== 'running') return;
  job.code = code;
  job.finishedAt = new Date().toISOString();
  job.state = code === 0 ? 'done' : code === 3 ? 'locked' : 'failed';
}

/* ------------------------------------------------------------------ run history */

type Outcome = 'ok' | 'failed' | 'locked' | 'skipped' | 'no new export' | 'incomplete';
interface Run {
  kind: 'export' | 'books';
  start: string;
  end: string;
  outcome: Outcome;
  summary: string;
  lines: { time: string; level: string; msg: string }[];
  screenshot?: string; // error screenshot file name, if one was saved that day
}

const LINE = /^(\d{4}-\d\d-\d\d) (\d\d:\d\d:\d\d),\d+ (\w+) (.*)$/;

/** Split a day's log into runs (a gap of more than 6 minutes starts a new one: startup can wait 4) and classify each. */
function parseLog(file: string, kind: Run['kind'], text: string, shots: Set<string>): Run[] {
  const runs: Run[] = [];
  let cur: Run | null = null, last = 0;
  for (const raw of text.split(/\r?\n/)) {
    const m = LINE.exec(raw);
    if (!m) { if (cur && raw.trim()) cur.lines.push({ time: '', level: 'TRACE', msg: raw.trim() }); continue; }
    const t = Date.parse(`${m[1]}T${m[2]}`);
    if (!cur || t - last > 360_000) runs.push((cur = { kind, start: `${m[1]} ${m[2]}`, end: '', outcome: 'incomplete', summary: 'no result logged (still running, or stopped early)', lines: [] }));
    cur.lines.push({ time: m[2], level: m[3], msg: m[4].trim() });
    cur.end = `${m[1]} ${m[2]}`;
    last = t;
  }
  const day = file.replace(/^books-/, '').replace(/\.log$/, '');
  for (const r of runs) {
    const text = r.lines.map(l => l.msg).join('\n');
    const err = r.lines.find(l => l.level === 'ERROR');
    const failedStep = r.lines.find(l => / exit [1-9]/.test(l.msg));
    if (err && /SetForegroundWindow/.test(err.msg)) r.outcome = 'locked', r.summary = 'PC was locked: Windows blocks driving Quicken behind the lock screen';
    else if (err) r.outcome = 'failed', r.summary = err.msg.replace(/^FAILED: /, '');
    else if (failedStep) r.outcome = 'failed', r.summary = failedStep.msg;
    else if (/desktop locked/.test(text)) r.outcome = 'locked', r.summary = 'PC was locked; Quicken can only be driven while unlocked';
    else if (/skipping/.test(text)) r.outcome = 'skipped', r.summary = r.lines.find(l => /skipping/.test(l.msg))!.msg;
    else if (/no new export/.test(text)) r.outcome = 'no new export', r.summary = r.lines[0].msg;
    else if (/^OK$/m.test(text) || /export_tables\.py exit 0/.test(text)) {
      r.outcome = 'ok';
      r.summary = r.lines.find(l => /^exported \d+ bytes|export_tables\.py exit 0/.test(l.msg))?.msg.slice(0, 160) ?? 'OK';
    } else if (kind === 'books' && /finance_summary\.py exit 0/.test(text)) r.outcome = 'ok', r.summary = 'summary refreshed';
    if ((r.outcome === 'failed' || r.outcome === 'locked') && kind === 'export') {
      // Screenshots are <day>-error.png (older) or <day>-HHMM-error.png: take the one nearest the run's end.
      const hhmm = r.end.slice(11, 16).replace(':', '');
      const mine = [...shots].filter(f => f.startsWith(day) && f.endsWith('-error.png')).sort();
      r.screenshot = mine.find(f => f.slice(11, 15) >= hhmm.slice(0, 4)) ?? mine.at(-1);
    }
  }
  return runs;
}

function history(days = 10): Run[] {
  const dir = path.join(AUTOMATION, 'logs');
  let files: string[] = [];
  try { files = fs.readdirSync(dir); } catch { return []; }
  const shots = new Set(files.filter(f => f.endsWith('.png')));
  const logs = files.filter(f => /^(books-)?\d{4}-\d\d-\d\d\.log$/.test(f)).sort().reverse().slice(0, days * 2);
  return logs.flatMap(f => parseLog(f, f.startsWith('books-') ? 'books' : 'export', fs.readFileSync(path.join(dir, f), 'utf-8'), shots))
    .sort((a, b) => b.start.localeCompare(a.start));
}

function handle(req: IncomingMessage, res: ServerResponse) {
  res.setHeader('Content-Type', 'application/json');
  res.setHeader('Cache-Control', 'no-store');
  if (req.method === 'GET' && req.url?.startsWith('/logs')) return res.end(JSON.stringify(history()));
  if (req.method === 'POST') {
    // Same-origin only: a page elsewhere can't start a sync through your browser.
    const origin = req.headers.origin, host = req.headers.host;
    if (origin && host && new URL(origin).host !== host) {
      res.statusCode = 403;
      return res.end(JSON.stringify({ error: 'cross-origin' }));
    }
    res.statusCode = start() ? 202 : 409;
  }
  res.end(JSON.stringify(job));
}

export function syncApi(): Plugin {
  // Must return nothing: Vite treats a function returned from configureServer as a post-hook.
  const mount = (server: { middlewares: { use: (path: string, fn: (req: IncomingMessage, res: ServerResponse) => void) => unknown } }) => {
    server.middlewares.use('/api/sync', handle);
  };
  return { name: 'books-sync-api', configureServer: mount, configurePreviewServer: mount };
}
