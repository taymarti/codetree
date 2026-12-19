/**
 * Derived "smart" views, in the spirit of Copilot / Monarch / Simplifi: insights, merchants,
 * daily spend, the cash-flow Sankey and left-to-spend. Pure functions over the loaded data.
 */
import type { Bill, Finance, PlanView, Posting } from './data';
import { label, money0, monthLong } from './format';
import { NOT_SPENDING, plannedSpend, TAXES, UNCATEGORIZED } from './model';
import { addMonths, currentMonth, monthProgress } from './period';

const isSpend = (p: Posting) => p.root === 'Expenses' && p.group !== TAXES;

/* ------------------------------------------------------------------ merchants */

/** "SQ *BLUE BOTTLE COFFEE SPRINGFIELD" / "Blue Bottle" -> "Blue Bottle Coffee" style key. */
export function merchantOf(p: Posting): string {
  const raw = (p.payee || p.narration || '').replace(/^(SQ|TST|SP|DD|PY|PAYPAL)\s*\*\s*/i, '');
  const words = raw.replace(/[#*]|\b\d[\d-]*\b|\b(xxx|ppd|id|web|www|com|inc|llc)\b.*/gi, ' ').replace(/\s+/g, ' ').trim().split(' ');
  const name = words.slice(0, 3).join(' ').replace(/[^\w &'.-]+$/, '');
  return name ? name.replace(/\b\w/g, c => c.toUpperCase()).replace(/\B\w+/g, w => w.toLowerCase()) : '(no payee)';
}

export interface Merchant {
  name: string;
  total: number;
  previous: number;
  count: number;
  last: Date;
  category: string; // most frequent top-level category
}

export function merchants(postings: Posting[], months: string[], prev: string[]): Merchant[] {
  const cur = new Set(months), before = new Set(prev);
  const by = new Map<string, Merchant & { cats: Map<string, number> }>();
  for (const p of postings) {
    if (!isSpend(p) || (!cur.has(p.month) && !before.has(p.month))) continue;
    const k = merchantOf(p);
    let m = by.get(k);
    if (!m) by.set(k, (m = { name: k, total: 0, previous: 0, count: 0, last: p.date, category: '', cats: new Map() }));
    if (before.has(p.month)) { m.previous += p.amount; continue; }
    m.total += p.amount;
    m.count++;
    if (p.date > m.last) m.last = p.date;
    m.cats.set(p.group, (m.cats.get(p.group) ?? 0) + 1);
  }
  return [...by.values()].filter(m => m.count > 0).map(({ cats, ...m }) => ({
    ...m, category: [...cats.entries()].sort((a, b) => b[1] - a[1])[0]?.[0] ?? '',
  })).sort((a, b) => b.total - a.total);
}

/* ------------------------------------------------------------------ daily spend */

/** Spending per calendar day (YYYY-MM-DD) for the months. */
export function dailySpend(postings: Posting[], months: string[]): Map<string, number> {
  const want = new Set(months), out = new Map<string, number>();
  for (const p of postings) {
    if (!isSpend(p) || !want.has(p.month)) continue;
    const d = p.date.toISOString().slice(0, 10);
    out.set(d, (out.get(d) ?? 0) + p.amount);
  }
  return out;
}

/* ------------------------------------------------------------------ sankey */

export interface SankeyData {
  nodes: { name: string; kind: 'source' | 'hub' | 'tax' | 'spend' | 'kept' | 'deficit' }[];
  links: { source: number; target: number; value: number }[];
}

/** Income sources -> Income -> taxes, top spending categories (rest grouped), and what was kept. */
export function cashFlowSankey(postings: Posting[], months: string[], maxCategories = 7): SankeyData | null {
  const want = new Set(months);
  const income = new Map<string, number>(), spend = new Map<string, number>();
  let taxes = 0;
  for (const p of postings) {
    if (!want.has(p.month)) continue;
    if (p.root === 'Income') {
      const k = label(p.category.split(':')[0] || p.group);
      income.set(k, (income.get(k) ?? 0) - p.amount);
    } else if (p.root === 'Expenses') {
      if (p.group === TAXES) taxes += p.amount;
      else spend.set(label(p.group), (spend.get(label(p.group)) ?? 0) + p.amount);
    }
  }
  const sources = [...income.entries()].filter(([, v]) => v > 1).sort((a, b) => b[1] - a[1]);
  const totalIn = sources.reduce((s, [, v]) => s + v, 0);
  if (totalIn <= 0) return null;
  const cats = [...spend.entries()].filter(([, v]) => v > 1).sort((a, b) => b[1] - a[1]);
  const top = cats.slice(0, maxCategories), rest = cats.slice(maxCategories).reduce((s, [, v]) => s + v, 0);
  if (rest > 1) top.push(['Everything else', rest]);
  const out = taxes + top.reduce((s, [, v]) => s + v, 0);
  const kept = totalIn - out;

  const nodes: SankeyData['nodes'] = [], links: SankeyData['links'] = [];
  const add = (name: string, kind: SankeyData['nodes'][number]['kind']) => nodes.push({ name, kind }) - 1;
  const hub = add('Income', 'hub');
  for (const [k, v] of sources) links.push({ source: add(k, 'source'), target: hub, value: v });
  if (kept < -1) links.push({ source: add('From savings', 'deficit'), target: hub, value: -kept });
  if (taxes > 1) links.push({ source: hub, target: add('Taxes', 'tax'), value: taxes });
  for (const [k, v] of top) links.push({ source: hub, target: add(k, 'spend'), value: v });
  if (kept > 1) links.push({ source: hub, target: add('Kept', 'kept'), value: kept });
  return { nodes, links };
}

/* ------------------------------------------------------------------ this month: left to spend */

export interface LeftToSpend {
  month: string;
  plan: number; // planned spending for the month (selected plan view)
  spent: number;
  billsDue: Bill[]; // registry bills not yet charged this month
  billsDueTotal: number;
  free: number; // plan - spent - bills still due
  daysLeft: number;
  perDay: number;
  pace: number; // fraction of the month elapsed
}

export function leftToSpend(f: Finance, view: PlanView, today = new Date()): LeftToSpend {
  const month = currentMonth();
  const plan = [...plannedSpend(f.budget, view, [month]).entries()].filter(([c]) => !NOT_SPENDING.has(c)).reduce((s, [, v]) => s + v, 0);
  const spent = f.postings.filter(p => p.month === month && isSpend(p)).reduce((s, p) => s + p.amount, 0);
  const billsDue = f.bills.filter(b => b.month === month && b.status === 'due').sort((a, b) => a.due.localeCompare(b.due));
  const billsDueTotal = billsDue.reduce((s, b) => s + b.expected, 0);
  const days = new Date(today.getFullYear(), today.getMonth() + 1, 0).getDate();
  const daysLeft = Math.max(1, days - today.getDate() + 1);
  const free = plan - spent - billsDueTotal;
  return { month, plan, spent, billsDue, billsDueTotal, free, daysLeft, perDay: free / daysLeft, pace: monthProgress(month) };
}

/* ------------------------------------------------------------------ insights */

export interface Insight {
  tone: 'good' | 'bad' | 'info';
  title: string;
  detail: string;
  focus?: string; // category key to open on the Spending view
}

/** A handful of plain-language observations about the period, most notable first. */
export function insights(f: Finance, months: string[], view: PlanView): Insight[] {
  const out: (Insight & { weight: number })[] = [];
  const cur = new Set(months);
  const spendIn = (ms: Set<string>) => {
    const m = new Map<string, number>();
    for (const p of f.postings) if (isSpend(p) && ms.has(p.month)) m.set(p.group, (m.get(p.group) ?? 0) + p.amount);
    return m;
  };
  // 1. Categories far from their recent average (same-length windows over the prior 3 periods).
  const len = months.length;
  const history = [1, 2, 3].map(k => new Set(months.map(m => addMonths(m, -len * k)))).filter(s => [...s].some(m => f.months.includes(m)));
  if (history.length) {
    const now = spendIn(cur), past = history.map(spendIn);
    for (const [cat, v] of now) {
      if (UNCATEGORIZED.has(cat)) continue;
      const avg = past.reduce((s, m) => s + (m.get(cat) ?? 0), 0) / past.length;
      const diff = v - avg;
      if (Math.abs(diff) >= 150 && avg > 0 && Math.abs(diff) / avg >= 0.4) {
        out.push({
          tone: diff > 0 ? 'bad' : 'good', weight: Math.abs(diff), focus: cat,
          title: `${label(cat)} ${diff > 0 ? 'up' : 'down'} ${Math.round(Math.abs(diff) / avg * 100)}%`,
          detail: `${money0(v)} vs a ${money0(avg)} average over the previous ${history.length * len} months.`,
        });
      }
    }
  }
  // 2. Over plan by the most.
  const plan = plannedSpend(f.budget, view, months), now = spendIn(cur);
  const pace = months.length === 1 ? monthProgress(months[0]) : 1;
  const over = [...now.entries()].map(([c, v]) => ({ c, v, p: (plan.get(c) ?? 0) * pace })).filter(x => x.p > 0 && x.v - x.p > 100)
    .sort((a, b) => (b.v - b.p) - (a.v - a.p))[0];
  if (over) out.push({ tone: 'bad', weight: over.v - over.p, focus: over.c, title: `${label(over.c)} is over plan`, detail: `${money0(over.v)} spent vs ${money0(over.p)} planned${pace < 1 ? ' so far' : ''}.` });
  // 3. Largest single charges.
  const big = f.postings.filter(p => isSpend(p) && cur.has(p.month) && p.amount >= 250).sort((a, b) => b.amount - a.amount).slice(0, 2);
  for (const p of big) out.push({ tone: 'info', weight: p.amount / 3, focus: p.group, title: `Large charge: ${money0(p.amount)}`, detail: `${merchantOf(p)} · ${label(p.group)} · ${p.date.toISOString().slice(5, 10)}` });
  // 4. New merchants (never seen before this period) with meaningful spend.
  const seen = new Set(f.postings.filter(p => isSpend(p) && p.month < months[0]).map(merchantOf));
  const fresh = new Map<string, number>();
  for (const p of f.postings) if (isSpend(p) && cur.has(p.month) && !seen.has(merchantOf(p))) fresh.set(merchantOf(p), (fresh.get(merchantOf(p)) ?? 0) + p.amount);
  const newOnes = [...fresh.entries()].filter(([, v]) => v >= 50).sort((a, b) => b[1] - a[1]);
  if (newOnes.length && f.months.indexOf(months[0]) > 1) {
    out.push({ tone: 'info', weight: newOnes.reduce((s, [, v]) => s + v, 0) / 4, title: `${newOnes.length} new merchant${newOnes.length > 1 ? 's' : ''}`,
      detail: newOnes.slice(0, 4).map(([k, v]) => `${k} ${money0(v)}`).join(' · ') });
  }
  // 5. Bill price changes this period.
  const changed = f.bills.filter(b => cur.has(b.month) && b.status === 'changed' && b.actual != null && Math.abs(b.actual - b.expected) >= 1);
  if (changed.length) out.push({ tone: 'bad', weight: 60, title: `${changed.length} bill${changed.length > 1 ? 's' : ''} changed price`,
    detail: changed.slice(0, 3).map(b => `${b.bill} ${money0(b.expected)} → ${money0(b.actual!)}`).join(' · ') });
  if (!out.length) out.push({ tone: 'good', weight: 0, title: 'Nothing unusual', detail: `Spending in ${months.length === 1 ? monthLong(months[0]) : 'this period'} looks like your normal pattern.` });
  return out.sort((a, b) => b.weight - a.weight).slice(0, 5);
}

