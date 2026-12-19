import { useMemo, useState } from 'react';
import { CartesianGrid, Legend, Line, LineChart, ReferenceLine, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts';
import type { Nav } from '../App';
import { PLAN_VIEWS, type Finance, type PlanView } from '../lib/data';
import { label, money0, monthLong, monthShort, moneyShort } from '../lib/format';
import { flows, NOT_SPENDING, plannedIncome, plannedSpend, TAXES } from '../lib/model';
import { currentMonth, monthProgress, periodLabel, periodMonths } from '../lib/period';
import { Card, Collapsible, PlanBar, Seg } from '../components/ui';

const VIEW_HELP: Record<PlanView, string> = {
  Budget: 'Cash timing: annual bills in their billing month, the bonus in December.',
  'Smoothed bills': 'Annual bills spread evenly (1/12 a month), like Quicken’s smoothed budget.',
  'Run-rate': 'Everything lumpy spread evenly: annual bills, bonus, its tax, match, Roth.',
};
const SERIES_COLOR: Record<string, string> = {
  Actual: 'var(--fg)', Budget: 'var(--c1)', 'Smoothed bills': 'var(--c2)', 'Run-rate': 'var(--c3)',
};
const NON_SPEND = NOT_SPENDING;

export function Plan({ data, nav, setNav }: { data: Finance; nav: Nav; setNav: (p: Partial<Nav>) => void }) {
  const months = periodMonths(nav.period);
  const pace = months.length === 1 ? monthProgress(months[0]) : 1;
  const actual = useMemo(() => flows(data.postings, months), [data, months.join()]);
  const plan = useMemo(() => plannedSpend(data.budget, nav.plan, months), [data, nav.plan, months.join()]);
  const planIncome = plannedIncome(data.budget, nav.plan, months);

  const actualByCat = useMemo(() => {
    const m = new Map<string, number>(), want = new Set(months);
    for (const p of data.postings) if (p.root === 'Expenses' && want.has(p.month)) m.set(p.group, (m.get(p.group) ?? 0) + p.amount);
    return m;
  }, [data, months.join()]);
  const cats = [...new Set([...plan.keys(), ...actualByCat.keys()])].filter(c => !NON_SPEND.has(c));
  const rows = cats.map(c => ({ key: c, plan: plan.get(c) ?? 0, actual: actualByCat.get(c) ?? 0 }))
    .filter(r => Math.abs(r.plan) > 0.5 || Math.abs(r.actual) > 0.5)
    .sort((a, b) => b.plan - a.plan || b.actual - a.actual);
  const planSpend = rows.reduce((s, r) => s + r.plan, 0);
  const planTaxes = plan.get(TAXES) ?? 0, planSavings = plan.get('Savings-And-Provisions') ?? 0;
  const planKept = planIncome - planTaxes - planSpend - planSavings;

  return (
    <div className="stack">
      <Card title="Plan" subtitle={VIEW_HELP[nav.plan]}
        action={<Seg value={nav.plan} onChange={v => setNav({ plan: v })} options={PLAN_VIEWS.map(v => ({ value: v, label: v }))} />}>
        <div className="kpis inner">
          {/* Pay and taxes land on paydays, so only spending is paced through an unfinished month. */}
          <Compare label="Income" plan={planIncome} actual={actual.income} pace={pace} lumpy good="up" />
          <Compare label="Taxes" plan={planTaxes} actual={actual.taxes} pace={pace} lumpy good="down" />
          <Compare label="Spending" plan={planSpend} actual={actual.spending} pace={pace} good="down" />
          <Compare label="Kept" plan={planKept} actual={actual.net} pace={pace} lumpy good="up"
            note={planSavings ? `plan also moves ${money0(planSavings)} to savings` : undefined} />
        </div>
      </Card>

      <Card title={`Spending vs plan · ${periodLabel(nav.period)}`}
        subtitle={pace < 1 ? `Month to date: the tick marks ${Math.round(pace * 100)}% of the plan, where spending would be if it were even across the month.` : 'Bar = share of plan used.'}>
        <table className="grid">
          <thead>
            <tr><th className="left">Category</th><th>Plan</th><th>Spent</th><th className="wide-col" /><th>Left</th></tr>
          </thead>
          <tbody>
            {rows.map(r => {
              const left = r.plan - r.actual;
              return (
                <tr key={r.key} className="clickable" onClick={() => setNav({ view: 'spending', focus: r.key })}>
                  <td className="left">{label(r.key)}</td>
                  <td className="num muted">{r.plan ? money0(r.plan) : '—'}</td>
                  <td className="num">{money0(r.actual)}</td>
                  <td className="wide-col"><PlanBar spent={r.actual} planned={r.plan} pace={pace} /></td>
                  <td className={`num ${left < -0.5 ? 'neg' : ''}`}>{r.plan ? (left < 0 ? `${money0(-left)} over` : money0(left)) : ''}</td>
                </tr>
              );
            })}
          </tbody>
          <tfoot>
            <tr><td className="left">Total</td><td className="num">{money0(planSpend)}</td><td className="num">{money0(actual.spending)}</td>
              <td className="wide-col"><PlanBar spent={actual.spending} planned={planSpend} pace={pace} /></td>
              <td className={`num ${planSpend - actual.spending < 0 ? 'neg' : ''}`}>{money0(planSpend - actual.spending)}</td></tr>
          </tfoot>
        </table>
      </Card>

      <Forecast data={data} selected={nav.plan} />

      <Card title="Annual plan" subtitle={`${nav.plan} · planned flows by category and month (income +, outflows −)`}>
        <AnnualGrid data={data} view={nav.plan} />
      </Card>
    </div>
  );
}

function Compare({ label: l, plan, actual, pace, good, note, lumpy = false }: {
  label: string; plan: number; actual: number; pace: number; good: 'up' | 'down'; note?: string; lumpy?: boolean;
}) {
  const inProgress = pace < 1;
  const target = lumpy ? plan : plan * pace;
  const diff = actual - target;
  const better = good === 'up' ? diff >= 0 : diff <= 0;
  return (
    <div className="kpi">
      <div className="kpi-label">{l}</div>
      <div className="kpi-value">{money0(actual)}</div>
      <div className="small muted">plan {money0(plan)}{inProgress && (lumpy ? ' this month · arrives on paydays' : ` · ${money0(target)} by today`)}</div>
      {Math.abs(diff) >= 0.5 && !(lumpy && inProgress) && <div className={`kpi-change ${better ? 'pos' : 'neg'}`}>{money0(Math.abs(diff))} {diff > 0 ? 'above' : 'below'}</div>}
      {note && <div className="small muted">{note}</div>}
    </div>
  );
}

function Forecast({ data, selected }: { data: Finance; selected: PlanView }) {
  const [mode, setMode] = useState<'monthly' | 'cumulative'>('cumulative');
  const [shown, setShown] = useState<Set<string>>(new Set(['Actual', 'Budget', 'Smoothed bills', 'Run-rate']));
  const chart = useMemo(() => {
    const by = new Map<string, Record<string, number | string>>();
    for (const f of data.forecast) {
      const row = by.get(f.month) ?? by.set(f.month, { month: f.month }).get(f.month)!;
      row[f.view] = mode === 'monthly' ? f.net : f.cumulative;
    }
    return [...by.values()].sort((a, b) => String(a.month).localeCompare(String(b.month)));
  }, [data, mode]);
  const now = currentMonth();
  const toggle = (k: string) => setShown(s => { const n = new Set(s); n.has(k) ? n.delete(k) : n.add(k); return n; });
  const end = chart.at(-1);
  return (
    <Card title="Forecast" subtitle={mode === 'cumulative'
      ? 'Running total of what you keep (net of taxes and spending) since May 2026, actual vs each plan.'
      : 'What you keep each month, actual vs each plan. Smoothing flattens the December bonus and annual bills.'}
      action={<Seg value={mode} onChange={setMode} options={[{ value: 'cumulative', label: 'Cumulative' }, { value: 'monthly', label: 'Monthly' }]} />}>
      <div className="legend-toggles">
        {['Actual', ...PLAN_VIEWS].map(k => (
          <button key={k} className={`chip ${shown.has(k) ? 'on' : ''} ${k === selected ? 'sel' : ''}`} onClick={() => toggle(k)}>
            <i style={{ background: SERIES_COLOR[k] }} />{k}
            {mode === 'cumulative' && end && typeof end[k] === 'number' && k !== 'Actual' && <span className="muted"> · {moneyShort(end[k] as number)} by {monthShort(String(end.month))}</span>}
          </button>
        ))}
      </div>
      <ResponsiveContainer width="100%" height={300}>
        <LineChart data={chart} margin={{ top: 8, right: 16, left: 8, bottom: 0 }}>
          <CartesianGrid vertical={false} stroke="var(--grid)" />
          <XAxis dataKey="month" tickFormatter={monthShort} tick={{ fill: 'var(--muted)', fontSize: 12 }} axisLine={false} tickLine={false} />
          <YAxis tickFormatter={moneyShort} tick={{ fill: 'var(--muted)', fontSize: 12 }} axisLine={false} tickLine={false} width={60} />
          <Tooltip formatter={(v: number) => money0(v)} labelFormatter={(m: string) => monthLong(m)}
            contentStyle={{ background: 'var(--card)', border: '1px solid var(--line)', borderRadius: 8 }} />
          <ReferenceLine x={now} stroke="var(--muted)" strokeDasharray="4 4" label={{ value: 'today', fill: 'var(--muted)', fontSize: 11, position: 'insideTopRight' }} />
          <ReferenceLine y={0} stroke="var(--line)" />
          <Legend content={() => null} />
          {['Actual', ...PLAN_VIEWS].filter(k => shown.has(k)).map(k => (
            <Line key={k} dataKey={k} stroke={SERIES_COLOR[k]} strokeWidth={k === 'Actual' || k === selected ? 2.5 : 1.5}
              strokeDasharray={k === 'Actual' ? undefined : k === selected ? undefined : '5 4'} dot={k === 'Actual' ? { r: 3 } : false}
              connectNulls isAnimationActive={false} />
          ))}
        </LineChart>
      </ResponsiveContainer>
    </Card>
  );
}

function AnnualGrid({ data, view }: { data: Finance; view: PlanView }) {
  const years = [...new Set(data.budget.map(b => b.month.slice(0, 4)))].sort();
  const [year, setYear] = useState(years.includes(currentMonth().slice(0, 4)) ? currentMonth().slice(0, 4) : years[0]);
  const months = Array.from({ length: 12 }, (_, i) => `${year}-${String(i + 1).padStart(2, '0')}`);
  const grid = useMemo(() => {
    const m = new Map<string, Map<string, number>>();
    for (const b of data.budget) {
      if (b.view !== view || !b.month.startsWith(year)) continue;
      const row = m.get(b.category) ?? m.set(b.category, new Map()).get(b.category)!;
      row.set(b.month, (row.get(b.month) ?? 0) + b.budget);
    }
    return [...m.entries()].sort((a, b) => (a[0] === 'Income' ? -1 : b[0] === 'Income' ? 1 : a[0].localeCompare(b[0])));
  }, [data, view, year]);
  const col = (m: string) => grid.reduce((s, [, r]) => s + (r.get(m) ?? 0), 0);
  const fmt = (v: number) => (Math.abs(v) < 0.5 ? '–' : Math.round(v).toLocaleString());
  return (
    <Collapsible header={<span>Show {year} plan by month</span>}>
      <div className="row gap pad-b">
        <Seg value={year} onChange={setYear} options={years.map(y => ({ value: y, label: y }))} />
      </div>
      <div className="scroll-x">
        <table className="grid compact annual">
          <thead><tr><th className="left">Category</th>{months.map(m => <th key={m}>{monthShort(m).slice(0, 3)}</th>)}<th>Year</th></tr></thead>
          <tbody>
            {grid.map(([cat, r]) => {
              const tot = months.reduce((s, m) => s + (r.get(m) ?? 0), 0);
              return (
                <tr key={cat}>
                  <td className="left nowrap">{label(cat)}</td>
                  {months.map(m => <td key={m} className={`num ${(r.get(m) ?? 0) > 0 ? 'pos' : ''}`}>{fmt(r.get(m) ?? 0)}</td>)}
                  <td className="num strong">{fmt(tot)}</td>
                </tr>
              );
            })}
          </tbody>
          <tfoot>
            <tr><td className="left">Net (kept)</td>{months.map(m => <td key={m} className="num">{fmt(col(m))}</td>)}
              <td className="num strong">{fmt(months.reduce((s, m) => s + col(m), 0))}</td></tr>
          </tfoot>
        </table>
      </div>
    </Collapsible>
  );
}
