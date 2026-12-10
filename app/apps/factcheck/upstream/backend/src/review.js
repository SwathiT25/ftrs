// Human review: people label a post or a pasted claim (verdict, checkable-claim spans, propaganda spans with technique).
// Labels are append-only (labels.sqlite), offsets are Unicode code points into the stored text (same convention as the
// annotation tool), and the export is shaped for training use.
import crypto from 'node:crypto';
import { cfg } from './config.js';
import { clean, cpLength, cpSlice, sha1, scriptLang, newsReviewText } from './text.js';

export const VERDICTS = [
  { code: 'LEGIT', label: 'True', hint: 'The claim is accurate.' },
  { code: 'MISLEADING', label: 'Misleading', hint: 'Partly true, missing context, or twisted.' },
  { code: 'FAKE', label: 'False', hint: 'The claim is not true.' },
  { code: 'INCONCLUSIVE', label: "Can't tell", hint: 'Not enough evidence to decide.' },
  { code: 'PROPAGANDA', label: 'Propaganda', hint: 'Mainly persuasion wording rather than a checkable claim.' },
];
export const CLAIM_FORMS = [
  { code: 'DIRECT_STATEMENT', label: 'States it as fact' },
  { code: 'REPORTED_OR_REQUOTED_STATEMENT', label: 'Quotes someone' },
  { code: 'ALLEGATION_OR_ACCUSATION', label: 'Accuses someone' },
  { code: 'PREDICTION_OR_FORECAST', label: 'Predicts' },
  { code: 'QUESTION_WITH_IMPLICIT_CLAIM', label: 'Question hiding a claim' },
  { code: 'DENIAL_OR_COUNTERCLAIM', label: 'Denies or counters' },
  { code: 'PARAPHRASED_STATEMENT', label: 'Paraphrase' },
  { code: 'OTHER', label: 'Other' },
  { code: 'UNCLEAR', label: 'Unclear' },
];
export const TECHNIQUES = [
  { code: 'Loaded_Language', label: 'Loaded language', hint: 'Emotionally charged words meant to sway.' },
  { code: 'Name_Calling,Labeling', label: 'Name-calling / labelling', hint: 'A negative or positive label stuck on a person or group.' },
  { code: 'Repetition', label: 'Repetition', hint: 'The same message repeated so it sticks.' },
  { code: 'Exaggeration,Minimisation', label: 'Exaggeration / minimising', hint: 'Making something bigger or smaller than it is.' },
  { code: 'Doubt', label: 'Doubt', hint: 'Casting doubt on a person, group or fact.' },
  { code: 'Appeal_to_fear-prejudice', label: 'Appeal to fear or prejudice', hint: 'Using fear or bias to push a view.' },
  { code: 'Flag-Waving', label: 'Flag-waving', hint: 'Playing on national or group pride.' },
  { code: 'Causal_Oversimplification', label: 'Oversimplified cause', hint: 'One cause blamed for a complex problem.' },
  { code: 'Slogans', label: 'Slogan', hint: 'A catchy phrase meant to rally.' },
  { code: 'Appeal_to_Authority', label: 'Appeal to authority', hint: 'True "because an authority said so".' },
  { code: 'Black-and-White_Fallacy', label: 'Only two options', hint: 'Presents two choices as the only ones.' },
  { code: 'Thought-terminating_Cliches', label: 'Thought-stopping phrase', hint: 'A phrase that shuts down discussion.' },
  { code: 'Whataboutism,Straw_Men,Red_Herring', label: 'Whataboutism / straw man', hint: 'Deflecting, or attacking a made-up version of the argument.' },
  { code: 'Bandwagon,Reductio_ad_hitlerum', label: 'Bandwagon / Hitler comparison', hint: '"Everyone agrees", or comparing to Hitler.' },
];
// Calibration of the matching: for each fact-check or news article the app showed, was it the same claim?
export const MATCH_LABELS = [
  { code: 'same', label: 'Same claim', hint: 'About the same event, image or statement.' },
  { code: 'topic', label: 'Same topic only', hint: 'Same people or subject, but a different claim.' },
  { code: 'unrelated', label: 'Unrelated', hint: 'Not about this text at all.' },
];
export const taxonomy = () => ({
  matchLabels: MATCH_LABELS,
  verdicts: VERDICTS, claimForms: CLAIM_FORMS, techniques: TECHNIQUES,
  checkWorthy: [{ code: 'yes', label: 'Worth checking' }, { code: 'no', label: 'Not worth checking' }, { code: 'unsure', label: 'Not sure' }],
  confidence: [{ code: 'sure', label: 'Sure' }, { code: 'unsure', label: 'Not sure' }],
});

const V = new Set(VERDICTS.map((v) => v.code));
const F = new Set(CLAIM_FORMS.map((v) => v.code));
const T = new Set(TECHNIQUES.map((v) => v.code));
const CW = new Set(['yes', 'no', 'unsure']);
const ML = new Set(MATCH_LABELS.map((m) => m.code));
const MAX_JUDGMENTS = 30;
const MAX_OUTCOMES = 60;

/** A fixed share of items is shown without model suggestions (picked by the item, not the person) to measure how much suggestions sway labels. */
export const isBlind = (ref) => parseInt(sha1(cfg.reviewerSalt + '|blind|' + ref).slice(0, 6), 16) / 0xffffff < cfg.blindShare;

/**
 * What the reviewer did with the suggestions they were shown. Kept next to the label so precision per technique and per claim form,
 * and the effect of showing suggestions at all, can be measured. A blind item never records shown suggestions.
 */
export function cleanSuggestionMeta(ref, body) {
  const blind = isBlind(ref);
  const shown = !blind && body?.suggestionsShown === true;
  const list = shown && Array.isArray(body?.suggestionOutcomes) ? body.suggestionOutcomes.slice(0, MAX_OUTCOMES) : [];
  const outcomes = list.map((o) => {
    const layer = String(o?.layer || '');
    const decision = String(o?.decision || '');
    if (!['propaganda', 'claims'].includes(layer) || !['accepted', 'rejected', 'ignored'].includes(decision)) throw new ReviewError(400, 'Unknown suggestion outcome.');
    const start = Number(o.start), end = Number(o.end), conf = o.confidence == null ? null : Number(o.confidence);
    return { layer, decision, start: Number.isInteger(start) ? start : null, end: Number.isInteger(end) ? end : null, label: clean(o.label, 80) || null,
      confidence: conf != null && Number.isFinite(conf) ? Math.round(conf * 10000) / 10000 : null };
  });
  return { blind, shown, versions: shown ? clean(body?.suggestionVersions, 200) || null : null, outcomes };
}
const MAX_SPANS = 60;
const NAME_RE = /^[\p{L}\p{N} ._-]{2,40}$/u;

export class ReviewError extends Error {
  constructor(status, message) { super(message); this.status = status; }
}

export const reviewerId = (name) => crypto.createHash('sha256').update(cfg.reviewerSalt + '|' + name.toLowerCase()).digest('hex').slice(0, 12);

export function parseReviewer(raw) {
  let decoded = String(raw || '');
  try { decoded = decodeURIComponent(decoded); } catch { /* keep as sent */ }
  const name = decoded.trim().replace(/\s+/g, ' ');
  if (!NAME_RE.test(name)) throw new ReviewError(400, 'Enter your name (2 to 40 letters or digits) before reviewing.');
  return { name, id: reviewerId(name) };
}

function cleanSpans(list, text, kind) {
  if (list == null) return [];
  if (!Array.isArray(list) || list.length > MAX_SPANS) throw new ReviewError(400, `Too many ${kind} spans.`);
  const len = cpLength(text);
  return list.map((s) => {
    const start = Number(s?.start), end = Number(s?.end);
    if (!Number.isInteger(start) || !Number.isInteger(end) || start < 0 || end > len || start >= end) throw new ReviewError(400, `A ${kind} span is outside the text.`);
    if (kind === 'claim') {
      const form = s.form == null || s.form === '' ? null : String(s.form);
      if (form && !F.has(form)) throw new ReviewError(400, 'Unknown claim form.');
      const cw = s.check_worthy == null ? 'yes' : String(s.check_worthy);
      if (!CW.has(cw)) throw new ReviewError(400, 'Unknown check-worthiness.');
      return { start, end, text: cpSlice(text, start, end), form, check_worthy: cw, normalised: clean(s.normalised, 300) || null };
    }
    const techniques = [...new Set(Array.isArray(s.techniques) ? s.techniques.map(String) : [])];
    if (!techniques.length || techniques.length > 4 || techniques.some((t) => !T.has(t))) throw new ReviewError(400, 'Pick one or more known propaganda techniques.');
    return { start, end, text: cpSlice(text, start, end), techniques };
  }).sort((a, b) => a.start - b.start || a.end - b.end);
}

/** Reviewer judgments of shown matches. The model's score at the time is kept with each one: that is what calibration needs. */
export function cleanJudgments(list) {
  if (list == null) return [];
  if (!Array.isArray(list) || list.length > MAX_JUDGMENTS) throw new ReviewError(400, 'Too many match judgments.');
  const seen = new Set();
  const out = [];
  for (const j of list) {
    const kind = String(j?.kind || '');
    if (kind !== 'factcheck' && kind !== 'news' && kind !== 'post') throw new ReviewError(400, 'Unknown kind of match.');
    const id = clean(j?.id, 120);
    if (!id) throw new ReviewError(400, 'A match is missing its id.');
    const label = String(j?.label || '');
    if (!ML.has(label)) throw new ReviewError(400, 'Unknown match judgment.');
    if (seen.has(kind + ':' + id)) continue;
    seen.add(kind + ':' + id);
    const rel = j.relevance == null ? null : Number(j.relevance);
    const str = j.strength == null ? null : Number(j.strength);
    out.push({
      kind, id, label,
      relevance: rel != null && Number.isFinite(rel) ? Math.max(0, Math.min(1, Math.round(rel * 10000) / 10000)) : null,
      strength: Number.isInteger(str) && str >= 0 && str <= 3 ? str : null,
      text: clean(j.text, 300) || null,
    });
  }
  return out;
}

export class Reviews {
  /** `resolvePost(id)` (async) finds a post that is not in the local feed, e.g. an older one read from the source on demand. */
  constructor(labelsDb, evidenceDb, resolvePost = async () => null) {
    this.db = labelsDb; this.ev = evidenceDb; this.resolvePost = resolvePost;
    this.q = {
      item: labelsDb.prepare('SELECT * FROM review_items WHERE ref = ?'),
      insItem: labelsDb.prepare('INSERT OR IGNORE INTO review_items(ref, kind, platform, author, url, lang, posted_at, text, created_at) VALUES(@ref,@kind,@platform,@author,@url,@lang,@posted_at,@text,@created_at)'),
      insEv: labelsDb.prepare(`INSERT INTO review_events(ref, reviewer_id, reviewer_name, created_at, skipped, skip_reason, verdict, confidence, nothing_to_check, note, claim_spans, prop_spans, match_judgments, suggestions_meta)
        VALUES(@ref,@reviewer_id,@reviewer_name,@created_at,@skipped,@skip_reason,@verdict,@confidence,@nothing_to_check,@note,@claim_spans,@prop_spans,@match_judgments,@suggestions_meta)`),
      mine: labelsDb.prepare('SELECT * FROM review_events WHERE ref = ? AND reviewer_id = ? ORDER BY id DESC LIMIT 1'),
      others: labelsDb.prepare('SELECT count(DISTINCT reviewer_id) AS n FROM review_events WHERE ref = ? AND reviewer_id <> ? AND skipped = 0'),
      feed: evidenceDb.prepare('SELECT * FROM feed WHERE id = ?'),
      news: evidenceDb.prepare('SELECT * FROM news WHERE id = ?'),
    };
  }

  async post(id) { return this.q.feed.get(id) || (await this.resolvePost(id)); }

  /** Item to review: a feed post (copied once, so the text never changes) or a pasted claim. */
  async ensureItem(ref, pastedText) {
    const have = this.q.item.get(ref);
    if (have) return have;
    const now = new Date().toISOString();
    if (ref.startsWith('feed:')) {
      const p = await this.post(ref.slice(5));
      if (!p) throw new ReviewError(404, 'That post is no longer available.');
      this.q.insItem.run({ ref, kind: 'feed', platform: p.platform, author: p.author, url: p.url, lang: p.lang, posted_at: p.posted_at, text: p.text, created_at: now });
    } else if (ref.startsWith('news:')) {
      const n = this.q.news.get(ref.slice(5));
      if (!n) throw new ReviewError(404, 'That article is no longer available.');
      this.q.insItem.run({ ref, kind: 'news', platform: n.domain, author: null, url: n.url, lang: n.lang, posted_at: n.published_at || n.scraped_at, text: newsReviewText(n), created_at: now });
    } else if (ref.startsWith('pasted:')) {
      const text = clean(pastedText, 5000);
      if (text.length < 8) throw new ReviewError(400, 'The text is too short to review.');
      if (ref !== 'pasted:' + sha1(text).slice(0, 20)) throw new ReviewError(400, 'The reference does not match the text.');
      this.q.insItem.run({ ref, kind: 'pasted', platform: null, author: null, url: null, lang: scriptLang(text), posted_at: null, text, created_at: now });
    } else throw new ReviewError(400, 'Unknown item.');
    return this.q.item.get(ref);
  }

  async getItem(ref, reviewer, pastedText = null) {
    const item = await this.ensureItemReadonly(ref, pastedText);
    const mine = this.q.mine.get(ref, reviewer.id);
    return { item: shapeItem(item), mine: mine && !mine.skipped ? shapeEvent(mine) : null, othersReviewed: this.q.others.get(ref, reviewer.id).n };
  }

  async ensureItemReadonly(ref, pastedText) {
    const have = this.q.item.get(ref);
    if (have) return have;
    if (ref.startsWith('feed:')) {
      const p = await this.post(ref.slice(5));
      if (!p) throw new ReviewError(404, 'That post is no longer available.');
      return { ref, kind: 'feed', platform: p.platform, author: p.author, url: p.url, lang: p.lang, posted_at: p.posted_at, text: p.text };
    }
    if (ref.startsWith('news:')) {
      const n = this.q.news.get(ref.slice(5));
      if (!n) throw new ReviewError(404, 'That article is no longer available.');
      return { ref, kind: 'news', platform: n.domain, author: null, url: n.url, lang: n.lang, posted_at: n.published_at || n.scraped_at, text: newsReviewText(n) };
    }
    if (ref.startsWith('pasted:')) {
      const text = clean(pastedText, 5000);
      if (text.length < 8) throw new ReviewError(404, 'Nothing to review yet.');
      return { ref, kind: 'pasted', platform: null, author: null, url: null, lang: scriptLang(text), posted_at: null, text };
    }
    throw new ReviewError(400, 'Unknown item.');
  }

  async save(reviewer, body) {
    const ref = String(body?.ref || '');
    const item = await this.ensureItem(ref, body?.text);
    const skipped = body.skip === true;
    let ev;
    if (skipped) {
      ev = { skipped: 1, skip_reason: clean(body.skipReason, 60) || 'skipped', verdict: null, confidence: null, nothing_to_check: 0, note: null, claim_spans: '[]', prop_spans: '[]', match_judgments: '[]', suggestions_meta: '{}' };
    } else {
      const verdict = String(body.verdict || '');
      if (!V.has(verdict)) throw new ReviewError(400, 'Choose a verdict first.');
      const confidence = body.confidence == null ? 'sure' : String(body.confidence);
      if (!['sure', 'unsure'].includes(confidence)) throw new ReviewError(400, 'Unknown confidence.');
      const nothing = body.nothingToCheck === true;
      const claims = nothing ? [] : cleanSpans(body.claimSpans, item.text, 'claim');
      const props = cleanSpans(body.propagandaSpans, item.text, 'propaganda');
      ev = { skipped: 0, skip_reason: null, verdict, confidence, nothing_to_check: nothing ? 1 : 0, note: clean(body.note, 500) || null,
        claim_spans: JSON.stringify(claims), prop_spans: JSON.stringify(props), match_judgments: JSON.stringify(cleanJudgments(body.matchJudgments)), suggestions_meta: JSON.stringify(cleanSuggestionMeta(ref, body)) };
    }
    this.q.insEv.run({ ref, reviewer_id: reviewer.id, reviewer_name: reviewer.name, created_at: new Date().toISOString(), ...ev });
    return { ok: true, ...(await this.getItem(ref, reviewer)) };
  }

  /** Next posts to review for this person: not reviewed or skipped by them, fewest reviews first, then random. */
  queue(reviewer, { platform, lang, limit = 8 } = {}) {
    const where = ["length(text) BETWEEN 40 AND 1500", "posted_at >= ?"];
    const params = [new Date(Date.now() - 4 * 86400000).toISOString()];
    if (platform) { where.push('platform = ?'); params.push(platform); }
    if (lang) { where.push('lang = ?'); params.push(lang); }
    const cand = this.ev.prepare(`SELECT id, platform, author, text, lang, posted_at FROM feed WHERE ${where.join(' AND ')} ORDER BY random() LIMIT 300`).all(...params);
    const seen = new Set(this.db.prepare('SELECT DISTINCT ref FROM review_events WHERE reviewer_id = ?').all(reviewer.id).map((r) => r.ref));
    const count = this.db.prepare('SELECT count(DISTINCT reviewer_id) AS n FROM review_events WHERE ref = ? AND skipped = 0');
    const rows = cand.filter((c) => !seen.has('feed:' + c.id)).map((c) => ({ ...c, reviews: count.get('feed:' + c.id).n }));
    rows.sort((a, b) => (Math.min(a.reviews, 2) - Math.min(b.reviews, 2)));
    return rows.slice(0, limit).map((c) => ({ ref: 'feed:' + c.id, platform: c.platform, author: c.author, lang: c.lang, postedAt: c.posted_at, reviews: c.reviews, snippet: c.text.slice(0, 220) }));
  }

  stats(reviewer) {
    const latest = 'id IN (SELECT max(id) FROM review_events GROUP BY ref, reviewer_id) AND skipped = 0';
    const byVerdict = Object.fromEntries(this.db.prepare(`SELECT verdict, count(*) AS n FROM review_events WHERE ${latest} GROUP BY verdict`).all().map((r) => [r.verdict, r.n]));
    const one = (sql, ...a) => this.db.prepare(sql).get(...a).n;
    let claimSpans = 0, propSpans = 0, matchJudgments = 0, shown = 0, accepted = 0, rejected = 0;
    for (const r of this.db.prepare(`SELECT claim_spans, prop_spans, match_judgments, suggestions_meta FROM review_events WHERE ${latest}`).iterate()) {
      claimSpans += JSON.parse(r.claim_spans).length; propSpans += JSON.parse(r.prop_spans).length; matchJudgments += JSON.parse(r.match_judgments || '[]').length;
      const sm = JSON.parse(r.suggestions_meta || '{}');
      if (sm.shown) shown++;
      for (const o of sm.outcomes || []) { if (o.decision === 'accepted') accepted++; else if (o.decision === 'rejected') rejected++; }
    }
    return {
      itemsLabelled: one(`SELECT count(DISTINCT ref) AS n FROM review_events WHERE ${latest}`),
      labels: one(`SELECT count(*) AS n FROM review_events WHERE ${latest}`),
      doubleLabelled: one(`SELECT count(*) AS n FROM (SELECT ref FROM review_events WHERE ${latest} GROUP BY ref HAVING count(*) >= 2)`),
      reviewers: one(`SELECT count(DISTINCT reviewer_id) AS n FROM review_events WHERE ${latest}`),
      byVerdict, claimSpans, propagandaSpans: propSpans, matchJudgments, suggestions: { itemsWithSuggestions: shown, accepted, rejected },
      mine: { labels: one(`SELECT count(*) AS n FROM review_events WHERE ${latest} AND reviewer_id = ?`, reviewer.id),
        skipped: one('SELECT count(DISTINCT ref) AS n FROM review_events WHERE skipped = 1 AND reviewer_id = ?', reviewer.id) },
    };
  }

  /** For a page of items: how many different people have reviewed each (and whether `meId` is one of them). Items nobody reviewed are left out. */
  reviewedBy(refs, meId = '') {
    if (!refs.length) return {};
    const rows = this.db.prepare(`SELECT ref, count(DISTINCT reviewer_id) AS n, max(reviewer_id = ?) AS me FROM review_events
      WHERE skipped = 0 AND ref IN (${refs.map(() => '?').join(',')}) GROUP BY ref`).all(meId, ...refs);
    return Object.fromEntries(rows.map((r) => [r.ref, { n: r.n, me: !!r.me }]));
  }

  // ---- signed-in reviewers (only used when logins are on) -------------------------------------------------------------

  /** Remember who a signed-in person is. `login` counts a sign-in. */
  touch(user, { login = false } = {}) {
    const id = reviewerId(user.username);
    const now = new Date().toISOString();
    this.db.prepare(`INSERT INTO reviewers(reviewer_id, username, full_name, role, first_seen, last_seen, logins) VALUES(?,?,?,?,?,?,?)
      ON CONFLICT(reviewer_id) DO UPDATE SET full_name = excluded.full_name, role = excluded.role, last_seen = excluded.last_seen, logins = logins + ?`)
      .run(id, user.username, user.fullName || '', user.role, now, now, login ? 1 : 0, login ? 1 : 0);
    return id;
  }

  /** Mark this minute as active for a person. One row per person per minute, so the count is their active time in minutes. */
  beat(user, page = '') {
    const id = reviewerId(user.username);
    this.db.prepare('INSERT OR IGNORE INTO reviewer_activity(reviewer_id, minute, page) VALUES(?,?,?)').run(id, new Date().toISOString().slice(0, 16), String(page).slice(0, 40));
  }

  /** Everyone who has signed in or labelled anything, with what they did and for how long. */
  team() {
    const latest = 'id IN (SELECT max(id) FROM review_events GROUP BY ref, reviewer_id)';
    const since7 = new Date(Date.now() - 7 * 86400000).toISOString();
    const people = new Map();
    const get = (id, name) => {
      if (!people.has(id)) people.set(id, { id, username: name || id, fullName: '', role: null, signedIn: false, labels: 0, skipped: 0, claimMarks: 0, propagandaMarks: 0, matchJudgments: 0,
        suggestionsAccepted: 0, suggestionsRejected: 0, byVerdict: {}, firstLabelAt: null, lastLabelAt: null, labels7d: 0, firstSeen: null, lastSeen: null, logins: 0, activeMinutes: 0, activeMinutes7d: 0 });
      return people.get(id);
    };
    for (const r of this.db.prepare('SELECT * FROM reviewers').all()) {
      const p = get(r.reviewer_id, r.username);
      Object.assign(p, { username: r.username, fullName: r.full_name, role: r.role, signedIn: true, firstSeen: r.first_seen, lastSeen: r.last_seen, logins: r.logins });
    }
    for (const e of this.db.prepare(`SELECT reviewer_id, reviewer_name, skipped, verdict, claim_spans, prop_spans, match_judgments, suggestions_meta, created_at FROM review_events WHERE ${latest}`).iterate()) {
      const p = get(e.reviewer_id, e.reviewer_name);
      if (e.skipped) { p.skipped++; continue; }
      p.labels++;
      p.byVerdict[e.verdict] = (p.byVerdict[e.verdict] || 0) + 1;
      p.claimMarks += JSON.parse(e.claim_spans).length;
      p.propagandaMarks += JSON.parse(e.prop_spans).length;
      p.matchJudgments += JSON.parse(e.match_judgments || '[]').length;
      for (const o of JSON.parse(e.suggestions_meta || '{}').outcomes || []) { if (o.decision === 'accepted') p.suggestionsAccepted++; else if (o.decision === 'rejected') p.suggestionsRejected++; }
      if (!p.firstLabelAt || e.created_at < p.firstLabelAt) p.firstLabelAt = e.created_at;
      if (!p.lastLabelAt || e.created_at > p.lastLabelAt) p.lastLabelAt = e.created_at;
      if (e.created_at >= since7) p.labels7d++;
    }
    const m7 = since7.slice(0, 16);
    for (const a of this.db.prepare('SELECT reviewer_id, count(*) AS n, sum(minute >= ?) AS n7 FROM reviewer_activity GROUP BY reviewer_id').all(m7)) {
      const p = people.get(a.reviewer_id);
      if (p) { p.activeMinutes = a.n; p.activeMinutes7d = a.n7 || 0; }
    }
    const list = [...people.values()].map((p) => ({ ...p, labelsPerActiveHour: p.activeMinutes >= 10 ? Math.round((p.labels / (p.activeMinutes / 60)) * 10) / 10 : null }));
    list.sort((a, b) => b.labels - a.labels || String(b.lastSeen || b.lastLabelAt || '').localeCompare(String(a.lastSeen || a.lastLabelAt || '')));
    return { reviewers: list, totals: { reviewers: list.length, labels: list.reduce((n, p) => n + p.labels, 0), activeMinutes: list.reduce((n, p) => n + p.activeMinutes, 0) } };
  }

  /** The most recent labels (newest first), optionally for one reviewer, with a short look at the text they labelled. */
  recentLabels({ reviewerId: rid = null, verdict = null, limit = 30, before = null } = {}) {
    const where = ['e.skipped = 0', 'e.id IN (SELECT max(id) FROM review_events GROUP BY ref, reviewer_id)'];
    const args = [];
    if (rid) { where.push('e.reviewer_id = ?'); args.push(rid); }
    if (verdict) { where.push('e.verdict = ?'); args.push(verdict); }
    if (before) { where.push('e.id < ?'); args.push(before); }
    const rows = this.db.prepare(`SELECT e.id, e.ref, e.reviewer_id, e.reviewer_name, e.created_at, e.verdict, e.confidence, e.nothing_to_check, e.note, e.claim_spans, e.prop_spans, e.match_judgments,
        i.kind, i.platform, i.lang, i.url, substr(i.text, 1, 280) AS snippet FROM review_events e JOIN review_items i ON i.ref = e.ref
        WHERE ${where.join(' AND ')} ORDER BY e.id DESC LIMIT ?`).all(...args, Math.min(100, Math.max(1, limit)));
    return rows.map((r) => ({ id: r.id, ref: r.ref, at: r.created_at, reviewer: { id: r.reviewer_id, name: r.reviewer_name }, verdict: r.verdict, confidence: r.confidence, nothingToCheck: !!r.nothing_to_check,
      note: r.note, claimMarks: JSON.parse(r.claim_spans).length, propagandaMarks: JSON.parse(r.prop_spans).length, matchJudgments: JSON.parse(r.match_judgments || '[]').length,
      kind: r.kind, platform: r.platform, lang: r.lang, url: r.url, snippet: r.snippet }));
  }

  /** One record per labelled item, with every reviewer's latest label (pseudonymous ids; `names` adds the reviewer's own name, for admins). */
  *exportRecords({ names = false } = {}) {
    const items = this.db.prepare(`SELECT DISTINCT i.* FROM review_items i JOIN review_events e ON e.ref = i.ref
      WHERE e.skipped = 0 ORDER BY i.created_at`).all();
    const latest = this.db.prepare(`SELECT * FROM review_events WHERE ref = ? AND skipped = 0 AND id IN (SELECT max(id) FROM review_events WHERE ref = ? GROUP BY reviewer_id) ORDER BY id`);
    for (const it of items) {
      const labels = latest.all(it.ref, it.ref).map((e) => ({
        reviewer: e.reviewer_id, ...(names ? { reviewer_name: e.reviewer_name } : {}), at: e.created_at, verdict: e.verdict, confidence: e.confidence, nothing_to_check: !!e.nothing_to_check,
        claim_spans: JSON.parse(e.claim_spans), propaganda_spans: JSON.parse(e.prop_spans), match_judgments: JSON.parse(e.match_judgments || '[]'), suggestions: JSON.parse(e.suggestions_meta || '{}'), note: e.note,
      }));
      if (!labels.length) continue;
      const verdicts = new Set(labels.map((l) => l.verdict));
      yield {
        id: it.ref, source: it.kind === 'pasted' ? 'pasted' : it.platform, url: it.url, lang: it.lang, posted_at: it.posted_at, text: it.text,
        offsets: 'unicode_code_points', labels,
        consensus: { n_reviewers: labels.length, agreed: verdicts.size === 1, verdict: verdicts.size === 1 ? labels[0].verdict : null },
      };
    }
  }

  exportCsv({ names = false } = {}) {
    const esc = (v) => { const s = v == null ? '' : String(v); return /[",\n]/.test(s) ? '"' + s.replace(/"/g, '""') + '"' : s; };
    const lines = ['id,source,lang,reviewer,' + (names ? 'reviewer_name,' : '') + 'verdict,confidence,claim_spans,propaganda_spans,url'];
    for (const r of this.exportRecords({ names })) {
      for (const l of r.labels) lines.push([r.id, r.source, r.lang, l.reviewer, ...(names ? [l.reviewer_name] : []), l.verdict, l.confidence, l.claim_spans.length, l.propaganda_spans.length, r.url].map(esc).join(','));
    }
    return lines.join('\n') + '\n';
  }
}

function shapeItem(i) {
  return { ref: i.ref, kind: i.kind, platform: i.platform, author: i.author, url: i.url, lang: i.lang, postedAt: i.posted_at, text: i.text };
}

function shapeEvent(e) {
  return { verdict: e.verdict, confidence: e.confidence, nothingToCheck: !!e.nothing_to_check, note: e.note,
    claimSpans: JSON.parse(e.claim_spans), propagandaSpans: JSON.parse(e.prop_spans), matchJudgments: JSON.parse(e.match_judgments || '[]'), suggestions: JSON.parse(e.suggestions_meta || '{}'), at: e.created_at };
}
