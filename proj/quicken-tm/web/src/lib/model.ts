import type { BudgetLine, Finance, PlanView, Posting } from './data';
import { label } from './format';

export const TAXES = 'Government-And-Taxes';
export const UNCATEGORIZED = new Set(['Uncategorized', 'Unidentified']);
/** Plan categories that are not spending: income, taxes, and money moved to savings. */
export const NOT_SPENDING = new Set(['Income', TAXES, 'Savings-And-Provisions']);

const inMonths = (months: string[]) => {
  const set = new Set(months);
  return (p: { month: string }) => set.has(p.month);
};

/** The headline flows for a set of months, all as positive numbers except net. */
export interface Flows {
  income: number;
  taxes: number;
  spending: number;
  net: number; // income - taxes - spending
  takeHome: number; // income - taxes
  savingsRate: number | null; // net / takeHome
}

export function flows(postings: Posting[], months: string[]): Flows {
  let income = 0, taxes = 0, spending = 0;
  for (const p of postings.filter(inMonths(months))) {
    if (p.root === 'Income') income -= p.amount;
    else if (p.root === 'Expenses') {
      if (p.group === TAXES) taxes += p.amount;
      else spending += p.amount;
    }
  }
  const takeHome = income - taxes;
  const net = takeHome - spending;
  return { income, taxes, spending, net, takeHome, savingsRate: takeHome > 0 ? net / takeHome : null };
}

/** A node in the spending tree: top category -> subcategory -> (transactions on demand). */
export interface CategoryNode {
  key: string; // account path below "Expenses", e.g. "Food:Fast-Food"
  name: string;
  amount: number;
  previous: number;
  count: number;
  children: CategoryNode[];
}

export function spendingTree(postings: Posting[], months: string[], prevMonths: string[], includeTaxes = false): CategoryNode[] {
  const roots = new Map<string, CategoryNode>();
  const node = (parent: Map<string, CategoryNode>, key: string, name: string) => {
    let n = parent.get(key);
    if (!n) parent.set(key, (n = { key, name, amount: 0, previous: 0, count: 0, children: [] }));
    return n;
  };
  const childMaps = new Map<string, Map<string, CategoryNode>>();
  const cur = inMonths(months), prev = inMonths(prevMonths);
  for (const p of postings) {
    if (p.root !== 'Expenses' || (!includeTaxes && p.group === TAXES)) continue;
    const isCur = cur(p), isPrev = prev(p);
    if (!isCur && !isPrev) continue;
    const parts = p.category.split(':');
    const top = node(roots, parts[0], label(parts[0]));
    const subKey = parts.length > 1 ? parts.slice(0, 2).join(':') : `${parts[0]}:(general)`;
    let kids = childMaps.get(top.key);
    if (!kids) childMaps.set(top.key, (kids = new Map()));
    const sub = node(kids, subKey, parts.length > 1 ? label(parts[1]) : `${label(parts[0])} (general)`);
    for (const n of [top, sub]) {
      if (isCur) { n.amount += p.amount; n.count += 1; }
      if (isPrev) n.previous += p.amount;
    }
  }
  for (const top of roots.values()) {
    top.children = [...(childMaps.get(top.key)?.values() ?? [])].filter(c => c.amount || c.previous).sort((a, b) => b.amount - a.amount);
  }
  return [...roots.values()].filter(n => n.amount || n.previous).sort((a, b) => b.amount - a.amount);
}

/** Planned spending per top-level category for the months (positive = planned outflow). */
export function plannedSpend(budget: BudgetLine[], view: PlanView, months: string[]): Map<string, number> {
  const out = new Map<string, number>();
  const want = inMonths(months);
  for (const b of budget) {
    if (b.view !== view || !want(b) || b.category === 'Income') continue;
    out.set(b.category, (out.get(b.category) ?? 0) - b.budget);
  }
  return out;
}

export function plannedIncome(budget: BudgetLine[], view: PlanView, months: string[]): number {
  const want = inMonths(months);
  return budget.filter(b => b.view === view && want(b) && b.category === 'Income').reduce((s, b) => s + b.budget, 0);
}

/** Monthly totals for a top-level category (or all spending when key is null), for sparklines. */
export function monthlySpend(postings: Posting[], months: string[], key: string | null): number[] {
  const by = new Map(months.map(m => [m, 0]));
  for (const p of postings) {
    if (p.root !== 'Expenses' || p.group === TAXES || !by.has(p.month)) continue;
    if (key && !(p.category === key || p.category.startsWith(key + ':'))) continue;
    by.set(p.month, by.get(p.month)! + p.amount);
  }
  return months.map(m => by.get(m)!);
}

export interface MonthFlow extends Flows {
  month: string;
}

export function monthlyFlows(f: Finance, months: string[]): MonthFlow[] {
  return months.map(m => ({ month: m, ...flows(f.postings, [m]) }));
}

/* ------------------------------------------------------------------ accounts */

export type AccountKind = 'Cash' | 'Investments' | 'Retirement' | 'Credit cards' | 'Loans & IOUs' | 'In transit';
export const ACCOUNT_KINDS: AccountKind[] = ['Cash', 'Investments', 'Retirement', 'Credit cards', 'Loans & IOUs', 'In transit'];

export function accountKind(account: string): AccountKind {
  if (account.startsWith('Assets:Clearing')) return 'In transit';
  if (account.startsWith('Assets:Retirement')) return 'Retirement';
  if (account.startsWith('Assets:Investments')) return 'Investments';
  if (account.startsWith('Assets')) return 'Cash';
  if (account.startsWith('Liabilities:Personal')) return 'Loans & IOUs';
  return 'Credit cards';
}

export function accountName(account: string): string {
  const parts = account.split(':');
  if (parts[1] === 'Personal' || parts[1] === 'Clearing') return label(parts.slice(2).join(' '));
  return label(parts.slice(1).join(' ')).replace(/(\d{4})$/, '··$1');
}

export interface AccountSummary {
  account: string;
  kind: AccountKind;
  name: string;
  balance: number; // as of the end date
  change: number; // over the period
  lastActivity: Date | null;
}

export function accounts(postings: Posting[], months: string[]): AccountSummary[] {
  const end = months[months.length - 1], start = months[0];
  const by = new Map<string, AccountSummary>();
  for (const p of postings) {
    if (p.root !== 'Assets' && p.root !== 'Liabilities') continue;
    if (p.month > end) continue;
    let a = by.get(p.account);
    if (!a) by.set(p.account, (a = { account: p.account, kind: accountKind(p.account), name: accountName(p.account), balance: 0, change: 0, lastActivity: null }));
    a.balance += p.amount;
    if (p.month >= start) a.change += p.amount;
    if (!a.lastActivity || p.date > a.lastActivity) a.lastActivity = p.date;
  }
  return [...by.values()].filter(a => Math.abs(a.balance) > 0.005 || Math.abs(a.change) > 0.005);
}

/** Net worth at the close of each day with activity. */
export function netWorthSeries(postings: Posting[]): { t: number; value: number }[] {
  const byDay = new Map<number, number>();
  for (const p of postings) {
    if (p.root !== 'Assets' && p.root !== 'Liabilities') continue;
    const t = p.date.getTime();
    byDay.set(t, (byDay.get(t) ?? 0) + p.amount);
  }
  let run = 0;
  return [...byDay.entries()].sort((a, b) => a[0] - b[0]).map(([t, v]) => ({ t, value: (run += v) }));
}

export function netWorthAt(postings: Posting[], endMonth: string): number {
  return postings.filter(p => (p.root === 'Assets' || p.root === 'Liabilities') && p.month <= endMonth).reduce((s, p) => s + p.amount, 0);
}

/* ------------------------------------------------------------------ transactions */

/** A whole transaction, seen from the side that matters for a list (its expense/income leg). */
export interface TxnRow {
  txnId: number;
  date: Date;
  payee: string;
  narration: string;
  category: string; // expense/income account below its root, or the other account for transfers
  amount: number; // spending +, income/refund -
  account: string; // the money account (card / checking)
  flag: string;
  needsReview: boolean;
}

export function transactions(postings: Posting[], months: string[], match: (p: Posting) => boolean): TxnRow[] {
  const want = inMonths(months);
  const legs = new Map<number, Posting[]>();
  for (const p of postings) if (want(p)) (legs.get(p.txnId) ?? legs.set(p.txnId, []).get(p.txnId)!).push(p);
  const rows: TxnRow[] = [];
  for (const [txnId, ps] of legs) {
    for (const p of ps.filter(match)) {
      const money = ps.find(q => q.root === 'Assets' || q.root === 'Liabilities');
      rows.push({
        txnId, date: p.date, payee: p.payee || p.narration, narration: p.memo || (p.payee ? p.narration : ''),
        category: p.category, amount: p.amount, account: money ? accountName(money.account) : '',
        flag: p.flag, needsReview: p.flag === '!' || UNCATEGORIZED.has(p.group) || !!p.review,
      });
    }
  }
  return rows.sort((a, b) => b.date.getTime() - a.date.getTime() || b.amount - a.amount);
}
