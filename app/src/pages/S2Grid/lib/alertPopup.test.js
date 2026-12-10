import assert from 'node:assert/strict'
import { test } from 'node:test'
import { countRose, loginPopupKey, newEntries, popupModel, todayEntries } from './alertPopup.js'

test('the login key changes with every sign-in (new audit id) and with the user', () => {
  assert.notEqual(loginPopupKey(7, 100), loginPopupKey(7, 101))
  assert.notEqual(loginPopupKey(7, 100), loginPopupKey(8, 100))
  assert.equal(loginPopupKey(7, null), loginPopupKey(7, ''))
})

test('newEntries keeps only rows after the seen cursor, newest first, capped', () => {
  const log = [{ id: 3 }, { id: 9 }, { id: 5 }, { id: 1 }, { id: 8 }, { id: 7 }]
  assert.deepEqual(newEntries(log, 4).map(e => e.id), [9, 8, 7, 5])
  assert.deepEqual(newEntries(log, 4, { limit: 2 }).map(e => e.id), [9, 8])
  assert.deepEqual(newEntries(log, 100), [])
  assert.deepEqual(newEntries(undefined, 0), [])
})

test('newEntries(onlyDigests) drops system notices so the list matches the unread badge', () => {
  const log = [{ id: 9, kind: 'feed_stalled' }, { id: 8, kind: 'digest' }, { id: 7, kind: 'digest' }]
  assert.deepEqual(newEntries(log, 0, { onlyDigests: true }).map(e => e.id), [8, 7])
  assert.deepEqual(newEntries(log, 0).map(e => e.id), [9, 8, 7])
})

test('popupModel: nothing new is a short auto-hiding note, new alerts stay until dismissed', () => {
  const none = popupModel({ count: 0 })
  assert.equal(none.tone, 'none'); assert.ok(none.autoHideMs > 0); assert.deepEqual(none.items, [])
  const some = popupModel({ count: 6, entries: [{ id: 2, rule_name: 'India reds' }], reason: 'login' })
  assert.equal(some.title, '6 new alerts'); assert.equal(some.autoHideMs, 0)
  assert.equal(some.items[0].title, 'India reds'); assert.equal(some.more, 5)
  assert.equal(popupModel({ count: 1 }).title, '1 new alert')
  assert.equal(popupModel({ count: 2, reason: 'arrived' }).subtitle, 'Just arrived.')
})

test('popupModel reads v4.1 digests through digestView', () => {
  const m = popupModel({ count: 1, v41: true, entries: [{ id: 4, rule_name: 'Pak reds', alert_type: 'taxonomy', n_events: 3, top_band: 'red', items: [] }] })
  assert.equal(m.items[0].title, 'Pak reds'); assert.match(m.items[0].line, /3 new events/); assert.equal(m.items[0].band, 'red')
})

test('countRose never fires on the first reading and only on an increase', () => {
  assert.equal(countRose(null, 3), false)
  assert.equal(countRose(undefined, 3), false)
  assert.equal(countRose(2, 3), true)
  assert.equal(countRose(3, 3), false)
  assert.equal(countRose(3, 0), false)
})

test('todayEntries keeps only rows whose day (in the viewer zone) is today and ignores bad timestamps', () => {
  const dayOf = iso => iso.slice(0, 10)
  const log = [{ id: 1, triggered_at: '2026-10-28T03:00:00Z' }, { id: 2, triggered_at: '2026-10-27T23:00:00Z' },
    { id: 3, triggered_at: 'not a date' }, { id: 4 }, { id: 5, triggered_at: '2026-10-28T20:00:00Z' }]
  assert.deepEqual(todayEntries(log, dayOf, '2026-10-28').map(e => e.id), [1, 5])
  assert.deepEqual(todayEntries(undefined, dayOf, '2026-10-28'), [])
})

test('the bell announces today unread, and points at older unread ones', () => {
  const some = popupModel({ count: 2, reason: 'bell', older: 3, entries: [{ id: 1, rule_name: 'A' }] })
  assert.equal(some.title, '2 unread alerts today'); assert.match(some.subtitle, /3 older unread alerts are in Alert setting/); assert.ok(some.canView)
  assert.equal(popupModel({ count: 1, reason: 'bell' }).title, '1 unread alert today')
  const none = popupModel({ count: 0, reason: 'bell', older: 1 })
  assert.equal(none.title, 'No unread alerts today'); assert.match(none.subtitle, /1 older unread alert is in Alert setting/); assert.ok(none.canView)
  const clear = popupModel({ count: 0, reason: 'bell' })
  assert.equal(clear.subtitle, 'You are up to date.'); assert.equal(clear.canView, false); assert.ok(clear.autoHideMs > 0)
})

test('a failed read says so instead of claiming there is nothing', () => {
  const m = popupModel({ count: 0, failed: true, reason: 'bell' })
  assert.equal(m.title, 'Could not read alerts'); assert.equal(m.canView, false)
})
