// A short fact-check brief for a piece of text (used by the Fortress chat's "Apply fact-check" switch).
//
// It takes the result of an ordinary claim check (published fact-checks and similar trusted-news articles) and turns it into what a
// reader needs at a glance: how many fact-checks were found with their original links, which trusted outlets reported a similar story
// with their links, and a few sentences that summarise those. Like the rest of the tool it reports what was FOUND, never whether the
// text is true: "nothing found" is worded as "not found", not as "true".
//
// The summary sentence(s) come from a language model when one is configured (EDUI_BRIEF_URL), written only from the items listed here;
// if it is not configured, is slow or fails, a fixed-format summary built from the same items is used, so the card is never empty.

import { clean } from './text.js';

const RATING_ORDER = ['False', 'Misleading', 'True', 'Unrated'];
const MAX_FC = 8, MAX_SRC = 8;
// Only close matches are listed. "Related" (strength 1) is the weakest band: such items often cover a different story, so they are
// hidden and only counted.
export const MIN_STRENGTH = 2;

/** Markdown and chat decoration make poor search text: drop links, citation markers, code and formatting marks, keep the words. */
export function plainText(markdown, max = 5000) {
  let t = String(markdown || '');
  t = t.replace(/```[\s\S]*?```/g, ' ');
  t = t.replace(/!\[[^\]]*\]\([^)]*\)/g, ' ');
  t = t.replace(/\[([^\]]+)\]\((?:https?:\/\/|\/)[^)]*\)/g, '$1');
  t = t.replace(/https?:\/\/\S+/g, ' ');
  t = t.replace(/\[(?:\d{1,3}(?:\s*,\s*\d{1,3})*)\]/g, ' ');               // [1] [2, 3] citation markers
  t = t.replace(/^\s{0,3}#{1,6}\s*/gm, '').replace(/^\s*[-*+]\s+/gm, '').replace(/^\s*\d+\.\s+/gm, '');
  t = t.replace(/[*_`>|~]+/g, ' ');
  t = t.replace(/\s+/g, ' ').trim();
  return clean(t, max);
}

const safeUrl = (u) => { try { const x = new URL(String(u)); return x.protocol === 'http:' || x.protocol === 'https:' ? x.toString() : null; } catch { return null; } };
const host = (u) => { try { return new URL(u).hostname.replace(/^www\./, ''); } catch { return null; } };

/**
 * One check result from several (the question the person asked and the answer they got): fact-checks and articles are merged, keeping the
 * strongest match of each, so a claim that only the short question matches well is not lost in the long answer's text.
 */
export function mergeChecks(checks) {
  const list = checks.filter(Boolean);
  if (list.length <= 1) return list[0] || null;
  const better = (a, b) => (b.strength ?? 0) > (a.strength ?? 0) || ((b.strength ?? 0) === (a.strength ?? 0) && (b.relevance ?? 0) > (a.relevance ?? 0));
  const fc = new Map(), news = new Map();
  for (const c of list) {
    for (const m of c.factchecks?.matches || []) { const k = m.id ?? m.url; if (!fc.has(k) || better(fc.get(k), m)) fc.set(k, m); }
    for (const a of c.news?.articles || []) { const k = String(a.outlet || a.url || a.id).toLowerCase(); if (!news.has(k) || better(news.get(k), a)) news.set(k, a); }
  }
  const rank = (x, y) => (y.strength ?? 0) - (x.strength ?? 0) || (y.relevance ?? 0) - (x.relevance ?? 0);
  const first = list[0];
  return {
    ...first,
    factchecks: { found: fc.size > 0, matches: [...fc.values()].sort(rank) },
    news: { ...first.news, found: news.size > 0, articles: [...news.values()].sort(rank) },
  };
}

/** The structured part of the brief, straight from a check result. Nothing here is generated. */
export function buildBrief(check) {
  const allFc = check?.factchecks?.matches || [];
  const allNews = check?.news?.articles || [];
  const hidden = {
    factchecks: allFc.filter((m) => (m.strength ?? 0) === 1).length,
    sources: allNews.filter((a) => (a.strength ?? 0) === 1).length,
  };
  const fcs = allFc.filter((m) => (m.strength ?? 0) >= MIN_STRENGTH).slice(0, MAX_FC).map((m) => ({
    title: String(m.title || m.claim || 'Fact-check').slice(0, 200),
    org: m.org || host(m.url) || 'Unknown',
    rating: m.ratingLabel || 'Unrated',
    ratingBy: m.ratingBy || null,
    url: safeUrl(m.url),
    published: m.published || null,
    match: m.strengthLabel || null,
    // the same story on other channels of the fact-checker (website, Telegram, Instagram): their links, so the original can be found
    also: (m.also || []).map((a) => ({ org: a.org || null, channel: a.channel || null, url: safeUrl(a.url) })).filter((a) => a.url).slice(0, 4),
  }));
  const byRating = {};
  for (const f of fcs) byRating[f.rating] = (byRating[f.rating] || 0) + 1;
  const arts = allNews.filter((a) => (a.strength ?? 0) >= MIN_STRENGTH).slice(0, MAX_SRC).map((a) => ({
    outlet: a.outlet || host(a.url) || 'Unknown',
    title: String(a.title || '').slice(0, 200),
    url: safeUrl(a.url),
    date: a.date || null,
    timing: a.timing || null,                 // around (near the time) | earlier | later (background)
    match: a.strengthLabel || null,
  }));
  const seen = new Set();
  const sources = arts.filter((a) => { const k = a.outlet.toLowerCase(); if (seen.has(k)) return false; seen.add(k); return true; });   // one entry per outlet
  return {
    found: fcs.length > 0 || sources.length > 0,
    hidden,                                   // loosely related items that were left out (only counted)
    factchecks: { count: fcs.length, byRating, items: fcs },
    sources: { count: sources.length, around: sources.filter((s) => s.timing === 'around').length, noCoverage: !!check?.news?.noCoverage, items: sources },
    checkedAt: check?.checkedAt || new Date().toISOString(),
    precision: check?.precision || 'standard',
    reviewRef: check?.reviewRef || null,
  };
}

const plural = (n, one, many) => `${n} ${n === 1 ? one : many}`;

/** Fixed-format summary written from the brief alone. */
export function templateSummary(b) {
  if (!b.found) {
    const loose = (b.hidden?.factchecks || 0) + (b.hidden?.sources || 0);
    return `No published fact-check and no trusted news report that closely matches this text was found${loose ? ` (${loose} loosely related item${loose === 1 ? ' was' : 's were'} left out because they do not cover the same claim)` : ''}. This only means nothing was found in our collection; it does not show that the text is true.`;
  }
  const parts = [];
  const f = b.factchecks;
  if (f.count) {
    const r = RATING_ORDER.filter((k) => f.byRating[k]).map((k) => `${f.byRating[k]} ${k.toLowerCase()}`);
    const orgs = [...new Set(f.items.map((i) => i.org))].slice(0, 3);
    parts.push(`${plural(f.count, 'fact-check covers', 'fact-checks cover')} a similar claim${r.length ? ` (${r.join(', ')})` : ''}, from ${orgs.join(', ')}${new Set(f.items.map((i) => i.org)).size > 3 ? ' and others' : ''}.`);
  } else {
    parts.push('No published fact-check covering a similar claim was found.');
  }
  const s = b.sources;
  if (s.count) {
    const names = s.items.slice(0, 3).map((i) => i.outlet);
    parts.push(`${plural(s.count, 'trusted outlet reported', 'trusted outlets reported')} a similar story${s.around ? ` (${s.around} around the same time)` : ''}: ${names.join(', ')}${s.count > 3 ? ' and others' : ''}.`);
  } else {
    parts.push(s.noCoverage ? 'Our news archive does not cover this period.' : 'No similar report from a trusted outlet was found.');
  }
  parts.push('This shows what has been published, not whether the text is correct. Open the links to read the originals.');
  return parts.join(' ');
}

const THINK = /<think>[\s\S]*?<\/think>/gi;

/** What the model is given: only the items found, as numbered lines. */
export function llmPrompt(b, text) {
  const lines = [];
  b.factchecks.items.forEach((f, i) => lines.push(`F${i + 1}. ${f.org} rated "${f.rating}"${f.match ? ` (${f.match} match)` : ''}: ${f.title}`));
  b.sources.items.forEach((s, i) => lines.push(`N${i + 1}. ${s.outlet}${s.timing ? ` (${s.timing === 'around' ? 'around the same time' : s.timing})` : ''}: ${s.title}`));
  const orgs = new Set(b.factchecks.items.map((f) => f.org)).size;
  const counts = `Exact counts (use these numbers as written): ${b.factchecks.count} fact-check(s) from ${orgs} fact-checking organisation(s); ${b.sources.count} trusted news outlet(s), of which ${b.sources.around} reported around the same time and ${b.sources.count - b.sources.around} are background coverage.`;
  return [
    { role: 'system', content: 'You write a short neutral summary of fact-check search results. Use ONLY the numbered items and the exact counts given; never invent or recount numbers. Write 3 to 4 plain sentences: (1) how many fact-checks were found and how they were rated, (2) which fact-checking organisations published them, (3) how many trusted news outlets reported a similar story, naming a few and saying whether it was around the same time or only background coverage. Do not say whether the text is true or false yourself, do not add facts, do not use markdown or lists, and do not include links.' },
    { role: 'user', content: `Text that was checked (for context only):\n${text.slice(0, 600)}\n\n${counts}\n\nResults:\n${lines.join('\n') || '(none)'}` },
  ];
}

/**
 * Asks the configured model and returns its text, cleaned of reasoning tags, links and markdown; null on any problem (not configured,
 * slow, refused, too short or long, or the answer calls the text itself true or false) so the caller can fall back.
 */
export async function askModel(messages, conf, fetchImpl = fetch, { maxTokens = 260, min = 40, max = 900, raw = false } = {}) {
  if (!conf?.url || !conf?.model) return null;
  try {
    const res = await fetchImpl(`${conf.url.replace(/\/+$/, '')}/chat/completions`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', ...(conf.key ? { Authorization: `Bearer ${conf.key}` } : {}) },
      body: JSON.stringify({ model: conf.model, messages, temperature: 0.2, max_tokens: maxTokens }),
      signal: AbortSignal.timeout(conf.timeoutMs || 12000),
    });
    if (!res.ok) return null;
    const j = await res.json();
    let out = String(j?.choices?.[0]?.message?.content || '').replace(THINK, '');
    if (out.includes('</think>')) out = out.split('</think>').pop();
    if (raw) return out.trim() || null;
    out = out.replace(/https?:\/\/\S+/g, '').replace(/[*_`#>]+/g, '').replace(/\s+/g, ' ').trim();
    if (out.length < min || out.length > max) return null;
    // a summary that calls the text true or false itself breaks the tool's one rule: use the fixed summary instead
    if (/\b(this|the) (text|claim|statement|answer) is (completely |entirely |totally )?(true|false|fake|correct|accurate)\b/i.test(out)) return null;
    return out;
  } catch { return null; }
}

/** Asks the configured model for the summary; returns null on any problem so the caller can fall back. */
export async function llmSummary(b, text, conf, fetchImpl = fetch) {
  if (!b.found) return null;
  return askModel(llmPrompt(b, text), conf, fetchImpl);
}

export async function makeBrief(check, text, conf, fetchImpl) {
  const b = buildBrief(check);
  const fromModel = await llmSummary(b, text, conf, fetchImpl);
  return { ...b, summary: fromModel || templateSummary(b), summaryBy: fromModel ? 'model' : 'template' };
}
