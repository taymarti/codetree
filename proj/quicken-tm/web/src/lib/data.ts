import { runServerCode, snapshot, type Row } from './deephaven';

/** One leg of a ledger transaction. Amount uses ledger signs: expenses +, income -, assets +, debts -. */
export interface Posting {
  date: Date;
  month: string;
  txnId: number;
  flag: string;
  payee: string;
  narration: string;
  account: string;
  root: string; // Assets | Liabilities | Equity | Income | Expenses
  group: string; // second account segment: the top-level category for Income/Expenses
  category: string; // account without its root
  amount: number;
  tag: string;
  review: string;
  memo: string;
}

export type PlanView = 'Budget' | 'Smoothed bills' | 'Run-rate';
export const PLAN_VIEWS: PlanView[] = ['Budget', 'Smoothed bills', 'Run-rate'];

/** Planned flow for a month x category x tag. Flows: income +, spending -. */
export interface BudgetLine {
  view: PlanView;
  month: string;
  category: string;
  tag: string;
  budget: number;
}

export interface ForecastRow {
  view: 'Actual' | PlanView;
  month: string;
  income: number;
  spending: number;
  net: number;
  cumulative: number;
}

export interface Bill {
  month: string;
  bill: string;
  expected: number;
  actual: number | null;
  status: string;
  category: string;
  card: string;
  date: string;
  due: string; // YYYY-MM-DD the bill is expected ('' for estimates)
  note: string;
  tag: string;
}

export interface Check {
  date: Date;
  account: string;
  statement: number;
  ledger: number;
  diff: number;
}

export interface Finance {
  postings: Posting[];
  budget: BudgetLine[];
  forecast: ForecastRow[];
  bills: Bill[];
  checks: Check[];
  months: string[]; // every month with ledger activity, ascending
  loadedAt: Date;
}

const s = (v: unknown) => (v == null ? '' : String(v));
const n = (v: unknown) => (v == null ? 0 : Number(v));

export async function loadFinance(): Promise<Finance> {
  const [p, b, f, r, c] = await Promise.all(
    ['web_postings', 'web_budget', 'web_forecast', 'web_recurring', 'web_checks'].map(snapshot),
  );
  const postings: Posting[] = p.map((x: Row) => ({
    date: x.Date as Date, month: s(x.Month), txnId: n(x.TxnId), flag: s(x.Flag), payee: s(x.Payee),
    narration: s(x.Narration), account: s(x.Account), root: s(x.Root), group: s(x.Group),
    category: s(x.Category), amount: n(x.Amount), tag: s(x.Tag), review: s(x.Review), memo: s(x.Memo),
  }));
  const months = [...new Set(postings.map(x => x.month))].sort();
  return {
    postings,
    months,
    budget: b.map(x => ({ view: s(x.View) as PlanView, month: s(x.Month), category: s(x.Category), tag: s(x.Tag), budget: n(x.Budget) })),
    forecast: f.map(x => ({
      view: s(x.View) as ForecastRow['view'], month: s(x.Month), income: n(x.Income), spending: n(x.Spending),
      net: n(x.Net), cumulative: n(x.Cumulative),
    })),
    bills: r.map(x => ({
      month: s(x.Month), bill: s(x.Bill), expected: n(x.Expected), actual: x.Actual == null || Number.isNaN(Number(x.Actual)) ? null : n(x.Actual),
      status: s(x.Status), category: s(x.Category), card: s(x.Card), date: s(x.Date), due: s(x.Due), note: s(x.Note), tag: s(x.Tag),
    })),
    checks: c.map(x => ({ date: x.Date as Date, account: s(x.Account), statement: n(x.Statement), ledger: n(x.Ledger), diff: n(x.Diff) })),
    loadedAt: new Date(),
  };
}

/** Re-read the Parquet export on the server, then fetch everything again. */
export async function refreshFinance(): Promise<Finance> {
  await runServerCode('reload_web()');
  return loadFinance();
}
