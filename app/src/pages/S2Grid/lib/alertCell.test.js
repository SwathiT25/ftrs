import test from 'node:test'
import assert from 'node:assert/strict'
import { splitAlertRows, alertItemLink, eventFromAlertItem } from './alertCell.js'

const ev = (gid, url, extra = {}) => ({ globaleventid: gid, url, title: `t${gid}`, ...extra })

test('an alert article is shown once: in the box, with the cell row, not again in the list', () => {
  const events = [ev(1, 'https://a.org/x'), ev(2, 'https://b.org/y'), ev(3, 'https://c.org/z')]
  const items = [{ globaleventid: 2, url: 'https://b.org/y', title: 'B' }]
  const { boxRows, rest } = splitAlertRows(items, events)
  assert.equal(boxRows.length, 1)
  assert.equal(boxRows[0].ev, events[1])           // the real row, so Validate gets the cell's own fields
  assert.deepEqual(rest.map(e => e.globaleventid), [1, 3])
})

test('matches by URL when the event id differs, ignoring www / slash / fragment', () => {
  const events = [ev(10, 'https://www.site.com/news/1/#top')]
  const { boxRows, rest } = splitAlertRows([{ globaleventid: 99, url: 'https://site.com/news/1' }], events)
  assert.equal(boxRows[0].ev, events[0])
  assert.equal(rest.length, 0)
})

test('an article the cell list does not hold still appears, with a row built from the item', () => {
  const { boxRows, rest } = splitAlertRows(
    [{ globaleventid: 7, url: 'https://x.org/a', title: 'Only in alert', place: 'Delhi', band: 'red', event_time: '2026-11-05T03:30:00+00:00' }],
    [ev(1, 'https://a.org/x')],
  )
  assert.equal(boxRows.length, 1)
  assert.equal(boxRows[0].inList, false)
  assert.equal(boxRows[0].ev.url, 'https://x.org/a')
  assert.equal(boxRows[0].ev.fullname, 'Delhi')
  assert.equal(boxRows[0].ev.tier, 'red')
  assert.equal(rest.length, 1)
})

test('two alert events on the same URL make one row', () => {
  const events = [ev(1, 'https://a.org/x'), ev(2, 'https://a.org/x?')]
  const items = [{ globaleventid: 1, url: 'https://a.org/x' }, { globaleventid: 2, url: 'https://a.org/x' }]
  const { boxRows, rest } = splitAlertRows(items, events)
  assert.equal(boxRows.length, 1)
  assert.equal(rest.length, 0)
})

test('the item link falls back to its first listed article', () => {
  assert.equal(alertItemLink({ articles: [{ url: null }, { url: 'https://n.org/1' }] }), 'https://n.org/1')
  assert.equal(eventFromAlertItem({ globaleventid: 5, articles: [{ url: 'https://n.org/1' }] }).url, 'https://n.org/1')
})

test('no items: the list is returned unchanged', () => {
  const events = [ev(1, 'https://a.org/x')]
  assert.deepEqual(splitAlertRows([], events), { boxRows: [], rest: events })
  assert.deepEqual(splitAlertRows(undefined, events), { boxRows: [], rest: events })
})
