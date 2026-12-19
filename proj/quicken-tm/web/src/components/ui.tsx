import { useState, type ReactNode } from 'react';
import { Line, LineChart, ResponsiveContainer, YAxis } from 'recharts';
import { money0, signed } from '../lib/format';

export function Card({ title, subtitle, action, children, className = '' }: {
  title?: ReactNode; subtitle?: ReactNode; action?: ReactNode; children: ReactNode; className?: string;
}) {
  return (
    <section className={`card ${className}`}>
      {(title || action) && (
        <div className="card-head">
          <div>
            {title && <h2>{title}</h2>}
            {subtitle && <p className="muted small">{subtitle}</p>}
          </div>
          {action}
        </div>
      )}
      {children}
    </section>
  );
}

/** A headline number with an optional change line; `good` says whether up is good. */
export function Kpi({ label, value, change, changeLabel, good = 'up', onClick }: {
  label: string; value: string; change?: number | null; changeLabel?: string; good?: 'up' | 'down'; onClick?: () => void;
}) {
  const tone = change == null || Math.abs(change) < 0.5 ? '' : (change > 0) === (good === 'up') ? 'pos' : 'neg';
  return (
    <div className={`kpi ${onClick ? 'clickable' : ''}`} onClick={onClick}>
      <div className="kpi-label">{label}</div>
      <div className="kpi-value">{value}</div>
      {change != null && <div className={`kpi-change ${tone}`}>{signed(change)} {changeLabel}</div>}
    </div>
  );
}

/**
 * Spent-vs-plan bar. The fill is what was spent; the tick is where spending "should" be by now
 * (the plan scaled by how much of the period has elapsed).
 */
export function PlanBar({ spent, planned, pace = 1 }: { spent: number; planned: number; pace?: number }) {
  if (planned <= 0) return <div className="planbar empty"><div className="fill over" style={{ width: spent > 0 ? '100%' : '0%' }} /></div>;
  const ratio = spent / planned;
  const tone = ratio > 1 ? 'over' : ratio > pace + 0.1 ? 'warn' : 'ok';
  return (
    <div className="planbar" title={`${money0(spent)} of ${money0(planned)}`}>
      <div className={`fill ${tone}`} style={{ width: `${Math.min(ratio, 1) * 100}%` }} />
      {pace < 1 && <div className="tick" style={{ left: `${pace * 100}%` }} />}
    </div>
  );
}

export function Sparkline({ values, highlightLast = true }: { values: number[]; highlightLast?: boolean }) {
  const data = values.map((v, i) => ({ i, v }));
  return (
    <div className="spark">
      <ResponsiveContainer width="100%" height={28}>
        <LineChart data={data} margin={{ top: 4, right: 4, bottom: 4, left: 4 }}>
          <YAxis hide domain={['dataMin', 'dataMax']} />
          <Line type="monotone" dataKey="v" stroke="var(--accent)" strokeWidth={1.5} isAnimationActive={false}
            dot={highlightLast ? (p: { index?: number; cx?: number; cy?: number }) =>
              p.index === values.length - 1 ? <circle key="last" cx={p.cx} cy={p.cy} r={2.5} fill="var(--accent)" /> : <g key={p.index} /> : false} />
        </LineChart>
      </ResponsiveContainer>
    </div>
  );
}

export function Delta({ value, good = 'down' }: { value: number; good?: 'up' | 'down' }) {
  if (Math.abs(value) < 0.5) return <span className="muted">—</span>;
  const tone = (value > 0) === (good === 'up') ? 'pos' : 'neg';
  return <span className={tone}>{signed(value)}</span>;
}

export function Collapsible({ open: initial = false, header, children }: { open?: boolean; header: ReactNode; children: ReactNode }) {
  const [open, setOpen] = useState(initial);
  return (
    <div className={`collapsible ${open ? 'open' : ''}`}>
      <button className="collapsible-head" onClick={() => setOpen(!open)} aria-expanded={open}>
        <span className="chev">{open ? '▾' : '▸'}</span>
        {header}
      </button>
      {open && <div className="collapsible-body">{children}</div>}
    </div>
  );
}

export function Seg<T extends string>({ value, options, onChange }: { value: T; options: { value: T; label: string }[]; onChange: (v: T) => void }) {
  return (
    <div className="seg small">
      {options.map(o => (
        <button key={o.value} className={value === o.value ? 'on' : ''} onClick={() => onChange(o.value)}>{o.label}</button>
      ))}
    </div>
  );
}
