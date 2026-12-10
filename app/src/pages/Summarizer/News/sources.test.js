import test from 'node:test'
import assert from 'node:assert/strict'
import {
  describeSources, includesSource, isAll, kindLabel, normalizeSelection, satpCountryNote, toggleSource,
} from './sources.js'

test('a selection is All or a subset in a fixed order; anything empty, unknown or complete is All', () => {
  assert.deepEqual(normalizeSelection(undefined), ['all'])
  assert.deepEqual(normalizeSelection([]), ['all'])
  assert.deepEqual(normalizeSelection(['nope']), ['all'])
  assert.deepEqual(normalizeSelection(['trusted', 'gdelt', 'satp']), ['all'])
  assert.deepEqual(normalizeSelection(['all', 'satp']), ['all'])
  assert.deepEqual(normalizeSelection(['trusted', 'satp']), ['satp', 'trusted'])
})

test('picking All clears the individual sources', () => {
  assert.deepEqual(toggleSource(['satp', 'trusted'], 'all'), ['all'])
  assert.deepEqual(toggleSource(['all'], 'all'), ['all'])
})

test('picking an individual source turns All off and can be combined with another', () => {
  assert.deepEqual(toggleSource(['all'], 'satp'), ['satp'])
  assert.deepEqual(toggleSource(['satp'], 'trusted'), ['satp', 'trusted'])
})

test('un-ticking the last source returns to All, and ticking all three collapses to All', () => {
  assert.deepEqual(toggleSource(['satp'], 'satp'), ['all'])
  assert.deepEqual(toggleSource(['satp', 'trusted'], 'trusted'), ['satp'])
  assert.deepEqual(toggleSource(['satp', 'trusted'], 'gdelt'), ['all'])
})

test('an unknown id changes nothing', () => {
  assert.deepEqual(toggleSource(['satp'], 'twitter'), ['satp'])
})

test('includesSource: All includes every family', () => {
  assert.equal(includesSource(['all'], 'satp'), true)
  assert.equal(includesSource(['trusted'], 'satp'), false)
  assert.equal(isAll(['gdelt']), false)
})

test('describeSources and kindLabel', () => {
  assert.equal(describeSources(['all']), 'All sources')
  assert.equal(describeSources(['satp', 'trusted']), 'SATP + Trusted sources')
  assert.equal(kindLabel('satp'), 'SATP')
  assert.equal(kindLabel('trusted'), 'Trusted')
  assert.equal(kindLabel('other'), '')
})

test('SATP country note: only when SATP is in the search and a chosen country is outside South Asia', () => {
  assert.equal(satpCountryNote(['all'], []), null)
  assert.equal(satpCountryNote(['trusted'], ['FR']), null)                 // SATP not searched
  assert.equal(satpCountryNote(['all'], ['IN', 'PK']), null)               // all covered
  assert.match(satpCountryNote(['satp'], ['FR']), /none of the countries/)
  assert.match(satpCountryNote(['all'], ['IN', 'FR']), /not the others/)
})
