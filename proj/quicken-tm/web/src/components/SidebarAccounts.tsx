import { useMemo } from 'react';
import type { Finance } from '../lib/data';
import { money } from '../lib/format';
import { ACCOUNT_KINDS, accountKind, accountName } from '../lib/model';

/** "MyBank Checking ··1234" -> "Checking ··1234": the group heading already says what it is. */
const shortName = (account: string) => accountName(account).replace(/^\S+ (?=\S)/, '');

/**
 * Quicken-style account bar: every account, grouped by kind, with its current balance (as of
 * the latest data, whatever period is selected). Clicking one opens it on the Accounts view.
 */
export function SidebarAccounts({ data, selected, onOpen }: { data: Finance; selected?: string; onOpen: (account: string) => void }) {
  const balances = useMemo(() => {
    const m = new Map<string, number>();
    for (const p of data.postings) if (p.root === 'Assets' || p.root === 'Liabilities') m.set(p.account, (m.get(p.account) ?? 0) + p.amount);
    return [...m.entries()].map(([account, balance]) => ({ account, balance: Math.abs(balance) < 0.005 ? 0 : balance, kind: accountKind(account) }))
      .filter(a => a.kind !== 'In transit' || a.balance !== 0);
  }, [data]);
  const total = balances.reduce((s, a) => s + a.balance, 0);
  return (
    <div className="side-accounts">
      {ACCOUNT_KINDS.map(kind => {
        const group = balances.filter(a => a.kind === kind).sort((a, b) => shortName(a.account).localeCompare(shortName(b.account)));
        if (!group.length) return null;
        const sum = group.reduce((s, a) => s + a.balance, 0);
        return (
          <div key={kind} className="side-group">
            <div className="side-group-head"><span>{kind}</span><span className={`num ${sum < 0 ? 'neg' : ''}`}>{money(sum)}</span></div>
            {group.map(a => (
              <button key={a.account} className={`side-acct ${selected === a.account ? 'active' : ''} ${a.balance === 0 ? 'zero' : ''}`}
                onClick={() => onOpen(a.account)} title={`${accountName(a.account)} (${a.account})`}>
                <span className="name">{shortName(a.account)}</span>
                <span className={`num ${a.balance < 0 ? 'neg' : ''}`}>{money(a.balance)}</span>
              </button>
            ))}
          </div>
        );
      })}
      <div className="side-group-head side-total"><span>Net worth · today</span><span className={`num ${total < 0 ? 'neg' : ''}`}>{money(total)}</span></div>
    </div>
  );
}
