import assert from 'node:assert/strict'
import { test } from 'node:test'
import { canSave, priorityState, sameSources, savedWithoutArticles, withPriorityOff, withPriorityOn } from './sourcePriority.js'
import { withDay, withRange } from './params.js'

const saved = ['thehindu.com', 'bbc.co.uk']

test('sameSources ignores order', () => {
  assert.ok(sameSources(['a', 'b'], ['b', 'a']))
  assert.ok(!sameSources(['a'], ['a', 'b']))
  assert.ok(sameSources([], []))
})

test('priorityState: none / on / custom / off', () => {
  assert.equal(priorityState({ sources: ['x.com'] }, []), 'none')
  assert.equal(priorityState({ sources: ['bbc.co.uk', 'thehindu.com'], sourceMode: 'in' }, saved), 'on')
  assert.equal(priorityState({ sources: ['bbc.co.uk'], sourceMode: 'in' }, saved), 'custom')
  assert.equal(priorityState({ sources: saved, sourceMode: 'out' }, saved), 'custom')   // "all except these" is not the priority
  assert.equal(priorityState({ sources: [], sourceMode: 'in' }, saved), 'off')
})

test('canSave needs an "only these" selection that differs from what is saved', () => {
  assert.ok(canSave({ sources: ['x.com'], sourceMode: 'in' }, saved))
  assert.ok(!canSave({ sources: [], sourceMode: 'in' }, saved))
  assert.ok(!canSave({ sources: ['x.com'], sourceMode: 'out' }, saved))
  assert.ok(!canSave({ sources: ['bbc.co.uk', 'thehindu.com'], sourceMode: 'in' }, saved))
  assert.ok(canSave({ sources: ['x.com'] }, []))
})

test('switching on and off, and the date keeps whatever the switch says', () => {
  const base = { date: '2026-11-10', dateFrom: '2026-11-10', sources: ['z.com'], sourceMode: 'out' }
  const on = withPriorityOn(base, saved)
  assert.deepEqual(on.sources, saved)
  assert.equal(on.sourceMode, 'in')
  assert.deepEqual(withDay(on, '2026-11-09').sources, saved)                       // priority survives a day change
  assert.deepEqual(withRange(on, '2026-11-03', '2026-11-09').sources, saved)       // ...and a range change
  const off = withPriorityOff(on)
  assert.deepEqual(off.sources, [])
  assert.deepEqual(withDay(off, '2026-11-09').sources, [])                         // off stays off
  assert.deepEqual(on.sources, saved)                                              // the saved array was copied, not shared
  on.sources.push('mutated.com')
  assert.deepEqual(saved, ['thehindu.com', 'bbc.co.uk'])
})

test('a filter that never had a priority behaves as before: a date change clears the ticks', () => {
  const f = { date: '2026-11-10', sources: ['x.com'], sourceMode: 'out' }
  const next = withDay(f, '2026-11-09')
  assert.deepEqual(next.sources, [])
  assert.equal(next.sourceMode, 'in')
})

test('savedWithoutArticles lists saved hosts missing from the scope', () => {
  assert.deepEqual(savedWithoutArticles(saved, [{ code: 'bbc.co.uk', n_events: 3 }]), ['thehindu.com'])
  assert.deepEqual(savedWithoutArticles([], [{ code: 'a' }]), [])
})
