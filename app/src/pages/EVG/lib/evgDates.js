// The date range of the EVG view, in the same terms as the S2 grid's From-To range (S2Grid/lib/dateRange.js): plain
// 'YYYY-MM-DD' IST days, clamped into the days the data covers. Pure helpers; the page owns the state.
import { addDays, normaliseRange } from '../../S2Grid/lib/dateRange.js'
import { isoDayIn } from '../../../lib/dateFormat.js'

const IST = 'Asia/Kolkata'

/** The first and last IST day with events, in the shape dateRange.js calls `meta` ({date_min, date_max}); null until /meta has arrived. */
export function dataDays(meta) {
  if (!meta?.first_seen || !meta?.horizon) return null
  return { date_min: isoDayIn(meta.first_seen, IST), date_max: isoDayIn(meta.horizon, IST) }
}

/** The range the page opens on: the last `n` days of data (3 days is the old 72 h window). */
export function defaultRange(days, n = 3) {
  if (!days) return null
  return normaliseRange(addDays(days.date_max, -(n - 1)), days.date_max, days)
}
