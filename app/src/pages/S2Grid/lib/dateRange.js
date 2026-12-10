// The From-To date range of the S2 grid (taxonomy v4.1). One range drives the map, the left-panel counts and every
// Metrics tile and chart. Days are plain 'YYYY-MM-DD' strings (S2 days, see CLAUDE.md "Dates and time zones"), so every
// helper here is string/UTC arithmetic with no time zone in it. All of them are pure.
import { formatDate } from '../../../lib/dateFormat.js'

/** The longest range one request may cover; the same cap the backend applies (service_v41.MAX_RANGE_DAYS). */
export const MAX_RANGE_DAYS = 92

/** Days covered by each Metrics preset button, keyed like the backend's old SPANS (the labels live in S2MetricsPanel). */
export const PRESET_DAYS = { '1d': 1, '7d': 7, '14d': 14, '21d': 21, '1m': 30, '2m': 60, '3m': 90 }

const DAY = /^\d{4}-\d{2}-\d{2}$/
const MS_DAY = 86400000

const toMs = day => Date.parse(`${day}T00:00:00Z`)
const fromMs = ms => new Date(ms).toISOString().slice(0, 10)

export function isDay(value) {
  return typeof value === 'string' && DAY.test(value) && !Number.isNaN(toMs(value))
}

export function addDays(day, delta) {
  return fromMs(toMs(day) + delta * MS_DAY)
}

/** Number of days in the range, both ends included (a single day is 1). */
export function rangeDays(from, to) {
  return Math.round((toMs(to) - toMs(from)) / MS_DAY) + 1
}

/**
 * A valid range from whatever the user typed: reversed ends are swapped, an empty end becomes the other end, both are
 * clamped into the loaded data window (`meta.date_min` / `meta.date_max`), and a range over MAX_RANGE_DAYS keeps its end
 * and loses its oldest days. Returns null when neither end is a day.
 */
export function normaliseRange(from, to, meta) {
  let lo = isDay(from) ? from : null
  let hi = isDay(to) ? to : null
  if (!lo && !hi) return null
  lo = lo || hi
  hi = hi || lo
  if (lo > hi) [lo, hi] = [hi, lo]
  const min = meta?.date_min, max = meta?.date_max
  if (max && hi > max) hi = max
  if (min && hi < min) hi = min
  if (min && lo < min) lo = min
  if (max && lo > max) lo = max
  if (lo > hi) lo = hi
  if (rangeDays(lo, hi) > MAX_RANGE_DAYS) lo = addDays(hi, -(MAX_RANGE_DAYS - 1))
  return { from: lo, to: hi }
}

/** The range a Metrics preset button stands for: that many days ending on `to` (never before the first data day). */
export function presetRange(key, to, meta) {
  const days = PRESET_DAYS[key]
  if (!days || !isDay(to)) return null
  return normaliseRange(addDays(to, -(days - 1)), to, meta)
}

/** Which preset button matches the current range, or '' for a custom range. A range clipped by the first data day still matches. */
export function activePreset(from, to, meta) {
  if (!isDay(from) || !isDay(to)) return ''
  for (const key of Object.keys(PRESET_DAYS)) {
    const want = presetRange(key, to, meta)
    if (want && want.from === from) return key
  }
  return ''
}

/**
 * The range one step earlier (dir -1) or later (dir +1): a single day moves by one day, a longer range by its own length
 * so consecutive steps tile the calendar. Null when the step would leave the loaded data window (the arrows stop there).
 */
export function shiftRange(from, to, dir, meta) {
  if (!isDay(from) || !isDay(to)) return null
  const step = rangeDays(from, to) * (dir < 0 ? -1 : 1)
  const next = { from: addDays(from, step), to: addDays(to, step) }
  if (meta?.date_min && next.to < meta.date_min) return null
  if (meta?.date_max && next.from > meta.date_max) return null
  return normaliseRange(next.from, next.to, meta)
}

/** 'dd/mm/yyyy' for one day, 'dd/mm/yyyy → dd/mm/yyyy · N days' for a range. */
export function rangeLabel(from, to) {
  if (!isDay(from) && !isDay(to)) return 'not selected'
  const lo = isDay(from) ? from : to
  const hi = isDay(to) ? to : lo
  if (lo === hi) return formatDate(lo)
  return `${formatDate(lo)} → ${formatDate(hi)} · ${rangeDays(lo, hi)} days`
}
