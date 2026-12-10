import { digestView } from './alertsV41.js'

export const MAX_POPUP_ENTRIES = 4
export const EMPTY_POPUP_HIDE_MS = 5000

/** One popup per sign-in: the key carries the login audit id, which is new on every sign-in (and survives a reload). */
export function loginPopupKey(userId, logId) {
  return `s2.alertPopup.login.${userId}.${logId || 'nolog'}`
}

/**
 * Log rows the analyst has not seen yet: newer than the 'seen' cursor, newest first, capped. `onlyDigests` (v4.1)
 * mirrors what the unread badge counts: the caller's own digests, not the system 'feed stalled' notices.
 */
export function newEntries(log, afterId, { limit = MAX_POPUP_ENTRIES, onlyDigests = false } = {}) {
  const cursor = Number(afterId) || 0
  return (Array.isArray(log) ? log : [])
    .filter(e => Number(e?.id) > cursor && (!onlyDigests || e.kind === 'digest'))
    .sort((a, b) => Number(b.id) - Number(a.id))
    .slice(0, limit)
}

function entryLine(entry, v41) {
  if (v41) {
    const v = digestView(entry)
    return { id: entry.id, title: v.title, line: v.line, band: v.band }
  }
  return { id: entry.id, title: entry.rule_name || 'Alert', line: '', band: null }
}

/** The entries triggered on `today` (a 'YYYY-MM-DD' in the viewer's zone); `dayOf(iso)` gives an entry's day there. */
export function todayEntries(entries, dayOf, today) {
  return (Array.isArray(entries) ? entries : [])
    .filter(e => e?.triggered_at && Number.isFinite(Date.parse(e.triggered_at)) && dayOf(e.triggered_at) === today)
}

/**
 * What the top-right popup shows. `count` is how many alerts it announces and `entries` the rows to list (may be
 * fewer than `count`: capped, or the log could not be read). `reason` is 'login', 'arrived' or 'bell' (the bell
 * announces today's unread; `older` is how many earlier unread alerts are waiting beyond them). `failed` = the
 * alerts could not be read at all.
 */
export function popupModel({ count, entries = [], reason = 'login', v41 = false, older = 0, failed = false }) {
  if (failed) {
    return { tone: 'none', title: 'Could not read alerts', subtitle: 'Try again in a moment.', items: [], more: 0, canView: false, autoHideMs: EMPTY_POPUP_HIDE_MS }
  }
  const n = Math.max(0, Number(count) || 0)
  const olderN = Math.max(0, Number(older) || 0)
  const olderText = `${olderN} older unread alert${olderN === 1 ? '' : 's'} ${olderN === 1 ? 'is' : 'are'} in Alert setting.`
  if (n === 0) {
    const today = reason === 'bell'
    return {
      tone: 'none',
      title: today ? 'No unread alerts today' : 'No new alerts',
      subtitle: olderN > 0 ? olderText : today ? 'You are up to date.' : 'Nothing new since you last viewed your alerts.',
      items: [], more: 0, canView: olderN > 0, autoHideMs: olderN > 0 ? 8000 : EMPTY_POPUP_HIDE_MS,
    }
  }
  const items = entries.map(e => entryLine(e, v41))
  const noun = `alert${n === 1 ? '' : 's'}`
  return {
    tone: 'new',
    title: reason === 'bell' ? `${n} unread ${noun} today` : `${n} new ${noun}`,
    subtitle: reason === 'bell' ? (olderN > 0 ? olderText : 'Not viewed yet.')
      : reason === 'login' ? 'Since you last viewed your alerts.' : 'Just arrived.',
    items,
    more: Math.max(0, n - items.length),
    canView: true,
    autoHideMs: 0,
  }
}

/** True when a new alert popup should appear because the unread count rose (never on the first reading). */
export function countRose(previous, current) {
  return previous !== null && previous !== undefined && Number(current) > Number(previous)
}
