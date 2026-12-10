import assert from 'node:assert/strict'
import { test } from 'node:test'
import { buildIndex, qualityCounts, minimise, toggle, triState, rollupCounts, labelFor, pathFor, filterTree } from './taxonomyTree.js'

const tree = {
  domains: [
    { code: 'D01', name: 'Violence', n_events: 10, topics: [
      { code: 'D01.T01', name: 'Armed conflict', n_events: 6, categories: [
        { code: 'D01.T01.C01', name: 'Airstrike', n_events: 4 },
        { code: 'D01.T01.C02', name: 'Shelling', n_events: 2 },
      ] },
      { code: 'D01.T02', name: 'Terrorism', n_events: 4, categories: [
        { code: 'D01.T02.C01', name: 'Bombing', n_events: 4 },
      ] },
    ] },
    { code: 'D02', name: 'Protest', n_events: 3, topics: [
      { code: 'D02.T01', name: 'Demonstrations', n_events: 3, categories: [
        { code: 'D02.T01.C01', name: 'Rally', n_events: 3 },
      ] },
    ] },
  ],
}
const idx = buildIndex(tree)

test('buildIndex: levels, parents, leaves are categories', () => {
  assert.equal(idx.get('D01').level, 'domain')
  assert.equal(idx.get('D01.T01').parent, 'D01')
  assert.deepEqual(idx.get('D01').leaves, ['D01.T01.C01', 'D01.T01.C02', 'D01.T02.C01'])
  assert.deepEqual(idx.get('D01.T01.C01').leaves, ['D01.T01.C01'])
  assert.equal(idx.size, 2 + 3 + 4)
})

test('minimise: full parent collapses, partial stays split, unknown ignored', () => {
  assert.deepEqual(minimise(['D01.T01.C01', 'D01.T01.C02'], idx), ['D01.T01'])
  assert.deepEqual(minimise(['D01.T01.C01', 'D01.T01.C02', 'D01.T02.C01'], idx), ['D01'])
  assert.deepEqual(minimise(['D01.T01.C01'], idx), ['D01.T01.C01'])
  assert.deepEqual(minimise(['D01.T01.C01', 'NOPE', 'D01.T01'], idx), ['D01.T01'])
  assert.deepEqual(minimise(['NOPE'], idx), [])
  assert.deepEqual(minimise([], idx), [])
})

test('toggle and triState', () => {
  let sel = toggle([], 'D01.T01.C01', idx)
  assert.deepEqual(sel, ['D01.T01.C01'])
  assert.equal(triState('D01.T01', sel, idx), 'some')
  assert.equal(triState('D01', sel, idx), 'some')
  assert.equal(triState('D02', sel, idx), 'none')
  sel = toggle(sel, 'D01.T01', idx) // partial -> select all
  assert.deepEqual(sel, ['D01.T01'])
  assert.equal(triState('D01.T01.C02', sel, idx), 'all')
  sel = toggle(sel, 'D01', idx)
  assert.deepEqual(sel, ['D01'])
  sel = toggle(sel, 'D01.T02.C01', idx) // untick one leaf of a full domain
  assert.deepEqual(sel, ['D01.T01'])
  sel = toggle(sel, 'D01.T01', idx)
  assert.deepEqual(sel, [])
  assert.deepEqual(toggle(['D02'], 'UNKNOWN', idx), ['D02'])
  assert.equal(triState('UNKNOWN', ['D02'], idx), 'none')
})

test('rollupCounts, labelFor, pathFor', () => {
  const c = rollupCounts(tree)
  assert.equal(c.get('D01'), 10)
  assert.equal(c.get('D01.T01.C02'), 2)
  assert.equal(rollupCounts({ domains: [{ code: 'X', name: 'x', topics: [{ code: 'X.T', name: 't', categories: [{ code: 'X.T.C', name: 'c', n_events: 5 }] }] }] }).get('X'), 5)
  assert.equal(labelFor('D01.T02', idx), 'Terrorism')
  assert.equal(labelFor('ZZ', idx), 'ZZ')
  assert.equal(pathFor('D01.T01.C02', idx), 'Violence › Armed conflict › Shelling')
})

test('filterTree keeps matches and their ancestors', () => {
  const f = filterTree(tree, 'shell')
  assert.deepEqual(f.domains.map(d => d.code), ['D01'])
  assert.deepEqual(f.domains[0].topics.map(t => t.code), ['D01.T01'])
  assert.deepEqual(f.domains[0].topics[0].categories.map(c => c.code), ['D01.T01.C02'])
  assert.deepEqual(filterTree(tree, 'protest').domains[0].topics.length, 1)
  assert.equal(filterTree(tree, 'zzzz').domains.length, 0)
  assert.equal(filterTree(tree, '  '), tree)
  assert.equal(filterTree(tree, 'd02.t01.c01').domains[0].topics[0].categories[0].name, 'Rally')
})

test('qualityCounts: sums shown and hidden over the selected leaves, everything when nothing is ticked', () => {
  const q = {
    domains: [
      { code: 'D01', n_events: 7, n_hidden: 3, topics: [
        { code: 'D01.T01', n_events: 7, n_hidden: 3, categories: [
          { code: 'D01.T01.C01', n_events: 5, n_hidden: 1 },
          { code: 'D01.T01.C02', n_events: 2, n_hidden: 2 },
        ] },
      ] },
      { code: 'D02', n_events: 4, n_hidden: 0, topics: [
        { code: 'D02.T01', n_events: 4, n_hidden: 0, categories: [
          { code: 'D02.T01.C01', n_events: 4, n_hidden: 0 },
        ] },
      ] },
    ],
  }
  const qi = buildIndex(q)
  assert.deepEqual(qualityCounts(q, [], qi), { shown: 11, hidden: 3, eligible: 14 })
  assert.deepEqual(qualityCounts(q, ['D01'], qi), { shown: 7, hidden: 3, eligible: 10 })
  assert.deepEqual(qualityCounts(q, ['D01.T01.C02', 'D02'], qi), { shown: 6, hidden: 2, eligible: 8 })
  // a tree from a backend without n_hidden counts as nothing hidden
  assert.deepEqual(qualityCounts(tree, [], idx), { shown: 13, hidden: 0, eligible: 13 })
})
