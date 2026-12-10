import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { ruleClaims, parseModelClaims, stripCites, citesIn, extractClaims } from '../src/claims.js';
import { ChatChecks, chatKey, claimDate, chatStats, templateChatSummary, claimResult } from '../src/chatcheck.js';

const ANSWER = 'Legal Dispute: X Corp vs. Operation Bluebird. A legal conflict exists between X Corp and a Virginia-based startup called Operation Bluebird regarding the "TWITTER" trademark N-016, N-020. A court ruled that X Corp has not abandoned the "TWITTER" marks N-016. Comedian Samay Raina became the first YouTube creator globally to surpass one million channel members N-020. There is no news specifically from today regarding Twitter. News: Showing 3 articles so far; more are available, ask for more to continue.';

test('stripCites / citesIn', () => {
  assert.equal(stripCites('A court ruled this [N-016, N-020]. Fine'), 'A court ruled this. Fine');
  assert.deepEqual(citesIn('x N-016, N-020 and S-003 and N-016'), ['N-016', 'N-020', 'S-003']);
});

test('ruleClaims keeps checkable sentences with their citations and drops meta lines', () => {
  const c = ruleClaims(ANSWER);
  assert.ok(c.length >= 2 && c.length <= 6);
  assert.ok(c.some((x) => /Samay Raina/.test(x.text) && x.cites.includes('N-020')));
  assert.ok(c.every((x) => !/N-0\d\d/.test(x.text)));
  assert.ok(c.every((x) => !/no news specifically|more are available/i.test(x.text)));
});

test('parseModelClaims: tolerant of fences, drops bad entries and unknown citations', () => {
  const raw = '```json\n[{"claim":"A court ruled that X Corp has not abandoned the TWITTER marks.","cites":["N-016","N-999"]},{"claim":"short"},"Samay Raina became the first YouTube creator to pass one million members."]\n```';
  const c = parseModelClaims(raw, ANSWER);
  assert.equal(c.length, 2);
  assert.deepEqual(c[0].cites, ['N-016']);
  assert.equal(parseModelClaims('no json here', ANSWER), null);
  assert.deepEqual(parseModelClaims('[]', ANSWER), []);
});

test('parseModelClaims: the main (generalised) claim comes first and borrows the cites of the specific ones', () => {
  const raw = '[{"claim":"A court ruled that X Corp has not abandoned the TWITTER marks.","cites":["N-016"]},{"claim":"The United States abstained from a UN vote on a resolution about women and girls.","cites":[],"main":true},{"claim":"Samay Raina became the first YouTube creator to pass one million members.","cites":["N-020"]}]';
  const c = parseModelClaims(raw, ANSWER);
  assert.equal(c.length, 3);
  assert.equal(c[0].main, true); assert.match(c[0].text, /United States abstained/);
  assert.deepEqual(c[0].cites.sort(), ['N-016', 'N-020']);
  assert.ok(c.slice(1).every((x) => !x.main));
});

test('extractClaims: model when it answers, rules when it does not', async () => {
  const conf = { url: 'http://llm/v1', model: 'm' };
  const ok = (content) => async () => ({ ok: true, json: async () => ({ choices: [{ message: { content } }] }) });
  const m = await extractClaims(ANSWER, '', conf, ok('[{"claim":"A court ruled that X Corp has not abandoned the TWITTER marks.","cites":["N-016"]}]'));
  assert.equal(m.by, 'model'); assert.equal(m.claims.length, 1);
  const r = await extractClaims(ANSWER, '', conf, async () => { throw new Error('down'); });
  assert.equal(r.by, 'rules'); assert.ok(r.claims.length >= 2);
  const none = await extractClaims(ANSWER, '', conf, ok('[]'));
  assert.deepEqual(none, { claims: [], by: 'model' });
});

test('claimDate: earliest valid cited date; none for unknown or future', () => {
  const sd = { 'N-016': '2026-09-01T00:00:00Z', 'N-020': '2026-11-10T00:00:00Z', 'N-021': '2999-01-01T00:00:00Z' };
  assert.equal(claimDate(['N-020', 'N-016'], sd), '2026-09-01T00:00:00.000Z');
  assert.equal(claimDate(['N-021'], sd), null);
  assert.equal(claimDate([], sd), null);
});

test('chatKey ignores markdown, links and whitespace', () => {
  assert.equal(chatKey('Q?', 'A **court** ruled [N-016](http://x.y/z)'), chatKey('Q?', 'A court ruled   N-016'));
});

const check = (fc, news) => ({ factchecks: { matches: fc }, news: { articles: news } });
test('stats count unique fact-checks and outlets across claims; summary never calls anything true', () => {
  const claims = [{ text: 'a', cites: [] }, { text: 'b', cites: [] }, { text: 'c', cites: [] }];
  const r0 = claimResult(0, claims[0], check([{ url: 'https://f/1', org: 'AFP', ratingLabel: 'False', strength: 3, title: 't' }], [{ outlet: 'bbc.com', url: 'https://bbc.com/1', strength: 2, title: 'n' }]), null);
  const r1 = claimResult(1, claims[1], check([{ url: 'https://f/1', org: 'AFP', ratingLabel: 'False', strength: 3, title: 't' }], [{ outlet: 'bbc.com', url: 'https://bbc.com/2', strength: 2, title: 'n' }, { outlet: 'thehindu.com', url: 'https://h/1', strength: 3, title: 'n' }]), null);
  const r2 = claimResult(2, claims[2], check([], []), null);
  const st = chatStats(claims, { 0: r0, 1: r1, 2: r2 });
  assert.equal(st.claims, 3); assert.equal(st.factchecks, 1); assert.equal(st.outlets, 2); assert.equal(st.unmatched, 1); assert.equal(st.withFactchecks, 2);
  const t = templateChatSummary(st);
  assert.match(t, /does not show/); assert.doesNotMatch(t, /(?<!not show (it |they )?)(is|are) true/);
  assert.match(templateChatSummary(chatStats([], {})), /No separate factual claims/);
});

test('ChatChecks saves per person and survives reopening', () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'cc-'));
  const a = new ChatChecks(dir);
  a.put('k1', 'alice', { key: 'k1', claims: [], results: {}, summary: 's' });
  a.close();
  const b = new ChatChecks(dir);
  assert.equal(b.get('k1', 'alice').summary, 's');
  assert.equal(b.get('k1', 'bob'), null);
  b.close();
  fs.rmSync(dir, { recursive: true, force: true });
});

test('an answer the model calls an overview has no main claim; the object form and the bare array both parse', () => {
  const ans = 'Things happened [N-001]. The RBI kept the repo rate at 5.5 percent [N-002].';
  const overview = JSON.stringify({ overview: true, claims: [
    { claim: 'Things happened in India in late 2026.', cites: ['N-001'], main: true },
    { claim: 'The RBI kept the repo rate unchanged at 5.5 percent.', cites: ['N-002'], main: false },
  ] });
  const a = parseModelClaims(overview, ans);
  assert.equal(a.length, 1);
  assert.ok(!a[0].main);
  const single = JSON.stringify({ overview: false, claims: [{ claim: 'The RBI kept the repo rate unchanged at 5.5 percent.', cites: ['N-002'], main: true }] });
  assert.equal(parseModelClaims(single, ans)[0].main, true);
  assert.equal(parseModelClaims('[{"claim":"The RBI kept the repo rate unchanged at 5.5 percent.","cites":["N-002"],"main":false}]', ans).length, 1);
  assert.deepEqual(parseModelClaims('{"overview": false, "claims": []}', ans), []);
});

test('claims the model marks as not specific are left out; a missing flag keeps the claim', () => {
  const ans = 'Developments happened [N-001]. The RBI kept the repo rate at 5.5 percent [N-002].';
  const raw = JSON.stringify({ overview: true, claims: [
    { claim: 'Significant developments occurred in India in late 2026.', cites: ['N-001'], main: false, specific: false },
    { claim: 'The RBI kept the repo rate unchanged at 5.5 percent.', cites: ['N-002'], main: false, specific: true },
    { claim: 'Parliament scheduled its winter session for 1 December.', cites: [], main: false },
  ] });
  assert.deepEqual(parseModelClaims(raw, ans).map((c) => c.text), ['The RBI kept the repo rate unchanged at 5.5 percent.', 'Parliament scheduled its winter session for 1 December.']);
});

import { judgeIndexes, judgeCheck } from '../src/judge.js';

test('judge keeps the fact-checks the model says are about the claim; any problem keeps everything', async () => {
  const conf = { url: 'http://x/v1', model: 'm' };
  const reply = (content) => async () => ({ ok: true, json: async () => ({ choices: [{ message: { content } }] }) });
  const check = { factchecks: { matches: [
    { title: 'Video shows Xi gifting Modi a portrait', strength: 3, strengthLabel: 'Very close' },
    { title: 'Modi and Xi met at the BRICS summit', strength: 2, strengthLabel: 'Close' },
    { title: 'Loosely related', strength: 1, strengthLabel: 'Related' },
  ] } };
  assert.deepEqual(await judgeIndexes('c', ['a', 'b'], conf, reply('```json\n{"same": [2, 9, "x"]}\n```')), [2]);
  const out = await judgeCheck(check, 'Modi and Xi met at the BRICS summit.', conf, reply('{"same": [2]}'));
  assert.deepEqual(out.factchecks.matches.map((m) => m.strength), [1, 2, 1]);
  assert.equal(check.factchecks.matches[0].strength, 3, 'the cached check is not changed');
  for (const bad of [reply('not json'), reply('{"same": "all"}'), async () => { throw new Error('down'); }, async () => ({ ok: false })]) {
    assert.equal(await judgeIndexes('c', ['a'], conf, bad), null);
    assert.equal(await judgeCheck(check, 'c', conf, bad), check);
  }
  assert.deepEqual((await judgeCheck(check, 'c', conf, reply('{"same": []}'))).factchecks.matches.map((m) => m.strength), [1, 1, 1]);
});

import { fixMojibake, looksGarbled } from '../src/text.js';
import { foreignDemote } from '../src/match.js';
import { judgeNews } from '../src/judge.js';

test('text stored as UTF-8 read as Windows-1252 is repaired, and unrepairable damage is recognised', () => {
  const garble = (s) => new TextDecoder('windows-1252').decode(Buffer.from(s, 'utf8'));
  for (const s of ['2026ミス日本「海の日」', '重要新闻_中华人民共和国外交部', 'Café résumé naïve — “quoted”']) {
    assert.equal(fixMojibake(garble(s)), s);
  }
  assert.equal(fixMojibake('RBI sells Rs 25,000 crore securities'), 'RBI sells Rs 25,000 crore securities');
  assert.equal(looksGarbled('2026ãƒŸã‚¹æ—¥æœ¬ã€Œæµ·ã®æ—¥ã€'), true);
  assert.equal(looksGarbled('Café opens in Zürich'), false);
  // the card's real title: its damaged tail has lost bytes, so it stays garbled and is treated as unusable
  assert.equal(looksGarbled(fixMojibake('2026ãƒŸã‚¹æ—¥æœ¬ã€Œæµ·ã®æ—¥ã€ã«ã‚ˆã‚‹é‡‘åå›½åœŸäº¤é€šå¤§è‡£ã€ç€¬å£æµ·ä¸Šä¿å®‰åºé•·å®˜ã¸ã…')), true);
});

test('an article in another script than the claim needs a very high re-ranker score', () => {
  const claim = 'The Reserve Bank of India scheduled a 250 billion rupee bond switch in November 2026.';
  const jp = { title: '2026ミス日本「海の日」', excerpt: '日本の海上保安庁' };
  assert.equal(foreignDemote(claim, jp, { strength: 2, rr: 0.4 }).strength, 1);
  assert.equal(foreignDemote(claim, jp, { strength: 2, rr: 0.85 }).strength, 2);
  assert.equal(foreignDemote(claim, { title: 'RBI bond switch', excerpt: '' }, { strength: 2, rr: 0.4 }).strength, 2);
  assert.equal(foreignDemote('हिंदी में दावा यहाँ है', { title: 'हिंदी समाचार शीर्षक', excerpt: '' }, { strength: 2, rr: 0.4 }).strength, 2);
});

test('news judge lowers articles about something else, keeps restatements, and fails open', async () => {
  const conf = { url: 'http://x/v1', model: 'm' };
  const reply = (content) => async () => ({ ok: true, json: async () => ({ choices: [{ message: { content } }] }) });
  const check = { news: { outlets: 2, backgroundOutlets: 1, articles: [
    { title: 'RBI schedules Rs 25,000 cr bond switch', strength: 2, timing: 'around', relevance: 0.5 },
    { title: 'RBI forward dollar position', strength: 2, timing: 'around', relevance: 0.4 },
    { title: 'Same claim restated', strength: 3, timing: 'earlier', relevance: 0.95 },
    { title: 'Other', strength: 1, timing: 'around' },
  ] } };
  const out = await judgeNews(check, 'RBI scheduled a bond switch', conf, reply('{"same": [1]}'));
  assert.deepEqual(out.news.articles.map((a) => a.strength), [2, 1, 3, 1]);
  assert.equal(out.news.outlets, 1);
  assert.equal(out.news.backgroundOutlets, 1);
  assert.equal(await judgeNews(check, 'c', conf, async () => { throw new Error('down'); }), check);
  assert.deepEqual((await judgeNews(check, 'c', conf, reply('{"same": []}'))).news.articles.map((a) => a.strength), [1, 1, 3, 1]);
});


test('an answer that found nothing and lists unrelated results keeps only the question\'s own claim', async () => {
  const conf = { url: 'http://x/v1', model: 'm' };
  const answer = 'Based on the provided evidence, there are no reports stating that everyone will receive 1,500,000. The news evidence includes various unrelated financial topics, such as: Gold and silver rates in Guwahati N-002. Recruitment for 291 vacancies at the Indian Overseas Bank in 2026 N-007.';
  const replies = [
    '{"overview": false, "claims": [{"claim": "The Indian Overseas Bank is recruiting for 291 vacancies in 2026.", "cites": ["N-007"], "main": false, "specific": true}]}',
    '{"overview": false, "claims": [{"claim": "The Indian government announced that everyone will get Rs 15 lakh before December 2026.", "cites": [], "main": true, "specific": false}]}',
  ];
  let n = 0;
  const f = async () => ({ ok: true, json: async () => ({ choices: [{ message: { content: replies[Math.min(n++, 1)] } }] }) });
  const r = await extractClaims(answer, 'is the government giving everyone 15 lakh?', conf, f);
  assert.deepEqual(r.claims.map((c) => [c.text, !!c.main]), [['The Indian government announced that everyone will get Rs 15 lakh before December 2026.', true]]);
  const down = async () => { throw new Error('down'); };
  assert.deepEqual((await extractClaims(answer, 'q', conf, down)).claims, [], 'no rule-based claims out of a nothing-found answer');
});

test('a denial-worded main claim is replaced by the question\'s own claim; overviews and claimless questions add nothing', async () => {
  const conf = { url: 'http://x/v1', model: 'm' };
  const seq = (...replies) => { let n = 0; const calls = []; const f = async (u, o) => { calls.push(1); return { ok: true, json: async () => ({ choices: [{ message: { content: replies[Math.min(n++, replies.length - 1)] } }] }) }; }; f.calls = calls; return f; };
  const answer = 'Based on the available evidence, there is no official news report confirming the payment. One user on YouTube commented, "What about my 15 lakhs" S-001.';
  const denial = '{"overview": false, "claims": [{"claim": "The Indian government has not announced a payment of 15 lakh.", "main": true, "specific": false}]}';
  const positive = '{"overview": false, "claims": [{"claim": "The Indian government announced that everyone will get 1,500,000 (15 lakh).", "main": true, "specific": false}]}';
  const f1 = seq(denial, positive);
  assert.deepEqual((await extractClaims(answer, 'Has the government announced 15 lakh for everyone?', conf, f1)).claims.map((c) => [c.text, !!c.main]), [['The Indian government announced that everyone will get 1,500,000 (15 lakh).', true]]);
  // a normal answer whose main claim is already there is not asked twice
  const f2 = seq('{"overview": false, "claims": [{"claim": "The RBI raised the repo rate by 25 bps to 5.50%.", "main": true, "specific": true}]}');
  await extractClaims('The RBI raised the repo rate by 25 bps to 5.50% N-001.', 'What did the RBI do?', conf, f2);
  assert.equal(f2.calls.length, 1);
  // an overview answer is not asked for a question claim either
  const f3 = seq('{"overview": true, "claims": [{"claim": "YouTube added a Gemini editing assistant for Shorts.", "cites": ["N-008"], "specific": true}]}');
  await extractClaims('YouTube announced updates N-004. YouTube added a Gemini editing assistant for Shorts N-008.', "What's new on YouTube?", conf, f3);
  assert.equal(f3.calls.length, 1);
  // a question that states no claim: the second ask returns nothing, the answer's own claims stay
  const f4 = seq('{"overview": false, "claims": [{"claim": "The Sensex fell 429 points after the RBI decision.", "cites": ["N-002"], "specific": true}]}', '{"overview": false, "claims": []}');
  assert.deepEqual((await extractClaims('The Sensex fell 429 points after the RBI decision N-002.', 'why did markets fall?', conf, f4)).claims.map((c) => c.text), ['The Sensex fell 429 points after the RBI decision.']);
});
