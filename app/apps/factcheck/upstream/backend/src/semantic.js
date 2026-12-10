// Client for the local semantic service (semantic/server.py). Every call degrades to "unavailable" instead of throwing,
// so keyword matching keeps working when the service is down or still loading.
import { cfg } from './config.js';

let lastOk = 0;
let lastErr = null;
export const lastError = () => lastErr;

async function call(path, body, timeoutMs) {
  const ctl = new AbortController();
  const timer = setTimeout(() => ctl.abort(), timeoutMs);
  try {
    const res = await fetch(cfg.semanticUrl + path, {
      method: body ? 'POST' : 'GET',
      headers: body ? { 'Content-Type': 'application/json' } : undefined,
      body: body ? JSON.stringify(body, (k, v) => (typeof v === 'string' ? v.toWellFormed() : v)) : undefined,   // a text cut inside an emoji would break the tokenizer
      signal: ctl.signal,
    });
    if (!res.ok) { lastErr = `${path} -> HTTP ${res.status} ${(await res.text()).slice(0, 120)}`; return null; }
    lastOk = Date.now();
    return await res.json();
  } catch (e) {
    lastErr = `${path} -> ${e.name}: ${String(e.message).slice(0, 120)}`;
    return null;
  } finally {
    clearTimeout(timer);
  }
}

export const status = () => call('/status', null, 3000);

/** Split a long text into up to 3 passages so a long post is matched by its parts, not only its opening. */
export function passages(text) {
  const t = String(text || '').replace(/\s+/g, ' ').trim();
  if (t.length <= 420) return [t];
  const sentences = t.split(/(?<=[.!?।॥؟。])\s+/).filter(Boolean);
  const out = [];
  let cur = '';
  for (const s of sentences) {
    if ((cur + ' ' + s).length > 380 && cur) { out.push(cur.trim()); cur = s; } else cur += ' ' + s;
    if (out.length >= 3) break;
  }
  if (cur.trim() && out.length < 3) out.push(cur.trim());
  const res = out.length ? out : [t.slice(0, 400)];
  return res.map((p) => p.slice(0, 700));
}

/** [{ id, score }] best first, or null when the service is unavailable. */
export async function search(collection, text, k = 30, minTs = 0) {
  const r = await call('/search', { collection, texts: passages(text), k, min_ts: minTs }, 20000);
  return r ? r.results : null;
}

export async function upsert(collection, docs) {
  return call('/upsert', { collection, docs }, 240000);
}

export async function prune(collection, minTs) {
  return call('/prune', { collection, min_ts: minTs }, 30000);
}

/**
 * How well each candidate text answers the claim, 0..1, in the same order; null when the re-ranker is unavailable.
 * A long text is judged by its passages and each candidate keeps its best score.
 */
export async function rerank(text, docs) {
  if (!docs.length) return [];
  const parts = passages(text).slice(0, 3);
  let best = null;
  for (const q of parts) {
    const r = await call('/rerank', { query: q, docs }, 15000);
    if (!r || !Array.isArray(r.scores) || r.scores.length !== docs.length) return null;
    best = best ? best.map((v, i) => Math.max(v, r.scores[i])) : r.scores;
  }
  return best;
}

/** Every id the service holds for a collection, or null. Used to find rows that were marked embedded but are not. */
export async function ids(collection) {
  const r = await call('/ids', { collection }, 60000);
  return r && Array.isArray(r.ids) ? r.ids : null;
}

export const recentlyAvailable = () => Date.now() - lastOk < 120000;

/** Propaganda technique spans for one text (CPU encoder in the service), or null when it is off or unavailable. First call loads the model (~20 s). */
export async function propaganda(text) {
  return call('/propaganda', { text: String(text || '').slice(0, 6000) }, 90000);
}
