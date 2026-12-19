import { useEffect, useMemo, useState } from 'react';
import { Area, AreaChart, CartesianGrid, ReferenceArea, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts';
import type { Nav } from '../App';
import type { Finance } from '../lib/data';
import { dateShort, label, money, money0, moneyShort } from '../lib/format';
import { accounts, ACCOUNT_KINDS, netWorthSeries, type AccountSummary } from '../lib/model';
import { addMonths, periodLabel, periodMonths } from '../lib/period';
import { Card, Delta } from '../components/ui';

export function Accounts({ data, nav }: { data: Finance; nav: Nav }) {
  const months = periodMonths(nav.period);
  const list = useMemo(() => accounts(data.postings, months), [data, months.join()]);
  const series = useMemo(() => netWorthSeries(data.postings), [data]);
  const start = Date.parse(`${months[0]}-01T00:00:00Z`), end = Date.parse(`${addMonths(months.at(-1)!, 1)}-01T00:00:00Z`);
  const total = list.reduce((s, a) => s + a.balance, 0);
  const [openAcct, setOpenAcct] = useState<string | null>(nav.focus ?? null);
  // Opened from the sidebar: expand that account and bring it into view.
  useEffect(() => {
    if (!nav.focus) return;
    setOpenAcct(nav.focus);
    requestAnimationFrame(() => document.getElementById(`acct-${nav.focus}`)?.scrollIntoView({ block: 'center', behavior: 'smooth' }));
  }, [nav.focus]);

  return (
    <div className="stack">
      <Card title={`Net worth · ${money0(total)}`} subtitle={`End of ${periodLabel(nav.period)} · shaded band = selected period`}>
        <ResponsiveContainer width="100%" height={220}>
          <AreaChart data={series} margin={{ top: 8, right: 8, left: 8, bottom: 0 }}>
            <defs>
              <linearGradient id="nw" x1="0" y1="0" x2="0" y2="1">
                <stop offset="0%" stopColor="var(--accent)" stopOpacity={0.35} />
                <stop offset="100%" stopColor="var(--accent)" stopOpacity={0} />
              </linearGradient>
            </defs>
            <CartesianGrid vertical={false} stroke="var(--grid)" />
            <XAxis dataKey="t" type="number" scale="time" domain={['dataMin', 'dataMax']} tickFormatter={t => dateShort(new Date(t))}
              tick={{ fill: 'var(--muted)', fontSize: 12 }} axisLine={false} tickLine={false} />
            <YAxis tickFormatter={moneyShort} tick={{ fill: 'var(--muted)', fontSize: 12 }} axisLine={false} tickLine={false} width={60} />
            <Tooltip formatter={(v: number) => money0(v)} labelFormatter={t => dateShort(new Date(Number(t)))}
              contentStyle={{ background: 'var(--card)', border: '1px solid var(--line)', borderRadius: 8 }} />
            <ReferenceArea x1={start} x2={end} fill="var(--hover)" ifOverflow="hidden" />
            <Area type="stepAfter" dataKey="value" name="Net worth" stroke="var(--accent)" strokeWidth={2} fill="url(#nw)" isAnimationActive={false} />
          </AreaChart>
        </ResponsiveContainer>
      </Card>

      {ACCOUNT_KINDS.map(kind => {
        const group = list.filter(a => a.kind === kind).sort((a, b) => Math.abs(b.balance) - Math.abs(a.balance));
        if (!group.length) return null;
        const sum = group.reduce((s, a) => s + a.balance, 0);
        return (
          <Card key={kind} title={<>{kind} <span className="muted">· {money0(sum)}</span></>}
            subtitle={kind === 'In transit' ? 'Card payments that bounced and were retried; should net to zero once both sides are recorded.' : undefined}>
            <table className="grid">
              <thead><tr><th className="left">Account</th><th>Balance</th><th>Change this period</th><th className="left">Statements</th><th /></tr></thead>
              <tbody>
                {group.map(a => (
                  <AccountRow key={a.account} a={a} data={data} months={months} open={openAcct === a.account}
                    onToggle={() => setOpenAcct(o => (o === a.account ? null : a.account))} />
                ))}
              </tbody>
            </table>
          </Card>
        );
      })}
    </div>
  );
}

function AccountRow({ a, data, months, open, onToggle }: { a: AccountSummary; data: Finance; months: string[]; open: boolean; onToggle: () => void }) {
  const endDate = new Date(`${addMonths(months.at(-1)!, 1)}-01T00:00:00Z`);
  const checks = data.checks.filter(c => c.account === a.account && c.date <= endDate);
  const last = checks.at(-1);
  const bad = checks.filter(c => Math.abs(c.diff) >= 0.005).length;
  const owes = a.kind === 'Credit cards' || a.kind === 'Loans & IOUs';
  return (
    <>
      <tr id={`acct-${a.account}`} className={`clickable ${open ? 'selected' : ''}`} onClick={onToggle}>
        <td className="left"><span className="chev">{open ? '▾' : '▸'}</span> {a.name}</td>
        <td className={`num ${a.balance < 0 ? 'neg' : ''}`}>{money(a.balance)}{owes && a.balance < 0 && <span className="muted small"> owed</span>}</td>
        <td className="num"><Delta value={a.change} good="up" /></td>
        <td className="left small">
          {last ? (bad ? <span className="neg">{bad} mismatched</span> : <span className="pos">✓ matches statement of {dateShort(new Date(last.date.getTime() - 86400000))}</span>)
            : <span className="muted">no statements</span>}
        </td>
        <td className="muted small">{a.lastActivity ? `last activity ${dateShort(a.lastActivity)}` : ''}</td>
      </tr>
      {open && (
        <tr className="detail">
          <td colSpan={5}><Register data={data} account={a.account} months={months} /></td>
        </tr>
      )}
    </>
  );
}

function Register({ data, account, months }: { data: Finance; account: string; months: string[] }) {
  const rows = useMemo(() => {
    const legs = new Map<number, string>();
    for (const p of data.postings) if (p.account !== account && !legs.has(p.txnId)) legs.set(p.txnId, p.category);
    let run = 0;
    const want = new Set(months);
    return data.postings.filter(p => p.account === account)
      .sort((a, b) => a.date.getTime() - b.date.getTime() || a.txnId - b.txnId)
      .map(p => ({ p, balance: (run += p.amount), other: legs.get(p.txnId) ?? '' }))
      .filter(r => want.has(r.p.month)).reverse();
  }, [data, account, months.join()]);
  const [shown, setShown] = useState(25);
  if (!rows.length) return <p className="muted small pad">No activity in this period.</p>;
  return (
    <div className="register">
      <table className="grid compact">
        <thead><tr><th className="left">Date</th><th className="left">Payee</th><th className="left">Category</th><th>Amount</th><th>Balance</th></tr></thead>
        <tbody>
          {rows.slice(0, shown).map(({ p, balance, other }, i) => (
            <tr key={i} className={p.flag === '!' ? 'review' : ''}>
              <td className="left nowrap">{dateShort(p.date)}</td>
              <td className="left">{p.payee || p.narration}</td>
              <td className="left small muted">{label(other.split(':').slice(-2).join(' › '))}</td>
              <td className={`num ${p.amount > 0 ? 'pos' : ''}`}>{money(p.amount)}</td>
              <td className="num">{money(balance)}</td>
            </tr>
          ))}
        </tbody>
      </table>
      {rows.length > shown && <button className="btn ghost wide" onClick={() => setShown(shown + 50)}>Show more ({rows.length - shown} left)</button>}
    </div>
  );
}
