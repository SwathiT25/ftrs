import assert from 'node:assert/strict'
import { test } from 'node:test'
import { buildCodeParams, dateScopeParams, sourceParams, withDay, withRange } from './params.js'

const filters = {
  countries: ['US', 'IN'], roots: ['13'], codes: ['138'], taxa: ['D01', 'D02.T01.C03'],
  colorMode: 'weighted', goldsteinRed: -2, goldsteinGreen: 2,
  weightedYellow: 0.34, weightedRed: 0.67, hybridYellow: 0.12, hybridRed: 0.67,
  aggMode: 'mean', aggCriticalMin: 1, aggElevatedMin: 1,
}
const dateParams = { date: '2026-10-08' }

// The inline construction S2Grid.jsx used before taxonomy mode existed.
function legacy(f, dp) {
  return {
    ...dp,
    roots: f.roots,
    codes: f.codes,
    countries: f.countries,
    color_mode: f.colorMode,
    goldstein_red: f.goldsteinRed,
    goldstein_green: f.goldsteinGreen,
    weighted_yellow: f.weightedYellow,
    weighted_red: f.weightedRed,
    agg_mode: f.aggMode,
    agg_critical_min: f.aggCriticalMin,
    agg_elevated_min: f.aggElevatedMin,
  }
}

test('non-v41 params match the legacy construction key-for-key, in order', () => {
  const got = buildCodeParams(filters, false, dateParams)
  const want = legacy(filters, dateParams)
  assert.deepEqual(Object.keys(got), Object.keys(want))
  assert.deepEqual(got, want)
  assert.ok(!('taxa' in got) && !('hybrid_red' in got))
})

test('v41 params send taxa instead of roots/codes', () => {
  const got = buildCodeParams({ ...filters, colorMode: 'hybrid' }, true, dateParams)
  assert.deepEqual(got.taxa, ['D01', 'D02.T01.C03'])
  assert.ok(!('roots' in got) && !('codes' in got))
  assert.equal(got.color_mode, 'hybrid')
  assert.equal(got.hybrid_yellow, 0.12)
  assert.equal(got.hybrid_red, 0.67)
  assert.equal(got.date, '2026-10-08')
})

test('v41 params always carry quality, defaulting to "default"', () => {
  assert.equal(buildCodeParams(filters, true, dateParams).quality, 'default')
  assert.equal(buildCodeParams({ ...filters, quality: 'off' }, true, dateParams).quality, 'off')
  assert.equal(buildCodeParams({ ...filters, quality: 'corroborated' }, true, dateParams).quality, 'corroborated')
})

test('thematic params never carry quality', () => {
  assert.ok(!('quality' in buildCodeParams({ ...filters, quality: 'off' }, false, dateParams)))
})


test('sourceParams sends nothing until a source is ticked, then the hosts and the mode', () => {
  assert.deepEqual(sourceParams({}), {})
  assert.deepEqual(sourceParams({ sources: [], sourceMode: 'out' }), {})
  assert.deepEqual(sourceParams({ sources: ['thehindu.com'] }), { sources: ['thehindu.com'], source_mode: 'in' })
  assert.deepEqual(sourceParams({ sources: ['a.com', 'b.in'], sourceMode: 'out' }), { sources: ['a.com', 'b.in'], source_mode: 'out' })
  assert.equal(sourceParams({ sources: ['a.com'], sourceMode: 'weird' }).source_mode, 'in')
})

test('v41 params carry the source filter; no source filter leaves the URL params exactly as before', () => {
  const plain = buildCodeParams({ ...filters, sources: [], sourceMode: 'out' }, true, dateParams)
  assert.deepEqual(plain, buildCodeParams(filters, true, dateParams))
  assert.ok(!('sources' in plain) && !('source_mode' in plain))
  const got = buildCodeParams({ ...filters, sources: ['thehindu.com'], sourceMode: 'out' }, true, dateParams)
  assert.deepEqual(got.sources, ['thehindu.com'])
  assert.equal(got.source_mode, 'out')
})

test('thematic (non-v41) params never carry the source filter', () => {
  const got = buildCodeParams({ ...filters, sources: ['thehindu.com'] }, false, dateParams)
  assert.ok(!('sources' in got) && !('source_mode' in got))
})

test('changing the day clears the ticked sources in the same update; the same day changes nothing', () => {
  const f = { ...filters, date: '2026-10-08', sources: ['thehindu.com'], sourceMode: 'out', quality: 'off' }
  const next = withDay(f, '2026-10-09')
  assert.equal(next.date, '2026-10-09')
  assert.deepEqual(next.sources, [])
  assert.equal(next.sourceMode, 'in')
  assert.equal(next.quality, 'off')                 // everything else is kept
  assert.deepEqual(next.countries, f.countries)
  assert.equal(withDay(f, '2026-10-08'), f)         // same object: no re-render, ticks kept
  assert.deepEqual(withDay({ ...filters, date: '' }, '2026-10-26').sources, [])
})

test('withDay snaps a range to that one day', () => {
  const f = { ...filters, date: '2026-10-08', dateFrom: '2026-10-01', sources: ['x.com'] }
  const next = withDay(f, '2026-10-08')
  assert.equal(next.dateFrom, '2026-10-08')
  assert.deepEqual(next.sources, [])
})

test('withRange sets both ends, clears sources, and an unchanged range is the same object', () => {
  const f = { ...filters, date: '2026-10-08', dateFrom: '2026-10-01', sources: ['x.com'], sourceMode: 'out' }
  const next = withRange(f, '2026-10-03', '2026-10-08')
  assert.equal(next.dateFrom, '2026-10-03')
  assert.equal(next.date, '2026-10-08')
  assert.deepEqual(next.sources, [])
  assert.equal(next.sourceMode, 'in')
  assert.equal(withRange(f, '2026-10-01', '2026-10-08'), f)
  const bare = { ...f, dateFrom: '' }              // no explicit start = a one-day range
  assert.equal(withRange(bare, '2026-10-08', '2026-10-08'), bare)
  assert.equal(withRange(bare, '2026-10-05', '2026-10-08').dateFrom, '2026-10-05')
})

test('dateScopeParams: v4.1 sends the range, the thematic backend keeps its single date', () => {
  const f = { date: '2026-10-08', dateFrom: '2026-10-01', allDates: false }
  assert.deepEqual(dateScopeParams(f, true), { date_from: '2026-10-01', date_to: '2026-10-08' })
  assert.deepEqual(dateScopeParams(f, false), { date: '2026-10-08' })
  assert.deepEqual(dateScopeParams({ date: '2026-10-08' }, true), { date_from: '2026-10-08', date_to: '2026-10-08' })
  assert.deepEqual(dateScopeParams({ date: '', allDates: true }, true), { all: true })
  assert.deepEqual(dateScopeParams({ date: '' }, true), {})
})
