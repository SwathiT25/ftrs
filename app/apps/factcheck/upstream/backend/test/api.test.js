import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { openEvidence, openLabels } from '../src/store.js';
import { Catalog } from '../src/catalog.js';
import { Reviews } from '../src/review.js';
import { buildApp } from '../src/app.js';
import { cpSlice } from '../src/text.js';

const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'edui-'));
const db = openEvidence(dir);
const labels = openLabels(dir);
const cat = new Catalog(db);
const reviews = new Reviews(labels, db);

const fc = (id, o) => ({ id, org: 'Org', site: 'org', channel: 'web', country: 'IN', tier: null, url: 'https://f.test/' + id, lang: 'en', title: '', claim: '', title_en: '', claim_en: '',
  rating: 'FAKE', rating_raw: 'False', rating_basis: 'fact_checker', summary: 's', body: 'b', published: '2026-11-01T00:00:00.000Z', claim_date: null, image: null, updated_at: null, dupkey: id, ...o });

cat.upsertFactchecks([
  fc('f1', { title: 'Video does not show mosque demolished in Delhi', claim: 'Video shows mosque demolished in Delhi', dupkey: 'mosque delhi' }),
  fc('f2', { title: 'Same mosque story on Telegram', claim: 'Video shows mosque demolished in Delhi', channel: 'telegram', rating_basis: 'auto', dupkey: 'mosque delhi' }),
  fc('f3', { title: 'Free laptops scheme is a hoax', claim: 'Government gives free laptops to all students', rating: 'MISLEADING', dupkey: 'laptops' }),
]);
cat.upsertNews([{ id: 'trusted:1', domain: 'news.example', url: 'https://news.example/a', title: 'Video shows mosque demolished in Delhi, officials say it is old', excerpt: 'The video shows a mosque being demolished in Delhi', published_at: new Date().toISOString(), scraped_at: new Date().toISOString(), date_basis: 'published', country: 'IN', lang: 'en' }]);
const now = new Date().toISOString();
cat.upsertFeed([{ id: 'telegram_posts:1', platform: 'telegram', source_table: 'telegram_posts', source_id: '1', author: 'chan', title: null, text: 'Breaking!!! Video shows mosque demolished in Delhi, share with everyone you know right now', url: 'https://t.me/x/1', lang: 'en', posted_at: now, engagement: 10, synced_at: now }]);

const app = await buildApp({ db, cat, reviews, syncer: null, staticDir: '/nonexistent' });
const H = { 'x-reviewer': encodeURIComponent('Asha K'), host: 'localhost' };
const post = (url, payload, headers = {}) => app.inject({ method: 'POST', url, payload, headers: { host: 'localhost', ...headers } });

test('check groups cross-posted fact-checks and finds news', async () => {
  const r = await post('/api/check', { text: 'Video shows mosque demolished in Delhi last week' });
  assert.equal(r.statusCode, 200);
  const b = r.json();
  assert.equal(b.factchecks.matches.length, 1, 'f1 and f2 are the same story, shown once');
  assert.equal(b.factchecks.matches[0].id, 'f1', 'the fact-checker-rated web copy represents the group');
  assert.equal(b.factchecks.matches[0].also.length, 1);
  assert.ok(b.news.found && b.news.articles[0].outlet === 'news.example');
  assert.match(b.reviewRef, /^pasted:[0-9a-f]{20}$/);
});

test('check rejects tiny input and cross-site posts', async () => {
  assert.equal((await post('/api/check', { text: 'hi' })).statusCode, 400);
  assert.equal((await post('/api/check', { text: 'long enough text here' }, { origin: 'https://evil.test' })).statusCode, 403);
});

test('library lists, filters and searches', async () => {
  const all = (await app.inject({ method: 'GET', url: '/api/factchecks' })).json();
  assert.equal(all.total, 2, 'canonical rows only (the Telegram copy is folded away)');
  const mis = (await app.inject({ method: 'GET', url: '/api/factchecks?rating=MISLEADING' })).json();
  assert.equal(mis.items.length, 1);
  const s = (await app.inject({ method: 'GET', url: '/api/factchecks?q=laptops' })).json();
  assert.equal(s.items[0].id, 'f3');
});

test('feed lists posts and summary counts platforms', async () => {
  const f = (await app.inject({ method: 'GET', url: '/api/feed?platform=telegram' })).json();
  assert.equal(f.total, 1);
  assert.equal(f.items[0].ref, 'feed:telegram_posts:1');
  const s = (await app.inject({ method: 'GET', url: '/api/feed/summary?hours=24' })).json();
  assert.equal(s.platforms[0].platform, 'telegram');
});

test('review needs a name, validates spans, keeps history and exports', async () => {
  const ref = 'feed:telegram_posts:1';
  assert.equal((await post('/api/review', { ref, verdict: 'FAKE' })).statusCode, 400, 'no reviewer name');
  const text = (await app.inject({ method: 'GET', url: '/api/feed/telegram_posts:1' })).json().text;
  const bad = await post('/api/review', { ref, verdict: 'FAKE', claimSpans: [{ start: 0, end: 9999 }] }, H);
  assert.equal(bad.statusCode, 400);
  const badTech = await post('/api/review', { ref, verdict: 'FAKE', propagandaSpans: [{ start: 0, end: 5, techniques: ['Nonsense'] }] }, H);
  assert.equal(badTech.statusCode, 400);
  const ok = await post('/api/review', { ref, verdict: 'FAKE', confidence: 'sure', claimSpans: [{ start: 9, end: 52, form: 'DIRECT_STATEMENT', check_worthy: 'yes' }],
    propagandaSpans: [{ start: 0, end: 9, techniques: ['Loaded_Language'] }] }, H);
  assert.equal(ok.statusCode, 200, ok.body);
  const saved = ok.json().mine;
  assert.equal(saved.claimSpans[0].text, cpSlice(text, 9, 52), 'span text is taken from the stored text, not the client');
  await post('/api/review', { ref, verdict: 'MISLEADING' }, H);
  const open = (await post('/api/review/open', { ref }, H)).json();
  assert.equal(open.mine.verdict, 'MISLEADING', 'latest version is current');
  assert.throws(() => labels.prepare('DELETE FROM review_events').run(), /append-only/);
  assert.throws(() => labels.prepare("UPDATE review_items SET text = 'x'").run(), /immutable/);
  const ex = (await app.inject({ method: 'GET', url: '/api/review/export' })).body.trim().split('\n').map(JSON.parse);
  assert.equal(ex.length, 1);
  assert.equal(ex[0].labels.length, 1, 'one record per reviewer, the latest version');
  assert.equal(ex[0].labels[0].verdict, 'MISLEADING');
  assert.notEqual(ex[0].labels[0].reviewer, 'Asha K', 'reviewer ids are pseudonymous in exports');
  const stats = (await app.inject({ method: 'GET', url: '/api/review/stats', headers: H })).json();
  assert.equal(stats.itemsLabelled, 1);
});

test('match judgments are saved, returned, counted and exported', async () => {
  const ref = (await post('/api/check', { text: 'Video shows mosque demolished in Delhi, share with everyone you know' })).json().reviewRef;
  const mj = [{ kind: 'factcheck', id: 'f1', label: 'same', relevance: 0.91, strength: 3, text: 'Video shows mosque demolished in Delhi' }, { kind: 'news', id: 'trusted:1', label: 'topic', relevance: 0.4, strength: 1 }];
  const saved = await post('/api/review', { ref, text: 'Video shows mosque demolished in Delhi, share with everyone you know', verdict: 'FAKE', matchJudgments: mj }, { 'x-reviewer': encodeURIComponent('Judge J'), host: 'localhost' });
  assert.equal(saved.statusCode, 200);
  assert.equal(saved.json().mine.matchJudgments.length, 2);
  assert.equal((await post('/api/review', { ref, text: 'Video shows mosque demolished in Delhi, share with everyone you know', verdict: 'FAKE', matchJudgments: [{ kind: 'news', id: '1', label: 'maybe' }] }, { 'x-reviewer': encodeURIComponent('Judge J'), host: 'localhost' })).statusCode, 400);
  const stats = (await app.inject({ method: 'GET', url: '/api/review/stats', headers: H })).json();
  assert.equal(stats.matchJudgments, 2);
  const ex = (await app.inject({ method: 'GET', url: '/api/review/export' })).body.trim().split('\n').map(JSON.parse).find((r) => r.id === ref);
  assert.equal(ex.labels[0].match_judgments[0].label, 'same');
});

test('pasted text can be reviewed only with its matching reference', async () => {
  const r = await post('/api/check', { text: 'Some pasted claim about a bridge collapse yesterday' });
  const ref = r.json().reviewRef;
  const good = await post('/api/review', { ref, text: 'Some pasted claim about a bridge collapse yesterday', verdict: 'INCONCLUSIVE' }, H);
  assert.equal(good.statusCode, 200, good.body);
  const mismatch = await post('/api/review', { ref: 'pasted:' + '0'.repeat(20), text: 'Different text entirely here', verdict: 'FAKE' }, H);
  assert.equal(mismatch.statusCode, 400);
});

test('queue skips what the reviewer already did', async () => {
  const q = (await app.inject({ method: 'GET', url: '/api/review/queue?limit=5', headers: { 'x-reviewer': encodeURIComponent('Ravi M') } })).json();
  assert.equal(q.items.length, 1);
  const mine = (await app.inject({ method: 'GET', url: '/api/review/queue', headers: H })).json();
  assert.equal(mine.items.length, 0);
});

test.after(() => { db.close(); labels.close(); fs.rmSync(dir, { recursive: true, force: true }); });

test('dates: before the news archive there is no coverage; the same check anchored today finds the article', async () => {
  const old = (await post('/api/check', { text: 'Video shows mosque demolished in Delhi last week', claimDate: '2020-01-05' })).json();
  assert.equal(old.news.noCoverage, true);
  assert.equal(old.news.articles.length, 0);
  assert.equal(old.anchored, true);
  const now = (await post('/api/check', { text: 'Video shows mosque demolished in Delhi last week' })).json();
  assert.equal(now.news.noCoverage, false);
  assert.equal(now.news.articles[0].timing, 'around');
  const future = (await post('/api/check', { text: 'Video shows mosque demolished in Delhi last week', claimDate: '2999-01-01' })).json();
  assert.equal(future.anchored, false, 'a date in the future is ignored');
});

test('dates: fact-checks say how far they are from the anchor', async () => {
  const r = (await post('/api/check', { text: 'Video shows mosque demolished in Delhi last week', claimDate: '2026-11-11' })).json();
  assert.equal(r.factchecks.matches[0].daysFromPost, -10, 'published 2026-11-01, ten days before the anchor');
});

test('feed: older ranges are limited to a month and need a valid order', async () => {
  const long = await app.inject({ method: 'GET', url: '/api/feed?from=2026-01-01&to=2026-06-01' });
  assert.equal(long.statusCode, 400);
  const backwards = await app.inject({ method: 'GET', url: '/api/feed?from=2026-03-10&to=2026-03-01' });
  assert.equal(backwards.statusCode, 400);
});
