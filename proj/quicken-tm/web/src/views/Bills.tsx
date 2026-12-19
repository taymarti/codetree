import { useMemo } from 'react';
import type { Nav } from '../App';
import type { Bill, Finance } from '../lib/data';
import { label, money, money0, monthLong, tagLabel } from '../lib/format';
import { Card, Collapsible } from '../components/ui';

const GROUPS: { title: string; statuses: string[]; tone: string; help: string; open: boolean }[] = [
  { title: 'Needs a look', statuses: ['missing', 'zombie', 'resumed'], tone: 'neg', open: true,
    help: 'Missing: its day passed with no charge. Zombie: cancelled but charged again. Resumed: paused but charged.' },
  { title: 'Different amount', statuses: ['changed', 'over', 'under'], tone: 'warn', open: true, help: 'Charged, but not the amount on file.' },
  { title: 'Still to come', statuses: ['due', 'to date', 'on track'], tone: '', open: true, help: 'Not charged yet this month.' },
  { title: 'Paid', statuses: ['paid', 'prepaid'], tone: 'pos', open: false, help: 'Charged as expected, or covered by an earlier payment.' },
];

export function Bills({ data, nav, setNav }: { data: Finance; nav: Nav; setNav: (p: Partial<Nav>) => void }) {
  const billMonths = [...new Set(data.bills.map(b => b.month))].sort();
  const month = billMonths.includes(nav.period.end) ? nav.period.end : billMonths.at(-1)!;
  const bills = useMemo(() => data.bills.filter(b => b.month === month), [data, month]);
  const expected = bills.reduce((s, b) => s + b.expected, 0);
  const charged = bills.reduce((s, b) => s + (b.actual ?? 0), 0);
  const known = new Set(GROUPS.flatMap(g => g.statuses));
  const other = bills.filter(b => !known.has(b.status));

  return (
    <div className="stack">
      <Card title={`Recurring bills · ${monthLong(month)}`}
        subtitle={month !== nav.period.end ? `No bill check for ${monthLong(nav.period.end)}; showing the latest month.` : 'From the bill registry (ledger/overrides/recurring.csv), checked against the books.'}
        action={<div className="row gap">{billMonths.slice(-4).map(m => (
          <button key={m} className={`chip ${m === month ? 'on' : ''}`} onClick={() => setNav({ period: { kind: 'month', end: m } })}>{monthLong(m)}</button>
        ))}</div>}>
        <div className="kpis inner">
          <div className="kpi"><div className="kpi-label">Bills</div><div className="kpi-value">{bills.length}</div></div>
          <div className="kpi"><div className="kpi-label">Expected</div><div className="kpi-value">{money0(expected)}</div></div>
          <div className="kpi"><div className="kpi-label">Charged so far</div><div className="kpi-value">{money0(charged)}</div></div>
        </div>
      </Card>

      {GROUPS.map(g => {
        const rows = bills.filter(b => g.statuses.includes(b.status));
        if (!rows.length) return null;
        return (
          <Card key={g.title}>
            <Collapsible open={g.open} header={<><span className={`badge ${g.tone}`}>{rows.length}</span><b>{g.title}</b><span className="muted small"> · {g.help}</span></>}>
              <BillTable rows={rows} />
            </Collapsible>
          </Card>
        );
      })}
      {other.length > 0 && <Card title="Other"><BillTable rows={other} /></Card>}
    </div>
  );
}

function BillTable({ rows }: { rows: Bill[] }) {
  return (
    <table className="grid">
      <thead><tr><th className="left">Bill</th><th className="left">Category</th><th className="left">Paid from</th><th>Expected</th><th>Charged</th><th className="left">Status</th></tr></thead>
      <tbody>
        {rows.sort((a, b) => b.expected - a.expected).map(b => (
          <tr key={b.bill}>
            <td className="left">
              <div>{b.bill}</div>
              {b.note && <div className="muted small clip" title={b.note}>{b.note}</div>}
            </td>
            <td className="left small">{label(b.category.split(':').slice(-1)[0])} <span className="tagletter small">{tagLabel(b.tag).letter}</span></td>
            <td className="left small muted">{b.card}</td>
            <td className="num">{money(b.expected)}</td>
            <td className="num">{b.actual == null ? '—' : money(b.actual)}{b.date && <div className="muted small">{b.date.slice(5)}</div>}</td>
            <td className="left"><span className={`status ${b.status.replace(' ', '-')}`}>{b.status}</span></td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}
