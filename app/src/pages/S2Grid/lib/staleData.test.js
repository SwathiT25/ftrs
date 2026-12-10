import test from 'node:test'
import assert from 'node:assert/strict'
import { keepWhileLoading } from './staleData.js'

test('fresh data is drawn and remembered with its scope', () => {
  const r = keepWhileLoading(null, { cells: [1] }, 'day1')
  assert.deepEqual(r.shown, { cells: [1] })
  assert.equal(r.held.scope, 'day1')
})

test('while the next viewport loads, the previous payload of the same scope stays up', () => {
  const first = keepWhileLoading(null, { cells: [1] }, 'day1')
  const loading = keepWhileLoading(first.held, null, 'day1')
  assert.deepEqual(loading.shown, { cells: [1] })
})

test('a different scope (day, country, colour mode) shows nothing until it loads', () => {
  const first = keepWhileLoading(null, { cells: [1] }, 'day1')
  const other = keepWhileLoading(first.held, null, 'day2')
  assert.equal(other.shown, null)
  assert.equal(other.held, null)
})

test('nothing held and nothing loaded stays empty', () => {
  assert.equal(keepWhileLoading(null, null, 'day1').shown, null)
})
