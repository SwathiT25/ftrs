import fs from 'node:fs';
import path from 'node:path';
import Fastify from 'fastify';
import fastifyStatic from '@fastify/static';
import rateLimit from '@fastify/rate-limit';
import { cfg } from './config.js';
import { clean, scriptLang, sha1, newsReviewText } from './text.js';
import { makeBrief, mergeChecks, plainText } from './brief.js';
import { judgeCheck, judgeNews } from './judge.js';
import { extractClaims } from './claims.js';
import { chatKey, claimDate, claimResult, chatSummary } from './chatcheck.js';
import { matchFactchecks, matchNews, shapeFactcheck, RATING_LABEL } from './match.js';
import { ReviewError, parseReviewer, reviewerId, taxonomy, isBlind } from './review.js';
import { AuthError } from './auth.js';
import * as semantic from './semantic.js';
import { liveFeed, livePost } from './live.js';
import { selectT } from './pg.js';

const intParam = (v, d, lo, hi) => { const n = Number.parseInt(v, 10); return Number.isFinite(n) ? Math.min(hi, Math.max(lo, n)) : d; };
const strParam = (v, max = 120) => (typeof v === 'string' ? v.trim().slice(0, max) : '');
const listParam = (v, max = 12) => strParam(v, 400).split(',').map((s) => s.trim()).filter(Boolean).slice(0, max);
const dateParam = (v) => (/^\d{4}-\d{2}-\d{2}$/.test(String(v || '')) ? v : null);

class Ttl {
  constructor(ms, max = 200) { this.ms = ms; this.max = max; this.m = new Map(); }
  get(k) { const e = this.m.get(k); if (!e) return undefined; if (Date.now() - e.t > this.ms) { this.m.delete(k); return undefined; } return e.v; }
  set(k, v) { if (this.m.size >= this.max) this.m.delete(this.m.keys().next().value); this.m.set(k, { t: Date.now(), v }); return v; }
}

export async function buildApp({ db, cat, reviews, reviewsTest = null, auth = null, syncer, suggester = null, insights = null, chatChecks = null, staticDir = path.join(cfg.root, 'frontend', 'dist'), logger = false }) {
  const app = Fastify({ logger, bodyLimit: 128 * 1024, trustProxy: false });
  // Behind the Fortress proxy every request arrives from the proxy's address, so limits are counted per signed-in person (the hook runs after sign-in).
  await app.register(rateLimit, { max: 300, timeWindow: '1 minute', hook: 'preHandler', keyGenerator: (req) => (req.user?.username ? 'u:' + String(req.user.username).toLowerCase() : req.ip) });
  const facetCache = new Ttl(10 * 60000, 20);
  const countCache = new Ttl(60000, 300);
  const checkCache = new Ttl(15 * 60000, 200);

  app.addHook('onRequest', async (req, reply) => {
    reply.header('X-Content-Type-Options', 'nosniff');
    reply.header('Referrer-Policy', 'no-referrer');
    reply.header('X-Frame-Options', 'DENY');
    if (req.url.startsWith('/api/')) reply.header('Cache-Control', 'no-store');
    if (req.method === 'POST') {                       // same-origin form posts only
      const origin = req.headers.origin;
      if (origin) { try { if (new URL(origin).host !== req.headers.host) return reply.code(403).send({ error: 'Cross-site request refused.' }); } catch { return reply.code(403).send({ error: 'Bad origin.' }); } }
    }
  });

  app.setErrorHandler((err, req, reply) => {
    if (err instanceof ReviewError || err instanceof AuthError) return reply.code(err.status).send({ error: err.message });
    if (err.statusCode && err.statusCode < 500) return reply.code(err.statusCode).send({ error: err.statusCode === 429 ? 'Too many requests. Please wait a moment.' : 'That request was not valid.' });
    req.log.error(err);
    return reply.code(500).send({ error: 'Something went wrong. Please try again.' });
  });

  // ---- sign-in (only when `auth` is given; otherwise the app is open and reviewers type a name, as before) -----------------------

  const OPEN_PATHS = new Set(['/api/health', '/api/auth/config', '/api/auth/login']);
  app.addHook('onRequest', async (req, reply) => {
    req.user = null; req.token = null; req.testMode = false;
    if (!auth || !req.url.startsWith('/api/')) return;
    const path = req.url.split('?')[0];
    if (OPEN_PATHS.has(path)) return;
    const m = /^Bearer (.+)$/i.exec(String(req.headers.authorization || ''));
    const token = m ? m[1].trim() : '';
    const user = await auth.verify(token);                 // throws a 503 when Fortress cannot be reached and the person was not signed in already
    if (!user) return reply.code(401).send({ error: 'Please sign in.', code: 'signin' });
    if (!auth.allowed(user)) return reply.code(403).send({ error: 'Your account does not have access to this tool.' });
    if (path.startsWith('/api/admin/') && user.role !== 'admin') return reply.code(403).send({ error: 'Only administrators can open this.' });
    req.user = user; req.token = token;
    // practice mode: an administrator can try the review tool without adding to the real label set
    req.testMode = !!reviewsTest && user.role === 'admin' && req.headers['x-test-mode'] === '1';
    if (req.method === 'POST' && (path === '/api/review/open' || path === '/api/review')) reviews.beat(user, 'review');
  });

  // the reviewer is the signed-in username; whatever name the browser sends is ignored
  const reviewer = (req) => (req.user ? { name: req.user.username, id: reviewerId(req.user.username) } : parseReviewer(req.headers['x-reviewer']));
  const R = (req) => (req.testMode ? reviewsTest : reviews);
  // "Reviewed by N" for the lists: counts people only, never what they decided (that would anchor the next reviewer)
  const reviewedBadges = (req, refs) => {
    let me = '';
    try { me = reviewer(req).id; } catch { /* no reviewer name given yet */ }
    return reviews.reviewedBy(refs, me);
  };
  const withBadge = (item, ref, badges) => (badges[ref] ? { ...item, reviews: badges[ref] } : item);

  app.get('/api/auth/config', async () => ({ mode: auth ? 'fortress' : 'off' }));
  if (auth) {
    app.post('/api/auth/login', { config: { rateLimit: { max: 12, timeWindow: '1 minute' } } }, async (req, reply) => {
      const username = strParam(req.body?.username, 80);
      const password = typeof req.body?.password === 'string' ? req.body.password.slice(0, 256) : '';
      if (!username || !password) return reply.code(400).send({ error: 'Enter your username and password.' });
      const out = await auth.login(username, password, req.ip, req.headers['user-agent']);   // the person's own address goes along, so Fortress's sign-in log shows it
      reviews.touch(out.user, { login: true });
      return { token: out.token, user: out.user };
    });
    app.get('/api/auth/me', async (req) => ({ user: req.user, testModeAvailable: !!reviewsTest && req.user.role === 'admin' }));
    app.post('/api/auth/logout', async (req) => { await auth.logout(req.token, req.ip); return { ok: true }; });
    app.post('/api/auth/heartbeat', { config: { rateLimit: { max: 30, timeWindow: '1 minute' } } }, async (req) => {
      reviews.touch(req.user);
      reviews.beat(req.user, strParam(req.body?.page, 40));
      return { ok: true };
    });
    // administrators: who reviewed what, how much, and for how long
    app.get('/api/admin/reviewers', async () => reviews.team());
    app.get('/api/admin/labels', async (req) => ({
      items: reviews.recentLabels({ reviewerId: strParam(req.query?.reviewer, 24) || null, verdict: strParam(req.query?.verdict, 30) || null, limit: intParam(req.query?.limit, 30, 1, 100), before: intParam(req.query?.before, 0, 0, 1e12) || null }),
    }));
  }

  // ---- health and overview ----------------------------------------------------------------------------------------

  app.get('/api/health', async () => ({ ok: true }));

  app.get('/api/overview', async () => {
    const one = (sql) => db.prepare(sql).get();
    const sem = await semantic.status();
    const fc = one('SELECT count(*) AS n, count(DISTINCT org) AS orgs, count(DISTINCT lang) AS langs, count(DISTINCT country) AS countries, max(published) AS newest FROM factchecks WHERE canon = 1');
    const feed = one('SELECT count(*) AS n, count(DISTINCT platform) AS platforms, max(posted_at) AS newest FROM feed');
    const news = one('SELECT count(*) AS n, count(DISTINCT domain) AS outlets, max(scraped_at) AS newest, min(scraped_at) AS since FROM news');
    // rows with no usable text (emb = 2, e.g. untitled placeholders) can never be embedded, so they are not counted as missing
    const cover = (k, total) => (total ? Math.min(1, ((sem?.collections?.[k]) || 0) / total) : 0);
    const fcReady = cover('factchecks', one('SELECT count(*) AS n FROM factchecks WHERE COALESCE(emb, 0) <> 2').n);
    const newsReady = cover('news', one('SELECT count(*) AS n FROM news WHERE COALESCE(emb, 0) <> 2').n);
    return {
      factchecks: { ...fc, lastChecked: syncer?.status.factchecks.lastOkAt || null },
      feed: { ...feed, windowDays: cfg.sync.feedDays, lastChecked: syncer?.status.feed.lastOkAt || null },
      news: { ...news, lastChecked: syncer?.status.news.lastOkAt || null },
      sync: syncer ? { semanticError: semantic.lastError(), embedding: syncer.status.embedding, feed: syncer.status.feed.lastOkAt || null, news: syncer.status.news.error || null } : null,
      meaningSearch: { available: !!sem, factchecksReady: fcReady, newsReady, indexing: !!sem && (fcReady < 0.995 || newsReady < 0.995) },
    };
  });

  // which optional parts this server has switched on (the front end hides what is off)
  app.get('/api/features', async () => ({ insights: !!insights, preannotate: !!suggester?.enabled }));

  // ---- check a claim --------------------------------------------------------------------------------------------------

  const runCheck = async (text, postedAt) => {
    const key = sha1(text + '|' + (postedAt || ''));
    const hit = checkCache.get(key);
    if (hit) return hit;
    const [fcs, news] = await Promise.all([matchFactchecks(cat, text, { limit: 8, anchor: postedAt, rerank: true }), matchNews(cat, text, { anchor: postedAt, limit: 8, rerank: true })]);
    const out = {
      reviewRef: 'pasted:' + sha1(text).slice(0, 20), language: scriptLang(text), checkedAt: new Date().toISOString(),
      factchecks: { found: fcs.matches.length > 0, matches: fcs.matches },
      anchored: !!postedAt, anchor: postedAt,
      news: { found: news.articles.length > 0, outlets: news.outlets, backgroundOutlets: news.backgroundOutlets, coverageStart: news.coverageStart, noCoverage: news.noCoverage, anchored: news.anchored, articles: news.articles },
      meaningSearch: fcs.semantic && news.semantic ? 'on' : fcs.semantic || news.semantic ? 'partial' : 'off',
      // 'high': a second model judged every close match; 'standard': it was unavailable, results rely on the first pass
      precision: fcs.reranked && (news.reranked || news.noCoverage) ? 'high' : 'standard',
    };
    // a model's second opinion on which fact-checks are about this very claim (similarity search also finds ones that only share names or topic)
    // (and the same for the trusted-news articles: a page that shares only the topic, the year or an organisation is not a report of this claim)
    const [byFc, byNews] = await Promise.all([judgeCheck(out, text, cfg.brief, fetch), judgeNews(out, text, cfg.brief, fetch)]);
    return checkCache.set(key, { ...byFc, news: byNews.news });
  };

  app.post('/api/check', { config: { rateLimit: { max: 24, timeWindow: '1 minute' } } }, async (req, reply) => {
    const text = clean(req.body?.text, 5000);
    if (text.length < 8) return reply.code(400).send({ error: 'Paste a sentence or two to check.' });
    // the date the text appeared: the post's own time, or a day typed in for pasted text (noon UTC); none = today
    const day = /^\d{4}-\d{2}-\d{2}$/.test(String(req.body?.claimDate || '')) ? `${req.body.claimDate}T12:00:00.000Z` : null;
    const stamp = req.body?.postedAt && !Number.isNaN(Date.parse(req.body.postedAt)) ? new Date(req.body.postedAt).toISOString() : day;
    const postedAt = stamp && Date.parse(stamp) <= Date.now() + 86400000 ? stamp : null;
    return runCheck(text, postedAt);
  });

  // A short brief for a text (the Fortress chat's fact-check switch): counts, original links, trusted outlets and a summary.
  const briefCache = new Ttl(10 * 60000, 200);
  app.post('/api/check/brief', { config: { rateLimit: { max: 30, timeWindow: '1 minute' } } }, async (req, reply) => {
    // `text` is the chatbot's answer, `question` (optional) what the person asked. Both are checked and merged: a short question often
    // matches the right fact-check far better than a long answer, whose passages dilute it.
    const text = plainText(req.body?.text, 5000);
    const question = plainText(req.body?.question, 600);
    const texts = [question, text].filter((t) => t.length >= 8);
    if (!texts.length) return reply.code(400).send({ error: 'There is not enough text to fact-check.' });
    const key = sha1(text + '|' + question);
    const hit = briefCache.get(key);
    if (hit) return hit;
    const merged = mergeChecks(await Promise.all(texts.map((t) => runCheck(t, null))));
    const out = { ...(await makeBrief(merged, `${question ? `Question: ${question}
` : ''}${text}`, cfg.brief)), checkedText: text.length >= 8 ? text : question, checkedQuestion: question.length >= 8 ? question : null };
    return briefCache.set(key, out);
  });


  // The chat's fact-check, claim by claim (replaces /api/check/brief for the Fortress chat). The chat calls these in order:
  // claims (split the answer) -> claim x N (one brief each, in parallel) -> summary (overall figures). Every step is saved per person,
  // so reopening a conversation shows the finished card (lookup).
  if (chatChecks) {
    const who = (req) => String(req.user?.username || 'open').toLowerCase().slice(0, 80);
    const publicRow = (row) => ({ key: row.key, claims: row.claims, by: row.by, results: row.results, stats: row.stats || null, summary: row.summary || null, summaryBy: row.summaryBy || null, createdAt: row.createdAt });
    const complete = (row) => row && row.summary != null && row.claims.every((_, i) => row.results[i]);

    app.post('/api/chat-check/claims', { config: { rateLimit: { max: 20, timeWindow: '1 minute' } } }, async (req, reply) => {
      const text = plainText(req.body?.text, 5000), question = plainText(req.body?.question, 600);
      if (text.length < 8 && question.length < 8) return reply.code(400).send({ error: 'There is not enough text to fact-check.' });
      const key = chatKey(question, text), user = who(req);
      const saved = chatChecks.get(key, user);
      if (saved) return publicRow(saved);
      const { claims, by } = await extractClaims(text, question, cfg.brief);
      const row = { key, question: question.length >= 8 ? question : null, claims: claims.map((c, i) => ({ id: i, text: c.text, cites: c.cites, ...(c.main ? { main: true } : {}) })), by, results: {}, createdAt: new Date().toISOString() };
      if (!row.claims.length) Object.assign(row, await chatSummary([], {}, cfg.brief));
      chatChecks.put(key, user, row);
      return publicRow(row);
    });

    app.post('/api/chat-check/claim', { config: { rateLimit: { max: 90, timeWindow: '1 minute' } } }, async (req, reply) => {
      const key = strParam(req.body?.key, 64), user = who(req);
      const row = chatChecks.get(key, user);
      const index = Number.parseInt(req.body?.index, 10);
      if (!row || !(index >= 0 && index < row.claims.length)) return reply.code(404).send({ error: 'Unknown claim.' });
      if (row.results[index]) return row.results[index];
      const claim = row.claims[index];
      const sd = req.body?.sourceDates && typeof req.body.sourceDates === 'object' ? req.body.sourceDates : {};
      const postedAt = claimDate(claim.cites, sd);
      // the main claim is also checked as the person asked it: a short question often matches the published fact-check best
      const check = claim.main && row.question
        ? mergeChecks(await Promise.all([runCheck(claim.text, postedAt), runCheck(row.question, null)]))
        : await runCheck(claim.text, postedAt);
      const result = claimResult(index, claim, check, postedAt);
      const fresh = chatChecks.get(key, user) || row;           // another claim may have been saved meanwhile
      fresh.results[index] = result;
      chatChecks.put(key, user, fresh);
      return result;
    });

    app.post('/api/chat-check/summary', { config: { rateLimit: { max: 30, timeWindow: '1 minute' } } }, async (req, reply) => {
      const key = strParam(req.body?.key, 64), user = who(req);
      const row = chatChecks.get(key, user);
      if (!row) return reply.code(404).send({ error: 'Unknown fact-check.' });
      if (!row.claims.every((_, i) => row.results[i])) return reply.code(409).send({ error: 'Some claims have not been checked yet.' });
      if (row.summary == null) { Object.assign(row, await chatSummary(row.claims, row.results, cfg.brief)); chatChecks.put(key, user, row); }
      return publicRow(row);
    });

    // finished fact-checks for answers already in a conversation (null where none was saved)
    app.post('/api/chat-check/lookup', { config: { rateLimit: { max: 60, timeWindow: '1 minute' } } }, async (req) => {
      const items = Array.isArray(req.body?.items) ? req.body.items.slice(0, 40) : [];
      const user = who(req);
      return { results: items.map((it) => { const row = chatChecks.get(chatKey(strParam(it?.question, 2000), strParam(it?.text, 20000)), user); return complete(row) ? publicRow(row) : null; }) };
    });
  }


  // ---- insights: spread, amplification, entities (EDUI_INSIGHTS=0 removes this route) ------------------------------------------------
  if (insights) {
    const insightCache = new Ttl(10 * 60000, 100);
    app.get('/api/patterns', async (req) => insights.patterns({ days: intParam(req.query?.days, 7, 1, 30), minAccounts: intParam(req.query?.minAccounts, 3, 2, 50) }));
    app.post('/api/insights', { config: { rateLimit: { max: 24, timeWindow: '1 minute' } } }, async (req, reply) => {
      const text = clean(req.body?.text, 5000);
      if (text.length < 8) return reply.code(400).send({ error: 'Paste a sentence or two to check.' });
      const postedAt = req.body?.postedAt && !Number.isNaN(Date.parse(req.body.postedAt)) ? new Date(req.body.postedAt).toISOString() : null;
      const key = sha1(text + '|' + (postedAt || ''));
      const selfKey = key + '|' + strParam(req.body?.selfId, 200);
      const hit = insightCache.get(selfKey);
      if (hit) return hit;
      const checked = checkCache.get(key);
      const news = checked ? checked.news.articles : (await matchNews(cat, text, { anchor: postedAt, limit: 8, rerank: true })).articles;
      const out = { ...(await insights.spread(text, news, strParam(req.body?.selfId, 200) || null)), entities: insights.entities(text), entitiesAvailable: insights.names.size > 0, hashtags: insights.hashtagStats(text) };
      return insightCache.set(selfKey, out);
    });
  }

  // ---- fact-checks library ------------------------------------------------------------------------------------------

  app.get('/api/factchecks/facets', async () => {
    const hit = facetCache.get('f');
    if (hit) return hit;
    const g = (sql) => db.prepare(sql).all();
    return facetCache.set('f', {
      ratings: g("SELECT rating AS code, count(*) AS n FROM factchecks WHERE canon = 1 GROUP BY rating ORDER BY n DESC").map((r) => ({ ...r, label: RATING_LABEL[r.code] || r.code })),
      orgs: g("SELECT org, max(country) AS country, count(*) AS n FROM factchecks WHERE canon = 1 AND org <> '' GROUP BY org ORDER BY n DESC LIMIT 120"),
      languages: g("SELECT lang AS code, count(*) AS n FROM factchecks WHERE canon = 1 AND lang IS NOT NULL GROUP BY lang ORDER BY n DESC LIMIT 40"),
      countries: g("SELECT country AS code, count(*) AS n FROM factchecks WHERE canon = 1 AND country IS NOT NULL GROUP BY country ORDER BY n DESC LIMIT 40"),
    });
  });

  app.get('/api/factchecks', async (req) => {
    const q = req.query || {};
    const text = strParam(q.q, 300);
    const ratings = listParam(q.rating).filter((r) => RATING_LABEL[r]);
    const org = strParam(q.org), lang = strParam(q.lang, 12), country = strParam(q.country, 8);
    const from = dateParam(q.from), to = dateParam(q.to);
    const size = intParam(q.size, 20, 1, 50), page = intParam(q.page, 1, 1, 500);
    const matchesFilters = (r) => (!ratings.length || ratings.includes(r.rating)) && (!org || r.org === org) && (!lang || r.lang === lang)
      && (!country || r.country === country) && (!from || (r.published && r.published.slice(0, 10) >= from)) && (!to || (r.published && r.published.slice(0, 10) <= to));
    if (text.length >= 2) {
      const res = await matchFactchecks(cat, text, { limit: 100 });
      const all = res.matches.filter(matchesFilters);
      return { mode: 'search', total: all.length, page, size, items: all.slice((page - 1) * size, page * size) };
    }
    const where = ['canon = 1'], params = [];
    if (ratings.length) { where.push(`rating IN (${ratings.map(() => '?').join(',')})`); params.push(...ratings); }
    if (org) { where.push('org = ?'); params.push(org); }
    if (lang) { where.push('lang = ?'); params.push(lang); }
    if (country) { where.push('country = ?'); params.push(country); }
    if (from) { where.push('published >= ?'); params.push(from); }
    if (to) { where.push('published < ?'); params.push(new Date(Date.parse(to) + 86400000).toISOString().slice(0, 10)); }
    const w = where.join(' AND ');
    const ck = w + '|' + params.join('|');
    let total = countCache.get(ck);
    if (total === undefined) total = countCache.set(ck, db.prepare(`SELECT count(*) AS n FROM factchecks WHERE ${w}`).get(...params).n);
    const rows = db.prepare(`SELECT * FROM factchecks WHERE ${w} ORDER BY (published IS NULL), published DESC, id LIMIT ? OFFSET ?`).all(...params, size, (page - 1) * size);
    return { mode: 'browse', total, page, size, items: rows.map((r) => shapeFactcheck(r, null, [])) };
  });

  app.get('/api/factchecks/:id', async (req, reply) => {
    const row = cat.factcheck(String(req.params.id).slice(0, 200));
    if (!row) return reply.code(404).send({ error: 'That fact-check was not found.' });
    const also = cat.also(row.dupkey, row.id).map((m) => ({ org: m.org, channel: m.channel, url: m.url }));
    const out = { ...shapeFactcheck(row, null, also), body: row.body || null, claimDate: row.claim_date, sourceTier: row.tier };
    const seed = row.claim_en || row.claim || row.title;
    const rel = seed ? await matchFactchecks(cat, seed, { limit: 6 }) : { matches: [] };
    out.related = rel.matches.filter((m) => m.id !== row.id).slice(0, 4);
    return out;
  });

  // ---- live feed --------------------------------------------------------------------------------------------------

  const shapePost = (p, full = false) => ({
    id: p.id, ref: 'feed:' + p.id, platform: p.platform, author: p.author, lang: p.lang, postedAt: p.posted_at, url: p.url, engagement: p.engagement,
    text: full ? p.text : p.text.length > 420 ? p.text.slice(0, 420).trimEnd() + '…' : p.text, truncated: !full && p.text.length > 420,
    ...(full ? { textEn: p.text_en || null } : { hasEn: !!p.text_en }),
  });

  app.get('/api/feed/summary', async (req) => {
    const hours = intParam(req.query?.hours, 72, 1, cfg.sync.feedDays * 24);
    const since = new Date(Date.now() - hours * 3600000).toISOString();
    const only = listParam(req.query?.platform, 20);   // the language list follows the platform picked; the platform counts always cover all of them
    const ck = 'sum|' + Math.floor(Date.now() / 60000) + '|' + hours + '|' + only.join(',');
    const hit = countCache.get(ck);
    if (hit) return hit;
    const platforms = db.prepare('SELECT platform, count(*) AS n, max(posted_at) AS newest FROM feed WHERE posted_at >= ? GROUP BY platform ORDER BY n DESC').all(since);
    const inPlat = only.length ? ` AND platform IN (${only.map(() => '?').join(',')})` : '';
    const languages = db.prepare(`SELECT lang AS code, count(*) AS n FROM feed WHERE posted_at >= ? AND lang IS NOT NULL AND lang <> ''${inPlat} GROUP BY lang ORDER BY n DESC LIMIT 25`).all(since, ...only);
    const unknown = db.prepare(`SELECT count(*) AS n FROM feed WHERE posted_at >= ? AND (lang IS NULL OR lang = '')${inPlat}`).get(since, ...only).n;
    return countCache.set(ck, { hours, platforms, languages, unknown });
  });

  app.get('/api/feed', async (req, reply) => {
    const q = req.query || {};
    const hours = intParam(q.hours, 72, 1, cfg.sync.feedDays * 24);
    const size = intParam(q.size, 20, 1, 50), page = intParam(q.page, 1, 1, 400);
    const platforms = listParam(q.platform, 20);
    const from = dateParam(q.from), to = dateParam(q.to);
    const cacheStart = Date.now() - cfg.sync.feedDays * 86400000;
    if (from && Date.parse(from) < cacheStart) {          // older than the local cache: read that date range from the source
      const end = new Date(Date.parse(to || from) + 86400000).toISOString();
      if (Date.parse(end) <= Date.parse(from)) return reply.code(400).send({ error: 'The end date is before the start date.' });
      if (Date.parse(end) - Date.parse(from) > cfg.sync.liveMaxRangeDays * 86400000) return reply.code(400).send({ error: `Pick a range of at most ${cfg.sync.liveMaxRangeDays} days for older posts.` });
      const r = await liveFeed({ from: new Date(from).toISOString(), to: end, platforms, q: strParam(q.q, 120), page: Math.min(page, 10), size });
      const rb = reviewedBadges(req, r.items.map((p) => 'feed:' + p.id));
      return { mode: 'range', total: null, page, size, hasMore: r.hasMore, partial: r.failedTables > 0, items: r.items.map((p) => withBadge(shapePost(p), 'feed:' + p.id, rb)) };
    }
    const where = ['posted_at >= ?'], params = [from ? new Date(from).toISOString() : new Date(Date.now() - hours * 3600000).toISOString()];
    if (to) { where.push('posted_at < ?'); params.push(new Date(Date.parse(to) + 86400000).toISOString()); }
    if (platforms.length) { where.push(`platform IN (${platforms.map(() => '?').join(',')})`); params.push(...platforms); }
    const lang = strParam(q.lang, 12);
    if (lang === 'none') where.push("(lang IS NULL OR lang = '')");   // posts the source gave no language for
    else if (lang) { where.push('lang = ?'); params.push(lang); }
    const text = strParam(q.q, 120).toLowerCase();
    if (text) { where.push('instr(lower(text), ?) > 0'); params.push(text); }
    const w = where.join(' AND ');
    const order = q.sort === 'popular' ? 'COALESCE(engagement, -1) DESC, posted_at DESC' : 'posted_at DESC';
    const total = db.prepare(`SELECT count(*) AS n FROM feed WHERE ${w}`).get(...params).n;
    const rows = db.prepare(`SELECT * FROM feed WHERE ${w} ORDER BY ${order} LIMIT ? OFFSET ?`).all(...params, size, (page - 1) * size);
    const hints = suggester?.enabled ? await suggester.hints(rows.map((r) => ({ ref: 'feed:' + r.id, text: r.text }))) : {};
    const rb = reviewedBadges(req, rows.map((r) => 'feed:' + r.id));
    return { mode: 'recent', total, page, size, hasMore: page * size < total, items: rows.map((r) => withBadge(hints['feed:' + r.id] ? { ...shapePost(r), hint: hints['feed:' + r.id] } : shapePost(r), 'feed:' + r.id, rb)) };
  });

  /** The English translation stored with a post (kept locally once found). Posts synced before translations were read are asked of the source. */
  const translationFor = async (id) => {
    const row = db.prepare('SELECT text_en FROM feed WHERE id = ?').get(id);
    if (row?.text_en) return row.text_en;
    const live = await livePost(id);
    if (live?.text_en) { db.prepare('UPDATE feed SET text_en = ? WHERE id = ?').run(live.text_en, id); return live.text_en; }
    return null;
  };
  /** The same for a news article: the source keeps translations of its trusted articles in a separate table. */
  const newsTranslation = async (id) => {
    const m = /^trusted:(\d+)$/.exec(String(id));
    if (!m) return null;
    try {
      const r = await selectT('news', "SELECT translated_title AS t, left(translated_content, 2500) AS c FROM raw.trustedsource_translated WHERE source_id = $1 AND translation_status IS DISTINCT FROM 'failed' ORDER BY id DESC LIMIT 1", [m[1]], 8000);
      const x = r[0];
      const txt = x ? `${x.t || ''}\n\n${x.c || ''}`.trim() : '';
      return txt.length > 20 ? txt : null;
    } catch { return null; }
  };

  app.get('/api/feed/:id', async (req, reply) => {
    const id = String(req.params.id).slice(0, 200);
    let p = db.prepare('SELECT * FROM feed WHERE id = ?').get(id);
    if (p && !p.text_en) { const en = await translationFor(id); if (en) p = { ...p, text_en: en }; }
    p = p || await livePost(id);
    if (!p) return reply.code(404).send({ error: 'That post is no longer available.' });
    return shapePost(p, true);
  });

  // ---- live news (the trusted-news archive the app already holds) ------------------------------------------------------------------

  const shapeNews = (n, full = false) => ({
    id: n.id, outlet: n.domain, title: n.title, url: n.url, lang: n.lang, country: n.country,
    publishedAt: n.published_at || n.scraped_at, dateBasis: n.published_at ? 'published' : 'collected',
    excerpt: full || !n.excerpt ? n.excerpt : n.excerpt.length > 360 ? n.excerpt.slice(0, 360).trimEnd() + '…' : n.excerpt,
  });

  app.get('/api/news/outlets', async (req) => {
    const hours = intParam(req.query?.hours, 72, 1, 720);
    const ck = 'nout|' + Math.floor(Date.now() / 60000) + '|' + hours;
    const hit = countCache.get(ck);
    if (hit) return hit;
    const since = new Date(Date.now() - hours * 3600000).toISOString();
    return countCache.set(ck, { hours, outlets: db.prepare('SELECT domain AS outlet, count(*) AS n FROM news WHERE scraped_at >= ? GROUP BY domain ORDER BY n DESC LIMIT 800').all(since) });
  });

  app.get('/api/news', async (req) => {
    const q = req.query || {};
    const hours = intParam(q.hours, 72, 1, 720);
    const size = intParam(q.size, 20, 1, 50), page = intParam(q.page, 1, 1, 400);
    const where = ['scraped_at >= ?'], params = [new Date(Date.now() - hours * 3600000).toISOString()];
    const outlet = strParam(q.outlet, 120);
    if (outlet) { where.push('domain = ?'); params.push(outlet); }
    const text = strParam(q.q, 120).toLowerCase();
    if (text) { where.push("instr(lower(COALESCE(title, '') || ' ' || COALESCE(excerpt, '')), ?) > 0"); params.push(text); }
    const w = where.join(' AND ');
    const total = db.prepare(`SELECT count(*) AS n FROM news WHERE ${w}`).get(...params).n;
    const rows = db.prepare(`SELECT * FROM news WHERE ${w} ORDER BY scraped_at DESC LIMIT ? OFFSET ?`).all(...params, size, (page - 1) * size);
    const hints = suggester?.enabled ? await suggester.hints(rows.map((r) => ({ ref: 'news:' + r.id, text: newsReviewText(r) }))) : {};
    const rb = reviewedBadges(req, rows.map((r) => 'news:' + r.id));
    return { total, page, size, hasMore: page * size < total, items: rows.map((r) => withBadge(hints['news:' + r.id] ? { ...shapeNews(r), hint: hints['news:' + r.id] } : shapeNews(r), 'news:' + r.id, rb)) };
  });

  app.get('/api/news/:id', async (req, reply) => {
    const n = db.prepare('SELECT * FROM news WHERE id = ?').get(String(req.params.id).slice(0, 200));
    if (!n) return reply.code(404).send({ error: 'That article is no longer available.' });
    return shapeNews(n, true);
  });

  // ---- human review ------------------------------------------------------------------------------------------------

  app.get('/api/review/taxonomy', async () => taxonomy());

  // Model suggestions for an item (propaganda technique spans, claim spans). Items picked as blind get none, whatever is stored.
  // Looking them up also queues whatever is missing, so a reviewer who opens an item first gets its suggestions within seconds.
  const suggestionsFor = async (item) => {
    if (!suggester?.enabled) return { enabled: false };
    if (isBlind(item.ref)) return { enabled: true, blind: true };
    const s = await suggester.lookup(item.text);
    if (s.missing) suggester.request(item.text, true);
    return { enabled: true, blind: false, propaganda: s.propaganda, claims: s.claims, working: s.missing, status: suggester.status() };
  };

  app.post('/api/review/open', async (req) => {
    const out = await R(req).getItem(String(req.body?.ref || ''), reviewer(req), req.body?.text);
    out.suggestions = await suggestionsFor(out.item);
    if (out.item.lang && !['en', 'und'].includes(out.item.lang)) {   // read-only translation shown beside the original; the marks a reviewer makes always refer to the original text
      out.item.textEn = out.item.ref.startsWith('feed:') ? await translationFor(out.item.ref.slice(5)) : out.item.ref.startsWith('news:') ? await newsTranslation(out.item.ref.slice(5)) : null;
    }
    return out;
  });

  app.post('/api/review/suggestions', async (req) => {
    const out = await R(req).getItem(String(req.body?.ref || ''), reviewer(req), req.body?.text);
    return suggestionsFor(out.item);
  });

  app.post('/api/review', { config: { rateLimit: { max: 120, timeWindow: '1 minute' } } }, async (req) => R(req).save(reviewer(req), req.body || {}));

  app.get('/api/review/queue', async (req) => {
    const items = R(req).queue(reviewer(req), { platform: strParam(req.query?.platform, 20) || null, lang: strParam(req.query?.lang, 12) || null, limit: intParam(req.query?.limit, 8, 1, 20) });
    if (suggester?.enabled) {   // what the models found, shown in the list; items without a result yet are prepared in the background
      const rows = items.map((it) => ({ ref: it.ref, text: R(req).q.feed.get(it.ref.slice(5))?.text }));
      let hints = await suggester.hints(rows);
      // items not scanned yet were just queued: give them a few seconds (the first one loads the encoder) so the list is filled in
      for (let n = 0; n < 2 && rows.some((r) => !hints[r.ref] && !isBlind(r.ref) && r.text); n++) { await new Promise((r) => setTimeout(r, 2500)); hints = await suggester.hints(rows); }
      for (const it of items) if (hints[it.ref]) it.hint = hints[it.ref];
    }
    return { items };
  });

  app.get('/api/review/stats', async (req) => R(req).stats(reviewer(req)));

  const adminOk = (req) => !cfg.adminToken || req.headers['x-admin-token'] === cfg.adminToken || req.query?.token === cfg.adminToken;

  app.get('/api/review/export', async (req, reply) => {
    if (!adminOk(req)) return reply.code(401).send({ error: 'An access token is needed to download the labels.' });
    if (auth && req.user?.role !== 'admin') return reply.code(403).send({ error: 'Only administrators can download the labels.' });
    const names = !!req.user && req.query?.names === '1';
    if (req.query?.format === 'csv') {
      reply.header('Content-Type', 'text/csv; charset=utf-8').header('Content-Disposition', 'attachment; filename="evidence-desk-labels.csv"');
      return R(req).exportCsv({ names });
    }
    reply.header('Content-Type', 'application/x-ndjson; charset=utf-8').header('Content-Disposition', 'attachment; filename="evidence-desk-labels.jsonl"');
    let out = '';
    for (const r of R(req).exportRecords({ names })) out += JSON.stringify(r) + '\n';
    return out;
  });

  // ---- front end ----------------------------------------------------------------------------------------------------

  if (fs.existsSync(staticDir)) {
    // the entry page must never be cached (it names the current build); the hashed files under /assets/ can be
    app.addHook('onSend', async (req, reply, payload) => {
      if (!req.url.startsWith('/api/') && String(reply.getHeader('content-type') || '').startsWith('text/html')) reply.header('Cache-Control', 'no-cache');
      return payload;
    });
    await app.register(fastifyStatic, { root: staticDir, maxAge: '1h' });
    app.setNotFoundHandler((req, reply) => {
      if (req.method === 'GET' && !req.url.startsWith('/api/')) return reply.sendFile('index.html');
      return reply.code(404).send({ error: 'Not found.' });
    });
  }
  return app;
}
