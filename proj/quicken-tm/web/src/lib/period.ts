import { monthLong, monthShort } from './format';

export type PeriodKind = 'month' | 'last3' | 'last6' | 'ytd' | 'last12';

export const PERIOD_KINDS: { kind: PeriodKind; label: string; short: string }[] = [
  { kind: 'month', label: 'Month', short: '1M' },
  { kind: 'last3', label: '3 months', short: '3M' },
  { kind: 'last6', label: '6 months', short: '6M' },
  { kind: 'ytd', label: 'Year to date', short: 'YTD' },
  { kind: 'last12', label: '12 months', short: '12M' },
];

/** A run of whole months ending at `end` (YYYY-MM). */
export interface Period {
  kind: PeriodKind;
  end: string;
}

export function addMonths(m: string, k: number): string {
  const total = Number(m.slice(0, 4)) * 12 + Number(m.slice(5, 7)) - 1 + k;
  return `${Math.floor(total / 12)}-${String((total % 12) + 1).padStart(2, '0')}`;
}

export function monthsBetween(a: string, b: string): string[] {
  const out: string[] = [];
  for (let m = a; m <= b; m = addMonths(m, 1)) out.push(m);
  return out;
}

export function periodMonths(p: Period): string[] {
  const len = { month: 1, last3: 3, last6: 6, last12: 12, ytd: Number(p.end.slice(5, 7)) }[p.kind];
  return monthsBetween(addMonths(p.end, -(len - 1)), p.end);
}

/** The period of the same length just before this one (for "vs previous"). */
export function previousPeriod(p: Period): string[] {
  const ms = periodMonths(p);
  return ms.map(m => addMonths(m, -ms.length));
}

export function periodLabel(p: Period): string {
  const ms = periodMonths(p);
  if (ms.length === 1) return monthLong(ms[0]);
  if (p.kind === 'ytd') return `${p.end.slice(0, 4)} to date`;
  return `${monthShort(ms[0])} – ${monthShort(ms[ms.length - 1])}`;
}

export const currentMonth = () => new Date().toISOString().slice(0, 7);

/** Fraction of the current month elapsed (1 for past months): for month-to-date pacing. */
export function monthProgress(m: string): number {
  const now = new Date();
  const cur = currentMonth();
  if (m < cur) return 1;
  if (m > cur) return 0;
  const days = new Date(now.getFullYear(), now.getMonth() + 1, 0).getDate();
  return now.getDate() / days;
}
