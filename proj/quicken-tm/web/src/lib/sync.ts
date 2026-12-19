/** Client for the "Sync with Quicken" endpoint in sync-api.ts (served by Vite on this PC). */

export type SyncState = 'idle' | 'running' | 'done' | 'failed' | 'locked';
export interface SyncJob {
  state: SyncState;
  lines: string[];
  startedAt?: string;
  finishedAt?: string;
  code?: number | null;
}

export type Outcome = 'ok' | 'failed' | 'locked' | 'skipped' | 'no new export' | 'incomplete';
export interface SyncRun {
  kind: 'export' | 'books';
  start: string;
  end: string;
  outcome: Outcome;
  summary: string;
  lines: { time: string; level: string; msg: string }[];
  screenshot?: string;
}

async function call<T>(url: string, init?: RequestInit): Promise<T> {
  const r = await fetch(url, { cache: 'no-store', ...init });
  if (!r.ok && r.status !== 409) throw new Error(`${url}: HTTP ${r.status}`);
  return r.json() as Promise<T>;
}

export const syncStatus = () => call<SyncJob>('/api/sync');
export const startSync = () => call<SyncJob>('/api/sync', { method: 'POST' });
export const syncHistory = () => call<SyncRun[]>('/api/sync/logs');

/** Start a sync (or join one already running) and report progress until it finishes. */
export async function runSync(onProgress: (job: SyncJob) => void): Promise<SyncJob> {
  let job = await startSync();
  onProgress(job);
  while (job.state === 'running') {
    await new Promise(r => setTimeout(r, 2000));
    job = await syncStatus();
    onProgress(job);
  }
  return job;
}
