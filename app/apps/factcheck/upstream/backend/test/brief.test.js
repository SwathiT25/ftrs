import test from 'node:test';
import assert from 'node:assert/strict';
import { plainText, buildBrief, templateSummary, llmSummary, makeBrief, mergeChecks } from '../src/brief.js';

const check = {
  checkedAt: '2026-11-27T10:00:00Z', precision: 'high', reviewRef: 'pasted:abc',
  factchecks: { matches: [
    { title: 'No, hot lemon water does not cure cancer', org: 'AFP', strength: 3, ratingLabel: 'False', ratingBy: 'source', url: 'https://factcheck.afp.com/x', published: '2026-11-01', strengthLabel: 'Very close', also: [{ org: 'AFP', channel: 'telegram', url: 'https://t.me/afp/1' }, { org: 'AFP', url: 'javascript:alert(1)' }] },
    { title: 'Lemon water claim', org: 'BOOM', strength: 2, ratingLabel: 'False', url: 'https://boomlive.in/y', strengthLabel: 'Close', also: [] },
    { title: 'Detox myths', org: 'Vishvas News', strength: 2, ratingLabel: 'Misleading', url: 'ftp://nope', strengthLabel: 'Related', also: [] },
  ] },
  news: { noCoverage: false, articles: [
    { outlet: 'thehindu.com', title: 'Doctors rebut lemon cure claim', url: 'https://thehindu.com/a', timing: 'around', strength: 2, strengthLabel: 'Close' },
    { outlet: 'THEHINDU.com', title: 'dup', url: 'https://thehindu.com/b', timing: 'later', strength: 2 },
    { outlet: 'bbc.com', title: 'Cancer myths', url: 'https://bbc.com/c', timing: 'earlier', strength: 2 },
  ] },
};

test('plainText drops links, citation markers and markdown but keeps the words', () => {
  const t = plainText('## Summary\n- **India** won [1][2, 3] see [the report](https://x.org/a) and https://y.org/z `code`\n1. next');
  assert.equal(t, 'Summary India won see the report and code next');
});

test('buildBrief counts fact-checks and one entry per outlet, and only keeps http(s) links', () => {
  const b = buildBrief(check);
  assert.equal(b.found, true);
  assert.equal(b.factchecks.count, 3);
  assert.deepEqual(b.factchecks.byRating, { False: 2, Misleading: 1 });
  assert.equal(b.factchecks.items[2].url, null);                      // ftp: link is dropped
  assert.equal(b.factchecks.items[0].also.length, 1);                 // javascript: link is dropped
  assert.equal(b.sources.count, 2);                                   // thehindu.com once
  assert.equal(b.sources.around, 1);
});

test('templateSummary reports what was found and never calls the text true or false', () => {
  const s = templateSummary(buildBrief(check));
  assert.match(s, /3 fact-checks cover a similar claim \(2 false, 1 misleading\)/);
  assert.match(s, /2 trusted outlets reported a similar story/);
  assert.match(s, /not whether the text is correct/);
  const none = templateSummary(buildBrief({ factchecks: { matches: [] }, news: { articles: [] } }));
  assert.match(none, /does not show that the text is true/);
  assert.match(templateSummary(buildBrief({ factchecks: { matches: [] }, news: { articles: [], noCoverage: true } })), /does not show/);
});

test('llmSummary: used when well-formed; null on errors, short output, or a verdict', async () => {
  const b = buildBrief(check);
  const conf = { url: 'http://llm/v1', model: 'm' };
  const ok = (content) => async () => ({ ok: true, json: async () => ({ choices: [{ message: { content } }] }) });
  const good = '<think>x</think>Three fact-checks were found, two rated false by AFP and BOOM, and The Hindu and BBC reported on it.';
  assert.match(await llmSummary(b, 'q', conf, ok(good)), /^Three fact-checks were found/);
  assert.equal(await llmSummary(b, 'q', conf, ok('too short')), null);
  assert.equal(await llmSummary(b, 'q', conf, ok('After looking at everything, the claim is false and nobody should believe it at all.')), null);
  assert.equal(await llmSummary(b, 'q', conf, async () => { throw new Error('down'); }), null);
  assert.equal(await llmSummary(b, 'q', conf, async () => ({ ok: false })), null);
  assert.equal(await llmSummary(b, 'q', { url: '', model: '' }, ok(good)), null);
});

test('makeBrief falls back to the template summary', async () => {
  const r = await makeBrief(check, 'q', { url: 'http://llm/v1', model: 'm' }, async () => { throw new Error('down'); });
  assert.equal(r.summaryBy, 'template');
  assert.ok(r.summary.length > 40);
});

test('weak "Related" matches are hidden and only counted; merging keeps the strongest match of each item', () => {
  const answer = { factchecks: { matches: [{ id: 'a', title: 'Unrelated story', org: 'BOOM', strength: 1, ratingLabel: 'False', url: 'https://b.in/a' }, { id: 's', title: 'US abstained?', org: 'Snopes', strength: 1, relevance: 0.1, ratingLabel: 'True', url: 'https://snopes.com/s' }] }, news: { articles: [{ outlet: 'sipri.org', title: 'Gender', url: 'https://sipri.org/x', strength: 1 }] } };
  const question = { factchecks: { matches: [{ id: 's', title: 'US abstained?', org: 'Snopes', strength: 3, relevance: 0.9, ratingLabel: 'True', url: 'https://snopes.com/s' }] }, news: { articles: [] } };
  const alone = buildBrief(answer);
  assert.equal(alone.factchecks.count, 0);
  assert.deepEqual(alone.hidden, { factchecks: 2, sources: 1 });
  assert.match(templateSummary(alone), /3 loosely related items were left out/);
  const merged = buildBrief(mergeChecks([question, answer]));
  assert.equal(merged.factchecks.count, 1);
  assert.equal(merged.factchecks.items[0].org, 'Snopes');
  assert.deepEqual(merged.hidden, { factchecks: 1, sources: 1 });
  assert.equal(mergeChecks([null, question]).factchecks.matches.length, 1);
});
