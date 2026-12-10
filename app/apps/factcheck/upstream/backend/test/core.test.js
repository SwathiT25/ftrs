import test from 'node:test';
import assert from 'node:assert/strict';
import { BM25 } from '../src/bm25.js';
import { tokens, dupKey, scriptLang, normLang, cpLength, cpSlice, clean } from '../src/text.js';
import { fuse, BANDS } from '../src/match.js';
import { mapFactcheck, mapNews, mapPost, SOCIAL, socialSql } from '../src/sources.js';

test('tokens: lowercases, drops stop words, handles Indic scripts and CJK bigrams', () => {
  assert.deepEqual(tokens('The Mosque was demolished in Delhi!'), ['mosque', 'demolished', 'delhi']);
  const hi = tokens('मस्जिद गिराए जाने का वीडियो');
  assert.ok(hi.includes('मस्जिद') && hi.includes('वीडियो'), 'Devanagari words stay whole (combining marks kept)');
  assert.deepEqual(tokens('北京大学'), ['北京', '京大', '大学']);
});

test('BM25 ranks the closer document first and reports coverage', () => {
  const idx = new BM25();
  idx.add('a', 'Video shows mosque being demolished in China');
  idx.add('b', 'Free laptops for all students announced by government');
  idx.add('c', 'Cricket world cup final highlights');
  for (let i = 0; i < 30; i++) idx.add('f' + i, 'weather report for city number ' + i);
  const r = idx.search('mosque demolished video', 5);
  assert.equal(r[0].id, 'a');
  assert.ok(r[0].norm > 0.5 && r[0].norm <= 1);
  assert.equal(idx.search('zzzz qqqq', 5).length, 0);
  idx.remove('a');
  assert.ok(!idx.search('mosque demolished', 5).some((x) => x.id === 'a'));
});

test('dupKey groups the same story regardless of case and punctuation', () => {
  assert.equal(dupKey('', 'Free Laptops, Anyone?!'), dupKey('free laptops anyone'));
});

test('language helpers', () => {
  assert.equal(scriptLang('यह एक परीक्षण वाक्य है'), 'hi');
  assert.equal(scriptLang('This is plain English text'), null);
  assert.equal(normLang('English'), 'en');
  assert.equal(normLang('hi-IN'), 'hi');
  assert.equal(normLang('unknown'), null);
});

test('code point helpers count emoji as one', () => {
  const s = 'a😀b';
  assert.equal(cpLength(s), 3);
  assert.equal(cpSlice(s, 1, 2), '😀');
  assert.equal(clean('  a \n\n\n\n b  '), 'a\n\nb');
});

test('fuse: keeps strong hits, drops weak ones, caps keyword-only hits when semantics are present', () => {
  const lex = [{ id: 'x', norm: 0.8 }, { id: 'y', norm: 0.1 }];
  const sem = [{ id: 'x', score: 0.85 }, { id: 'z', score: 0.7 }, { id: 'w', score: 0.3 }];
  const out = fuse(lex, sem);
  assert.deepEqual(out.map((o) => o.id), ['x', 'z']);
  assert.equal(out[0].strength, 3);
  assert.equal(out[1].strength, 2);
  const kwOnly = fuse([{ id: 'k', norm: 0.9 }], [{ id: 'other', score: 0.2 }]);
  assert.equal(kwOnly[0].strength, 1, 'a wording overlap that meaning search disagrees with is only Related');
  assert.equal(fuse([{ id: 'k', norm: 0.9 }], [{ id: 'other', score: 0.2 }], undefined, () => false)[0].strength, 3, 'documents without a vector are not judged by meaning');
  assert.equal(fuse([{ id: 'k', norm: 0.9 }], null)[0].strength, 3);
  assert.ok(BANDS.fc.sem.veryClose > BANDS.fc.sem.close && BANDS.news.sem.close > BANDS.news.sem.related);
  const gib = new BM25();
  for (let i = 0; i < 40; i++) gib.add('d' + i, `random words about nothing in particular number ${i} here`);
  gib.add('real', 'Video shows mosque demolished in Delhi');
  assert.ok(!(gib.search('asdf qwer zxcv random words nothing here', 3)[0]?.norm >= 0.35), 'words nobody uses count against coverage');
});

test('mapFactcheck: ratings, who gave them, bare-domain shells, future dates', () => {
  const base = { id: 'r1', site: 'x', platform: 'web', org: 'Org', title: 'T', claim: 'C', verdict_std: 'FAKE', verdict_basis: 'claimreview', published: new Date('2026-01-01') };
  assert.equal(mapFactcheck(base).rating_basis, 'fact_checker');
  assert.equal(mapFactcheck({ ...base, verdict_basis: 'llm:gemma' }).rating_basis, 'auto');
  assert.equal(mapFactcheck({ ...base, verdict_std: 'NO_VERDICT' }).rating, 'UNRATED');
  assert.equal(mapFactcheck({ ...base, title: 'reuters.com', claim: '' }), null);
  assert.equal(mapFactcheck({ ...base, is_fact_check: false }), null);
  assert.equal(mapFactcheck({ ...base, published: new Date(Date.now() + 5 * 864e5) }).published, null);
});

test('mapNews: drops PDF bytes and untrusted future dates', () => {
  const r = { sid: '1', ts: new Date(), url: 'https://www.example.com/a', title: 'Hello', body: '%PDF-1.4 ....', pub: new Date(Date.now() + 3 * 864e5) };
  const n = mapNews(r);
  assert.equal(n.excerpt, '');
  assert.equal(n.date_basis, 'scraped');
  assert.equal(n.domain, 'example.com');
});

test('mapPost joins title and body and ignores empty posts', () => {
  const p = mapPost('reddit_posts', { sid: '9', ts: new Date(), title: 'Big news', body: 'Something happened in the city today', author: 'u', url: 'https://x.test/1', lang: 'en', eng: 5 }, 'now');
  assert.ok(p.text.startsWith('Big news'));
  assert.equal(p.id, 'reddit_posts:9');
  assert.equal(mapPost('reddit_posts', { sid: '9', ts: new Date(), title: '', body: 'http://a.b/c' }, 'now'), null);
});

test('every social table builds a SELECT-only query', () => {
  for (const t of Object.keys(SOCIAL)) {
    for (const keyset of [false, true]) {
      const sql = socialSql(SOCIAL[t], keyset).replace('{table}', t);
      assert.match(sql, /^\s*SELECT/);
      assert.doesNotMatch(sql, /;|\b(insert|update|delete|drop|alter)\b/i);
    }
  }
});

test('mergeSimilar folds re-worded copies of one claim into a single group', async () => {
  const { mergeSimilar } = await import('../src/match.js');
  const g = (id, claim, rank) => ({ best: { row: { id, claim, title: claim }, f: { score: 1 }, rank }, members: [{ id }] });
  const out = mergeSimilar([
    g('a', "All students will be provided free laptops under the 'Free Laptop Scheme 2026' by the Central Government", 2),
    g('b', "Central Government's 'Free Laptop Scheme 2026' gives all students free laptops", 3),
    g('c', 'A video shows a mosque being demolished in Kolkata', 2),
  ]);
  assert.equal(out.length, 2);
  assert.equal(out[0].members.length, 2);
  assert.equal(out[0].best.row.id, 'b', 'the better-ranked copy represents the group');
});

test('timing bands: two days before to five days after is around the time', async () => {
  const { timingOf } = await import('../src/match.js');
  assert.deepEqual([-3, -2, 0, 5, 6].map(timingOf), ['earlier', 'around', 'around', 'around', 'later']);
});

test('BM25 timestamps survive compaction and can be read back', () => {
  const idx = new BM25();
  for (let i = 0; i < 6000; i++) idx.add('d' + i, 'filler text number ' + i, 100 + i);
  assert.equal(idx.tsOf('d10'), 110);
  for (let i = 0; i < 5000; i++) idx.remove('d' + i);
  assert.equal(idx.compactIfNeeded((id) => 'filler text number ' + id.slice(1)), true);
  assert.equal(idx.tsOf('d5500'), 5600);
  assert.equal(idx.size, 1000);
});

import { calibrate, recommend } from '../src/calibrate.js';
import { cleanJudgments } from '../src/review.js';

test('calibration recommends bands from labelled matches', () => {
  const rows = [];
  for (let i = 0; i < 20; i++) rows.push({ ref: 'r' + i, id: 'a', kind: 'factcheck', label: 'same', relevance: 0.8 + i / 100 });
  for (let i = 0; i < 20; i++) rows.push({ ref: 'r' + i, id: 'b', kind: 'factcheck', label: 'topic', relevance: 0.3 + i / 50 });
  for (let i = 0; i < 20; i++) rows.push({ ref: 'r' + i, id: 'c', kind: 'factcheck', label: 'unrelated', relevance: i / 200 });
  const c = calibrate(rows).kinds.factcheck;
  assert.equal(c.n, 60);
  assert.ok(c.close >= 0.65 && c.close <= 0.8, 'close sits between the topical and the same-claim scores: ' + c.close);
  assert.ok(c.veryClose >= 0.8, 'very close is within the same-claim range: ' + c.veryClose);
  assert.ok(c.related <= 0.35, 'related keeps 95% of the on-topic matches: ' + c.related);
  assert.equal(c.closePrecision, 1);
});

test('calibration handles empty, one-sided and split input', () => {
  assert.match(recommend([]).note, /no "same claim"/);
  assert.match(recommend([{ label: 'same', relevance: 0.9 }]).note, /nothing to separate/);
  const split = calibrate([{ ref: 'x', id: '1', kind: 'news', label: 'same', relevance: 0.9 }, { ref: 'x', id: '1', kind: 'news', label: 'topic', relevance: 0.9 }]);
  assert.equal(split.disagreements, 1);
  assert.equal(split.kinds.news.n, 0);
});

test('match judgments are validated and trimmed', () => {
  assert.deepEqual(cleanJudgments(null), []);
  const ok = cleanJudgments([{ kind: 'factcheck', id: 'f1', label: 'same', relevance: 0.83456789, strength: 3, text: ' a  b ' }, { kind: 'factcheck', id: 'f1', label: 'topic' }]);
  assert.equal(ok.length, 1, 'duplicates dropped');
  assert.equal(ok[0].relevance, 0.8346);
  assert.throws(() => cleanJudgments([{ kind: 'x', id: '1', label: 'same' }]), /kind/);
  assert.throws(() => cleanJudgments([{ kind: 'news', id: '1', label: 'maybe' }]), /judgment/);
  assert.throws(() => cleanJudgments(Array.from({ length: 31 }, (_, i) => ({ kind: 'news', id: String(i), label: 'same' }))), /Too many/);
});
