import test from 'node:test'
import assert from 'node:assert/strict'
import { cellContaining, s2TokenLevel, zoomForLevel } from './cellToken.js'

test('the level of a cell token', () => {
  assert.equal(s2TokenLevel('390cfd'), 10)       // the level-10 cell near Delhi seen on the map
  assert.equal(s2TokenLevel('89c25'), 8)
  assert.equal(s2TokenLevel('3'), 0)
  assert.equal(s2TokenLevel('89c259'), 10)
  assert.equal(s2TokenLevel('zz'), null)
  assert.equal(s2TokenLevel(''), null)
  assert.equal(s2TokenLevel(undefined), null)
})

test('zoom for a level', () => {
  assert.equal(zoomForLevel(12), 12)
  assert.equal(zoomForLevel(3), 10)
  assert.equal(zoomForLevel(null), 10)
  assert.equal(zoomForLevel(20), 10)
})

test('the cell holding a point', () => {
  const a = { token: 'a', poly: [[10, 10], [10, 11], [11, 11], [11, 10]] }
  const b = { token: 'b', poly: [[10, 11], [10, 12], [11, 12], [11, 11]] }
  assert.equal(cellContaining([a, b], 10.5, 10.5).token, 'a')
  assert.equal(cellContaining([a, b], 10.5, 11.5).token, 'b')
  assert.equal(cellContaining([a, b], 12, 10.5), null)
  assert.equal(cellContaining([], 1, 1), null)
  const w = { token: 'w', poly: [[0, 179.5], [0, -179.5], [1, -179.5], [1, 179.5]] }     // across the antimeridian
  assert.equal(cellContaining([w], 0.5, 179.9).token, 'w')
  assert.equal(cellContaining([w], 0.5, -179.9).token, 'w')
})
