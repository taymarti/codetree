import { useMemo, useState } from 'react';
import { Bar, CartesianGrid, Cell, ComposedChart, ReferenceLine, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts';
import type { Finance, PlanView } from '../lib/data';
import { money0, moneyShort } from '../lib/format';
import { monthProgress } from '../lib/period';
import { Card, Seg } from './ui';

/** Your Quicken tag framework: income at the top, each bucket a step down, overage last. */
const BUCKETS: Record<string, string> = {
  A: 'Income', B: 'Tax', C: 'Provisions', D: 'Finance', E: 'Insurance', F: 'Fixed essential',
  G: 'Fixed discretionary', H: 'Prepaid local', I: 'Local', J: 'Non-local', K: 'CapEx', L: 'OpEx', M: 'Overage',
};
const UNTAGGED = '–';

interface Step {
  letter: string;
  name: string;
  actual: number; // flow: income +, outflow -
  plan: number;
}

function steps(f: Finance, months: string[], view: PlanView): Step[] {
  const want = new Set(months);
  const actual = new Map<string, number>(), plan = new Map<string, number>();
  const letter = (tag: string) => (tag && BUCKETS[tag[0]] ? tag[0] : UNTAGGED);
  for (const p of f.postings) {
    if (!want.has(p.month) || (p.root !== 'Income' && p.root !== 'Expenses')) continue;
    actual.set(letter(p.tag), (actual.get(letter(p.tag)) ?? 0) - p.amount);
  }
  for (const b of f.budget) {
    if (b.view !== view || !want.has(b.month)) continue;
    plan.set(letter(b.tag), (plan.get(letter(b.tag)) ?? 0) + b.budget);
  }
  return [...new Set([...actual.keys(), ...plan.keys()])]
    .filter(k => Math.abs(actual.get(k) ?? 0) > 0.5 || Math.abs(plan.get(k) ?? 0) > 0.5)
    .sort((a, b) => (a === UNTAGGED ? 1 : b === UNTAGGED ? -1 : a.localeCompare(b)))
    .map(k => ({ letter: k, name: BUCKETS[k] ?? 'Untagged', actual: actual.get(k) ?? 0, plan: plan.get(k) ?? 0 }));
}

/**
 * The P&L waterfall: start from A (income) and step down through each bucket to what is left.
 * Floating bars use Recharts range values [from, to].
 */
export function PnlWaterfall({ data, months, view }: { data: Finance; months: string[]; view: PlanView }) {
  const [basis, setBasis] = useState<'actual' | 'plan'>('actual');
  const list = useMemo(() => steps(data, months, view), [data, months.join(), view]);
  const pace = months.length === 1 ? monthProgress(months[0]) : 1;
  const chart = useMemo(() => {
    let run = 0;
    const rows = list.map(s => {
      const v = basis === 'actual' ? s.actual : s.plan;
      const from = run;
      run += v;
      return { label: `${s.letter} ${s.name}`, range: [from, run] as [number, number], value: v, kind: v >= 0 ? 'in' : 'out' };
    });
    rows.push({ label: basis === 'actual' ? 'Kept' : 'Plan kept', range: [0, run], value: run, kind: run >= 0 ? 'total' : 'deficit' });
    return rows;
  }, [list, basis]);
  const kept = list.reduce((s, x) => s + x.actual, 0), planKept = list.reduce((s, x) => s + x.plan, 0);
  if (!list.length) return null;

  const fill = { in: 'var(--income)', out: 'var(--spend)', total: 'var(--accent)', deficit: 'var(--neg)' } as const;
  return (
    <Card title="P&L waterfall" subtitle={`A income stepping down through your buckets to what you kept · ${view.toLowerCase()} plan`}
      action={<Seg value={basis} onChange={setBasis} options={[{ value: 'actual', label: 'Actual' }, { value: 'plan', label: 'Plan' }]} />}>
      <ResponsiveContainer width="100%" height={280}>
        <ComposedChart data={chart} margin={{ top: 8, right: 8, left: 8, bottom: 0 }}>
          <CartesianGrid vertical={false} stroke="var(--grid)" />
          <XAxis dataKey="label" interval={0} tick={{ fill: 'var(--muted)', fontSize: 11 }} axisLine={false} tickLine={false}
            tickFormatter={(l: string) => l.split(' ')[0]} />
          <YAxis tickFormatter={moneyShort} tick={{ fill: 'var(--muted)', fontSize: 12 }} axisLine={false} tickLine={false} width={60} />
          <ReferenceLine y={0} stroke="var(--line)" />
          <Tooltip cursor={{ fill: 'var(--hover)' }} content={({ active, payload }) => {
            const r = active && payload?.[0]?.payload as (typeof chart)[number] | undefined;
            return r ? <div className="tip"><b>{r.label}</b><div><span>{r.kind === 'total' || r.kind === 'deficit' ? 'Left' : 'Flow'}</span><span className="num">{money0(r.value)}</span></div></div> : null;
          }} />
          <Bar dataKey="range" isAnimationActive={false} radius={2} maxBarSize={44}>
            {chart.map((r, i) => <Cell key={i} fill={fill[r.kind as keyof typeof fill]} />)}
          </Bar>
        </ComposedChart>
      </ResponsiveContainer>
      <table className="grid compact">
        <thead><tr><th className="left">Bucket</th><th>Actual</th><th>Plan{pace < 1 ? ' (month)' : ''}</th><th className="hide-sm">Difference</th></tr></thead>
        <tbody>
          {list.map(s => {
            const diff = s.actual - s.plan; // flows: positive diff is always better (more in / less out)
            return (
              <tr key={s.letter}>
                <td className="left"><span className="tagletter">{s.letter}</span>{s.name}</td>
                <td className={`num ${s.actual > 0 ? 'pos' : ''}`}>{money0(s.actual)}</td>
                <td className="num muted">{s.plan ? money0(s.plan) : '—'}</td>
                <td className={`num hide-sm ${pace < 1 && s.letter <= 'C' ? 'muted' : diff >= 0.5 ? 'pos' : diff <= -0.5 ? 'neg' : 'muted'}`}>
                  {Math.abs(diff) < 0.5 ? '—' : `${diff > 0 ? '+' : '−'}${money0(Math.abs(diff))}`}
                </td>
              </tr>
            );
          })}
        </tbody>
        <tfoot>
          <tr>
            <td className="left">Kept</td>
            <td className={`num ${kept >= 0 ? 'pos' : 'neg'}`}>{money0(kept)}</td>
            <td className="num">{money0(planKept)}</td>
            <td className={`num hide-sm ${kept - planKept >= 0 ? 'pos' : 'neg'}`}>{`${kept - planKept >= 0 ? '+' : '−'}${money0(Math.abs(kept - planKept))}`}</td>
          </tr>
        </tfoot>
      </table>
      {pace < 1 && <p className="muted small">Month in progress: plan figures are for the whole month, and income and tax arrive on paydays.</p>}
    </Card>
  );
}
