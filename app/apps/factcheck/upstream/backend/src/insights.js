// Context for a claim that works the same for social posts and news: how far it has spread (similar posts and similar news, by day),
// how concentrated that spread is (amplification) and which known entities the text names.
//
// Everything here is switched off by EDUI_INSIGHTS=0 (see config.js); then the routes are not registered and the app is as it was.
// Similar items are found with the same meaning search as the rest of the app (bge-m3 vectors, then the re-ranker). What counts as
// "similar enough" and as "concentrated" are assumed thresholds (ASSUMED below), shown to the reader as such, not validated ones.
import * as semantic from './semantic.js';
import { select } from './pg.js';
import { cfg } from './config.js';
import { sha1, feedDupKey, hashtagsOf } from './text.js';

const log = (...a) => console.log(new Date().toISOString(), ...a);

export const ASSUMED = {
  similarRerank: 0.5,     // re-ranker score at or above which a post is counted as saying the same thing
  similarCosine: 0.78,    // the same, when the re-ranker is unavailable (cosine of the meaning vectors)
  minItems: 10,           // fewer similar items than this: no amplification statement is made
  topShare: 0.5,          // one source behind at least this share of the items = "concentrated"
  copyShare: 0.5,         // at least this share word-for-word repeats = "copied"
};

const DAY = 86400000;
// words that carry content: links, #hashtags and @mentions do not (a post made only of those says nothing that can be matched)
const contentWords = (t) => String(t || '').replace(/https?:\/\/\S+|[#@][\p{L}\p{N}_]+/gu, ' ').match(/[\p{L}\p{N}]+/gu) || [];
export const MIN_WORDS = 4;
const norm = (t) => String(t || '').toLowerCase().replace(/https?:\/\/\S+/g, ' ').replace(/[^\p{L}\p{N}]+/gu, ' ').trim().slice(0, 160);
const dayKey = (ms) => new Date(ms).toISOString().slice(0, 10);

const STOP = new Set(['the', 'of', 'and', 'in', 'a', 'an', 'to', 'for', 'on', 'at', 'by', 'with', 'from', 'or', 'as', 'de', 'la', 'le', 'el', 'del', 'al', 'bin', 'van', 'von']);

export class Insights {
  constructor(db) { this.db = db; this.names = new Map(); this.loadedAt = null; this.error = null; this.timer = null; this.maxWords = 1; this.common = new Set(); }

  /**
   * Words that news text mostly writes in lower case ("party", "ministers", "independent"): a name made only of them is a common phrase, not a name.
   * Learned from a sample of the news archive we hold, so it needs no word list.
   */
  commonWords() {
    const c = new Map();
    try {
      for (const r of this.db.prepare('SELECT title, excerpt FROM news WHERE rowid % 16 = 0 LIMIT 20000').iterate()) {
        for (const w of `${r.title || ''} ${r.excerpt || ''}`.match(/\p{L}{3,}/gu) || []) {
          const lower = w === w.toLowerCase(), cap = !lower && w[0] === w[0].toUpperCase() && w.slice(1) === w.slice(1).toLowerCase();
          if (!lower && !cap) continue;
          const k = w.toLowerCase(); const e = c.get(k) || [0, 0]; e[lower ? 0 : 1]++; c.set(k, e);
        }
      }
    } catch { /* no archive: no filter */ }
    return new Set([...c].filter(([, [lo, ca]]) => lo >= 8 && lo / (lo + ca) >= 0.3).map(([k]) => k));
  }

  // ---- known entities (names and aliases of the entity tracker, read-only) --------------------------------------------------
  async loadEntities() {
    try {
      const rows = await select('social', "SELECT canonical_name, label, aliases FROM et_entity WHERE merged_into IS NULL AND label <> 'civilian' AND flag IS NULL LIMIT 120000");
      this.ingest(rows);
      log(`insights: ${this.names.size} entity names loaded`);
    } catch (e) { this.error = String(e.message || e).slice(0, 160); log('insights: entities not loaded:', this.error); }
  }

  /** Build the name list from tracker rows [{ canonical_name, label, aliases }], leaving out phrases that are not names. */
  ingest(rows) {
    {
      const m = new Map();
      let words = 1;
      const common = this.commonWords();
      const add = (name, label, canon) => {
        const k = norm(name);
        if (k.length < 4 || /^\d+$/.test(k)) return;
        const toks = k.split(' '), w = toks.length;
        if (w > 4 || (w === 1 && k.length < 5)) return;      // short single words are too ambiguous to match
        const body = toks.filter((t) => !STOP.has(t));
        if (body.length === 0) return;                         // "of the"
        const plain = body.every((t) => common.has(t));
        if (plain && body.length < 2) return;                  // "party", "independent"
        if (!m.has(k)) { m.set(k, { name: canon, label, needCaps: plain }); words = Math.max(words, w); }   // "cabinet ministers": only when written as a name
      };
      for (const r of rows) {
        add(r.canonical_name, r.label, r.canonical_name);
        const al = Array.isArray(r.aliases) ? r.aliases : [];
        for (const a of al) add(typeof a === 'string' ? a : a?.name || a?.alias, r.label, r.canonical_name);
      }
      this.names = m; this.maxWords = words; this.common = common; this.loadedAt = new Date().toISOString(); this.error = null;
    }
  }

  start() {
    const tick = async () => { await this.loadEntities(); this.timer = setTimeout(tick, (this.names.size ? 24 * 60 : 30) * 60000); };
    this.timer = setTimeout(tick, 20000);
  }
  stop() { clearTimeout(this.timer); }

  /**
   * Known entities named in the text (whole words only), most mentioned first. The tracker's list contains ordinary words ("video",
   * "share") as names, so a one-word name only counts when it is written as a name: capitalised in the middle of a sentence, or an
   * acronym in capitals. Several-word names count as they are. Text without letter case (Devanagari, Arabic, CJK) matches several-word names only.
   */
  entities(text, max = 12) {
    if (!this.names.size) return [];
    const src = String(text || '');
    const toks = [...src.matchAll(/[\p{L}\p{N}]+/gu)].map((m) => ({ w: m[0], at: m.index }));
    const lower = toks.map((t) => t.w.toLowerCase());
    const cased = (w) => w.toLowerCase() !== w.toUpperCase();
    const startsSentence = (t) => t.at === 0 || /[.!?।॥؟。\n]\s*$/.test(src.slice(Math.max(0, t.at - 4), t.at));
    const asName = (t) => cased(t.w) && ((t.w.length >= 3 && t.w === t.w.toUpperCase()) || (t.w[0] === t.w[0].toUpperCase() && !startsSentence(t)));
    const found = new Map();
    for (let i = 0; i < toks.length; i++) {
      for (let n = Math.min(this.maxWords, 4, toks.length - i); n >= 1; n--) {
        const hit = this.names.get(lower.slice(i, i + n).join(' '));
        if (!hit || (n === 1 && !asName(toks[i]))) continue;
        if (hit.needCaps && !toks.slice(i, i + n).every((t) => STOP.has(t.w.toLowerCase()) || (cased(t.w) && t.w[0] === t.w[0].toUpperCase()))) continue;
        const f = found.get(hit.name) || { ...hit, count: 0 }; f.count++; found.set(hit.name, f); i += n - 1; break;
      }
    }
    return [...found.values()].sort((a, b) => b.count - a.count).slice(0, max);
  }

  // ---- hashtags ---------------------------------------------------------------------------------------------------------------

  tagsAvailable() { try { return !!this.db.prepare("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'feed_tags'").get(); } catch { return false; } }

  /** For each hashtag in the text: who has used it in the posts we hold (the last 30 days), how widely, and how that changed lately. Counts distinct accounts, not only posts. */
  hashtagStats(text, max = 8) {
    if (!this.tagsAvailable()) return [];
    const q = this.db.prepare('SELECT f.platform, f.author, f.posted_at FROM feed_tags t JOIN feed f ON f.id = t.post_id WHERE t.tag = ? ORDER BY f.posted_at DESC LIMIT 20000');
    const now = Date.now(), out = [];
    for (const tag of hashtagsOf(text).slice(0, 20)) {
      const rows = q.all(tag);
      if (!rows.length) { out.push({ tag, posts: 0, accounts: 0 }); continue; }
      const acct = new Map(), plat = new Map(), day = new Map(), a24 = new Set(), p24 = new Set();
      let first = Infinity, last = 0;
      for (const r of rows) {
        const key = `${r.platform}|${r.author || '?'}`;
        acct.set(key, (acct.get(key) || 0) + 1); plat.set(r.platform, (plat.get(r.platform) || 0) + 1);
        const t = Date.parse(r.posted_at);
        if (Number.isNaN(t)) continue;
        first = Math.min(first, t); last = Math.max(last, t);
        if (now - t < 14 * DAY) day.set(dayKey(t), (day.get(dayKey(t)) || 0) + 1);
        if (now - t < DAY) a24.add(key); else if (now - t < 2 * DAY) p24.add(key);
      }
      const top = [...acct.entries()].sort((a, b) => b[1] - a[1]);
      out.push({
        tag, posts: rows.length, accounts: acct.size,
        platforms: [...plat.entries()].sort((a, b) => b[1] - a[1]).slice(0, 4).map(([name, n]) => ({ name, n })),
        firstSeen: Number.isFinite(first) ? new Date(first).toISOString() : null, lastSeen: last ? new Date(last).toISOString() : null,
        perDay: [...day.entries()].sort().map(([d, n]) => ({ day: d, n })),
        topAccounts: top.slice(0, 3).map(([k, n]) => ({ platform: k.split('|')[0], name: k.split('|').slice(1).join('|'), n })),
        topShare: Math.round((top[0][1] / rows.length) * 100) / 100,
        accountsLast24h: a24.size, accountsPrev24h: p24.size,
        breadth: acct.size === 1 ? 'one account' : acct.size <= 4 ? 'a few accounts' : 'many accounts',
      });
    }
    return out.sort((a, b) => b.posts - a.posts).slice(0, max);
  }

  // ---- templated posting: several accounts, the same hashtag block or the same wording ---------------------------------------------

  /**
   * Candidates, not verdicts: groups of posts by at least `minAccounts` different accounts that carry the identical set of 3+ hashtags,
   * or the identical wording (hashtags, links and @mentions left out). Each group says how tightly it is bunched in time, how much of it is
   * word-for-word, and whether its hashtags are used by many other accounts anyway (then it is more likely a shared event than a template).
   */
  patterns({ days = 7, minAccounts = 3 } = {}) {
    days = Math.min(30, Math.max(1, Number(days) || 7)); minAccounts = Math.min(50, Math.max(2, Number(minAccounts) || 3));
    const ck = `${days}|${minAccounts}`;
    this.patternCache ||= new Map();
    const hit = this.patternCache.get(ck);
    if (hit && Date.now() - hit.t < 10 * 60000) return hit.v;
    if (!this.tagsAvailable()) return { available: false, groups: [] };
    const since = new Date(Date.now() - days * DAY).toISOString();
    const posts = new Map(this.db.prepare('SELECT id, platform, author, posted_at, url, lang, text FROM feed WHERE posted_at >= ?').all(since).map((p) => [p.id, p]));
    const tagsBy = new Map();
    for (const r of this.db.prepare('SELECT t.post_id AS id, t.tag FROM feed_tags t JOIN feed f ON f.id = t.post_id WHERE f.posted_at >= ?').iterate(since)) { if (!tagsBy.has(r.id)) tagsBy.set(r.id, []); tagsBy.get(r.id).push(r.tag); }
    const acctOf = (p) => `${p.platform}|${p.author || '?'}`;
    const tagAcct = new Map();
    for (const [id, tags] of tagsBy) { const p = posts.get(id); if (!p) continue; for (const t of tags) { if (!tagAcct.has(t)) tagAcct.set(t, new Set()); tagAcct.get(t).add(acctOf(p)); } }
    const groups = new Map();
    const add = (kind, key, p, extra) => { const k = kind + '|' + key; if (!groups.has(k)) groups.set(k, { kind, key, posts: [], ...extra }); groups.get(k).posts.push(p); };
    for (const [id, tags] of tagsBy) { const p = posts.get(id); if (p && tags.length >= 3) add('hashtag_block', [...tags].sort().join(' '), p, { tags: [...tags].sort() }); }
    const copyKey = (t) => String(t || '').toLowerCase().replace(/https?:\/\/\S+|[#@][\p{L}\p{N}_]+/gu, ' ').replace(/\s+/g, ' ').trim().slice(0, 160);
    for (const p of posts.values()) { const k = copyKey(p.text); if (k.length >= 40 && k.split(' ').length >= 5) add('same_text', k, p, {}); }
    const out = [];
    for (const g of groups.values()) {
      const byAcct = new Map();
      for (const p of g.posts) { const a = acctOf(p); if (!byAcct.has(a)) byAcct.set(a, []); byAcct.get(a).push(p); }
      if (byAcct.size < minAccounts || [...byAcct.keys()].every((a) => a.endsWith('|?'))) continue;
      const times = g.posts.map((p) => ({ t: Date.parse(p.posted_at), a: acctOf(p) })).filter((x) => !Number.isNaN(x.t)).sort((a, b) => a.t - b.t);
      let densest = 0;
      for (let i = 0, j = 0; i < times.length; i++) {            // most different accounts inside any one hour
        while (times[i].t - times[j].t > 3600000) j++;
        densest = Math.max(densest, new Set(times.slice(j, i + 1).map((x) => x.a)).size);
      }
      const wording = new Map();
      for (const p of g.posts) { const k = copyKey(p.text); wording.set(k, (wording.get(k) || 0) + 1); }
      const sameWording = g.kind === 'same_text' ? 1 : Math.round((Math.max(...wording.values()) / g.posts.length) * 100) / 100;
      const breadths = (g.tags || []).map((t) => tagAcct.get(t)?.size || 0).sort((a, b) => a - b);
      const tagBreadth = breadths.length ? breadths[Math.floor(breadths.length / 2)] : null;
      const hints = { synchronised: densest >= Math.max(3, Math.ceil(byAcct.size / 2)), copied: sameWording >= 0.6, widelyUsedTags: tagBreadth != null && tagBreadth >= 25 };
      const plat = new Map(); for (const p of g.posts) plat.set(p.platform, (plat.get(p.platform) || 0) + 1);
      const sorted = [...g.posts].sort((a, b) => (a.posted_at < b.posted_at ? -1 : 1));
      const firstEach = [...byAcct.values()].map((v) => v.sort((a, b) => (a.posted_at < b.posted_at ? -1 : 1))[0]).sort((a, b) => (a.posted_at < b.posted_at ? -1 : 1));
      const examples = [...firstEach, ...sorted.filter((p) => !firstEach.includes(p))].slice(0, 10)
        .map((p) => ({ id: p.id, platform: p.platform, author: p.author, at: p.posted_at, url: p.url || null, lang: p.lang || null, snippet: String(p.text || '').replace(/\s+/g, ' ').slice(0, 160) }));
      out.push({
        id: sha1(g.kind + '|' + g.key).slice(0, 12), kind: g.kind, tags: g.tags || null, wording: g.kind === 'same_text' ? g.key.slice(0, 160) : null,
        posts: g.posts.length, accounts: byAcct.size, platforms: [...plat.entries()].sort((a, b) => b[1] - a[1]).map(([name, n]) => ({ name, n })),
        firstSeen: sorted[0].posted_at, lastSeen: sorted[sorted.length - 1].posted_at,
        spanHours: Math.round(((Date.parse(sorted[sorted.length - 1].posted_at) - Date.parse(sorted[0].posted_at)) / 3600000) * 10) / 10,
        densestHour: densest, sameWording, tagBreadth, hints,
        score: Math.round(byAcct.size * (1 + sameWording) * (hints.synchronised ? 1.5 : 1) / (hints.widelyUsedTags ? 3 : 1) * 10) / 10,
        examples,
      });
    }
    out.sort((a, b) => b.score - a.score);
    const v = { available: true, days, minAccounts, total: out.length, groups: out.slice(0, 40), computedAt: new Date().toISOString() };
    this.patternCache.set(ck, { t: Date.now(), v });
    return v;
  }

  // ---- spread and amplification ---------------------------------------------------------------------------------------------
  /** Similar posts from the live feed (meaning search + re-ranker). null when meaning search is unavailable. */
  async similarPosts(text, selfId = null) {
    if (contentWords(text).length < MIN_WORDS) return { method: 'rerank', posts: [], examples: [], tooShort: true };
    const minTs = Math.floor((Date.now() - cfg.feedEmbedDays * DAY) / 1000);
    const hits = await semantic.search('feed', text, 80, minTs);
    if (hits == null) return null;
    const cand = hits.filter((h) => h.score >= 0.6).slice(0, 40);
    if (!cand.length) return { method: 'rerank', posts: [] };
    const get = this.db.prepare('SELECT id, platform, author, text, text_en, posted_at, url, lang, engagement FROM feed WHERE id = ?');
    const own = selfId ? get.get(selfId) : null;
    const ownKey = own ? feedDupKey(own) : null;
    const seen = new Set();
    const rows = cand.filter((h) => h.id !== selfId).map((h) => ({ ...get.get(h.id), cos: h.score })).filter((r) => r.id && contentWords(r.text).length >= MIN_WORDS)
      .filter((r) => { const k = feedDupKey(r); if (k === ownKey || seen.has(k)) return false; seen.add(k); return true; });   // one entry per post, and not the post itself   // the post being checked is not counted as a copy of itself
    const rr = await semantic.rerank(text, rows.map((r) => String(r.text).slice(0, 700)));
    const scored = rows.map((r, i) => ({ ...r, relevance: rr ? rr[i] : null }));
    const counts = (r) => (rr ? r.relevance >= ASSUMED.similarRerank : r.cos >= ASSUMED.similarCosine);
    const posts = scored.filter(counts);
    // what was counted, plus the closest few that were not, so a reviewer can judge both sides of the cut-off
    const by = (a, b) => (b.relevance ?? b.cos) - (a.relevance ?? a.cos);
    const ex = (r, counted) => ({ id: r.id, platform: r.platform, author: r.author, at: r.posted_at, url: r.url || null, lang: r.lang || null, engagement: r.engagement ?? null,
      snippet: String(r.text).replace(/\s+/g, ' ').slice(0, 160), text: String(r.text).slice(0, 1500), textEn: r.text_en ? String(r.text_en).slice(0, 1500) : null, relevance: r.relevance, counted });
    const examples = [...posts.sort(by).slice(0, 5).map((r) => ex(r, true)), ...scored.filter((r) => !counts(r) && (r.relevance ?? 0) >= 0.2).sort(by).slice(0, 3).map((r) => ex(r, false))];
    return { method: rr ? 'rerank' : 'cosine', posts, examples };
  }

  /** `news`: the close news matches the check already found ({ id, outlet, date, strength }). */
  async spread(text, news = [], selfId = null) {
    const sp = await this.similarPosts(text, selfId);
    const posts = sp?.posts || [];
    const art = news.filter((a) => a.strength >= 2 && a.date).map((a) => ({ at: Date.parse(a.date), outlet: a.outlet, id: a.id })).filter((a) => !Number.isNaN(a.at));
    const pts = posts.map((p) => ({ at: Date.parse(p.posted_at), platform: p.platform, author: p.author || 'unknown', text: p.text })).filter((p) => !Number.isNaN(p.at));
    const days = (items) => {
      const m = new Map();
      for (const x of items) { const k = dayKey(x.at); m.set(k, (m.get(k) || 0) + 1); }
      return [...m.entries()].sort().map(([day, n]) => ({ day, n }));
    };
    const count = (items, key) => [...items.reduce((m, x) => m.set(x[key], (m.get(x[key]) || 0) + 1), new Map()).entries()].sort((a, b) => b[1] - a[1]);
    const now = Date.now();
    const win = (items, a, b) => items.filter((x) => x.at >= now - b * DAY && x.at < now - a * DAY).length;
    const part = (items, srcKey) => ({
      n: items.length,
      firstSeen: items.length ? new Date(Math.min(...items.map((x) => x.at))).toISOString() : null,
      lastSeen: items.length ? new Date(Math.max(...items.map((x) => x.at))).toISOString() : null,
      perDay: days(items), last24h: win(items, 0, 1), prev24h: win(items, 1, 2),
      sources: count(items, srcKey).slice(0, 6).map(([name, n]) => ({ name, n })),
    });
    return {
      available: sp != null,
      tooShort: !!sp?.tooShort,
      examples: sp?.examples || [],
      method: sp?.method || null,
      windowDays: cfg.feedEmbedDays,
      posts: { ...part(pts, 'platform'), authors: count(pts, 'author').slice(0, 5).map(([name, n]) => ({ name, n })) },
      news: part(art, 'outlet'),
      amplification: this.amplification(pts),
      assumed: ASSUMED,
    };
  }

  /** How concentrated the similar posts are: one author behind most of them, or the same text copied many times. */
  amplification(pts) {
    const n = pts.length;
    if (n < ASSUMED.minItems) return { n, enough: false, minItems: ASSUMED.minItems };
    const by = new Map(); const seen = new Set(); let copies = 0;
    for (const p of pts) {
      by.set(p.author, (by.get(p.author) || 0) + 1);
      const h = sha1(norm(p.text));
      if (seen.has(h)) copies++; else seen.add(h);
    }
    const shares = [...by.values()].map((v) => v / n);
    const top = Math.max(...shares);
    const effective = 1 / shares.reduce((s, x) => s + x * x, 0);
    const copyShare = copies / n;
    const flag = top >= ASSUMED.topShare ? 'concentrated' : copyShare >= ASSUMED.copyShare ? 'copied' : null;
    return { n, enough: true, topSourceShare: Math.round(top * 100) / 100, effectiveSources: Math.round(effective * 10) / 10, copyShare: Math.round(copyShare * 100) / 100, flag };
  }
}
