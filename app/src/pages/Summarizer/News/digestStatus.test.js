import assert from 'node:assert/strict'
import { test } from 'node:test'
import {
  attemptLabel, describeFailure, describeOutcome, filterHistory, historyCounts, inferFailureKind, nextRunText,
  recipientsLabel, stateMeta, watchingText,
} from './digestStatus.js'

const run = (status, extra = {}) => ({ id: `${status}-${Math.random()}`, status, count: 3, error: null, ...extra })

test('every state the server can report has a label and a tone', () => {
  for (const s of ['not_configured', 'paused', 'scheduled', 'due', 'retrying', 'sent', 'gave_up', 'missed']) {
    const m = stateMeta(s)
    assert.ok(m.label && m.tone && m.text, s)
  }
  assert.deepEqual(stateMeta('something-new'), { label: 'something-new', tone: 'muted', text: '' })
})

test('a failure is explained by its recorded category', () => {
  const f = describeFailure(run('failed', { error_kind: 'smtp_quota', error: '550 5.4.5 Daily user sending limit exceeded' }))
  assert.equal(f.title, 'Email limit reached')
  assert.match(f.hint, /clears by itself/)
  assert.match(f.detail, /5\.4\.5/)
})

test('rows without a category are read from their error text', () => {
  assert.equal(inferFailureKind('550 5.4.5 Daily user sending limit exceeded'), 'smtp_quota')
  assert.equal(inferFailureKind('(535, b"Username and Password not accepted")'), 'smtp_auth')
  assert.equal(inferFailureKind('summarization LLM call failed for keyword=x'), 'llm_unavailable')
  assert.equal(inferFailureKind('search failed for keyword=x: OpenSearch timeout'), 'search_unavailable')
  assert.equal(inferFailureKind('connection reset by peer'), 'smtp_transient')
  assert.equal(inferFailureKind('template broke'), 'other')
  assert.equal(inferFailureKind(''), 'other')
  assert.equal(describeFailure(run('failed', { error: 'summarization LLM call failed' })).title, 'Summary service unavailable')
})

test('an unknown category falls back to reading the text, never to a blank', () => {
  const f = describeFailure(run('failed', { error_kind: 'brand-new', error: 'daily limit 5.4.5' }))
  assert.equal(f.kind, 'smtp_quota')
})

test('only failed runs have a failure', () => {
  assert.equal(describeFailure(run('sent')), null)
  assert.equal(describeFailure(run('no_results')), null)
  assert.equal(describeFailure(null), null)
})

test('outcome lines', () => {
  assert.equal(describeOutcome(run('sent', { count: 1 })), 'Sent 1 article')
  assert.equal(describeOutcome(run('sent', { count: 12 })), 'Sent 12 articles')
  assert.match(describeOutcome(run('no_results', { count: 0 })), /nothing was emailed/)
  assert.equal(describeOutcome(run('failed', { error_kind: 'smtp_auth' })), 'Email login rejected')
})

test('history filters and counts keep test sends apart from scheduled runs', () => {
  const h = [run('sent'), run('failed'), run('failed'), run('no_results'),
    run('sent', { run_type: 'test' }), run('failed', { run_type: 'test' }), run('sent', { run_type: 'scheduled' })]
  assert.deepEqual(historyCounts(h), { all: 7, sent: 2, failed: 2, no_results: 1, test: 2 })
  assert.equal(filterHistory(h, 'all').length, 7)
  assert.equal(filterHistory(h, 'failed').length, 2)
  assert.equal(filterHistory(h, 'sent').length, 2)
  assert.equal(filterHistory(h, 'test').length, 2)
  assert.equal(filterHistory(h, undefined).length, 7)
  assert.deepEqual(historyCounts(null), { all: 0, sent: 0, failed: 0, no_results: 0, test: 0 })
})

test('recipient and attempt labels', () => {
  assert.equal(recipientsLabel(run('sent', { recipients: ['a@x.com'] })), 'a@x.com')
  assert.equal(recipientsLabel(run('sent', { recipients: ['a@x.com', 'b@x.com', 'c@x.com'] })), 'a@x.com +2')
  assert.equal(recipientsLabel(run('sent')), '')
  assert.equal(attemptLabel(run('failed', { attempt: 2 })), 'Attempt 2 of 3')
  assert.equal(attemptLabel(run('failed', { attempt: 2 }), 5), 'Attempt 2 of 5')
  assert.equal(attemptLabel(run('sent', { run_type: 'test' })), 'Test send')
  assert.equal(attemptLabel(run('sent')), '')
})

test('the next-run line follows the state', () => {
  const fmt = (iso) => `<${iso}>`
  const base = { configured: true, max_attempts: 3, attempts_in_slot: 0, next_run: '2026-10-19T01:30:00+00:00' }
  assert.equal(nextRunText({ ...base, state: 'scheduled' }, fmt), '<2026-10-19T01:30:00+00:00>')
  assert.equal(nextRunText({ ...base, state: 'sent' }, fmt), '<2026-10-19T01:30:00+00:00>')
  assert.equal(nextRunText({ ...base, state: 'paused' }, fmt), 'Paused')
  assert.equal(nextRunText({ ...base, state: 'due' }, fmt), 'Within a minute')
  assert.equal(nextRunText({ ...base, state: 'retrying', attempts_in_slot: 1, next_retry_at: 'T' }, fmt), 'Retry at <T> (attempt 2 of 3)')
  assert.equal(nextRunText({ configured: false }, fmt), '—')
  assert.equal(nextRunText(null, fmt), '—')
})

test('what the digest watches reads as one line', () => {
  assert.equal(watchingText({ keyword: 'Myanmar', taxonomy_codes: [], countries: [] }), 'Myanmar · all countries')
  assert.equal(watchingText({ keyword: '', taxonomy_codes: ['D01', 'D02'], countries: ['IN'] }), '2 taxonomy topics · 1 country')
  assert.equal(watchingText({ keyword: 'x', taxonomy_codes: ['D01'], countries: ['IN', 'PK'] }), 'x · 1 taxonomy topic · 2 countries')
  assert.equal(watchingText(null), '')
})
