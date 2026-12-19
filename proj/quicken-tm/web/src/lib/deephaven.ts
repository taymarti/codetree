/**
 * The Deephaven connection (same pattern as deephaven-compare/desk-app/web): the JS API module is
 * served by the Deephaven server itself (/jsapi/dh-core.js, proxied same-origin by Vite), so the
 * client always matches the server version. Types come from @deephaven/jsapi-types (dev only).
 */
import type { dh as Dh } from '@deephaven/jsapi-types';

type DhApi = typeof Dh;
type Table = Dh.Table;
export type Row = Record<string, unknown>;

interface Deephaven {
  dh: DhApi;
  connection: Dh.IdeConnection;
}

async function connect(): Promise<Deephaven> {
  const origin = window.location.origin;
  const mod = await import(/* @vite-ignore */ `${origin}/jsapi/dh-core.js`);
  const dh: DhApi = mod.default;
  // Always websockets: over https (the Tailscale address) the JS API would otherwise use fetch
  // streaming, which doesn't survive the tailscale serve -> Vite proxy chain.
  const client = new dh.CoreClient(origin, { useWebsockets: true });
  await client.login({ type: dh.CoreClient.LOGIN_TYPE_ANONYMOUS });
  const connection = await client.getAsIdeConnection();
  return { dh, connection };
}

let deephaven: Promise<Deephaven> | null = null;
function session(): Promise<Deephaven> {
  deephaven ??= connect().catch(e => {
    deephaven = null; // allow a retry after the server comes back
    throw new Error(describe(e));
  });
  return deephaven;
}

/** JS API failures can be bare Event objects; turn them into something readable. */
function describe(e: unknown): string {
  if (e instanceof Error) return e.message;
  const ev = e as { type?: string; detail?: unknown; message?: string };
  if (ev?.message) return ev.message;
  if (ev?.type) return `Deephaven connection ${ev.type}${ev.detail ? `: ${String(ev.detail)}` : ''}`;
  return String(e);
}

/** Unwrap JS API value wrappers (LongWrapper, DateWrapper, BigDecimal) into plain JS values. */
function toJs(value: unknown): unknown {
  if (value != null && typeof value === 'object') {
    const v = value as { asNumber?: () => number; asDate?: () => Date };
    if (typeof v.asDate === 'function') return v.asDate();
    if (typeof v.asNumber === 'function') return v.asNumber();
  }
  return value;
}

/** Every row of a published table (the web_* tables are small), as plain objects. */
export async function snapshot(name: string): Promise<Row[]> {
  const { dh, connection } = await session();
  const table = (await connection.getObject({ type: dh.VariableType.TABLE, name })) as Table;
  try {
    if (table.size === 0) return [];
    table.setViewport(0, table.size > 0 ? table.size - 1 : 100_000); // size < 0 = not yet known
    const data = await table.getViewportData();
    const columns = table.columns;
    return data.rows.map(r => Object.fromEntries(columns.map(c => [c.name, toJs(r.get(c))])));
  } finally {
    table.close();
  }
}

/** Run Python on the server (anonymous console session), e.g. reload_web() after an export. */
export async function runServerCode(code: string): Promise<void> {
  const { connection } = await session();
  const ide = await connection.startSession('python');
  try {
    const result = await ide.runCode(code);
    if (result.error) throw new Error(result.error);
  } finally {
    ide.close();
  }
}
