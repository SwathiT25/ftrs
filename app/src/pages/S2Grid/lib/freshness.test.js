import assert from 'node:assert/strict'
import { test } from 'node:test'
import { buildKey, describeFreshness } from './freshness.js'

const NOW = Date.parse('2026-10-10T12:30:00Z')
const base = { status: 'ok', next_run: '2026-10-10T13:05:00+00:00', last_success: { new_articles: 5203 },
               data_freshness: { metrics_built_at: '2026-10-10T12:18:00+00:00' } }

test('healthy pipeline: age, articles added, next run', () => {
  const f = describeFreshness(base, NOW)
  assert.equal(f.level, 'ok')
  assert.equal(f.text, 'Data updated 12 min ago · +5,203 articles last cycle · next run ~13:05 UTC')
})
test('late, halted and never-run are flagged, not hidden', () => {
  assert.equal(describeFreshness({ ...base, status: 'late' }, NOW).level, 'late')
  assert.match(describeFreshness({ ...base, status: 'halted' }, NOW).text, /HALTED/)
  assert.equal(describeFreshness({ ...base, status: 'never run', data_freshness: {} }, NOW).level, 'late')
})
test('unavailable endpoint shows nothing rather than a wrong status', () => {
  assert.deepEqual(describeFreshness(null, NOW), { level: 'unknown', text: '' })
  assert.deepEqual(describeFreshness({ error: 'x' }, NOW), { level: 'unknown', text: '' })
})
test('hours are used past 90 minutes; the clock never goes negative', () => {
  assert.match(describeFreshness({ ...base, data_freshness: { metrics_built_at: '2026-10-10T09:30:00+00:00' } }, NOW).text, /3 h ago/)
  assert.match(describeFreshness({ ...base, data_freshness: { metrics_built_at: '2026-10-10T12:40:00+00:00' } }, NOW).text, /just now/)
})
test('buildKey only exists for the taxonomy backend with a build id', () => {
  assert.deepEqual(buildKey({ source: 'v41', built_at: 'T1' }), { build: 'T1' })
  assert.deepEqual(buildKey({ source: 'thematic', built_at: 'T1' }), {})
  assert.deepEqual(buildKey(null), {})
})
