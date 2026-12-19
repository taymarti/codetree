import { useCallback, useEffect, useMemo, useState } from 'react';
import { loadFinance, refreshFinance, type Finance, type PlanView } from './lib/data';
import { addMonths, currentMonth, PERIOD_KINDS, periodLabel, type Period, type PeriodKind } from './lib/period';
import { monthLong } from './lib/format';
import { Overview } from './views/Overview';
import { Spending } from './views/Spending';
import { Plan } from './views/Plan';
import { Accounts } from './views/Accounts';
import { Bills } from './views/Bills';
import { SidebarAccounts } from './components/SidebarAccounts';
import { SyncLog } from './views/SyncLog';
import { runSync, syncHistory, syncStatus, type SyncJob, type SyncRun } from './lib/sync';

export type ViewName = 'overview' | 'spending' | 'plan' | 'accounts' | 'bills' | 'sync';
const VIEWS: { key: ViewName; label: string; short: string; icon: string; hint: string }[] = [
  { key: 'overview', label: 'Overview', short: 'Overview', icon: '◎', hint: 'The story of the period' },
  { key: 'spending', label: 'Spending', short: 'Spending', icon: '◔', hint: 'Where the money went' },
  { key: 'plan', label: 'Budget & forecast', short: 'Budget', icon: '◫', hint: 'Plan vs actual, and what is ahead' },
  { key: 'accounts', label: 'Accounts', short: 'Accounts', icon: '▤', hint: 'Balances, registers, reconciliation' },
  { key: 'bills', label: 'Bills', short: 'Bills', icon: '☰', hint: 'Recurring charges this month' },
  { key: 'sync', label: 'Sync log', short: 'Sync', icon: '⟳', hint: 'Quicken sync runs and errors' },
];

/** Everything a view needs to know about where the user is. Kept in the URL hash. */
export interface Nav {
  view: ViewName;
  period: Period;
  plan: PlanView;
  focus?: string; // e.g. a category key to open on the Spending view
}

function readHash(fallbackEnd: string): Nav {
  const q = new URLSearchParams(window.location.hash.slice(1));
  return {
    view: (q.get('v') as ViewName) || 'overview',
    period: { kind: (q.get('p') as PeriodKind) || 'month', end: q.get('m') || fallbackEnd },
    plan: (q.get('plan') as PlanView) || 'Smoothed bills',
    focus: q.get('f') ?? undefined,
  };
}

function writeHash(n: Nav) {
  const q = new URLSearchParams({ v: n.view, p: n.period.kind, m: n.period.end, plan: n.plan });
  if (n.focus) q.set('f', n.focus);
  window.history.replaceState(null, '', `#${q}`);
}

export function App() {
  const [data, setData] = useState<Finance | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [nav, setNavState] = useState<Nav | null>(null);

  const load = useCallback(async (refresh: boolean) => {
    setBusy(true);
    try {
      const d = await (refresh ? refreshFinance().catch(() => loadFinance()) : loadFinance());
      setData(d);
      setError(null);
      // Default: the last complete month, so the first screen tells a finished story.
      setNavState(n => n ?? readHash(d.months.filter(m => m < currentMonth()).at(-1) ?? d.months.at(-1)!));
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }, []);
  // Opening the app re-reads the latest export on the server (cheap), so a new Quicken sync
  // shows up without pressing Refresh. Retry and the server-down path use a plain load.
  useEffect(() => void load(true), [load]);
  // Links, back/forward and edited URLs change the hash without a reload.
  useEffect(() => {
    const onHash = () => setNavState(n => (n ? readHash(n.period.end) : n));
    window.addEventListener('hashchange', onHash);
    return () => window.removeEventListener('hashchange', onHash);
  }, []);

  const setNav = useCallback((patch: Partial<Nav>) => {
    setNavState(n => {
      const next = { ...n!, ...patch };
      if (patch.view && !('focus' in patch)) next.focus = undefined;
      writeHash(next);
      return next;
    });
    if (patch.view) window.scrollTo({ top: 0 });
  }, []);

  // "Sync with Quicken": runs the export on the PC (sync-api.ts), then reloads the books.
  const [sync, setSync] = useState<SyncJob | null>(null);
  const [history, setHistory] = useState<SyncRun[] | null>(null);
  const loadHistory = useCallback(() => { syncHistory().then(setHistory).catch(() => setHistory([])); }, []);
  const doSync = useCallback(async () => {
    try {
      const job = await runSync(setSync);
      if (job.state === 'done') await load(true);
    } catch (e) {
      setSync({ state: 'failed', lines: [e instanceof Error ? e.message : String(e)] });
    }
    loadHistory();
  }, [load, loadHistory]);
  useEffect(() => {
    loadHistory();
    // Join a sync started from another device (e.g. the phone) so this one shows its progress too.
    syncStatus().then(j => { setSync(j); if (j.state === 'running') void doSync(); }).catch(() => undefined);
  }, [loadHistory, doSync]);
  const latestExport = history?.find(r => r.kind === 'export' && r.outcome !== 'skipped');
  const syncAlert = sync?.state === 'failed' || sync?.state === 'locked'
    || ((!sync || sync.state === 'idle') && (latestExport?.outcome === 'failed' || latestExport?.outcome === 'locked'));

  if (!data || !nav) {
    return (
      <div className="splash">
        {error ? (
          <>
            <h2>Can't reach the books server</h2>
            <p className="muted">{error}</p>
            <p className="muted">Deephaven may still be starting (about a minute after sign-in). If it doesn't come back, run <code>Start Finance Tools.bat</code> on the PC, or see <code>deephaven\server.log</code>.</p>
            <button className="btn" onClick={() => load(false)}>Retry</button>
          </>
        ) : (
          <p className="muted">Loading your books…</p>
        )}
      </div>
    );
  }

  return (
    <div className="shell">
      <aside className="sidebar">
        <div className="brand">Books</div>
        <nav>
          {VIEWS.map(v => (
            <button key={v.key} className={`navitem ${nav.view === v.key ? 'active' : ''}`} onClick={() => setNav({ view: v.key })}>
              <span>{v.label}{v.key === 'sync' && syncAlert && <i className="alert-dot" title="Last sync had a problem" />}</span>
              <small>{v.hint}</small>
            </button>
          ))}
        </nav>
        <SidebarAccounts data={data} selected={nav.view === 'accounts' ? nav.focus : undefined}
          onOpen={account => setNav({ view: 'accounts', focus: account })} />
        <div className="sidebar-foot">
          <button className="btn ghost" disabled={busy || sync?.state === 'running'} onClick={doSync}
            title="Run One Step Update in Quicken, export, sync the books and reload">
            {sync?.state === 'running' ? 'Syncing with Quicken…' : busy ? 'Refreshing…' : 'Sync with Quicken'}
          </button>
          <SyncStatus job={sync} onOpenLog={() => setNav({ view: 'sync' })} />
          <small className="muted">Data loaded {data.loadedAt.toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' })}</small>
          {error && <small className="neg">{error}</small>}
        </div>
      </aside>
      <main>
        <PeriodBar nav={nav} months={data.months} setNav={setNav} onRefresh={doSync} busy={busy || sync?.state === 'running'} />
        <div className="sync-banner"><SyncStatus job={sync} onOpenLog={() => setNav({ view: 'sync' })} /></div>
        {nav.view === 'sync'
          ? <SyncLog job={sync} history={history} onSync={doSync} onReload={loadHistory} />
          : <Body data={data} nav={nav} setNav={setNav} />}
      </main>
      {/* Phone: bottom tab bar replaces the sidebar (see styles.css @media). */}
      <nav className="tabbar">
        {VIEWS.map(v => (
          <button key={v.key} className={nav.view === v.key ? 'active' : ''} onClick={() => setNav({ view: v.key })}>
            <span className="ico">{v.icon}{v.key === 'sync' && syncAlert && <i className="alert-dot" />}</span>{v.short}
          </button>
        ))}
      </nav>
    </div>
  );
}

function Body({ data, nav, setNav }: { data: Finance; nav: Nav; setNav: (p: Partial<Nav>) => void }) {
  switch (nav.view) {
    case 'overview': return <Overview data={data} nav={nav} setNav={setNav} />;
    case 'spending': return <Spending data={data} nav={nav} setNav={setNav} />;
    case 'plan': return <Plan data={data} nav={nav} setNav={setNav} />;
    case 'accounts': return <Accounts data={data} nav={nav} />;
    case 'bills': return <Bills data={data} nav={nav} setNav={setNav} />;
    case 'sync': return null; // rendered by App, which holds the sync state
  }
}

function PeriodBar({ nav, months, setNav, onRefresh, busy }: {
  nav: Nav; months: string[]; setNav: (p: Partial<Nav>) => void; onRefresh: () => void; busy: boolean;
}) {
  const first = months[0], last = months[months.length - 1];
  const options = useMemo(() => [...months].reverse(), [months]);
  const step = (k: number) => {
    const end = addMonths(nav.period.end, k);
    if (end >= first && end <= last) setNav({ period: { ...nav.period, end } });
  };
  return (
    <header className="periodbar">
      <div className="period-title">
        <h1>{periodLabel(nav.period)}</h1>
        {nav.period.end === currentMonth() && <span className="pill">month to date</span>}
        <button className="btn ghost small phone-only" onClick={onRefresh} disabled={busy} aria-label="Sync with Quicken">{busy ? '…' : '↻'}</button>
      </div>
      <div className="period-controls">
        <div className="seg">
          {PERIOD_KINDS.map(k => (
            <button key={k.kind} className={nav.period.kind === k.kind ? 'on' : ''} onClick={() => setNav({ period: { ...nav.period, kind: k.kind } })}>
              <span className="lg">{k.label}</span><span className="sm">{k.short}</span>
            </button>
          ))}
        </div>
        <div className="stepper">
          <button className="btn ghost" onClick={() => step(-1)} disabled={nav.period.end <= first} aria-label="Previous month">‹</button>
          <select value={nav.period.end} onChange={e => setNav({ period: { ...nav.period, end: e.target.value } })}>
            {options.map(m => <option key={m} value={m}>{monthLong(m)}</option>)}
          </select>
          <button className="btn ghost" onClick={() => step(1)} disabled={nav.period.end >= last} aria-label="Next month">›</button>
        </div>
      </div>
    </header>
  );
}

/** One line about the current sync: progress while running, the outcome after, errors in red. */
function SyncStatus({ job, onOpenLog }: { job: SyncJob | null; onOpenLog: () => void }) {
  if (!job || job.state === 'idle') return null;
  const last = job.lines.at(-1) ?? 'starting…';
  const at = job.finishedAt ? new Date(job.finishedAt).toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' }) : '';
  if (job.state === 'running') return <small className="muted sync-line">⏳ {last}</small>;
  if (job.state === 'done') return <small className="pos sync-line">✓ Synced with Quicken {at}</small>;
  return (
    <small className="neg sync-line clickable" onClick={onOpenLog}>
      {job.state === 'locked' ? '🔒 PC is locked: unlock it, then sync again.' : `✕ Sync failed: ${last}`} <u>Sync log ›</u>
    </small>
  );
}
