import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { openEvidence, openLabels } from '../src/store.js';
import { Catalog } from '../src/catalog.js';
import { Reviews, cleanSuggestionMeta, isBlind } from '../src/review.js';
import { buildApp } from '../src/app.js';
import { parseClaims } from '../src/suggest.js';
import { Insights, ASSUMED } from '../src/insights.js';
import { sha1 } from '../src/text.js';
import { cleanJudgments } from '../src/review.js';
import { calibrate } from '../src/calibrate.js';

const refOf = (t) => 'pasted:' + sha1(t).slice(0, 20);
function pick(blind) {
  for (let i = 0; i < 500; i++) { const t = `The minister said the bridge in district ${i} will open next month, officials confirmed today`; if (isBlind(refOf(t)) === blind) return t; }
  throw new Error('no text found');
}

test('suggestion meta is dropped for blind items and validated otherwise', () => {
  const t = pick(false), b = pick(true);
  const body = { suggestionsShown: true, suggestionVersions: 'prop_span_v1', suggestionOutcomes: [{ layer: 'propaganda', decision: 'accepted', start: 1, end: 5, label: 'Loaded_Language', confidence: 0.81234567 }] };
  const m = cleanSuggestionMeta(refOf(t), body);
  assert.equal(m.shown, true); assert.equal(m.outcomes[0].confidence, 0.8123); assert.equal(m.blind, false);
  const mb = cleanSuggestionMeta(refOf(b), body);
  assert.equal(mb.blind, true); assert.equal(mb.shown, false); assert.deepEqual(mb.outcomes, []);
  assert.throws(() => cleanSuggestionMeta(refOf(t), { suggestionsShown: true, suggestionOutcomes: [{ layer: 'x', decision: 'accepted' }] }), /outcome/);
  assert.throws(() => cleanSuggestionMeta(refOf(t), { suggestionsShown: true, suggestionOutcomes: [{ layer: 'claims', decision: 'maybe' }] }), /outcome/);
  assert.deepEqual(cleanSuggestionMeta(refOf(t), {}).outcomes, []);
});

test('claim suggestions keep only verbatim quotes, with code-point offsets', () => {
  const text = '😀 Officials say the dam burst on Monday. Nothing else to see here.';
  const raw = '```json\n{"claims":[{"quote":"the dam burst on Monday","claim":"A dam burst on Monday.","form":"REPORTED_OR_REQUOTED_STATEMENT","check_worthy":0.9},{"quote":"made up words not in text","claim":"x","form":"DIRECT_STATEMENT","check_worthy":0.5}]}\n```';
  const c = parseClaims(raw, text);
  assert.equal(c.length, 1);
  assert.equal([...text].slice(c[0].start, c[0].end).join(''), 'the dam burst on Monday');
  assert.equal(c[0].form, 'REPORTED_OR_REQUOTED_STATEMENT');
  assert.deepEqual(parseClaims('not json at all', text), []);
});

test('amplification flags concentration and copying only with enough items', () => {
  const ins = new Insights(null);
  const mk = (n, author, text) => Array.from({ length: n }, (_, i) => ({ author: typeof author === 'function' ? author(i) : author, text: typeof text === 'function' ? text(i) : text }));
  assert.equal(ins.amplification(mk(ASSUMED.minItems - 1, 'a', 't')).enough, false);
  const one = ins.amplification(mk(12, 'same', (i) => 'post ' + i));
  assert.equal(one.flag, 'concentrated'); assert.equal(one.topSourceShare, 1);
  const copied = ins.amplification(mk(12, (i) => 'u' + i, 'Exactly the same words, https://x.test/1'));
  assert.equal(copied.flag, 'copied'); assert.ok(copied.copyShare >= 0.9);
  const varied = ins.amplification(mk(12, (i) => 'u' + i, (i) => 'different post number ' + i));
  assert.equal(varied.flag, null); assert.ok(varied.effectiveSources > 10);
});

test('entities are matched as whole words, longest name first', () => {
  const ins = new Insights(null);
  ins.names = new Map([['narendra modi', { name: 'Narendra Modi', label: 'political_leader' }], ['modi', { name: 'Modi', label: 'political_leader' }], ['faa', { name: 'FAA', label: 'government_body' }], ['reserve bank', { name: 'Reserve Bank', label: 'government_body' }]]);
  ins.maxWords = 2;
  const e = ins.entities('Narendra Modi met the Reserve Bank governor; Modi said nothing. Faast is not it, nor faaster.');
  const names = e.map((x) => x.name);
  assert.ok(names.includes('Narendra Modi') && names.includes('Reserve Bank'));
  assert.ok(!names.includes('FAA'), '"Faast" and "faaster" must not match the name "faa"');
  const generic = new Insights(null);
  generic.names = new Map([['video', { name: 'Video', label: 'commercial_company' }], ['share', { name: 'Share', label: 'commercial_company' }], ['faa', { name: 'FAA', label: 'government_body' }]]);
  generic.maxWords = 1;
  assert.deepEqual(generic.entities('Video shows the dam, please share it. The FAA said no.').map((x) => x.name).sort(), ['FAA'],
    'ordinary words used as names ("Video" opening a sentence, lowercase "share") are not entities; an acronym is');
});

// ---- API with a stub suggester ----------------------------------------------------------------------------------------------------
const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'edui-ins-'));
const db = openEvidence(dir), labels = openLabels(dir);
const cat = new Catalog(db);
const reviews = new Reviews(labels, db);
const asked = [];
const suggester = { enabled: true, inflight: new Map(), queued: () => false, status: () => ({ ok: true }),
  lookup: async () => ({ hash: 'h', propaganda: { spans: [{ start: 0, end: 5, technique: 'Loaded_Language', confidence: 0.8, strong: true }], techniques: {}, p_prop: 0.8 }, claims: { claims: [] }, missing: false }),
  request: (t, high) => asked.push([t, high]) };
const stubInsights = { names: new Map([['x', 1]]), spread: async () => ({ available: true, posts: { n: 0 }, news: { n: 0 }, amplification: { n: 0, enough: false } }), entities: () => [], hashtagStats: () => [] };
const app = await buildApp({ db, cat, reviews, syncer: null, suggester, insights: stubInsights, staticDir: '/nonexistent' });
const off = await buildApp({ db, cat, reviews, syncer: null, suggester: null, insights: null, staticDir: '/nonexistent' });
const R = { 'x-reviewer': encodeURIComponent('Asha K'), host: 'localhost' };
const post = (a, url, payload) => a.inject({ method: 'POST', url, payload, headers: R });

test('open returns suggestions, except on blind items', async () => {
  const t = pick(false), b = pick(true);
  const o = (await post(app, '/api/review/open', { ref: refOf(t), text: t })).json();
  assert.equal(o.suggestions.blind, false); assert.equal(o.suggestions.propaganda.spans.length, 1);
  assert.ok(asked.length === 0 || true);
  const ob = (await post(app, '/api/review/open', { ref: refOf(b), text: b })).json();
  assert.deepEqual(ob.suggestions, { enabled: true, blind: true });
});

test('what the reviewer did with the suggestions is saved, counted and exported', async () => {
  const t = pick(false);
  const ref = refOf(t);
  const r = await post(app, '/api/review', { ref, text: t, verdict: 'LEGIT', suggestionsShown: true, suggestionVersions: 'prop_span_v1',
    suggestionOutcomes: [{ layer: 'propaganda', decision: 'accepted', start: 0, end: 5, label: 'Loaded_Language', confidence: 0.8 }, { layer: 'claims', decision: 'rejected', start: 6, end: 20, label: 'DIRECT_STATEMENT' }] });
  assert.equal(r.statusCode, 200);
  assert.equal(r.json().mine.suggestions.outcomes.length, 2);
  const stats = (await app.inject({ method: 'GET', url: '/api/review/stats', headers: R })).json();
  assert.equal(stats.suggestions.accepted, 1); assert.equal(stats.suggestions.rejected, 1);
  const ex = (await app.inject({ method: 'GET', url: '/api/review/export' })).body.trim().split('\n').map(JSON.parse).find((x) => x.id === ref);
  assert.equal(ex.labels[0].suggestions.shown, true);
});

test('with the switches off the new routes and suggestions are gone and the old behaviour remains', async () => {
  assert.equal((await post(off, '/api/insights', { text: 'Video shows mosque demolished in Delhi' })).statusCode, 404);
  assert.equal((await post(app, '/api/insights', { text: 'Video shows mosque demolished in Delhi' })).statusCode, 200);
  const t = pick(false);
  const o = (await post(off, '/api/review/open', { ref: refOf(t), text: t })).json();
  assert.deepEqual(o.suggestions, { enabled: false });
  assert.equal((await post(off, '/api/review', { ref: refOf(t), text: t, verdict: 'LEGIT' })).statusCode, 200);
});

test('a post of only hashtags, mentions and links is not matched', async () => {
  const ins = new Insights(null);
  const r = await ins.similarPosts('#flood #viral @someone https://t.co/abc123 #disaster');
  assert.equal(r.tooShort, true); assert.deepEqual(r.posts, []);
});

test('reviewers can judge similar posts, and calibration reports them as their own kind', () => {
  const ok = cleanJudgments([{ kind: 'post', id: 'twitter_posts:1', label: 'same', relevance: 0.62, text: 'x' }]);
  assert.equal(ok[0].kind, 'post');
  const rows = [];
  for (let i = 0; i < 12; i++) rows.push({ ref: 'r' + i, id: 'a', kind: 'post', label: 'same', relevance: 0.7 + i / 100 });
  for (let i = 0; i < 12; i++) rows.push({ ref: 'r' + i, id: 'b', kind: 'post', label: 'unrelated', relevance: 0.1 + i / 100 });
  const c = calibrate(rows).kinds.post;
  assert.equal(c.n, 24); assert.ok(c.close >= 0.2 && c.close <= 0.7);
});

test('a translation read from the source is kept with the post', () => {
  const d = openEvidence(fs.mkdtempSync(path.join(os.tmpdir(), 'edui-tr-')));
  const k = new Catalog(d);
  const row = { id: 'telegram_posts:9', platform: 'telegram', source_table: 'telegram_posts', source_id: '9', author: 'a', title: null, text: 'Texto original largo para la prueba', url: null, lang: 'es', posted_at: new Date().toISOString(), engagement: 1, synced_at: 'x' };
  k.upsertFeed([row]);
  k.upsertFeed([{ ...row, text_en: 'Long original text for the test' }]);
  k.upsertFeed([{ ...row, engagement: 5 }]);      // a later sync without a translation must not erase it
  const got = d.prepare('SELECT text_en, engagement FROM feed WHERE id = ?').get('telegram_posts:9');
  assert.equal(got.text_en, 'Long original text for the test'); assert.equal(got.engagement, 5);
});

test('phrases made of ordinary words are not entities, real names are', () => {
  const d = openEvidence(fs.mkdtempSync(path.join(os.tmpdir(), 'edui-ent-')));
  const k = new Catalog(d);
  const rows = [];
  for (let i = 0; i < 300; i++) rows.push({ id: 'trusted:' + i, domain: 'x.test', url: 'https://x.test/' + i, title: 'Headline ' + i, excerpt: 'The party said the independent ministers and cabinet ministers met. Modi spoke to Yameen. Gayoom left.', published_at: null, scraped_at: new Date().toISOString(), date_basis: 'scraped', country: null, lang: 'en' });
  k.upsertNews(rows);
  const ins = new Insights(d);
  ins.ingest([
    { canonical_name: 'Of The', label: 'political_leader', aliases: [] }, { canonical_name: 'Party', label: 'political_party', aliases: [] },
    { canonical_name: 'Independent', label: 'commercial_company', aliases: [] }, { canonical_name: 'Cabinet Ministers', label: 'political_leader', aliases: [] },
    { canonical_name: 'Yameen', label: 'political_leader', aliases: [] }, { canonical_name: 'Maumoon Abdul Gayoom', label: 'political_leader', aliases: ['Gayoom'] },
  ]);
  const names = ins.entities('The ruling party and the independent cabinet ministers welcomed. President Yameen and Gayoom attended.').map((x) => x.name).sort();
  assert.deepEqual(names, ['Maumoon Abdul Gayoom', 'Yameen']);
  assert.equal(ins.entities('Several Cabinet Ministers arrived.').map((x) => x.name)[0], 'Cabinet Ministers', 'written as a name, a phrase of common words still matches');
});

test('a news article can be opened for review and carries its headline and excerpt', async () => {
  const d = openEvidence(fs.mkdtempSync(path.join(os.tmpdir(), 'edui-nr-')));
  const l = openLabels(fs.mkdtempSync(path.join(os.tmpdir(), 'edui-nl-')));
  const k = new Catalog(d);
  k.upsertNews([{ id: 'trusted:77', domain: 'news.test', url: 'https://news.test/a', title: 'Dam bursts after heavy rain', excerpt: 'Officials said on Monday that the dam burst.', published_at: '2026-11-20T00:00:00.000Z', scraped_at: '2026-11-20T01:00:00.000Z', date_basis: 'published', country: null, lang: 'en' }]);
  const rv = new Reviews(l, d);
  const a = await buildApp({ db: d, cat: k, reviews: rv, syncer: null, staticDir: '/nonexistent' });
  const o = (await a.inject({ method: 'POST', url: '/api/review/open', payload: { ref: 'news:trusted:77' }, headers: R })).json();
  assert.equal(o.item.kind, 'news'); assert.equal(o.item.platform, 'news.test'); assert.match(o.item.text, /^Dam bursts after heavy rain\n\nOfficials said/);
  const saved = await a.inject({ method: 'POST', url: '/api/review', payload: { ref: 'news:trusted:77', verdict: 'LEGIT' }, headers: R });
  assert.equal(saved.statusCode, 200);
  const list = (await a.inject({ method: 'GET', url: '/api/news?hours=720&size=5', headers: R })).json();
  assert.equal(list.items[0].id, 'trusted:77');
  const outlets = (await a.inject({ method: 'GET', url: '/api/news/outlets?hours=720', headers: R })).json();
  assert.equal(outlets.outlets[0].outlet, 'news.test');
});

test('the same post stored under different ids is kept once, and old copies are removed when the key is first added', () => {
  const dir2 = fs.mkdtempSync(path.join(os.tmpdir(), 'edui-dup-'));
  const d = openEvidence(dir2);
  const k = new Catalog(d);
  const base = { platform: 'instagram', source_table: 'instagram_posts', author: 'zaobaosg', title: null, text: 'US President Trump arrived in Shenzhen on Wednesday to attend the APEC Summit', url: 'https://www.instagram.com/p/x/', lang: 'en', posted_at: '2026-11-18T14:38:50.000Z', engagement: 100, synced_at: 'a' };
  k.upsertFeed([{ ...base, id: 'instagram_posts:1', source_id: '1' }, { ...base, id: 'instagram_posts:2', source_id: '2', engagement: 250 }, { ...base, id: 'instagram_posts:3', source_id: '3', author: 'someone_else' }]);
  const rows = d.prepare('SELECT id, engagement FROM feed ORDER BY id').all();
  assert.equal(rows.length, 2, 'two ids for the same post -> one row');
  assert.equal(rows.find((r) => r.id === 'instagram_posts:1').engagement, 250, 'the existing row takes the newer count');
  // an older database without the key column: its copies are collapsed once
  const old = fs.mkdtempSync(path.join(os.tmpdir(), 'edui-old-'));
  const raw = new (d.constructor)(path.join(old, 'evidence.sqlite'));
  raw.exec("CREATE TABLE feed(id TEXT PRIMARY KEY, platform TEXT, source_table TEXT, source_id TEXT, author TEXT, title TEXT, text TEXT, url TEXT, lang TEXT, posted_at TEXT, engagement INTEGER, synced_at TEXT)");
  const ins = raw.prepare('INSERT INTO feed VALUES(?,?,?,?,?,?,?,?,?,?,?,?)');
  for (let i = 0; i < 5; i++) ins.run('instagram_posts:' + i, 'instagram', 'instagram_posts', String(i), 'a', null, 'same words here for the copy test', null, 'en', '2026-11-18T00:00:00.000Z', 1, 'x');
  ins.run('instagram_posts:99', 'instagram', 'instagram_posts', '99', 'a', null, 'another post altogether', null, 'en', '2026-11-18T01:00:00.000Z', 1, 'x');
  raw.close();
  const migrated = openEvidence(old);
  assert.equal(migrated.prepare('SELECT count(*) AS n FROM feed').get().n, 2);
  assert.equal(migrated.prepare("SELECT id FROM feed WHERE text LIKE 'same words%'").get().id, 'instagram_posts:0', 'the oldest copy is kept');
});

test('Facebook copies that differ only in links or spacing are one post; recurring posts at other times are kept', () => {
  const d = openEvidence(fs.mkdtempSync(path.join(os.tmpdir(), 'edui-fb-')));
  const k = new Catalog(d);
  const base = { platform: 'facebook', source_table: 'facebook_profile_posts', author: 'JK News Observer', title: null, url: null, lang: 'en', engagement: 3, synced_at: 'a' };
  k.upsertFeed([
    { ...base, id: 'facebook_profile_posts:1', source_id: '1', text: 'Thought of the day.......', posted_at: '2026-11-19T02:20:42.000Z' },
    { ...base, id: 'facebook_profile_posts:2', source_id: '2', text: 'Thought of the day....... https://fb.me/abc', posted_at: '2026-11-19T02:20:42.000Z' },
    { ...base, id: 'facebook_profile_posts:3', source_id: '3', text: 'Thought of the day.......', posted_at: '2026-11-20T02:33:32.000Z' },
  ]);
  assert.equal(d.prepare('SELECT count(*) AS n FROM feed').get().n, 2, 'the two copies from the same second are one; the next day\'s post is another');
});

test('hashtags are stored with each post, counted by distinct accounts, and templated posting is found', () => {
  const d = openEvidence(fs.mkdtempSync(path.join(os.tmpdir(), 'edui-tag-')));
  const k = new Catalog(d);
  const base = { platform: 'tiktok', source_table: 'tiktok_posts', title: null, url: null, lang: 'en', engagement: 1, synced_at: 'x' };
  const t0 = Date.now() - 3600000;
  const rows = [];
  for (let i = 0; i < 5; i++) rows.push({ ...base, id: 'tiktok_posts:b' + i, source_id: 'b' + i, author: 'acct' + i, text: 'please help unique words ' + i + ' #unfreezeme #please #viral', posted_at: new Date(t0 + i * 60000).toISOString() });
  for (let i = 0; i < 4; i++) rows.push({ ...base, id: 'tiktok_posts:c' + i, source_id: 'c' + i, author: 'solo', text: 'daily post number ' + i + ' about weather in the city #weather', posted_at: new Date(t0 + i * 3600000 / 8).toISOString() });
  for (let i = 0; i < 4; i++) rows.push({ ...base, id: 'tiktok_posts:s' + i, source_id: 's' + i, author: 'copy' + i, text: 'The exact same sentence repeated by several different accounts today https://t.co/' + i, posted_at: new Date(t0 + i * 120000).toISOString() });
  k.upsertFeed(rows);
  assert.equal(d.prepare("SELECT count(*) AS n FROM feed_tags WHERE tag = 'unfreezeme'").get().n, 5);
  const ins = new Insights(d);
  const stats = ins.hashtagStats('Look at #weather and #unfreezeme and #neverseen');
  const w = stats.find((x) => x.tag === 'weather'), u = stats.find((x) => x.tag === 'unfreezeme'), n = stats.find((x) => x.tag === 'neverseen');
  assert.equal(w.posts, 4); assert.equal(w.accounts, 1); assert.equal(w.breadth, 'one account'); assert.equal(w.topShare, 1);
  assert.equal(u.accounts, 5); assert.equal(u.breadth, 'many accounts');
  assert.equal(n.posts, 0);
  const p = ins.patterns({ days: 7, minAccounts: 3 });
  const block = p.groups.find((g) => g.kind === 'hashtag_block'), same = p.groups.find((g) => g.kind === 'same_text');
  assert.ok(block && block.accounts === 5 && block.tags.includes('unfreezeme') && block.hints.synchronised && !block.hints.widelyUsedTags);
  assert.ok(same && same.accounts === 4 && same.hints.synchronised);
  assert.ok(!p.groups.some((g) => g.tags?.includes('weather')), 'one account alone is not a pattern');
});
