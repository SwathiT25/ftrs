import assert from 'node:assert/strict'
import { test } from 'node:test'
import {
  CENTER_TABS, applyDaySeen, applySeen, centerSubtitle, dayChip, dayLabel, eventDay, fromReport, fromS2, mergeDays, mergeItems,
  relativeDay, shouldAutoHide, trackProblem, trackTarget, withDay,
  countBySource, daysOfKind, filterSource, latestDayOf, mergeDaysBySource, mergeSources, sourceDayChip,
} from './alertCenter.js'

const TODAY = '2026-10-28'
const s2 = (id, day, seen = false, hour = 8) => ({ ...fromS2({ id, triggered_at: `${day}T0${hour}:00:00+05:30`, seen }), day })
const rep = (key, day, seen = false, hour = 9) => ({ ...fromReport({ key, run_id: Number(key.split(':')[1]), source: key.split(':')[0], run_at: `${day}T0${hour}:00:00+05:30`, seen, day }) })
const state = () => ({
  unseen: [rep('news:7', TODAY), s2(9, TODAY), s2(8, TODAY, false, 7)],
  seen: [s2(4, TODAY, true, 6)],
  dayItems: [rep('news:7', TODAY), s2(9, TODAY), s2(5, '2026-10-27')],
  days: [{ day: TODAY, total: 4, unseen: 3 }, { day: '2026-10-27', total: 2, unseen: 1 }],
  unseenCount: 3,
})

test('the centre has exactly the three sessions: unseen, seen and by date', () => {
  assert.deepEqual(CENTER_TABS.map(t => t.id), ['unseen', 'seen', 'date'])
})

test('both kinds of notification become one list model', () => {
  const a = fromS2({ id: 12, triggered_at: '2026-10-28T08:00:00Z', seen: false })
  assert.deepEqual([a.key, a.kind, a.seen], ['s2:12', 's2', false])
  const b = fromReport({ key: 'social:5', run_id: 5, source: 'social', run_at: '2026-10-28T09:00:00Z', seen: true, day: TODAY })
  assert.deepEqual([b.key, b.kind, b.source, b.seen, b.day], ['social:5', 'report', 'social', true, TODAY])
  assert.equal(fromS2({ id: 1, triggered_at: 'x' }).seen, true)                  // a row without a flag (an admin viewing others') is not "unseen"
})

test('items merge newest first without duplicates, whatever their kind', () => {
  const merged = mergeItems([s2(1, TODAY, false, 6), rep('news:2', TODAY, false, 7)], [rep('news:2', TODAY, false, 7), s2(3, TODAY, false, 8)])
  assert.deepEqual(merged.map(i => i.key), ['s2:3', 'news:2', 's2:1'])
  assert.deepEqual(mergeItems(undefined, null), [])
})

test('the days of both sources add up, newest first', () => {
  assert.deepEqual(mergeDays([{ day: TODAY, total: 2, unseen: 1 }, { day: '2026-10-26', total: 1, unseen: 0 }], [{ day: TODAY, total: 3, unseen: 3 }, { day: '2026-10-27', total: 1, unseen: 1 }]),
    [{ day: TODAY, total: 5, unseen: 4 }, { day: '2026-10-27', total: 1, unseen: 1 }, { day: '2026-10-26', total: 1, unseen: 0 }])
  assert.deepEqual(mergeDays(), [])
})

test('days read dd/mm/yyyy and say Today / Yesterday', () => {
  assert.equal(dayLabel('2026-10-28'), '28/10/2026'); assert.equal(dayLabel(''), ''); assert.equal(dayLabel('bad'), 'bad')
  assert.equal(relativeDay(TODAY, TODAY), 'Today'); assert.equal(relativeDay('2026-10-27', TODAY), 'Yesterday'); assert.equal(relativeDay('2026-10-25', TODAY), '25/10/2026')
  assert.equal(relativeDay('2026-09-30', '2026-10-01'), 'Yesterday')
  assert.deepEqual(dayChip({ day: TODAY, total: 3, unseen: 1 }, TODAY), { day: TODAY, label: 'Today', total: 3, unseen: 1 })
})

test('marking an alert seen moves it to Seen (today only) and lowers its day and the count', () => {
  const s = applySeen(state(), ['s2:9'], TODAY)
  assert.deepEqual(s.unseen.map(i => i.key), ['news:7', 's2:8'])
  assert.deepEqual(s.seen.map(i => i.key), ['s2:9', 's2:4']); assert.ok(s.seen[0].seen === true)
  assert.equal(s.dayItems.find(i => i.key === 's2:9').seen, true)
  assert.equal(s.days.find(d => d.day === TODAY).unseen, 2); assert.equal(s.unseenCount, 2)
})

test('an alert of an older day marked seen stays out of today\'s Seen list', () => {
  const st = { ...state(), unseen: [...state().unseen, s2(2, '2026-10-27')], unseenCount: 4 }
  const s = applySeen(st, ['s2:2'], TODAY)
  assert.ok(!s.seen.some(i => i.key === 's2:2'))                    // it is under By date, not under today's Seen
  assert.equal(s.unseenCount, 4)                                    // and today's unseen count is untouched
  assert.equal(s.days.find(d => d.day === '2026-10-27').unseen, 0)
})

test('several marks, an unknown key and a repeat never corrupt the counts', () => {
  const once = applySeen(state(), ['s2:9', 'news:7', 'junk'], TODAY)
  assert.deepEqual(once.unseen.map(i => i.key), ['s2:8']); assert.equal(once.unseenCount, 1)
  const again = applySeen(once, ['s2:9', 'news:7'], TODAY)
  assert.equal(again.unseenCount, 1); assert.deepEqual(again.seen.map(i => i.key), once.seen.map(i => i.key)); assert.ok(again.days.every(d => d.unseen >= 0))
})

test('marking a whole day seen empties that day\'s unseen and moves today\'s into Seen', () => {
  const s = applyDaySeen(state(), TODAY)
  assert.deepEqual(s.unseen, []); assert.deepEqual(s.seen.map(i => i.key), ['news:7', 's2:9', 's2:8', 's2:4'])
  assert.equal(s.days.find(d => d.day === TODAY).unseen, 0); assert.equal(s.days.find(d => d.day === '2026-10-27').unseen, 1); assert.equal(s.unseenCount, 0)
})

test('subtitle and auto-hide follow what is waiting today', () => {
  assert.equal(centerSubtitle(0), 'You are up to date today.'); assert.equal(centerSubtitle(1), '1 unseen alert today'); assert.equal(centerSubtitle(5), '5 unseen alerts today')
  assert.equal(shouldAutoHide({ reason: 'login', unseenCount: 0, touched: false }), true)
  assert.equal(shouldAutoHide({ reason: 'login', unseenCount: 2, touched: false }), false)
  assert.equal(shouldAutoHide({ reason: 'bell', unseenCount: 0, touched: false }), false)
  assert.equal(shouldAutoHide({ reason: 'arrived', unseenCount: 0, touched: true }), false)
})

test('items get their S2 day so counters can follow a mark-seen', () => {
  const rows = withDay([{ key: 'a', time: '2026-10-28T20:30:00Z' }, { key: 'b', day: '2026-10-01' }, { key: 'c' }], iso => iso.slice(0, 10))
  assert.deepEqual(rows.map(r => r.day), ['2026-10-28', '2026-10-01', null])
})

test('an event click carries where to go, which day to show and which event to track', () => {
  const ev = { lat: 25.6, lon: 85.12, cell_token: '39ed', globaleventid: 1329, event_time: '2026-10-27T10:45:00Z', place: 'Patna', band: 'red', w: 0.9 }
  const dayOf = iso => iso.slice(0, 10)
  assert.equal(eventDay(ev, dayOf), '2026-10-27'); assert.equal(eventDay({}, dayOf), null)
  assert.deepEqual(trackTarget(ev, dayOf), { lat: 25.6, lon: 85.12, cell_token: '39ed', day: '2026-10-27', globaleventid: 1329, place: 'Patna', band: 'red', w: 0.9 })
  assert.equal(trackTarget({ lat: 'x', lon: 1 }, dayOf), null); assert.equal(trackTarget(null, dayOf), null)
})

test('a day outside the map\'s data window is explained, not silently ignored', () => {
  const meta = { date_min: '2026-09-16', date_max: '2026-10-28' }
  assert.equal(trackProblem('2026-10-20', meta), ''); assert.equal(trackProblem(null, meta), ''); assert.equal(trackProblem('2026-10-20', null), '')
  assert.match(trackProblem('2026-08-01', meta), /no data for 01\/08\/2026 \(it holds 16\/09\/2026 to 28\/10\/2026\)/)
  assert.match(trackProblem('2026-11-02', meta), /no data for 02\/11\/2026/)
})

// A row exactly as /alerts41/log sends it (timestamps are strings with a space and the +00:00 offset), next to a report alert.
const S2_ROW = { id: 29, kind: 'digest', rule_id: 2, rule_name: 'India-alert', triggered_at: '2026-10-27 14:49:26.581+00:00', n_events: 4, top_band: 'red', items: [], owner_id: 43, seen: true, mine: true }
const REPORT = { key: 'news:2174', source: 'news', run_id: '2174', run_at: '2026-10-28T11:21:28+00:00', seen: false, day: '2026-10-28', name: 'test1', count: 12, excerpt: 'x' }

test('both kinds land in one list and an instability alert keeps its own day', () => {
  const dayOf = iso => new Date(iso).toLocaleDateString('en-CA', { timeZone: 'Asia/Kolkata' })
  const items = mergeSources([S2_ROW, { id: 28, kind: 'feed_stalled', triggered_at: '2026-10-27 03:16:54+00:00' }], [REPORT], dayOf)
  assert.deepEqual(items.map(i => i.key), ['news:2174', 's2:29'])                 // the system notice is not a notification
  assert.equal(items.find(i => i.key === 's2:29').day, '2026-10-27')               // 14:49 UTC is 20:19 IST: still the 27th
  assert.equal(items.find(i => i.key === 's2:29').seen, true); assert.equal(items.find(i => i.key === 'news:2174').seen, false)
  assert.deepEqual(mergeSources(undefined, undefined, dayOf), [])
  assert.deepEqual(mergeSources([S2_ROW], [], dayOf).map(i => i.kind), ['s2'])    // a source with nothing (or that failed) leaves the other whole
  assert.deepEqual(mergeSources([], [REPORT], dayOf).map(i => i.kind), ['report'])
})

test('lists can be counted and narrowed by kind', () => {
  const items = mergeSources([S2_ROW], [REPORT, { ...REPORT, key: 'social:ab', run_id: 'ab', source: 'social' }], iso => iso.slice(0, 10))
  assert.deepEqual(countBySource(items), { all: 3, s2: 1, report: 2 })
  assert.deepEqual(filterSource(items, 's2').map(i => i.key), ['s2:29'])
  assert.deepEqual(filterSource(items, 'report').map(i => i.kind), ['report', 'report'])
  assert.equal(filterSource(items, 'all').length, 3); assert.deepEqual(filterSource(undefined, 's2'), []); assert.deepEqual(countBySource(undefined), { all: 0, s2: 0, report: 0 })
})

test('days of the two sources sit side by side with their own counts', () => {
  const days = mergeDaysBySource([{ day: '2026-10-27', total: 2, unseen: 0 }, { day: '2026-10-19', total: 7, unseen: 1 }], [{ day: '2026-10-28', total: 3, unseen: 1 }, { day: '2026-10-27', total: 4, unseen: 0 }])
  assert.deepEqual(days, [
    { day: '2026-10-28', total: 3, unseen: 1, s2: 0, report: 3, s2Unseen: 0, reportUnseen: 1 },
    { day: '2026-10-27', total: 6, unseen: 0, s2: 2, report: 4, s2Unseen: 0, reportUnseen: 0 },
    { day: '2026-10-19', total: 7, unseen: 1, s2: 7, report: 0, s2Unseen: 1, reportUnseen: 0 },
  ])
  assert.equal(sourceDayChip(days[2], '2026-10-28', 's2').unseen, 1); assert.equal(sourceDayChip(days[2], '2026-10-28', 'report').unseen, 0)   // the dot follows the kind
  assert.equal(sourceDayChip(days[1], '2026-10-28', 's2').total, 2); assert.equal(sourceDayChip(days[1], '2026-10-28', 'report').total, 4); assert.equal(sourceDayChip(days[1], '2026-10-28', 'all').total, 6)
  assert.equal(sourceDayChip(days[1], '2026-10-28', 'all').label, 'Yesterday')
  assert.deepEqual(days.map(d => sourceDayChip(d, '2026-10-28', 's2')).filter(c => c.total > 0).map(c => c.day), ['2026-10-27', '2026-10-19'])   // days with none of a kind are hidden
})

test('when a kind has nothing today the latest day it has is offered', () => {
  const days = [{ day: '2026-10-28', total: 3, unseen: 0, s2: 0, report: 3 }, { day: '2026-10-27', total: 6, unseen: 0, s2: 2, report: 4 }, { day: '2026-10-19', total: 7, unseen: 0, s2: 7, report: 0 }]
  assert.deepEqual(latestDayOf(days, 's2', '2026-10-28'), { day: '2026-10-27', count: 2 })
  assert.deepEqual(latestDayOf(days, 'report', '2026-10-28'), { day: '2026-10-27', count: 4 })
  assert.equal(latestDayOf(days, 's2', '2026-10-27') && latestDayOf(days, 's2', '2026-10-27').day, '2026-10-19')
  assert.equal(latestDayOf([{ day: '2026-10-28', s2: 0, report: 1 }], 's2', '2026-10-28'), null); assert.equal(latestDayOf(undefined, 's2'), null)
})

test('each kind has its own layer of dates', () => {
  const days = [{ day: '2026-10-28', s2: 0, report: 3 }, { day: '2026-10-27', s2: 2, report: 4 }, { day: '2026-10-19', s2: 7, report: 0 }]
  assert.deepEqual(daysOfKind(days, 's2').map(d => d.day), ['2026-10-27', '2026-10-19'])
  assert.deepEqual(daysOfKind(days, 'report').map(d => d.day), ['2026-10-28', '2026-10-27'])
  assert.deepEqual(daysOfKind(undefined, 's2'), [])
})

test('marking a day seen for one kind leaves the other kind unseen', () => {
  const st = {
    unseen: [],
    seen: [],
    dayItems: [{ ...s2(9, TODAY), day: TODAY }, { ...rep('news:7', TODAY), day: TODAY }],
    days: [{ day: TODAY, total: 2, unseen: 2, s2: 1, report: 1, s2Unseen: 1, reportUnseen: 1 }],
    unseenCount: 2,
  }
  const a = applyDaySeen(st, TODAY, 'report')
  assert.deepEqual(a.dayItems.map(i => [i.key, i.seen]), [['s2:9', false], ['news:7', true]])
  assert.deepEqual([a.days[0].unseen, a.days[0].s2Unseen, a.days[0].reportUnseen], [1, 1, 0])
  const b = applyDaySeen(st, TODAY, 's2')
  assert.deepEqual([b.days[0].unseen, b.days[0].s2Unseen, b.days[0].reportUnseen], [1, 0, 1])
  const all = applyDaySeen(st, TODAY)
  assert.deepEqual([all.days[0].unseen, all.days[0].s2Unseen, all.days[0].reportUnseen], [0, 0, 0])
  const one = applySeen(st, ['news:7'], TODAY)                                   // one alert: only its own kind's counter moves
  assert.deepEqual([one.days[0].unseen, one.days[0].s2Unseen, one.days[0].reportUnseen], [1, 1, 0])
})
