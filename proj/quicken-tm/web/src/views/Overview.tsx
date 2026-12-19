import { useMemo } from 'react';
import { Bar, CartesianGrid, Cell, ComposedChart, Line, ReferenceLine, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts';
import type { Nav } from '../App';
import type { Finance } from '../lib/data';
import { money0, monthLong, monthShort, moneyShort, pct, signed } from '../lib/format';
import { flows, monthlyFlows, netWorthAt, NOT_SPENDING, plannedSpend, spendingTree, UNCATEGORIZED, transactions } from '../lib/model';
import { addMonths, currentMonth, monthProgress, monthsBetween, periodLabel, periodMonths, previousPeriod } from '../lib/period';
import { Card, Delta, Kpi, PlanBar } from '../components/ui';
import { CashFlow, Insights, ThisMonth } from '../components/Smart';
import { PnlWaterfall } from '../components/Waterfall';

export function Overview({ data, nav, setNav }: { data: Finance; nav: Nav; setNav: (p: Partial<Nav>) => void }) {
  const months = periodMonths(nav.period);
  const prev = previousPeriod(nav.period);
  const hasPrev = prev.some(m => data.months.includes(m));
  const cur = useMemo(() => flows(data.postings, months), [data, months.join()]);
  const before = useMemo(() => flows(data.postings, prev), [data, prev.join()]);
  const tree = useMemo(() => spendingTree(data.postings, months, prev), [data, months.join(), prev.join()]);
  const plan = useMemo(() => plannedSpend(data.budget, nav.plan, months), [data, nav.plan, months.join()]);
  const planTotal = [...plan.entries()].filter(([c]) => !NOT_SPENDING.has(c)).reduce((s, [, v]) => s + v, 0);
  const pace = months.length === 1 ? monthProgress(months[0]) : 1;
  const nwEnd = netWorthAt(data.postings, nav.period.end);
  const nwStart = netWorthAt(data.postings, addMonths(months[0], -1));

  const trendMonths = monthsBetween(data.months[0] > addMonths(nav.period.end, -11) ? data.months[0] : addMonths(nav.period.end, -11), nav.period.end);
  const trend = useMemo(() => monthlyFlows(data, trendMonths).map(f => ({
    month: f.month, income: f.takeHome, spending: -f.spending, net: f.net,
  })), [data, trendMonths.join()]);

  const reviewRows = useMemo(
    () => transactions(data.postings, months, p => p.root === 'Expenses' || p.root === 'Income').filter(r => r.needsReview),
    [data, months.join()],
  );
  const uncategorized = reviewRows.filter(r => UNCATEGORIZED.has(r.category.split(':')[0]));
  const billMonth = data.bills.filter(b => b.month === nav.period.end);
  const missing = billMonth.filter(b => ['missing', 'zombie', 'resumed'].includes(b.status));
  const changed = billMonth.filter(b => b.status === 'changed');
  const mismatches = data.checks.filter(c => Math.abs(c.diff) >= 0.005);

  const pl = periodLabel(nav.period);
  const prevLabel = prev.length === 1 ? monthLong(prev[0]) : 'the previous period';
  const spendVsPrev = cur.spending - before.spending;
  const top3 = tree.slice(0, 3).map(n => n.name);

  return (
    <div className="stack">
      <ThisMonth data={data} nav={nav} setNav={setNav} />
      <Card className="story">
        <p className="lede">
          In {pl} you brought in <b>{money0(cur.income)}</b>
          {cur.taxes > 0.5 && <>, paid <b>{money0(cur.taxes)}</b> in taxes</>}, and spent <b>{money0(cur.spending)}</b>
          {top3.length > 0 && <> — mostly on {top3.join(', ').replace(/, ([^,]*)$/, ' and $1')}</>}.{' '}
          {cur.net >= 0
            ? <>You kept <b className="pos">{money0(cur.net)}</b>{cur.savingsRate != null && <> ({pct(cur.savingsRate)} of take-home pay)</>}.</>
            : <>You spent <b className="neg">{money0(-cur.net)}</b> more than you took home.</>}
        </p>
        <p className="muted">
          {hasPrev && <>Spending was {Math.abs(spendVsPrev) < 0.5 ? 'flat' : <><b className={spendVsPrev > 0 ? 'neg' : 'pos'}>{money0(Math.abs(spendVsPrev))} {spendVsPrev > 0 ? 'higher' : 'lower'}</b></>} than {prevLabel}. </>}
          {planTotal > 0 && <>Against the <i>{nav.plan.toLowerCase()}</i> plan ({money0(planTotal * pace)}{pace < 1 && ' so far'}), you are{' '}
            <b className={cur.spending > planTotal * pace ? 'neg' : 'pos'}>{money0(Math.abs(cur.spending - planTotal * pace))} {cur.spending > planTotal * pace ? 'over' : 'under'}</b>. </>}
          Net worth {nwEnd - nwStart >= 0 ? 'rose' : 'fell'} {money0(Math.abs(nwEnd - nwStart))} to {money0(nwEnd)}
          {nav.period.end >= currentMonth() ? ' so far' : ` by the end of ${monthLong(nav.period.end)}`}.
        </p>
      </Card>

      <div className="kpis">
        <Kpi label="Take-home pay" value={money0(cur.takeHome)} change={hasPrev ? cur.takeHome - before.takeHome : null} changeLabel={`vs ${prevLabel}`} />
        <Kpi label="Spending" value={money0(cur.spending)} change={hasPrev ? spendVsPrev : null} changeLabel={`vs ${prevLabel}`} good="down"
          onClick={() => setNav({ view: 'spending' })} />
        <Kpi label="Kept" value={money0(cur.net)} change={hasPrev ? cur.net - before.net : null} changeLabel={`vs ${prevLabel}`} />
        <Kpi label={nav.period.end >= currentMonth() ? 'Net worth · today' : `Net worth · end of ${monthShort(nav.period.end)}`} value={money0(nwEnd)} change={nwEnd - nwStart} changeLabel="this period" onClick={() => setNav({ view: 'accounts' })} />
      </div>

      <div className="cols">
        <Card title="Where it went" subtitle={`Spending by category · bar = share of ${nav.plan.toLowerCase()} plan used${pace < 1 ? ', tick = where you should be today' : ''}`}
          action={<button className="btn ghost small" onClick={() => setNav({ view: 'spending' })}>All categories ›</button>}>
          <table className="grid compact">
            <thead>
              <tr><th className="left">Category</th><th>Spent</th><th className="wide-col">vs plan</th><th>Plan</th>{hasPrev && <th>vs prev</th>}</tr>
            </thead>
            <tbody>
              {tree.filter(n => n.amount > 0.5).slice(0, 10).map(n => {
                const p = plan.get(n.key) ?? 0;
                return (
                  <tr key={n.key} className="clickable" onClick={() => setNav({ view: 'spending', focus: n.key })}>
                    <td className="left">{n.name}</td>
                    <td className="num">{money0(n.amount)}</td>
                    <td className="wide-col"><PlanBar spent={n.amount} planned={p} pace={pace} /></td>
                    <td className="num muted">{p ? money0(p) : '—'}</td>
                    {hasPrev && <td className="num"><Delta value={n.amount - n.previous} /></td>}
                  </tr>
                );
              })}
            </tbody>
          </table>
        </Card>

        <div className="stack">
        <Insights data={data} months={months} nav={nav} setNav={setNav} />
        <Card title="Needs attention" subtitle="Things to fix so the numbers can be trusted">
          <ul className="attention">
            <Attention n={uncategorized.length} what="uncategorized transactions" amount={uncategorized.reduce((s, r) => s + Math.abs(r.amount), 0)}
              onClick={() => setNav({ view: 'spending', focus: 'Uncategorized' })} />
            <Attention n={reviewRows.length - uncategorized.length} what="flagged for review" onClick={() => setNav({ view: 'spending' })} />
            <Attention n={missing.length} what={`bills missing in ${monthShort(nav.period.end)}`} detail={missing.map(b => b.bill).join(', ')}
              onClick={() => setNav({ view: 'bills' })} />
            <Attention n={changed.length} what="bills charged a different amount" detail={changed.map(b => b.bill).join(', ')} tone="warn"
              onClick={() => setNav({ view: 'bills' })} />
            <Attention n={mismatches.length} what="statement balances that don't match" onClick={() => setNav({ view: 'accounts' })} />
          </ul>
          {uncategorized.length + reviewRows.length + missing.length + changed.length + mismatches.length === 0 && (
            <p className="pos small">All clear for this period.</p>
          )}
        </Card>
        </div>
      </div>

      <PnlWaterfall data={data} months={months} view={nav.plan} />

      <CashFlow data={data} months={months} />

      <Card title="The last 12 months" subtitle="Take-home pay vs spending, with what you kept · click a month to open it">
        <ResponsiveContainer width="100%" height={260}>
          <ComposedChart data={trend} margin={{ top: 8, right: 8, left: 8, bottom: 0 }}
            onClick={(e: { activeLabel?: string } | null) => e?.activeLabel && setNav({ period: { kind: 'month', end: e.activeLabel } })}>
            <CartesianGrid vertical={false} stroke="var(--grid)" />
            <XAxis dataKey="month" tickFormatter={monthShort} tick={{ fill: 'var(--muted)', fontSize: 12 }} axisLine={false} tickLine={false} />
            <YAxis tickFormatter={moneyShort} tick={{ fill: 'var(--muted)', fontSize: 12 }} axisLine={false} tickLine={false} width={56} />
            <Tooltip content={<TrendTip />} cursor={{ fill: 'var(--hover)' }} />
            <ReferenceLine y={0} stroke="var(--line)" />
            <Bar dataKey="income" name="Take-home" radius={[3, 3, 0, 0]} maxBarSize={28}>
              {trend.map(t => <Cell key={t.month} fill="var(--income)" fillOpacity={months.includes(t.month) ? 1 : 0.35} />)}
            </Bar>
            <Bar dataKey="spending" name="Spending" radius={[0, 0, 3, 3]} maxBarSize={28}>
              {trend.map(t => <Cell key={t.month} fill="var(--spend)" fillOpacity={months.includes(t.month) ? 1 : 0.35} />)}
            </Bar>
            <Line dataKey="net" name="Kept" stroke="var(--fg)" strokeWidth={2} dot={{ r: 3 }} isAnimationActive={false} />
          </ComposedChart>
        </ResponsiveContainer>
      </Card>
    </div>
  );
}

function Attention({ n, what, amount, detail, tone = 'neg', onClick }: {
  n: number; what: string; amount?: number; detail?: string; tone?: 'neg' | 'warn'; onClick: () => void;
}) {
  if (n === 0) return null;
  return (
    <li className="clickable" onClick={onClick}>
      <span className={`badge ${tone}`}>{n}</span>
      <div>
        <div>{what}{amount ? <span className="muted"> · {money0(amount)}</span> : null}</div>
        {detail && <div className="muted small clip">{detail}</div>}
      </div>
      <span className="muted">›</span>
    </li>
  );
}

function TrendTip({ active, payload, label: m }: { active?: boolean; payload?: { name: string; value: number }[]; label?: string }) {
  if (!active || !payload?.length || !m) return null;
  const get = (k: string) => payload.find(p => p.name === k)?.value ?? 0;
  return (
    <div className="tip">
      <b>{monthLong(m)}</b>
      <div>Take-home <span className="num">{money0(get('Take-home'))}</span></div>
      <div>Spending <span className="num">{money0(-get('Spending'))}</span></div>
      <div>Kept <span className="num">{signed(get('Kept'))}</span></div>
    </div>
  );
}

