const usd = new Intl.NumberFormat('en-US', { style: 'currency', currency: 'USD' });
const usd0 = new Intl.NumberFormat('en-US', { style: 'currency', currency: 'USD', maximumFractionDigits: 0 });
const compact = new Intl.NumberFormat('en-US', { style: 'currency', currency: 'USD', notation: 'compact', maximumFractionDigits: 1 });

export const money = (v: number) => usd.format(v);
export const money0 = (v: number) => usd0.format(Math.round(v) === 0 ? 0 : v);
export const moneyShort = (v: number) => (Math.abs(v) < 1000 ? usd0.format(v) : compact.format(v));
export const pct = (v: number) => `${Math.round(v * 100)}%`;

/** "+$120" / "−$45": a change, with a real minus sign. */
export function signed(v: number): string {
  const s = money0(Math.abs(v));
  return v > 0.5 ? `+${s}` : v < -0.5 ? `−${s}` : s;
}

const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
export const monthShort = (m: string) => `${MONTHS[Number(m.slice(5, 7)) - 1]} ${m.slice(2, 4)}`;
export const monthLong = (m: string) => `${MONTHS[Number(m.slice(5, 7)) - 1]} ${m.slice(0, 4)}`;

export const dateShort = (d: Date) =>
  d.toLocaleDateString('en-US', { month: 'short', day: 'numeric', timeZone: 'UTC' });

/** "General-Admin-And-Compliance" -> "General Admin & Compliance". */
export function label(segment: string): string {
  return segment.replace(/-And-/g, ' & ').replace(/-/g, ' ');
}

/** Waterfall tag "I-Local" -> "Local" with its letter "I" kept separately. */
export function tagLabel(tag: string): { letter: string; name: string } {
  if (!tag) return { letter: '–', name: 'Untagged' };
  const [letter, ...rest] = tag.split('-');
  return { letter, name: rest.join(' ') || letter };
}
