import { useMemo, useState } from 'react';
import type { TxnRow } from '../lib/model';
import { dateShort, label, money } from '../lib/format';

/** A transaction list with a search box; shows the first `limit` rows and grows on demand. */
export function TxnTable({ rows, limit = 15, showCategory = true, empty = 'No transactions in this period.' }: {
  rows: TxnRow[]; limit?: number; showCategory?: boolean; empty?: string;
}) {
  const [q, setQ] = useState('');
  const [shown, setShown] = useState(limit);
  const filtered = useMemo(() => {
    const s = q.trim().toLowerCase();
    return s ? rows.filter(r => `${r.payee} ${r.narration} ${r.category} ${r.account}`.toLowerCase().includes(s)) : rows;
  }, [rows, q]);
  const total = filtered.reduce((s, r) => s + r.amount, 0);
  if (rows.length === 0) return <p className="muted small pad">{empty}</p>;
  return (
    <div className="txns">
      <div className="txns-bar">
        <input type="search" placeholder="Search payee, memo, category…" value={q} onChange={e => setQ(e.target.value)} />
        <span className="muted small">{filtered.length} transactions · {money(total)}</span>
      </div>
      <table className="grid">
        <thead>
          <tr>
            <th className="left">Date</th>
            <th className="left">Payee</th>
            {showCategory && <th className="left">Category</th>}
            <th className="left">Account</th>
            <th>Amount</th>
          </tr>
        </thead>
        <tbody>
          {filtered.slice(0, shown).map((r, i) => (
            <tr key={`${r.txnId}-${i}`} className={r.needsReview ? 'review' : ''}>
              <td className="left nowrap">{dateShort(r.date)}</td>
              <td className="left">
                <div className="payee">{r.payee}</div>
                {r.narration && <div className="muted small">{r.narration}</div>}
              </td>
              {showCategory && <td className="left small">{label(r.category.split(':').slice(-2).join(' › '))}</td>}
              <td className="left small muted nowrap">{r.account}</td>
              <td className={`num ${r.amount < 0 ? 'pos' : ''}`}>{r.amount < 0 ? `+${money(-r.amount)}` : money(r.amount)}</td>
            </tr>
          ))}
        </tbody>
      </table>
      {filtered.length > shown && (
        <button className="btn ghost wide" onClick={() => setShown(shown + 50)}>Show more ({filtered.length - shown} left)</button>
      )}
    </div>
  );
}
