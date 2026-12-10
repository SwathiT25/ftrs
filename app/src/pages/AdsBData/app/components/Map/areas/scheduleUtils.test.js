import test from 'node:test'
import assert from 'node:assert/strict'
import { describeSchedule, scheduleToBody, scheduleFromArea, scheduleIsOver, rangeDates, isoPlus } from './scheduleUtils.js'

const FEEDBACK = { dates: ['2026-10-20', '2026-10-21'], start: '10:00', end: '13:00', tz: 'IST' }

test('the customer example reads the way the alert e-mail does', () => {
  assert.equal(describeSchedule(FEEDBACK), '20/10/2026 – 21/10/2026, 10:00–13:00 IST')
  assert.equal(describeSchedule({ ...FEEDBACK, start: '', end: '' }), '20/10/2026 – 21/10/2026, whole days (IST)')
  assert.equal(describeSchedule({ ...FEEDBACK, dates: ['2026-10-20', '2026-10-21', '2026-10-23'] }), '20/10/2026 – 21/10/2026, 23/10/2026, 10:00–13:00 IST')
  assert.equal(describeSchedule(null), 'always active')
})

test('the form is turned into the API body, or refused with a plain message', () => {
  assert.deepEqual(scheduleToBody({ ...FEEDBACK, dates: ['2026-10-21', '2026-10-20'] }), { dates: ['2026-10-20', '2026-10-21'], start: '10:00', end: '13:00', tz: 'IST' })
  assert.deepEqual(scheduleToBody({ dates: ['2026-10-20'], start: '', end: '', tz: 'UTC' }), { dates: ['2026-10-20'], start: null, end: null, tz: 'UTC' })
  assert.equal(scheduleToBody(null), null)
  assert.throws(() => scheduleToBody({ dates: [], start: '', end: '', tz: 'IST' }), /at least one effective date/)
  assert.throws(() => scheduleToBody({ dates: ['2026-10-20'], start: '10:00', end: '', tz: 'IST' }), /both a start and an end/)
  assert.throws(() => scheduleToBody({ dates: ['2026-10-20'], start: '10:00', end: '10:00', tz: 'IST' }), /same/)
})

test('an API area becomes form state and back', () => {
  assert.equal(scheduleFromArea({ schedule: null }), null)
  assert.deepEqual(scheduleFromArea({ schedule: { dates: ['2026-10-20'], start: null, end: null, tz: 'IST' } }), { dates: ['2026-10-20'], start: '', end: '', tz: 'IST' })
})

test('dates are listed from a range and a day is added across month ends', () => {
  assert.deepEqual(rangeDates('2026-10-30', '2026-11-02'), ['2026-10-30', '2026-10-31', '2026-11-01', '2026-11-02'])
  assert.deepEqual(rangeDates('2026-10-22', '2026-10-20'), [])
  assert.equal(isoPlus('2026-12-31', 1), '2027-01-01')
})

test('"already over" follows the zone: 13:00 IST on the last date is 07:30 UTC', () => {
  assert.equal(scheduleIsOver(FEEDBACK, new Date('2026-10-21T07:29:00Z')), false)
  assert.equal(scheduleIsOver(FEEDBACK, new Date('2026-10-21T07:30:00Z')), true)
  assert.equal(scheduleIsOver({ dates: ['2026-10-21'], start: '', end: '', tz: 'IST' }, new Date('2026-10-21T18:29:00Z')), false)   // whole day: until 23:59 IST
  assert.equal(scheduleIsOver({ dates: ['2026-10-21'], start: '', end: '', tz: 'IST' }, new Date('2026-10-21T18:30:00Z')), true)
  assert.equal(scheduleIsOver({ dates: ['2026-10-20'], start: '22:00', end: '02:00', tz: 'UTC' }, new Date('2026-10-21T01:59:00Z')), false)  // past midnight
  assert.equal(scheduleIsOver({ dates: ['2026-10-20'], start: '22:00', end: '02:00', tz: 'UTC' }, new Date('2026-10-21T02:00:00Z')), true)
  assert.equal(scheduleIsOver(null), false)
})
