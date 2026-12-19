import { Fragment, useEffect, useMemo, useState } from 'react';
import type { Nav } from '../App';
import type { Finance, Posting } from '../lib/data';
import { label, money0, pct, tagLabel } from '../lib/format';
import { plannedSpend, TAXES, transactions } from '../lib/model';
import { addMonths, monthProgress, monthsBetween, periodLabel, periodMonths, previousPeriod } from '../lib/period';
import { Card, Delta, PlanBar, Seg, Sparkline } from '../components/ui';
import { TxnTable } from '../components/TxnTable';
import { Merchants, SpendCalendar, type Pick } from '../components/SpendingExtras';

type GroupBy = 'category' | 'tag';

interface Node {
  key: string;
  name: string;
  badge?: string;
  amount: number;
  previous: number;
  count: number;
  match: (p: Posting) => boolean;
  children: Node[];
}

const top = (p: Posting) => p.category.split(':')[0];
const sub = (p: Posting) => p.category.split(':').slice(0, 2).join(':');

function build(postings: Posting[], months: string[], prev: string[], groupBy: GroupBy, taxes: boolean): Node[] {
  const cur = new Set(months), before = new Set(prev);
  const l1 = groupBy === 'category' ? top : (p: Posting) => p.tag || '(untagged)';
  const l2 = groupBy === 'category' ? sub : top;
  const roots = new Map<string, Node & { kids: Map<string, Node> }>();
  for (const p of postings) {
    if (p.root !== 'Expenses' || (!taxes && p.group === TAXES)) continue;
    const isCur = cur.has(p.month), isPrev = before.has(p.month);
    if (!isCur && !isPrev) continue;
    const k1 = l1(p), k2 = l2(p);
    let r = roots.get(k1);
    if (!r) {
      const t = tagLabel(k1 === '(untagged)' ? '' : k1);
      r = {
        key: k1, name: groupBy === 'category' ? label(k1) : t.name, badge: groupBy === 'tag' ? t.letter : undefined,
        amount: 0, previous: 0, count: 0, children: [], kids: new Map(), match: q => l1(q) === k1,
      };
      roots.set(k1, r);
    }
    let c = r.kids.get(k2);
    if (!c) {
      const name = groupBy === 'category' ? (k2.includes(':') ? label(k2.split(':')[1]) : 'General') : label(k2);
      r.kids.set(k2, (c = { key: `${k1}|${k2}`, name, amount: 0, previous: 0, count: 0, children: [], match: q => l1(q) === k1 && l2(q) === k2 }));
    }
    for (const n of [r, c]) {
      if (isCur) { n.amount += p.amount; n.count++; }
      if (isPrev) n.previous += p.amount;
    }
  }
  const order = (a: Node, b: Node) => groupBy === 'tag' && a.badge && b.badge ? a.badge.localeCompare(b.badge) : b.amount - a.amount;
  return [...roots.values()].map(r => ({ ...r, children: [...r.kids.values()].filter(c => c.amount || c.previous).sort((a, b) => b.amount - a.amount) }))
    .filter(r => Math.abs(r.amount) > 0.005 || Math.abs(r.previous) > 0.005).sort(order);
}

export function Spending({ data, nav, setNav }: { data: Finance; nav: Nav; setNav: (p: Partial<Nav>) => void }) {
  const [mode, setMode] = useState<'categories' | 'merchants' | 'calendar'>('categories');
  const [pick, setPick] = useState<Pick | null>(null); // merchant or day chosen in the other tabs
  const [groupBy, setGroupBy] = useState<GroupBy>('category');
  const [taxes, setTaxes] = useState(false);
  const months = periodMonths(nav.period);
  const prev = previousPeriod(nav.period);
  const hasPrev = prev.some(m => data.months.includes(m));
  const tree = useMemo(() => build(data.postings, months, prev, groupBy, taxes), [data, months.join(), prev.join(), groupBy, taxes]);
  const total = tree.reduce((s, n) => s + n.amount, 0);
  const plan = useMemo(() => plannedSpend(data.budget, nav.plan, months), [data, nav.plan, months.join()]);
  const pace = months.length === 1 ? monthProgress(months[0]) : 1;
  const trendMonths = monthsBetween(addMonths(nav.period.end, -5), nav.period.end);

  const [open, setOpen] = useState<Set<string>>(new Set(nav.focus ? [nav.focus] : []));
  const [selected, setSelected] = useState<string | null>(nav.focus ?? null);
  useEffect(() => { if (nav.focus) { setMode('categories'); setGroupBy('category'); setOpen(new Set([nav.focus])); setSelected(nav.focus); } }, [nav.focus]);

  const selNode = tree.flatMap(n => [n, ...n.children]).find(n => n.key === selected) ?? null;
  const rows = useMemo(
    () => {
      const filter = mode === 'categories' ? selNode?.match : pick?.match;
      return transactions(data.postings, months, p => p.root === 'Expenses' && (taxes || p.group !== TAXES) && (filter ? filter(p) : true));
    },
    [data, months.join(), selNode, taxes, mode, pick],
  );
  const toggle = (k: string) => setOpen(o => { const n = new Set(o); n.has(k) ? n.delete(k) : n.add(k); return n; });
  const select = (k: string) => setSelected(s => (s === k ? null : k));

  return (
    <div className="stack">
      <Card
        title={`Spending · ${money0(total)}`}
        subtitle={`${periodLabel(nav.period)} · click a row to see its transactions, ▸ to break it down`}
        action={
          <div className="row gap wrap">
            <Seg value={mode} onChange={v => { setMode(v); setPick(null); }}
              options={[{ value: 'categories', label: 'Categories' }, { value: 'merchants', label: 'Merchants' }, { value: 'calendar', label: 'Calendar' }]} />
            {mode === 'categories' && <Seg value={groupBy} onChange={v => { setGroupBy(v); setOpen(new Set()); setSelected(null); setNav({ focus: undefined }); }}
              options={[{ value: 'category', label: 'By category' }, { value: 'tag', label: 'By budget bucket' }]} />}
            <label className="check"><input type="checkbox" checked={taxes} onChange={e => setTaxes(e.target.checked)} /> Include taxes</label>
          </div>
        }
      >
        {mode === 'merchants' && <Merchants data={data} months={months} prev={prev} hasPrev={hasPrev} pick={pick} onPick={setPick} />}
        {mode === 'calendar' && <SpendCalendar data={data} months={months} pick={pick} onPick={setPick} />}
        {mode === 'categories' && <table className="grid tree">
          <thead>
            <tr>
              <th className="left">{groupBy === 'category' ? 'Category' : 'Bucket'}</th>
              <th>Spent</th>
              <th>Share</th>
              {groupBy === 'category' && <th className="wide-col">vs {nav.plan.toLowerCase()} plan</th>}
              {hasPrev && <th>vs previous</th>}
              <th className="spark-col">Last 6 months</th>
            </tr>
          </thead>
          <tbody>
            {tree.map(n => {
              const isOpen = open.has(n.key);
              const p = groupBy === 'category' ? plan.get(n.key) ?? 0 : 0;
              return (
                <Fragment key={n.key}>
                  <tr className={`clickable l1 ${selected === n.key ? 'selected' : ''}`} onClick={() => select(n.key)}>
                    <td className="left">
                      <button className="chev-btn" onClick={e => { e.stopPropagation(); toggle(n.key); }} aria-label="Expand">{n.children.length > 1 ? (isOpen ? '▾' : '▸') : ''}</button>
                      {n.badge && <span className="tagletter">{n.badge}</span>}
                      {n.name} <span className="muted small">{n.count}</span>
                    </td>
                    <td className="num">{money0(n.amount)}</td>
                    <td className="num muted">{total ? pct(n.amount / total) : ''}</td>
                    {groupBy === 'category' && (
                      <td className="wide-col">
                        <div className="row gap"><PlanBar spent={n.amount} planned={p} pace={pace} /><span className="muted small nowrap">{p ? money0(p) : 'no plan'}</span></div>
                      </td>
                    )}
                    {hasPrev && <td className="num"><Delta value={n.amount - n.previous} /></td>}
                    <td className="spark-col"><Sparkline values={trend(data.postings, trendMonths, n.match)} /></td>
                  </tr>
                  {isOpen && n.children.map(c => (
                    <tr key={c.key} className={`clickable l2 ${selected === c.key ? 'selected' : ''}`} onClick={() => select(c.key)}>
                      <td className="left">{c.name} <span className="muted small">{c.count}</span></td>
                      <td className="num">{money0(c.amount)}</td>
                      <td className="num muted">{total ? pct(c.amount / total) : ''}</td>
                      {groupBy === 'category' && <td />}
                      {hasPrev && <td className="num"><Delta value={c.amount - c.previous} /></td>}
                      <td className="spark-col"><Sparkline values={trend(data.postings, trendMonths, c.match)} /></td>
                    </tr>
                  ))}
                </Fragment>
              );
            })}
          </tbody>
        </table>}
      </Card>

      <Card title={(mode === 'categories' ? selNode?.name : pick?.label) ? `Transactions · ${mode === 'categories' ? selNode!.name : pick!.label}` : 'All transactions'}
        action={(mode === 'categories' ? selNode : pick) && <button className="btn ghost small" onClick={() => { setSelected(null); setPick(null); setNav({ focus: undefined }); }}>Show all</button>}>
        <TxnTable key={`${mode}-${mode === 'categories' ? selected ?? 'all' : pick?.label ?? 'all'}`} rows={rows} />
      </Card>
    </div>
  );
}

function trend(postings: Posting[], months: string[], match: (p: Posting) => boolean): number[] {
  const by = new Map(months.map(m => [m, 0]));
  for (const p of postings) if (p.root === 'Expenses' && by.has(p.month) && match(p)) by.set(p.month, by.get(p.month)! + p.amount);
  return months.map(m => by.get(m)!);
}

