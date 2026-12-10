import assert from 'node:assert/strict'
import { requestUnreadCount } from './s2UnreadCount.js'

const successful = await requestUnreadCount(async url => {
  assert.equal(url, '/alerts/unread-count?after_id=4')
  return { count: '3', max_id: '7' }
}, '/alerts/unread-count?after_id=4')
assert.deepEqual(successful, { count: 3, maxId: 7, today: null })          // legacy replies carry no 'today'

const v41 = await requestUnreadCount(async () => ({ count: 4, today: 2, max_id: 90 }), '/alerts41/unread-count')
assert.deepEqual(v41, { count: 4, maxId: 90, today: 2 })
assert.equal((await requestUnreadCount(async () => ({ count: 1, today: 0, max_id: 1 }), 'u')).today, 0, 'a real 0 stays 0, not null')

const failed = await requestUnreadCount(async () => { throw new Error('503') }, '/alerts/unread-count')
assert.equal(failed, null, 'a failed poll must not overwrite the last successful count/cursor')

console.log('S2 unread-count helper: 4 checks passed')
