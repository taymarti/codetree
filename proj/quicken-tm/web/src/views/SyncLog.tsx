import type { SyncJob, SyncRun } from '../lib/sync';
import { Card, Collapsible } from '../components/ui';

const OUTCOME_TONE: Record<string, string> = {
  ok: 'paid', failed: 'missing', locked: 'changed', skipped: '', 'no new export': '', incomplete: 'changed',
};
const KIND = { export: 'Quicken export', books: 'Books sync' };

/** Every recent export / books-sync run (scheduled, on unlock, or from the Sync button), newest first. */
export function SyncLog({ job, history, onSync, onReload }: {
  job: SyncJob | null; history: SyncRun[] | null; onSync: () => void; onReload: () => void;
}) {
  return (
    <div className="stack">
      <Card title="Sync with Quicken"
        subtitle="Runs One Step Update in Quicken, exports a QIF, syncs it into the books and reloads the app. Quicken is driven through its menus, so the PC must be unlocked."
        action={<div className="row gap">
          <button className="btn ghost small" onClick={onReload}>Reload log</button>
          <button className="btn" onClick={onSync} disabled={job?.state === 'running'}>{job?.state === 'running' ? 'Syncing…' : 'Sync now'}</button>
        </div>}>
        {job && job.state !== 'idle' ? (
          <div className={`syncjob ${job.state}`}>
            <div className="row between">
              <b>{{ running: 'Running…', done: 'Finished', failed: 'Failed', locked: 'PC is locked', idle: '' }[job.state]}</b>
              <span className="muted small">
                {job.startedAt && `started ${new Date(job.startedAt).toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' })}`}
                {job.finishedAt && ` · ended ${new Date(job.finishedAt).toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' })}`}
              </span>
            </div>
            {job.state === 'locked' && <p className="small">Unlock the PC and press Sync again, or just unlock it: the scheduled task exports on unlock.</p>}
            <pre className="loglines">{job.lines.join('\n') || '…'}</pre>
          </div>
        ) : <p className="muted small">No sync started from the app since the server started.</p>}
      </Card>

      <Card title="Recent runs" subtitle="From the scheduled task (nightly, on unlock, at sign-in), the desktop shortcut and the Sync button.">
        {!history ? <p className="muted small">Loading…</p> : history.length === 0 ? <p className="muted small">No logs found.</p> : (
          <div className="runs">
            {history.map((r, i) => (
              <Collapsible key={`${r.kind}-${r.start}-${i}`} header={
                <div className="run-head">
                  <span className="run-time">{r.start.slice(5, 16)}</span>
                  <span className="run-kind">{KIND[r.kind]}</span>
                  <span className={`status ${OUTCOME_TONE[r.outcome] ?? ''}`}>{r.outcome}</span>
                  <span className="run-sum muted small">{r.summary}</span>
                </div>
              }>
                <pre className="loglines">{r.lines.map(l => `${l.time} ${l.level === 'INFO' ? '' : l.level + ' '}${l.msg}`).join('\n')}</pre>
                {r.screenshot && <p className="muted small">Screenshot of the screen at the failure: <code>_automation\logs\{r.screenshot}</code></p>}
              </Collapsible>
            ))}
          </div>
        )}
      </Card>
    </div>
  );
}
