import assert from 'node:assert/strict'
import { test } from 'node:test'
import {
  MAX_RANGE_DAYS, activePreset, addDays, normaliseRange, presetRange, rangeDays, rangeLabel, shiftRange,
} from './dateRange.js'

const meta = { date_min: '2026-09-28', date_max: '2026-11-10' }

test('day arithmetic crosses month ends and counts both ends', () => {
  assert.equal(addDays('2026-10-31', 1), '2026-11-01')
  assert.equal(addDays('2026-03-01', -1), '2026-02-28')
  assert.equal(rangeDays('2026-11-10', '2026-11-10'), 1)
  assert.equal(rangeDays('2026-11-04', '2026-11-10'), 7)
})

test('normaliseRange: swaps, fills one empty end, clamps to the data window and to the length cap', () => {
  assert.deepEqual(normaliseRange('2026-11-10', '2026-11-04', meta), { from: '2026-11-04', to: '2026-11-10' })
  assert.deepEqual(normaliseRange('', '2026-11-04', meta), { from: '2026-11-04', to: '2026-11-04' })
  assert.deepEqual(normaliseRange('2026-01-01', '2026-11-30', meta), { from: '2026-09-28', to: '2026-11-10' })
  assert.equal(normaliseRange('', '', meta), null)
  assert.equal(normaliseRange('junk', undefined, meta), null)
  const wide = normaliseRange('2026-01-01', '2026-11-10', null)
  assert.equal(wide.to, '2026-11-10')
  assert.equal(rangeDays(wide.from, wide.to), MAX_RANGE_DAYS)
})

test('presets end on the picked day and stop at the first data day', () => {
  assert.deepEqual(presetRange('1d', '2026-11-10', meta), { from: '2026-11-10', to: '2026-11-10' })
  assert.deepEqual(presetRange('7d', '2026-11-10', meta), { from: '2026-11-04', to: '2026-11-10' })
  assert.deepEqual(presetRange('1m', '2026-11-10', meta), { from: '2026-10-12', to: '2026-11-10' })
  assert.deepEqual(presetRange('3m', '2026-11-10', meta), { from: '2026-09-28', to: '2026-11-10' })   // 90 days > 44 loaded
  assert.equal(presetRange('nope', '2026-11-10', meta), null)
})

test('activePreset recognises a preset range and says nothing for a custom one', () => {
  assert.equal(activePreset('2026-11-10', '2026-11-10', meta), '1d')
  assert.equal(activePreset('2026-11-04', '2026-11-10', meta), '7d')
  assert.equal(activePreset('2026-11-05', '2026-11-10', meta), '')
  assert.equal(activePreset('', '2026-11-10', meta), '')
})

test('shiftRange moves a day by one and a range by its own length, and stops at the data window', () => {
  assert.deepEqual(shiftRange('2026-11-09', '2026-11-09', -1, meta), { from: '2026-11-08', to: '2026-11-08' })
  assert.deepEqual(shiftRange('2026-11-04', '2026-11-10', -1, meta), { from: '2026-10-28', to: '2026-11-03' })
  assert.equal(shiftRange('2026-11-10', '2026-11-10', 1, meta), null)
  assert.equal(shiftRange('2026-09-28', '2026-09-28', -1, meta), null)
  // a step that only partly leaves the window is clipped, not refused
  assert.deepEqual(shiftRange('2026-10-02', '2026-10-08', -1, meta), { from: '2026-09-28', to: '2026-10-01' })
})

test('rangeLabel is dd/mm/yyyy and names the length of a range', () => {
  assert.equal(rangeLabel('2026-11-10', '2026-11-10'), '10/11/2026')
  assert.equal(rangeLabel('2026-11-04', '2026-11-10'), '04/11/2026 → 10/11/2026 · 7 days')
  assert.equal(rangeLabel('', ''), 'not selected')
})
