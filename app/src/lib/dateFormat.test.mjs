import test from 'node:test'
import assert from 'node:assert/strict'
import {
  convertWallTime, defaultTzFor, describeSchedule, formatClock12, formatDate, formatDateTime, formatTime, from12h,
  getDisplayTz, isoDayIn, setDisplayTz, to12h, tzLabel, tzOffsetMs,
} from './dateFormat.js'

const T = '2026-10-09T08:35:32Z'

test('dates are dd/mm/yyyy and times 24-hour with the zone label', () => {
  setDisplayTz('Asia/Kolkata')
  assert.equal(formatDate(T), '09/10/2026')
  assert.equal(formatDateTime(T), '09/10/2026 14:05 IST')
  assert.equal(formatDateTime(T, undefined, { seconds: true }), '09/10/2026 14:05:32 IST')
  assert.equal(formatTime('2026-10-09T15:00:00Z'), '20:30 IST') // never 08:30 pm
  assert.equal(formatDateTime(T, 'UTC'), '09/10/2026 08:35 UTC')
})

test('a calendar day is reformatted, never shifted by a zone', () => {
  setDisplayTz('America/Los_Angeles')
  assert.equal(formatDate('2026-10-09'), '09/10/2026')
  setDisplayTz('Asia/Kolkata')
})

test('formatters follow the module zone set by the provider', () => {
  setDisplayTz('UTC')
  assert.equal(getDisplayTz(), 'UTC')
  assert.equal(formatDateTime(T), '09/10/2026 08:35 UTC')
  setDisplayTz(null)
  assert.equal(getDisplayTz(), 'UTC') // the platform default
})

test('empty and invalid values', () => {
  assert.equal(formatDate(null), '—')
  assert.equal(formatDateTime('', undefined, { fallback: 'never' }), 'never')
  assert.equal(formatDateTime('not a date'), 'not a date')
})

test('alert schedules keep their own zone and are shown converted', () => {
  assert.equal(convertWallTime('09:00', 'Asia/Kolkata', 'UTC', new Date(T)), '03:30')
  assert.equal(convertWallTime('00:15', 'Asia/Kolkata', 'UTC', new Date(T)), '18:45')
  assert.equal(describeSchedule(['09:00', '15:00'], 'Asia/Kolkata', 'Asia/Kolkata'), '09:00, 15:00 IST')
  assert.equal(describeSchedule(['09:00'], 'Asia/Kolkata', 'UTC'), '03:30 UTC (set as 09:00 IST)')
})

test('zone helpers', () => {
  assert.equal(tzLabel('Asia/Kolkata'), 'IST')
  assert.equal(tzLabel('UTC'), 'UTC')
  assert.equal(tzOffsetMs('Asia/Kolkata', new Date(T)), 19_800_000)
  assert.equal(isoDayIn('2026-10-09T20:00:00Z', 'Asia/Kolkata'), '2026-10-10')
})

test('IST is the default zone for the Report Generator and the S2 Grid only', () => {
  assert.equal(defaultTzFor('summarizer'), 'Asia/Kolkata')
  assert.equal(defaultTzFor('instability'), 'Asia/Kolkata')
  assert.equal(defaultTzFor('adsb-data'), 'UTC')
  assert.equal(defaultTzFor('translator'), 'UTC')
  assert.equal(defaultTzFor(undefined), 'UTC')
})

test('an IST midnight is named by its IST day, not the UTC date of its start instant', () => {
  assert.equal(isoDayIn('2026-10-17T18:30:00Z', 'Asia/Kolkata'), '2026-10-18')
  assert.equal(isoDayIn('2026-10-17T18:30:00Z', 'UTC'), '2026-10-17')
})

test('12-hour clock: midnight and noon are 12 AM and 12 PM, and every minute round-trips', () => {
  assert.deepEqual(to12h('00:00'), { hour: 12, minute: 0, period: 'AM' })
  assert.deepEqual(to12h('00:30'), { hour: 12, minute: 30, period: 'AM' })
  assert.deepEqual(to12h('11:49'), { hour: 11, minute: 49, period: 'AM' })
  assert.deepEqual(to12h('12:00'), { hour: 12, minute: 0, period: 'PM' })
  assert.deepEqual(to12h('13:05'), { hour: 1, minute: 5, period: 'PM' })
  assert.deepEqual(to12h('23:59'), { hour: 11, minute: 59, period: 'PM' })
  assert.equal(from12h(12, 0, 'AM'), '00:00')
  assert.equal(from12h(12, 0, 'PM'), '12:00')
  assert.equal(from12h(1, 5, 'PM'), '13:05')
  assert.equal(from12h(11, 49, 'AM'), '11:49')
  for (let h = 0; h < 24; h++) {
    for (const m of [0, 1, 9, 30, 59]) {
      const v = `${String(h).padStart(2, '0')}:${String(m).padStart(2, '0')}`
      const p = to12h(v)
      assert.equal(from12h(p.hour, p.minute, p.period), v)
    }
  }
})

test('12-hour clock: bad input is not a time', () => {
  for (const bad of ['', null, undefined, '24:00', '12:60', 'noon', '7', '12:5']) assert.equal(to12h(bad), null)
  assert.equal(formatClock12('noon'), 'noon')
})

test('formatClock12 reads like a clock face', () => {
  assert.equal(formatClock12('00:00'), '12:00 AM')
  assert.equal(formatClock12('09:05'), '9:05 AM')
  assert.equal(formatClock12('12:00'), '12:00 PM')
  assert.equal(formatClock12('18:30'), '6:30 PM')
})

test('describeSchedule can read in 12-hour form; the default stays 24-hour', () => {
  assert.equal(describeSchedule(['11:49'], 'Asia/Kolkata', 'Asia/Kolkata'), '11:49 IST')
  assert.equal(describeSchedule(['11:49', '18:30'], 'Asia/Kolkata', 'Asia/Kolkata', { hour12: true }), '11:49 AM, 6:30 PM IST')
  assert.equal(describeSchedule(['09:00'], 'Asia/Kolkata', 'UTC', { hour12: true }), '3:30 AM UTC (set as 9:00 AM IST)')
  assert.equal(describeSchedule([], 'Asia/Kolkata', 'UTC', { hour12: true }), '—')
})
