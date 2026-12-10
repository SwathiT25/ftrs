// Pre-annotation: model suggestions for the review tool (propaganda technique spans and checkable-claim spans).
//
// Suggestions are model output, not human judgments, so they live in their own table (human_labels.suggestions, keyed by the text's
// hash, the layer and the model version) and are never mixed into the append-only label tables. What a reviewer did with each
// suggestion is saved with their label (review.js, suggestions_meta).
//
//  - propaganda: the span encoder in the semantic service (CPU). Needs no credentials.
//  - claims: the shared Gemma server (OpenAI-compatible). Used only when a key is configured (see config.js); a refused key
//    switches this layer off for 30 minutes instead of retrying on every item.
//
// Work runs on a small in-process queue: the item a reviewer just opened first, then the next items in their queue, then (in short
// bursts, so the 1+ GB encoder is given back between them) the newest feed posts. Nothing here can block saving a label.
import pg from 'pg';
import { cfg } from './config.js';
import { cpLength, sha1, newsReviewText } from './text.js';
import { CLAIM_FORMS, isBlind } from './review.js';
import * as semantic from './semantic.js';

const log = (...a) => console.log(new Date().toISOString(), ...a);

export const PROP_VERSION = 'prop_span_v1';
export const claimsVersion = () => `gemma:${cfg.gemma.model || 'none'}:v1`;
const FORMS = new Set(CLAIM_FORMS.map((f) => f.code));

export const textHash = (text) => sha1(String(text).normalize('NFC'));
export { isBlind };

const DDL = [
  'CREATE SCHEMA IF NOT EXISTS human_labels',
  `CREATE TABLE IF NOT EXISTS human_labels.suggestions(
     text_hash text NOT NULL, layer text NOT NULL, model_version text NOT NULL, result jsonb NOT NULL,
     created_at timestamptz NOT NULL DEFAULT now(), PRIMARY KEY (text_hash, layer, model_version))`,
];

// ---- storage: the shared database, with a small in-memory copy so a database outage never stops the tool -------------------

export class SuggestionStore {
  constructor() { this.pool = null; this.ready = false; this.initP = null; this.mem = new Map(); this.error = null; }

  connect() {
    if (this.pool) return this.pool;
    const c = cfg.db.factcheck;
    if (!c?.host || !c.user || !c.password) throw new Error('database is not configured');
    this.pool = new pg.Pool({ ...c, max: 2, connectionTimeoutMillis: 10000, idleTimeoutMillis: 30000,
      options: '-c statement_timeout=15000 -c idle_in_transaction_session_timeout=30000', application_name: 'evidence-desk-suggestions' });
    this.pool.on('error', () => { /* idle connection errors must not crash the process */ });
    return this.pool;
  }

  /** Creates the table once; callers that arrive meanwhile wait for the same attempt (two CREATE statements at once collide in Postgres). */
  async init() {
    if (this.ready) return true;
    this.initP ||= (async () => {
      try { const p = this.connect(); for (const sql of DDL) await p.query(sql); this.ready = true; this.error = null; } catch (e) { this.error = this.scrub(e); }
      this.initP = null;
      return this.ready;
    })();
    return this.initP;
  }

  scrub(e) { let m = String(e.message || e); if (cfg.db.factcheck?.password) m = m.split(cfg.db.factcheck.password).join('***'); return m.slice(0, 160); }

  async get(hash) {
    const out = {};
    for (const layer of ['propaganda', 'claims']) { const v = this.mem.get(`${hash}|${layer}|${layer === 'claims' ? claimsVersion() : PROP_VERSION}`); if (v) out[layer] = v; }
    if (out.propaganda && (out.claims || !claimsOn())) return out;
    if (!(await this.init())) return out;
    try {
      const r = await this.pool.query('SELECT layer, model_version, result FROM human_labels.suggestions WHERE text_hash = $1', [hash]);
      for (const row of r.rows) {
        const want = row.layer === 'claims' ? claimsVersion() : PROP_VERSION;
        if (row.model_version === want) { out[row.layer] = row.result; this.remember(hash, row.layer, row.model_version, row.result); }
      }
    } catch (e) { this.error = this.scrub(e); }
    return out;
  }

  /** Stored suggestions for many texts at once: Map hash -> { propaganda, claims }. */
  async many(hashes) {
    const out = new Map();
    const need = [];
    for (const h of hashes) {
      const p = this.mem.get(`${h}|propaganda|${PROP_VERSION}`);
      if (p) out.set(h, { propaganda: p, claims: this.mem.get(`${h}|claims|${claimsVersion()}`) || null }); else need.push(h);
    }
    if (need.length && (await this.init())) {
      try {
        const r = await this.pool.query(`SELECT text_hash, layer, model_version, result FROM human_labels.suggestions
          WHERE text_hash = ANY($1) AND ((layer = 'propaganda' AND model_version = $2) OR (layer = 'claims' AND model_version = $3))`, [need, PROP_VERSION, claimsVersion()]);
        for (const row of r.rows) {
          const e = out.get(row.text_hash) || { propaganda: null, claims: null };
          e[row.layer] = row.result; out.set(row.text_hash, e);
          this.remember(row.text_hash, row.layer, row.model_version, row.result);
        }
      } catch (e) { this.error = this.scrub(e); }
    }
    return out;
  }

  /** Which of these hashes already have a propaganda suggestion (used to pick work for the background fill). */
  async have(hashes, layer = 'propaganda') {
    if (!hashes.length || !(await this.init())) return new Set();
    try {
      const r = await this.pool.query('SELECT text_hash FROM human_labels.suggestions WHERE layer = $1 AND model_version = $2 AND text_hash = ANY($3)',
        [layer, layer === 'claims' ? claimsVersion() : PROP_VERSION, hashes]);
      return new Set(r.rows.map((x) => x.text_hash));
    } catch (e) { this.error = this.scrub(e); return new Set(); }
  }

  remember(hash, layer, version, result) {
    if (this.mem.size >= 2000) this.mem.delete(this.mem.keys().next().value);
    this.mem.set(`${hash}|${layer}|${version}`, result);
  }

  async put(hash, layer, version, result) {
    this.remember(hash, layer, version, result);
    if (!(await this.init())) return;
    try {
      await this.pool.query(`INSERT INTO human_labels.suggestions(text_hash, layer, model_version, result) VALUES($1,$2,$3,$4::jsonb)
        ON CONFLICT (text_hash, layer, model_version) DO UPDATE SET result = EXCLUDED.result, created_at = now()`, [hash, layer, version, JSON.stringify(result)]);
    } catch (e) { this.error = this.scrub(e); }
  }

  async close() { try { await this.pool?.end(); } catch { /* already closed */ } }
}

// ---- claims through Gemma -----------------------------------------------------------------------------------------------------

export const claimsOn = () => !!(cfg.gemma.url && cfg.gemma.model && cfg.gemma.key);
let gemmaOffUntil = 0;
let gemmaState = claimsOn() ? 'ready' : 'not configured';
export const gemmaStatus = () => (claimsOn() && Date.now() < gemmaOffUntil ? 'key refused, paused' : gemmaState);

const SYSTEM = `You find checkable claims in a social media post or news text. A checkable claim states something about the world that could be true or false (an event, a number, who did or said what). Skip opinions, questions without a claim, greetings, jokes and adverts.
Reply with JSON only: {"claims":[{"quote":"...","claim":"...","form":"...","check_worthy":0.0}]}
- "quote": copied EXACTLY, character for character, from the text, in its own language. One sentence or less.
- "claim": the same claim as one short, self-contained English sentence.
- "form": one of ${CLAIM_FORMS.map((f) => f.code).join(', ')}.
- "check_worthy": 0 to 1, how much a fact-checker should care (public interest, harm, reach).
At most 5 claims. If there is nothing checkable reply {"claims":[]}.`;

async function askGemma(text) {
  const ctl = new AbortController();
  const timer = setTimeout(() => ctl.abort(), 90000);
  try {
    const res = await fetch(cfg.gemma.url + '/chat/completions', {
      method: 'POST', signal: ctl.signal,
      headers: { 'Content-Type': 'application/json', Authorization: 'Bearer ' + cfg.gemma.key },
      body: JSON.stringify({ model: cfg.gemma.model, temperature: 0, max_tokens: 900, messages: [{ role: 'system', content: SYSTEM }, { role: 'user', content: text.slice(0, 4000).toWellFormed() }] }),
    });
    if (res.status === 401 || res.status === 403) { gemmaOffUntil = Date.now() + 30 * 60000; gemmaState = 'key refused'; return null; }
    if (!res.ok) { gemmaState = `error ${res.status}`; return null; }
    const body = await res.json();
    gemmaState = 'ready';
    return String(body?.choices?.[0]?.message?.content || '');
  } catch (e) { gemmaState = `unreachable (${e.name})`; return null; } finally { clearTimeout(timer); }
}

/** Gemma's answer -> spans, keeping only claims whose quote really is in the text (offsets in Unicode code points). */
export function parseClaims(raw, text) {
  let obj = null;
  try { obj = JSON.parse(raw.replace(/^```(?:json)?\s*|\s*```$/g, '').trim()); } catch { const m = raw.match(/\{[\s\S]*\}/); if (m) { try { obj = JSON.parse(m[0]); } catch { /* not JSON */ } } }
  const list = Array.isArray(obj?.claims) ? obj.claims : [];
  const out = [];
  for (const c of list.slice(0, 5)) {
    const quote = String(c?.quote || '').trim();
    const at = quote ? text.indexOf(quote) : -1;
    if (at < 0 || quote.length < 6) continue;
    const start = cpLength(text.slice(0, at));
    const end = start + cpLength(quote);
    if (out.some((o) => start < o.end && end > o.start)) continue;
    const cw = Number(c.check_worthy);
    out.push({ start, end, text: quote, form: FORMS.has(c.form) ? c.form : 'UNCLEAR', checkWorthy: Number.isFinite(cw) ? Math.max(0, Math.min(1, Math.round(cw * 100) / 100)) : null,
      normalised: String(c.claim || '').trim().slice(0, 300) || null });
  }
  return out;
}

// ---- the engine --------------------------------------------------------------------------------------------------------------

export class Suggester {
  constructor(store = new SuggestionStore()) {
    this.store = store; this.inflight = new Map(); this.high = []; this.low = []; this.running = 0; this.maxRun = 2; this.gemmaRun = 0; this.stopped = false;
    this.stats = { propaganda: 0, claims: 0, failed: 0, lastBurstAt: null };
  }

  get enabled() { return cfg.preannotate; }

  /** What is stored for this text, plus whether work for the missing layers is on its way. */
  async lookup(text) {
    const hash = textHash(text);
    const have = await this.store.get(hash);
    const wantClaims = claimsOn() && Date.now() >= gemmaOffUntil;
    const missing = !have.propaganda || (wantClaims && !have.claims);   // a layer that is switched off is not "missing"
    return { hash, propaganda: have.propaganda || null, claims: have.claims || null, missing };
  }

  queued(hash) { return this.high.some((j) => j.hash === hash) || this.low.some((j) => j.hash === hash); }

  /** Queue the missing layers for this text. High priority goes first; the same text is never worked on twice at once. */
  request(text, high = true) {
    if (!this.enabled || this.stopped) return;
    const hash = textHash(text);
    if (this.inflight.has(hash)) return;
    const q = high ? this.high : this.low;
    if (this.queued(hash)) { if (high) { const i = this.low.findIndex((j) => j.hash === hash); if (i >= 0) this.high.push(...this.low.splice(i, 1)); } return; }
    if (q.length >= 400) return;
    q.push({ hash, text });
    this.pump();
  }

  pump() {
    while (!this.stopped && this.running < this.maxRun && (this.high.length || this.low.length)) {
      const job = this.high.shift() || this.low.shift();
      this.running++;
      this.inflight.set(job.hash, true);
      this.work(job).catch(() => { this.stats.failed++; }).finally(() => { this.running--; this.inflight.delete(job.hash); this.pump(); });
    }
  }

  async work({ hash, text }) {
    const have = await this.store.get(hash);
    if (!have.propaganda) {
      const r = await semantic.propaganda(text);
      if (r) { await this.store.put(hash, 'propaganda', PROP_VERSION, { ...r, at: new Date().toISOString() }); this.stats.propaganda++; } else this.stats.failed++;
    }
    if (!have.claims && claimsOn() && Date.now() >= gemmaOffUntil && this.gemmaRun < cfg.gemma.concurrency) {
      this.gemmaRun++;
      try {
        const raw = await askGemma(text);
        if (raw != null) { await this.store.put(hash, 'claims', claimsVersion(), { claims: parseClaims(raw, text), at: new Date().toISOString() }); this.stats.claims++; } else this.stats.failed++;
      } finally { this.gemmaRun--; }
    }
  }

  /**
   * One-line summaries for a list of items ({ ref, text }) so lists can show what the models found: { [ref]: { strong, techniques, pProp, claims } }.
   * Items with no stored suggestion yet are queued (low priority) and simply have no entry. Blind items never get one.
   */
  async hints(items) {
    const out = {};
    if (!this.enabled) return out;
    const live = items.filter((i) => i.text && !isBlind(i.ref));
    const hashes = live.map((i) => textHash(i.text));
    const have = await this.store.many([...new Set(hashes)]);
    live.forEach((i, k) => {
      const m = have.get(hashes[k]);
      if (!m?.propaganda) { this.request(i.text, false); return; }
      const strong = (m.propaganda.spans || []).filter((s) => s.strong).sort((a, b) => b.confidence - a.confidence);
      out[i.ref] = { strong: strong.length, techniques: [...new Set(strong.map((s) => s.technique))].slice(0, 2), pProp: m.propaganda.p_prop ?? null, claims: m.claims ? (m.claims.claims || []).length : null };
    });
    return out;
  }

  /** Newest review-sized feed posts that have no suggestion yet, in bursts of at most `max` every `everyMin` minutes. */
  startBackground(db, { everyMin = 30, max = 60 } = {}) {
    if (!this.enabled) return;
    const burst = async () => {
      if (this.stopped) return;
      try {
        const rows = db.prepare("SELECT text FROM feed WHERE length(text) BETWEEN 40 AND 1500 AND posted_at >= ? ORDER BY posted_at DESC LIMIT 600")
          .all(new Date(Date.now() - 4 * 86400000).toISOString());
        const news = db.prepare('SELECT title, excerpt FROM news WHERE scraped_at >= ? ORDER BY scraped_at DESC LIMIT 300').all(new Date(Date.now() - 86400000).toISOString()).map((r) => ({ text: newsReviewText(r) }));
        const all = [...rows.slice(0, 400), ...news];
        const hashes = all.map((r) => textHash(r.text));
        const done = await this.store.have(hashes);
        let n = 0, nn = 0;
        for (let i = 0; i < rows.length && n < max; i++) { if (!done.has(textHash(rows[i].text))) { this.request(rows[i].text, false); n++; } }
        for (const r of news) { if (nn >= 30) break; if (!done.has(textHash(r.text))) { this.request(r.text, false); nn++; } }
        this.stats.lastBurstAt = new Date().toISOString();
        if (n) log(`pre-annotation: ${n} feed posts queued`);
      } catch (e) { log('pre-annotation burst failed:', String(e.message || e).slice(0, 120)); }
      if (!this.stopped) this.timer = setTimeout(burst, everyMin * 60000);
    };
    this.timer = setTimeout(burst, 60000);
  }

  stop() { this.stopped = true; clearTimeout(this.timer); }
  status() { return { enabled: this.enabled, queued: this.high.length + this.low.length, running: this.running, gemma: gemmaStatus(), store: this.store.error, ...this.stats }; }
}

