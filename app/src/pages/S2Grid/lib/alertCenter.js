// Pure helpers for the notification centre (the top-right panel with the Unseen / Seen / By date sessions).
// Two kinds of notification share it: instability-analysis digests (kind 's2') and Report Generator alerts (kind 'report',
// the News and Social alert-session runs). The server owns which ones an account has seen; this file only shapes lists
// and counts. Unseen and Seen show TODAY only: older alerts live under By date. Tested in alertCenter.test.js.

export const CENTER_TABS = [
  { id: 'unseen', label: 'Unseen' },
  { id: 'seen', label: 'Seen' },
  { id: 'date', label: 'By date' },
]
export const DAY_WINDOW = 30
export const EMPTY_HIDE_MS = 6000

const byTimeDesc = (a, b) => (Date.parse(b.time) || 0) - (Date.parse(a.time) || 0) || String(b.key).localeCompare(String(a.key))

/** A centre item from an instability digest row (the /alerts41/log shape). */
export function fromS2(row) {
  return { key: `s2:${row.id}`, kind: 's2', id: row.id, time: row.triggered_at, seen: row.seen !== false, day: row.day || null, raw: row }
}

/** A centre item from a Report Generator alert (the /report-alerts/feed shape). */
export function fromReport(item) {
  return { key: item.key, kind: 'report', id: item.run_id, source: item.source, time: item.run_at, seen: item.seen !== false, day: item.day || null, raw: item }
}

/** Give each item its day (YYYY-MM-DD in the S2 zone) when the server did not, so day counters can follow a mark-seen. */
export function withDay(items, dayOf) {
  return (items || []).map(i => ({ ...i, day: i.day || (i.time ? dayOf(i.time) : null) }))
}

/** Merge lists of items: newest first, no duplicates by key. */
export function mergeItems(...lists) {
  const seen = new Set()
  const out = []
  for (const list of lists) for (const i of list || []) if (!seen.has(i.key)) { seen.add(i.key); out.push(i) }
  return out.sort(byTimeDesc)
}

export const SOURCES = [
  { id: 'all', label: 'All' },
  { id: 's2', label: 'Instability analysis' },
  { id: 'report', label: 'Report generator' },
]

/** One merged list from the two sources' raw replies: instability digests (rows of /alerts41/log; system notices are
 * dropped) and Report Generator alerts (items of /report-alerts/feed), newest first, each with its S2 day. */
export function mergeSources(s2Rows, reportItems, dayOf) {
  const digests = (s2Rows || []).filter(r => r && r.kind === 'digest').map(fromS2)
  return withDay(mergeItems(digests, (reportItems || []).map(fromReport)), dayOf)
}

/** How many of each kind a list holds: { all, s2, report }. */
export function countBySource(items) {
  const list = items || []
  const s2 = list.filter(i => i.kind === 's2').length
  return { all: list.length, s2, report: list.length - s2 }
}

/** The list narrowed to one kind ('all' keeps everything). */
export function filterSource(items, source) {
  return source === 's2' || source === 'report' ? (items || []).filter(i => i.kind === source) : (items || [])
}

/** The per-day summaries of the two sources side by side: { day, total, unseen, s2, report }, newest day first. */
export function mergeDaysBySource(s2Days, reportDays) {
  const by = {}
  const add = (list, kind) => {
    for (const d of list || []) {
      const e = by[d.day] || (by[d.day] = { day: d.day, total: 0, unseen: 0, s2: 0, report: 0, s2Unseen: 0, reportUnseen: 0 })
      e.total += Number(d.total) || 0
      e.unseen += Number(d.unseen) || 0
      e[kind] += Number(d.total) || 0
      e[`${kind}Unseen`] += Number(d.unseen) || 0
    }
  }
  add(s2Days, 's2')
  add(reportDays, 'report')
  return Object.values(by).sort((a, b) => b.day.localeCompare(a.day))
}

/** The most recent day (that is not `exceptDay`) on which this kind of alert exists, with its count: where to look when a
 * kind has nothing today. null when there is none. */
export function latestDayOf(days, kind, exceptDay) {
  const hit = (days || []).find(d => d.day !== exceptDay && Number(d[kind]) > 0)
  return hit ? { day: hit.day, count: hit[kind] } : null
}

/** A day chip for one source filter: its count for that kind (hidden at 0 for a kind), the unseen flag as before. */
export function sourceDayChip(entry, todayIso, source) {
  const total = source === 's2' ? entry.s2 : source === 'report' ? entry.report : entry.total
  const unseen = source === 's2' ? entry.s2Unseen : source === 'report' ? entry.reportUnseen : entry.unseen
  return { ...dayChip(entry, todayIso), total: Number(total) || 0, unseen: Number(unseen) || 0 }
}

/** The days that have alerts of one kind, newest first (the date layer under a kind). */
export function daysOfKind(days, kind) {
  return (days || []).filter(d => Number(d[kind]) > 0)
}

/** Add up the per-day summaries of the two sources; newest day first. */
export function mergeDays(...lists) {
  const by = {}
  for (const list of lists) {
    for (const d of list || []) {
      const e = by[d.day] || (by[d.day] = { day: d.day, total: 0, unseen: 0 })
      e.total += Number(d.total) || 0
      e.unseen += Number(d.unseen) || 0
    }
  }
  return Object.values(by).sort((a, b) => b.day.localeCompare(a.day))
}

/** 'YYYY-MM-DD' -> 'dd/mm/yyyy' (the platform's date format) without going through a Date, so no zone can shift the day. */
export function dayLabel(day) {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(String(day || ''))
  return m ? `${m[3]}/${m[2]}/${m[1]}` : String(day || '')
}

/** 'Today' / 'Yesterday' / dd/mm/yyyy, given today's day in the same zone as `day`. */
export function relativeDay(day, todayIso) {
  if (!day) return ''
  if (day === todayIso) return 'Today'
  const t = Date.parse(`${todayIso}T00:00:00Z`)
  const d = Date.parse(`${day}T00:00:00Z`)
  if (Number.isFinite(t) && Number.isFinite(d) && Math.round((t - d) / 86400000) === 1) return 'Yesterday'
  return dayLabel(day)
}

/**
 * Mark items seen in every list: they leave Unseen, join Seen (only when they are today's: older ones live under By date),
 * turn `seen` in the day list, and the day counters and today's unseen count follow.
 * `state` = { unseen, seen, dayItems, days, unseenCount }; `keys` = item keys; returns a new state.
 */
export function applySeen(state, keys, todayIso) {
  const mark = new Set(keys)
  const fresh = [...state.unseen, ...state.dayItems].filter(i => mark.has(i.key) && i.seen === false)
  const dayHits = {}
  for (const i of new Map(fresh.map(x => [x.key, x])).values()) {
    if (!i.day) continue
    const h = dayHits[i.day] || (dayHits[i.day] = { s2: 0, report: 0 })
    h[i.kind === 's2' ? 's2' : 'report'] += 1
  }
  const moved = state.unseen.filter(i => mark.has(i.key)).map(i => ({ ...i, seen: true }))
  return {
    ...state,
    unseen: state.unseen.filter(i => !mark.has(i.key)),
    seen: mergeItems(state.seen, moved.filter(i => !todayIso || i.day === todayIso)),
    dayItems: state.dayItems.map(i => (mark.has(i.key) ? { ...i, seen: true } : i)),
    days: state.days.map(d => {
      const h = dayHits[d.day]
      if (!h) return d
      return { ...d, unseen: Math.max(0, d.unseen - h.s2 - h.report), s2Unseen: Math.max(0, (d.s2Unseen ?? 0) - h.s2), reportUnseen: Math.max(0, (d.reportUnseen ?? 0) - h.report) }
    }),
    unseenCount: Math.max(0, (state.unseenCount ?? state.unseen.length) - moved.filter(i => !todayIso || i.day === todayIso).length),
  }
}

/** Everything of one day seen (today's Unseen list, or a day under By date), optionally only one kind ('s2' / 'report'):
 * those items move to Seen and that day's counters for the kind go to 0. */
export function applyDaySeen(state, day, kind) {
  const inKind = i => !kind || i.kind === kind
  const keys = [...state.unseen, ...state.dayItems].filter(i => i.day === day && i.seen === false && inKind(i)).map(i => i.key)
  const next = applySeen(state, keys, day)
  return {
    ...next,
    days: next.days.map(d => {
      if (d.day !== day) return d
      const s2Unseen = !kind || kind === 's2' ? 0 : d.s2Unseen ?? 0
      const reportUnseen = !kind || kind === 'report' ? 0 : d.reportUnseen ?? 0
      return { ...d, s2Unseen, reportUnseen, unseen: kind ? s2Unseen + reportUnseen : 0 }
    }),
  }
}

/** The line under the centre's title: what is waiting today. */
export function centerSubtitle(unseenCount) {
  const n = Number(unseenCount) || 0
  return n === 0 ? 'You are up to date today.' : `${n} unseen alert${n === 1 ? '' : 's'} today`
}

/** True when the centre should close itself: it opened on its own (sign-in / new alert) with nothing unseen, and the
 * person has not touched it. A centre opened by the bell, or with unseen alerts, stays until closed. */
export function shouldAutoHide({ reason, unseenCount, touched }) {
  return reason !== 'bell' && Number(unseenCount) === 0 && !touched
}

/** The chip text for one day: "Today · 3" with a flag when some are unseen. */
export function dayChip(entry, todayIso) {
  return { day: entry.day, label: relativeDay(entry.day, todayIso), total: entry.total, unseen: entry.unseen }
}

/** Which map day an event belongs to: the S2 day of its event time (the day the map's date control uses). */
export function eventDay(item, dayOf) {
  return item?.event_time ? dayOf(item.event_time) : null
}

/** Where an event click should take the map: its place, its cell, the day to show and the event to track. */
export function trackTarget(item, dayOf) {
  const lat = Number(item?.lat), lon = Number(item?.lon)
  if (!Number.isFinite(lat) || !Number.isFinite(lon)) return null
  return { lat, lon, cell_token: item.cell_token || null, day: eventDay(item, dayOf), globaleventid: item.globaleventid ?? null, place: item.place || '', band: item.band || null, w: item.w ?? null }
}

/** What to tell the person when an old event's day cannot be shown ('' when it can): the map only holds a window of days. */
export function trackProblem(day, meta) {
  if (!day) return ''
  const lo = meta?.date_min, hi = meta?.date_max
  if ((lo && day < lo) || (hi && day > hi)) return `The map has no data for ${dayLabel(day)} (it holds ${lo ? dayLabel(lo) : '…'} to ${hi ? dayLabel(hi) : '…'}).`
  return ''
}
