import { useMemo, useState } from 'react';
import type { Finance, Posting } from '../lib/data';
import { dateShort, label, money0, monthLong } from '../lib/format';
import { dailySpend, merchantOf, merchants } from '../lib/insights';
import { Delta } from './ui';

/** A merchant or a day chosen in these tabs; filters the transaction list below. */
export interface Pick {
  label: string;
  match: (p: Posting) => boolean;
}

export function Merchants({ data, months, prev, hasPrev, pick, onPick }: {
  data: Finance; months: string[]; prev: string[]; hasPrev: boolean; pick: Pick | null; onPick: (p: Pick | null) => void;
}) {
  const list = useMemo(() => merchants(data.postings, months, prev), [data, months.join(), prev.join()]);
  const [shown, setShown] = useState(20);
  const total = list.reduce((s, m) => s + m.total, 0);
  return (
    <>
      <table className="grid">
        <thead>
          <tr>
            <th className="left">Merchant</th><th className="left hide-sm">Category</th><th>Visits</th><th className="hide-sm">Average</th>
            <th>Total</th><th className="hide-sm">Share</th>{hasPrev && <th className="hide-sm">vs previous</th>}<th className="hide-sm">Last</th>
          </tr>
        </thead>
        <tbody>
          {list.slice(0, shown).map(m => (
            <tr key={m.name} className={`clickable ${pick?.label === m.name ? 'selected' : ''}`}
              onClick={() => onPick(pick?.label === m.name ? null : { label: m.name, match: p => merchantOf(p) === m.name })}>
              <td className="left">{m.name}</td>
              <td className="left small muted hide-sm">{label(m.category)}</td>
              <td className="num">{m.count}</td>
              <td className="num hide-sm">{money0(m.total / m.count)}</td>
              <td className="num strong">{money0(m.total)}</td>
              <td className="num muted hide-sm">{total ? `${Math.round((m.total / total) * 100)}%` : ''}</td>
              {hasPrev && <td className="num hide-sm">{m.previous ? <Delta value={m.total - m.previous} /> : <span className="pill">new</span>}</td>}
              <td className="num muted small hide-sm">{dateShort(m.last)}</td>
            </tr>
          ))}
        </tbody>
      </table>
      {list.length > shown && <button className="btn ghost wide" onClick={() => setShown(shown + 30)}>Show more ({list.length - shown} left)</button>}
    </>
  );
}

const DOW = ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'];

/** Copilot-style daily heatmap: one calendar per month of the period (latest first, up to 6). */
export function SpendCalendar({ data, months, pick, onPick }: { data: Finance; months: string[]; pick: Pick | null; onPick: (p: Pick | null) => void }) {
  const days = useMemo(() => dailySpend(data.postings, months), [data, months.join()]);
  const values = [...days.values()].sort((a, b) => a - b);
  const p90 = values[Math.floor(values.length * 0.9)] ?? 1;
  const today = new Date().toISOString().slice(0, 10);
  return (
    <div className="calendars">
      {[...months].reverse().slice(0, 6).map(m => {
        const first = new Date(`${m}-01T00:00:00Z`);
        const n = new Date(Date.UTC(first.getUTCFullYear(), first.getUTCMonth() + 1, 0)).getUTCDate();
        const cells: (string | null)[] = [...Array(first.getUTCDay()).fill(null), ...Array.from({ length: n }, (_, i) => `${m}-${String(i + 1).padStart(2, '0')}`)];
        const monthTotal = [...days.entries()].filter(([d]) => d.startsWith(m)).reduce((s, [, v]) => s + v, 0);
        const quiet = cells.filter(d => d && d <= today && !(days.get(d) ?? 0)).length;
        return (
          <div key={m} className="cal">
            <div className="cal-head"><b>{monthLong(m)}</b><span className="muted small">{money0(monthTotal)} · {quiet} no-spend day{quiet === 1 ? '' : 's'}</span></div>
            <div className="cal-grid">
              {DOW.map(d => <div key={d} className="cal-dow">{d[0]}</div>)}
              {cells.map((d, i) => {
                if (!d) return <div key={i} />;
                const v = days.get(d) ?? 0;
                const heat = v <= 0 ? 0 : Math.min(1, 0.15 + (v / p90) * 0.85);
                return (
                  <button key={d} className={`cal-day ${pick?.label === dateShort(new Date(`${d}T00:00:00Z`)) ? 'sel' : ''} ${d > today ? 'future' : ''}`}
                    style={{ background: heat ? `color-mix(in srgb, var(--spend) ${Math.round(heat * 100)}%, transparent)` : undefined }}
                    title={`${d}: ${money0(v)}`} disabled={d > today}
                    onClick={() => {
                      const lbl = dateShort(new Date(`${d}T00:00:00Z`));
                      onPick(pick?.label === lbl ? null : { label: lbl, match: p => p.date.toISOString().slice(0, 10) === d });
                    }}>
                    <span>{Number(d.slice(8))}</span>
                    {v > 0 && <small>{v >= 1000 ? `${(v / 1000).toFixed(1)}k` : Math.round(v)}</small>}
                  </button>
                );
              })}
            </div>
          </div>
        );
      })}
    </div>
  );
}
