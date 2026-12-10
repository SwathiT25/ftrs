// Fact-checks of chatbot answers, claim by claim, kept so that reopening a conversation shows them again.
//
// One row per (answer, person): the claims the answer was split into, one brief per claim (the same brief a pasted text gets: close
// fact-checks and trusted outlets, with their dates), and an overall summary. The row is filled in step by step as the claims are
// checked, and is only handed back by a lookup once it is complete.

import path from 'node:path';
import { openDb } from './store.js';
import { cfg } from './config.js';
import { sha1 } from './text.js';
import { askModel, buildBrief, plainText } from './brief.js';

const SCHEMA = `
CREATE TABLE IF NOT EXISTS chat_checks(
  key TEXT NOT NULL, username TEXT NOT NULL, data TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
  PRIMARY KEY(key, username));
CREATE INDEX IF NOT EXISTS chat_checks_user ON chat_checks(username, updated_at);
`;
const KEEP_DAYS = 365;

/** The same answer and question always give the same key, whatever markdown or links decorate them. */
export const chatKey = (question, text) => sha1(plainText(question, 600) + '|' + plainText(text, 5000)).slice(0, 32);

export class ChatChecks {
  constructor(dir = cfg.dataDir) {
    this.db = openDb(path.join(dir, 'chatcheck.sqlite'), SCHEMA);
    this.db.prepare('DELETE FROM chat_checks WHERE updated_at < ?').run(new Date(Date.now() - KEEP_DAYS * 86400000).toISOString());
    this._get = this.db.prepare('SELECT data FROM chat_checks WHERE key = ? AND username = ?');
    this._put = this.db.prepare('INSERT INTO chat_checks(key, username, data, created_at, updated_at) VALUES(?,?,?,?,?) ON CONFLICT(key, username) DO UPDATE SET data = excluded.data, updated_at = excluded.updated_at');
  }
  get(key, username) { const r = this._get.get(key, username); return r ? JSON.parse(r.data) : null; }
  put(key, username, row) { const now = new Date().toISOString(); this._put.run(key, username, JSON.stringify(row), row.createdAt || now, now); return row; }
  close() { this.db.close(); }
}

/** The earliest valid date among the cited sources, as the claim's own date; null when none is known (or it lies in the future). */
export function claimDate(cites, sourceDates) {
  const ms = (cites || []).map((c) => Date.parse(sourceDates?.[c])).filter((t) => Number.isFinite(t) && t <= Date.now() + 86400000);
  return ms.length ? new Date(Math.min(...ms)).toISOString() : null;
}

/** One claim's result: its brief plus where its date came from. */
export function claimResult(index, claim, check, postedAt) {
  const b = buildBrief(check);
  return { index, claim: claim.text, cites: claim.cites || [], ...(claim.main ? { main: true } : {}), postedAt, ...b };
}

/** Totals across the claims, for the overall figures: unique fact-checks, unique fact-checking organisations, unique trusted outlets. */
export function chatStats(claims, results) {
  const done = claims.map((_, i) => results[i]).filter(Boolean);
  const fcUrls = new Set(), orgs = new Set(), outlets = new Set();
  const byRating = {};
  for (const r of done) {
    for (const f of r.factchecks.items) {
      const k = f.url || f.title;
      if (fcUrls.has(k)) continue;
      fcUrls.add(k); orgs.add(f.org); byRating[f.rating] = (byRating[f.rating] || 0) + 1;
    }
    for (const s of r.sources.items) outlets.add(s.outlet.toLowerCase());
  }
  return {
    claims: claims.length,
    withFactchecks: done.filter((r) => r.factchecks.count > 0).length,
    withSources: done.filter((r) => r.sources.count > 0).length,
    unmatched: done.filter((r) => !r.found).length,
    factchecks: fcUrls.size, organisations: orgs.size, outlets: outlets.size, byRating,
  };
}

const plural = (n, one, many) => `${n} ${n === 1 ? one : many}`;

/** Fixed-format overall summary, written from the figures alone. */
export function templateChatSummary(st) {
  if (!st.claims) return 'No separate factual claims that could be fact-checked were found in this answer.';
  const parts = [`${plural(st.claims, 'claim was', 'claims were')} checked separately.`];
  if (st.factchecks) {
    const r = Object.entries(st.byRating).map(([k, n]) => `${n} ${k.toLowerCase()}`).join(', ');
    parts.push(`${plural(st.factchecks, 'published fact-check on the same or a similar claim covers', 'published fact-checks on the same or similar claims cover')} ${plural(st.withFactchecks, 'of them', 'of them')} (rated ${r}), from ${plural(st.organisations, 'organisation', 'organisations')}.`);
  } else parts.push('No published fact-check closely matches any of them.');
  parts.push(st.outlets ? `${plural(st.outlets, 'trusted outlet', 'trusted outlets')} reported on ${plural(st.withSources, 'claim', 'claims')}.` : 'No trusted news outlet in our collection reported on them.');
  if (st.unmatched) parts.push(`${plural(st.unmatched, 'claim has', 'claims have')} no close match, which does not show ${st.unmatched === 1 ? 'it is' : 'they are'} true.`);
  parts.push('This shows what has been published, not whether the answer is correct.');
  return parts.join(' ');
}

/** Overall summary: from the model when available (written only from the per-claim figures), otherwise the fixed one. */
export async function chatSummary(claims, results, conf, fetchImpl) {
  const st = chatStats(claims, results);
  if (!st.claims) return { stats: st, summary: templateChatSummary(st), summaryBy: 'template' };
  const lines = claims.map((c, i) => {
    const r = results[i];
    if (!r) return `C${i + 1}. ${c.text} -> not checked`;
    const fc = r.factchecks.items.map((f) => `${f.org} rated "${f.rating}"`).join('; ');
    return `C${i + 1}. ${c.text} -> ${r.factchecks.count} fact-check(s)${fc ? ` (${fc})` : ''}; ${r.sources.count} trusted outlet(s)`;
  });
  const prompt = [
    { role: 'system', content: 'You write a short neutral overview of fact-check search results for several claims taken from one answer. Use ONLY the numbered lines and the exact totals given; never invent or recount numbers. Write 2 to 3 plain sentences: how many claims were checked, how many have published fact-checks and how those were rated (a rating belongs to the claim the fact-checker examined, which can be the opposite of the claim in the answer, so say that fact-checks on the same or a related claim were rated so, never that a claim of the answer itself is rated so), how many were reported by trusted news outlets, and how many have no close match (say that this does not make them true). Do not say whether any claim is true or false yourself, do not add facts, do not use markdown or lists, and do not include links.' },
    { role: 'user', content: `Exact totals: ${st.claims} claims; ${st.withFactchecks} with a published fact-check (${st.factchecks} fact-checks from ${st.organisations} organisations); ${st.withSources} reported by trusted outlets (${st.outlets} outlets); ${st.unmatched} with no close match.\n\n${lines.join('\n')}` },
  ];
  const out = await askModel(prompt, conf, fetchImpl, { maxTokens: 220 });
  return { stats: st, summary: out || templateChatSummary(st), summaryBy: out ? 'model' : 'template' };
}
