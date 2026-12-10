// Matching a claim against fact-checks and trusted news: keyword (BM25) and meaning (bge-m3) results are merged, then a
// re-ranker (bge-reranker-v2-m3) reads the claim together with each candidate and decides how closely it matches.
import * as semantic from './semantic.js';
import { cfg } from './config.js';
import { tokens, fixMojibake, looksGarbled, scriptLang } from './text.js';

// Strength bands. Semantic = cosine of bge-m3 vectors (random pairs sit near 0.45, the same claim at 0.70 and above);
// keyword = share of the query's distinctive wording the document covers. Calibrated on sample claims against the live data.
// News uses stricter bands: articles are long and merely on the same topic far more often than fact-checks are.
export const BANDS = {
  fc: { sem: { veryClose: 0.74, close: 0.66, related: 0.58 }, lex: { veryClose: 0.75, close: 0.55, related: 0.35 } },
  news: { sem: { veryClose: 0.72, close: 0.62, related: 0.56 }, lex: { veryClose: 0.8, close: 0.6, related: 0.45 } },
};
// Re-ranker bands: the model's probability that the candidate is about the same claim, not merely the same topic.
// Calibrated by hand on about ten sample claims against live data: off-topic candidates scored below 0.05, same-topic-but-different-claim
// candidates 0.1 to 0.75, and restatements of the claim above 0.8. Re-tune once reviewers have labelled real matches.
export const RR_BANDS = { fc: { veryClose: 0.8, close: 0.3, related: 0.05 }, news: { veryClose: 0.75, close: 0.25, related: 0.04 } };
export const STRENGTH = { 3: 'Very close', 2: 'Close', 1: 'Related', 0: 'Not related' };
export const RATING_LABEL = { FAKE: 'False', MISLEADING: 'Misleading', LEGIT: 'True', UNRATED: 'Unrated' };

/** Keyword search that copes with long pasted posts: each passage is searched and a document keeps its best coverage. */
export function lexSearch(index, text, k = 60, accept = null) {
  const parts = semantic.passages(text);
  const best = new Map();
  for (const p of parts.length > 1 ? [text, ...parts] : parts) {
    for (const r of index.search(p, k, accept)) {
      const cur = best.get(r.id);
      if (!cur || r.norm > cur.norm) best.set(r.id, r);
    }
  }
  return [...best.values()].sort((a, b) => b.norm - a.norm).slice(0, k);
}

const band = (v, b) => (v >= b.veryClose ? 3 : v >= b.close ? 2 : v >= b.related ? 1 : 0);
const clamp01 = (x) => Math.max(0, Math.min(1, x));

/** Merge keyword and semantic hits into [{ id, lex, sem, strength, score }], best first, weak ones removed. */
export function fuse(lex, sem, bands = BANDS.fc, hasVector = () => true) {
  const m = new Map();
  // a keyword hit needs at least two of the query's distinctive words (one, if the query has only one)
  for (const r of lex || []) m.set(r.id, { id: r.id, lex: (r.hits ?? 99) >= (r.needed ?? 0) ? r.norm : 0, sem: 0 });
  for (const r of sem || []) { const e = m.get(r.id) || { id: r.id, lex: 0, sem: 0 }; e.sem = r.score; m.set(r.id, e); }
  const haveSem = !!sem && sem.length > 0;
  const out = [];
  for (const e of m.values()) {
    const s = Math.max(band(e.sem, bands.sem), band(e.lex, bands.lex));
    if (!s) continue;
    // when meaning-search had its say and does not see the document as related, a wording overlap alone is only "Related"
    // (documents that have no vector yet are not judged this way, so partial indexing does not hurt exact matches)
    const strength = haveSem && e.sem < bands.sem.related && hasVector(e.id) ? 1 : s;
    const score = haveSem ? 0.65 * clamp01((e.sem - 0.4) / 0.5) + 0.35 * e.lex : e.lex;
    out.push({ ...e, strength, score });
  }
  return out.sort((a, b) => b.score - a.score);
}

/**
 * Let the re-ranker judge the candidates. Strength comes from its score alone: a shared keyword or a nearby vector no
 * longer makes a "close" match. Candidates it scores as unrelated are dropped. Without the re-ranker the input is returned as is.
 */
export async function refine(text, candidates, docOf, bands) {
  const head = candidates.filter((f) => docOf(f.id));
  const scores = head.length ? await semantic.rerank(text, head.map((f) => docOf(f.id))) : [];
  if (!scores) return { items: candidates, reranked: false };
  const items = [];
  head.forEach((f, i) => {
    const strength = band(scores[i], bands);
    if (strength) items.push({ ...f, rr: scores[i], strength, score: 0.8 * scores[i] + 0.2 * f.score });
  });
  return { items: items.sort((a, b) => b.score - a.score), reranked: true };
}

const tidy = (t) => String(t || '').replace(/[#*_>`]+/g, ' ').replace(/\s+/g, ' ').trim();
const fcDoc = (row) => row && tidy(row.claim_en || row.claim || row.title_en || row.title).slice(0, 700);
const newsDoc = (row) => row && tidy(fixMojibake(`${row.title || ''}. ${(row.excerpt || '').slice(0, 500)}`));

const daysBetween = (aIso, bIso) => Math.round((Date.parse(aIso) - Date.parse(bIso)) / 86400000);

export async function matchFactchecks(cat, text, { limit = 8, anchor = null, rerank = false } = {}) {
  const [semHits, lexHits] = await Promise.all([semantic.search('factchecks', text, 40), Promise.resolve(lexSearch(cat.fc, text, 60))]);
  let fused = fuse(lexHits, semHits, BANDS.fc, (id) => cat.factcheck(id)?.emb === 1).slice(0, 40);
  let reranked = false;
  if (rerank && fused.length) ({ items: fused, reranked } = await refine(text, fused, (id) => fcDoc(cat.factcheck(id)), RR_BANDS.fc));
  const groups = new Map();
  for (const f of fused) {
    const row = cat.factcheck(f.id);
    if (!row) continue;
    const key = row.dupkey || row.id;
    const rank = (row.rating_basis === 'fact_checker' ? 2 : 0) + (row.channel === 'web' ? 1 : 0);
    const g = groups.get(key);
    if (!g) groups.set(key, { best: { row, f, rank }, members: [row] });
    else { g.members.push(row); if (rank > g.best.rank) g.best = { row, f: g.best.f.score >= f.score ? g.best.f : f, rank }; }
  }
  const matches = mergeSimilar([...groups.values()]).slice(0, limit).map(({ best, members }) => {
    const { row, f } = best;
    const seen = new Set([row.url, `${row.org}|${row.channel}`]);
    const also = [];
    for (const m of [...members, ...cat.also(row.dupkey, row.id)]) {
      const k = `${m.org}|${m.channel}`;
      if (m.id === row.id || seen.has(m.url) || seen.has(k)) continue;
      seen.add(m.url); seen.add(k); also.push({ org: m.org, channel: m.channel, url: m.url });
    }
    const m = shapeFactcheck(row, f, also.slice(0, 5));
    if (anchor && row.published) m.daysFromPost = daysBetween(row.published, anchor);   // positive: published after the post
    return m;
  });
  return { semantic: semHits !== null, reranked, matches };
}

/** The same claim is often re-published with small wording changes (PIB does this a lot): merge groups whose claims overlap strongly. */
export function mergeSimilar(groups) {
  const kept = [];
  for (const g of groups) {
    const r = g.best.row;
    const set = new Set(tokens(r.claim_en || r.claim || r.title_en || r.title));
    const twin = set.size >= 3 ? kept.find((k) => {
      let inter = 0;
      for (const t of set) if (k.set.has(t)) inter++;
      return inter / (set.size + k.set.size - inter) >= 0.6;
    }) : null;
    if (twin) {
      twin.members.push(...g.members);
      if (g.best.rank > twin.best.rank) twin.best = { row: g.best.row, f: twin.best.f.score >= g.best.f.score ? twin.best.f : g.best.f, rank: g.best.rank };
    } else kept.push({ ...g, set });
  }
  return kept;
}

const weakTitle = (t) => !t || String(t).replace(/[#\s\p{P}\p{S}]/gu, '').length < 12;   // e.g. "#PIBFactCheck"

export function shapeFactcheck(row, f = null, also = []) {
  const title = row.title_en || row.title;
  const claim = row.claim_en || row.claim;
  return {
    id: row.id, title: weakTitle(title) && claim ? claim : title, titleOriginal: row.title_en && row.title_en !== row.title ? row.title : null,
    claim: row.claim_en || row.claim || null, claimOriginal: row.claim_en && row.claim && row.claim_en !== row.claim ? row.claim : null,
    rating: row.rating, ratingLabel: RATING_LABEL[row.rating] || 'Unrated', ratingBy: row.rating_basis,
    ratingNote: row.rating_raw || null, org: row.org, country: row.country, lang: row.lang, channel: row.channel,
    published: row.published, url: row.url, summary: row.summary || null, image: row.image || null,
    ...(f ? { strength: f.strength, strengthLabel: STRENGTH[f.strength], ...(f.rr != null ? { relevance: Math.round(f.rr * 100) / 100 } : {}) } : {}),
    also,
  };
}

/** Placeholder pages ("Untitled" with no text) say nothing and attract odd matches. */
const junkNews = (row) => ((!row.title || /^untitled$/i.test(row.title.trim())) && (row.excerpt || '').length < 40)
  || looksGarbled(fixMojibake(`${row.title || ''} ${row.excerpt || ''}`));   // unreadable even after repair

// An article in another script than the claim (a Japanese or Chinese page for an English claim) is only believed on a very high re-ranker
// score: the model reads such pages poorly and they share a year or a number with the claim by chance.
export const FOREIGN_MIN_RR = 0.7;
export function foreignDemote(claimText, row, f) {
  const theirs = scriptLang(fixMojibake(`${row.title || ''} ${row.excerpt || ''}`));
  if (!theirs || theirs === scriptLang(claimText) || f.rr == null || f.rr >= FOREIGN_MIN_RR) return f;
  return f.strength > 1 ? { ...f, strength: 1 } : f;
}

// "Around the time": from 2 days before to 5 days after the date of the claim. Everything else is background.
export const AROUND = { before: 2, after: 5 };
export const timingOf = (days) => (days < -AROUND.before ? 'earlier' : days > AROUND.after ? 'later' : 'around');

const bestBy = (list, key) => { const m = new Map(); for (const r of list || []) { const c = m.get(r[key]); if (!c || r.score > c.score) m.set(r[key], r); } return [...m.values()]; };

/**
 * Trusted news for a claim, judged against the date it appeared (`anchor`, an ISO date; today when unknown).
 * The archive only starts when collection began, so a date before that has no coverage rather than "not found".
 */
export async function matchNews(cat, text, { anchor = null, limit = 8, rerank = false } = {}) {
  const a = anchor || new Date().toISOString();
  const start = cat.newsStart();
  const noCoverage = !start || Date.parse(a) + AROUND.after * 86400000 < Date.parse(start);
  const base = { semantic: true, reranked: false, anchored: !!anchor, coverageStart: start, noCoverage, outlets: 0, backgroundOutlets: 0, articles: [] };
  if (noCoverage) return base;
  // an article published in the window was collected no earlier than the window's start, so that bound is safe for the search
  const minTs = Math.floor((Date.parse(a) - (AROUND.before + 1) * 86400000) / 1000);
  const [semAll, semWin] = await Promise.all([semantic.search('news', text, 40), semantic.search('news', text, 60, minTs)]);
  const lexAll = lexSearch(cat.news, text, 60);
  const lexWin = lexSearch(cat.news, text, 60, (id) => cat.news.tsOf(id) >= minTs);
  const semHits = semAll === null && semWin === null ? null : bestBy([...(semAll || []), ...(semWin || [])].map((r) => ({ ...r, score: r.score })), 'id');
  const lexHits = bestBy([...lexAll, ...lexWin].map((r) => ({ ...r, score: r.norm })), 'id').map(({ id, norm, hits, needed }) => ({ id, norm, hits, needed }));
  let fused = fuse(lexHits, semHits, BANDS.news, (id) => cat.newsItem(id)?.emb === 1).slice(0, 80);
  if (rerank && fused.length) {
    // judge the best overall and the best inside the date window (at most 64 in one call), so a recent match is not crowded out by older ones
    const pick = new Map();
    for (const f of fused.slice(0, 34)) pick.set(f.id, f);
    for (const f of fused) { if (pick.size >= 64) break; if (cat.news.tsOf(f.id) >= minTs) pick.set(f.id, f); }
    const r = await refine(text, [...pick.values()], (id) => newsDoc(cat.newsItem(id)), RR_BANDS.news);
    fused = r.items; base.reranked = r.reranked;
  }
  const around = new Map(), other = new Map();
  for (let f of fused) {
    const row = cat.newsItem(f.id);
    if (!row || junkNews(row)) continue;
    f = foreignDemote(text, row, f);
    let date = row.published_at || row.scraped_at;
    if (Date.parse(date) > Date.now() + 12 * 3600000) date = row.scraped_at;   // a publication date from the future is not trusted
    const days = daysBetween(date, a);
    const timing = timingOf(days);
    const dom = row.domain || row.url || row.id;
    const bucket = timing === 'around' ? around : other;
    const cur = bucket.get(dom);
    if (!cur || f.score > cur.f.score) bucket.set(dom, { row, f, date, days, timing });
  }
  const shape = ({ row, f, date, days, timing }) => ({
    id: row.id, title: fixMojibake(row.title), outlet: row.domain, url: row.url, date, dateBasis: row.date_basis, lang: row.lang, country: row.country,
    excerpt: fixMojibake(row.excerpt || '').slice(0, 260), strength: f.strength, strengthLabel: STRENGTH[f.strength], ...(f.rr != null ? { relevance: Math.round(f.rr * 100) / 100 } : {}), timing,
    daysFromPost: base.anchored ? days : null,
  });
  const rank = (m) => [...m.values()].sort((x, y) => y.f.score - x.f.score);
  const inWindow = rank(around), outside = rank(other).filter((r) => !around.has(r.row.domain || r.row.url || r.row.id));
  base.outlets = inWindow.filter((r) => r.f.strength >= 2).length;
  base.backgroundOutlets = outside.filter((r) => r.f.strength >= 2).length;
  base.articles = [...inWindow.slice(0, limit), ...outside.slice(0, Math.max(3, limit - inWindow.length))].map(shape);
  return base;
}
