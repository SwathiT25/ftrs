// Read-only access to the source PostgreSQL databases.
// Every session is opened with default_transaction_read_only=on and a statement timeout, and the first use of a pool
// verifies that the server confirms it. Only a single SELECT / WITH statement is accepted.
import pg from 'pg';
import { cfg } from './config.js';

// timestamp without time zone is UTC in these databases; int8 (counts, sums) fits a JS number.
pg.types.setTypeParser(1114, (s) => new Date(s.replace(' ', 'T') + 'Z'));
pg.types.setTypeParser(20, (s) => Number(s));

const OPTIONS = '-c default_transaction_read_only=on -c statement_timeout=90000 -c idle_in_transaction_session_timeout=60000';
const pools = new Map();
const verified = new Set();

function redact(msg, name) {
  let s = String(msg || '');
  const pw = cfg.db[name]?.password;
  if (pw) s = s.split(pw).join('***');
  return s.slice(0, 200);
}

export function pool(name) {
  if (!pools.has(name)) {
    const c = cfg.db[name];
    if (!c || !c.host || !c.user || !c.password) throw new Error(`database "${name}" is not configured`);
    const p = new pg.Pool({ ...c, max: 2, connectionTimeoutMillis: 10000, idleTimeoutMillis: 30000, options: OPTIONS, application_name: 'evidence-desk-ui' });
    p.on('error', () => { /* idle client errors must not crash the process */ });
    pools.set(name, p);
  }
  return pools.get(name);
}

const SELECT_ONLY = /^\s*(select|with)\b/i;

export async function select(name, sql, params = []) {
  if (!SELECT_ONLY.test(sql) || /;\s*\S/.test(sql)) throw new Error('only a single SELECT is allowed');
  const p = pool(name);
  try {
    if (!verified.has(name)) {
      const r = await p.query('SHOW transaction_read_only');
      if (String(r.rows[0].transaction_read_only).toLowerCase() !== 'on') throw new Error('session is not read-only; refusing to use it');
      verified.add(name);
    }
    return (await p.query(sql, params)).rows;
  } catch (e) {
    throw new Error(`${name} database: ${e.code || e.name}: ${redact(e.message, name)}`);
  }
}

/** Like select(), with its own (shorter) statement timeout, for on-demand queries made while a person waits. */
export async function selectT(name, sql, params = [], ms = 20000) {
  if (!SELECT_ONLY.test(sql) || /;\s*\S/.test(sql)) throw new Error('only a single SELECT is allowed');
  const p = pool(name);
  let client;
  try {
    client = await p.connect();
    await client.query('BEGIN READ ONLY');
    await client.query(`SET LOCAL statement_timeout = ${Math.max(1000, Math.min(90000, Number(ms) | 0))}`);
    const r = await client.query(sql, params);
    await client.query('COMMIT');
    return r.rows;
  } catch (e) {
    try { await client?.query('ROLLBACK'); } catch { /* connection already gone */ }
    throw new Error(`${name} database: ${e.code || e.name}: ${redact(e.message, name)}`);
  } finally { client?.release(); }
}

export async function closeAll() {
  await Promise.allSettled([...pools.values()].map((p) => p.end()));
  pools.clear();
}
