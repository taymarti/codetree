import { useMemo } from 'react';
import { Layer, Rectangle, ResponsiveContainer, Sankey, Tooltip } from 'recharts';
import type { Nav } from '../App';
import type { Finance } from '../lib/data';
import { dateShort, money0, monthLong } from '../lib/format';
import { cashFlowSankey, insights, leftToSpend, type SankeyData } from '../lib/insights';
import { Card, Collapsible, PlanBar } from './ui';

/** Copilot/Simplifi-style "what can I still spend this month" card. Always about the current month. */
export function ThisMonth({ data, nav, setNav }: { data: Finance; nav: Nav; setNav: (p: Partial<Nav>) => void }) {
  const l = useMemo(() => leftToSpend(data, nav.plan), [data, nav.plan]);
  if (l.plan <= 0) return null;
  const today = new Date().toISOString().slice(0, 10);
  const upcoming = l.billsDue.filter(b => !b.due || b.due >= today);
  const late = l.billsDue.length - upcoming.length;
  return (
    <Card className="thismonth" title={`${monthLong(l.month)} so far`}
      subtitle={`${nav.plan} plan · ${l.daysLeft} day${l.daysLeft > 1 ? 's' : ''} left`}
      action={nav.period.end !== l.month ? <button className="btn ghost small" onClick={() => setNav({ period: { kind: 'month', end: l.month } })}>Open {monthLong(l.month)} ›</button> : undefined}>
      <div className="ltsp">
        <div className="ltsp-main">
          <div className="kpi-label">Free to spend</div>
          <div className={`ltsp-value ${l.free < 0 ? 'neg' : ''}`}>{money0(l.free)}</div>
          <div className="muted small">{l.free > 0 ? `about ${money0(l.perDay)} a day` : 'already past the plan once bills are paid'}</div>
        </div>
        <div className="ltsp-math">
          <Row label="Spending plan" value={money0(l.plan)} />
          <Row label="Spent so far" value={`− ${money0(l.spent)}`} />
          <Row label={`Bills still due (${l.billsDue.length})`} value={`− ${money0(l.billsDueTotal)}`} />
          <PlanBar spent={l.spent + l.billsDueTotal} planned={l.plan} pace={l.pace} />
          <div className="muted small">bar = spent + committed bills; tick = how far through the month you are</div>
        </div>
      </div>
      {l.billsDue.length > 0 && (
        <Collapsible header={<span className="small">Upcoming bills · {money0(l.billsDueTotal)}{late ? <span className="neg"> · {late} past due date</span> : null}</span>}>
          <ul className="upcoming">
            {l.billsDue.map(b => (
              <li key={b.bill} className={b.due && b.due < today ? 'late' : ''}>
                <span className="when">{b.due ? dateShort(new Date(`${b.due}T00:00:00Z`)) : '—'}</span>
                <span className="what">{b.bill}</span>
                <span className="muted small">{b.card}</span>
                <span className="num">{money0(b.expected)}</span>
              </li>
            ))}
          </ul>
        </Collapsible>
      )}
    </Card>
  );
}

function Row({ label, value }: { label: string; value: string }) {
  return <div className="row between"><span className="muted">{label}</span><span className="num">{value}</span></div>;
}

export function Insights({ data, months, nav, setNav }: { data: Finance; months: string[]; nav: Nav; setNav: (p: Partial<Nav>) => void }) {
  const list = useMemo(() => insights(data, months, nav.plan), [data, months.join(), nav.plan]);
  return (
    <Card title="Insights" subtitle="What stands out this period">
      <ul className="insights">
        {list.map((i, k) => (
          <li key={k} className={`${i.tone} ${i.focus ? 'clickable' : ''}`} onClick={() => i.focus && setNav({ view: 'spending', focus: i.focus })}>
            <span className="dot" />
            <div><div className="strong">{i.title}</div><div className="muted small">{i.detail}</div></div>
          </li>
        ))}
      </ul>
    </Card>
  );
}

const NODE_COLOR: Record<SankeyData['nodes'][number]['kind'], string> = {
  source: 'var(--income)', hub: 'var(--accent)', tax: 'var(--muted)', spend: 'var(--spend)', kept: 'var(--pos)', deficit: 'var(--neg)',
};

/** Monarch-style cash-flow Sankey: where the period's income came from and where it went. */
export function CashFlow({ data, months }: { data: Finance; months: string[] }) {
  const sankey = useMemo(() => cashFlowSankey(data.postings, months, 5), [data, months.join()]);
  if (!sankey) return null;
  const total = sankey.links.filter(l => l.target === 0).reduce((s, l) => s + l.value, 0);
  return (
    <Card title="Cash flow" subtitle="Where the money came from and where it went">
      <ResponsiveContainer width="100%" height={Math.max(300, sankey.nodes.length * 40)}>
        <Sankey data={sankey} nodePadding={26} nodeWidth={10} margin={{ top: 8, right: 250, bottom: 8, left: 170 }} iterations={64}
          link={{ stroke: 'var(--accent)', strokeOpacity: 0.18 }}
          node={(props: NodeProps) => <SankeyNode {...props} total={total} />}>
          <Tooltip formatter={(v: number) => money0(v)} contentStyle={{ background: 'var(--card)', border: '1px solid var(--line)', borderRadius: 8 }} />
        </Sankey>
      </ResponsiveContainer>
    </Card>
  );
}

interface NodeProps {
  x: number; y: number; width: number; height: number; index: number;
  payload: { name: string; kind: SankeyData['nodes'][number]['kind']; value: number; sourceLinks: unknown[] };
}

function SankeyNode({ x, y, width, height, payload, total }: NodeProps & { total: number }) {
  // Sources (left column) label to their left; everything else to the right of the node.
  const left = payload.kind === 'source' || payload.kind === 'deficit';
  const tx = left ? x - 8 : x + width + 8;
  const share = !left && payload.kind !== 'hub' && total ? ` · ${Math.round((payload.value / total) * 100)}%` : '';
  return (
    <Layer>
      <Rectangle x={x} y={y} width={width} height={Math.max(height, 3)} fill={NODE_COLOR[payload.kind]} radius={2} />
      <text x={tx} y={y + Math.max(height, 3) / 2 + 4} textAnchor={left ? 'end' : 'start'} fontSize={12.5} fill="var(--fg)">
        {payload.name} <tspan fill="var(--muted)" fontSize={11.5}>{money0(payload.value)}{share}</tspan>
      </text>
    </Layer>
  );
}
