import test from 'node:test'
import assert from 'node:assert/strict'
import { emptyWatch, loadWatch, saveWatch, isWatched, toggleWatch, removeWatch, markSeen, MAX_WATCH } from './watchlist.js'

const mem = () => { const m = new Map(); return { getItem: (k) => (m.has(k) ? m.get(k) : null), setItem: (k, v) => { m.set(k, String(v)) }, m } }

test('pinning and unpinning an event', () => {
  let w = emptyWatch()
  w = toggleWatch(w, 'EV-1'); w = toggleWatch(w, 'EV-2')
  assert.deepEqual(w.ids, ['EV-2', 'EV-1'])                       // newest pin first
  assert.equal(isWatched(w, 'EV-1'), true)
  w = toggleWatch(w, 'EV-1')
  assert.deepEqual(w.ids, ['EV-2'])
  assert.equal(isWatched(w, 'EV-1'), false)
})

test('the list is capped', () => {
  let w = emptyWatch()
  for (let i = 0; i < MAX_WATCH + 20; i++) w = toggleWatch(w, `EV-${i}`)
  assert.equal(w.ids.length, MAX_WATCH)
  assert.equal(w.ids[0], `EV-${MAX_WATCH + 19}`)
})

test('what the viewer last saw of an event is remembered, and forgotten with the pin', () => {
  let w = markSeen(toggleWatch(emptyWatch(), 'EV-1'), 'EV-1', 4, '2026-11-25T01:00:00Z')
  assert.deepEqual(w.seen['EV-1'], { n_articles: 4, at: '2026-11-25T01:00:00Z' })
  w = markSeen(w, 'EV-1', 6, '2026-11-25T02:00:00Z')
  assert.equal(w.seen['EV-1'].n_articles, 6)
  w = removeWatch(w, 'EV-1')
  assert.deepEqual(w, { ids: [], seen: {} })
})

test('the watchlist is saved per account and survives a reload', () => {
  const st = mem()
  const w = markSeen(toggleWatch(emptyWatch(), 'EV-9'), 'EV-9', 3)
  assert.equal(saveWatch(st, 7, w), true)
  assert.deepEqual(loadWatch(st, 7).ids, ['EV-9'])
  assert.equal(loadWatch(st, 7).seen['EV-9'].n_articles, 3)
  assert.deepEqual(loadWatch(st, 8), emptyWatch())                // another account sees none of it
})

test('missing, blocked or corrupt storage never breaks the page', () => {
  const boom = { getItem() { throw new Error('blocked') }, setItem() { throw new Error('full') } }
  assert.deepEqual(loadWatch(boom, 1), emptyWatch())
  assert.equal(saveWatch(boom, 1, emptyWatch()), false)
  assert.deepEqual(loadWatch(undefined, 1), emptyWatch())
  const st = mem(); st.setItem('evg_watch:1', '{not json')
  assert.deepEqual(loadWatch(st, 1), emptyWatch())
  st.setItem('evg_watch:1', JSON.stringify({ ids: ['EV-1', 5, null], seen: [] }))
  assert.deepEqual(loadWatch(st, 1), { ids: ['EV-1'], seen: {} })  // only strings, and a list is not a seen-map
})
