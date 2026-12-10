import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { S2_ALERTS_V41, S2_ENDPOINTS, S2_REPORT_ALERTS, isAbort, s2Get, s2Query } from './api'
import { useAlertCenter } from './useAlertCenter'
import { useAuth } from '../../auth/AuthContext'
import { requestUnreadCount } from '../../lib/s2UnreadCount'
import { MAX_POPUP_ENTRIES, countRose, loginPopupKey, newEntries, popupModel, todayEntries } from './lib/alertPopup'
import { isoDayIn } from '../../lib/dateFormat'

/** The unread entries that were triggered today, by the day the clock shows (the module's display zone). */
const todayOf = entries => todayEntries(entries, iso => isoDayIn(iso), isoDayIn(new Date()))

// The two alert systems number their log rows independently, so each keeps its own 'seen' cursor.
export function alertSeenCursorKey(userId, v41 = false) { return `${v41 ? 's2.alerts41' : 's2.alerts'}.lastSeen.${userId}` }

export function readSeenCursor(key) {
  try {
    const value = Number(localStorage.getItem(key))
    return Number.isSafeInteger(value) && value > 0 ? value : 0
  } catch { return 0 }
}

/** The unread reading: the instability alerts' count plus (v4.1) the Report Generator alerts', so the badge and the centre
 * count both kinds. A Report Generator service that cannot be reached leaves the instability count as it is. */
async function readUnread(ep, afterId) {
  const r = await requestUnreadCount(s2Get, `${ep.unread}${s2Query({ after_id: afterId })}`)
  if (!r || !ep.report) return r
  try {
    const rep = await s2Get(ep.report.unread)
    return { ...r, count: r.count + (Number(rep?.count) || 0), today: (r.today ?? 0) + (Number(rep?.today) || 0) }
  } catch { return r }
}

/**
 * The notification half of the alert system: the unread count behind the bell, the login popup, the 30 s poll, and the
 * Unseen / Seen / By date centre. It was part of S2Grid's `useAlerts`; it lives on its own so InstabilityPage can own it
 * and the bell, popup and centre keep working whichever data source (EVG or Classic GDELT) the dashboard shows.
 *
 * `panelOpenRef` is set by the rule builder (S2Grid) and only matters to the retired thematic alerts, which pause their
 * poll while the settings panel is open.
 */
export function useAlertNotifications({ v41 = false, ready = true } = {}) {
  const { user } = useAuth()
  // Endpoints per alert system. The two never mix: v4.1 rules, log, cursor and recipients are served from their own
  // /alerts41/* routes, which keep their state in a separate schema from the thematic rules.
  const ep = useMemo(() => (v41
    ? { ...S2_ALERTS_V41, tempRecipients: null, report: S2_REPORT_ALERTS }
    : {
        users: S2_ENDPOINTS.alertUsers, tempRecipients: S2_ENDPOINTS.alertTempRecipients, rules: S2_ENDPOINTS.alertRules,
        ruleDelete: S2_ENDPOINTS.alertRuleDelete, log: S2_ENDPOINTS.alertLog, unread: S2_ENDPOINTS.alertUnreadCount,
        test: S2_ENDPOINTS.alertTest,
      }), [v41])
  const ownerRef = useRef(user?.id)
  ownerRef.current = user?.id
  const ownerGenerationRef = useRef(0)
  const requestGuard = useCallback(() => {
    const owner = user?.id, generation = ownerGenerationRef.current
    return () => Boolean(owner) && ownerRef.current === owner && ownerGenerationRef.current === generation
  }, [user?.id])
  const panelOpenRef = useRef(false)
  const [unreadCount, setUnreadCount] = useState(0)
  const [unreadError, setUnreadError] = useState(false)
  const [popup, setPopup] = useState(null)   // the top-right alert notice: at sign-in and when new alerts arrive
  const [todayUnread, setTodayUnread] = useState(null)   // unread alerts triggered today (null = not known yet)
  const [center, setCenter] = useState({ open: false, reason: 'bell' })   // v4.1: the Unseen / Seen / By date notification centre
  const lastCountRef = useRef(null)
  const unreadEntriesRef = useRef({ key: '', entries: [] })
  const seenCursorKey = alertSeenCursorKey(user?.id ?? 'unknown', v41)

  useEffect(() => {
    ownerGenerationRef.current += 1
    setUnreadCount(0)
    setUnreadError(false)
    setPopup(null)
    setCenter({ open: false, reason: 'bell' })
    setTodayUnread(null)
    lastCountRef.current = null
    unreadEntriesRef.current = { key: '', entries: [] }
    return () => { ownerGenerationRef.current += 1 }
  }, [user?.id])

  // v4.1: seen / unseen live on the account (alerts_v41.log_reads). The badge, today's count and the centre all read them.
  const refreshUnread = useCallback(async () => {
    if (!user?.id || !ep.unread) return
    const isCurrent = requestGuard()
    const result = await readUnread(ep, 0)
    if (!result || !isCurrent()) return
    setUnreadCount(result.count)
    setUnreadError(false)
    setTodayUnread(result.today ?? 0)
    lastCountRef.current = result.today ?? result.count
  }, [user?.id, ep, requestGuard])
  const centerHook = useAlertCenter({ ep, enabled: v41, unseenTotal: todayUnread ?? 0, onCounts: refreshUnread })
  const centerRefreshRef = useRef(centerHook.refresh)
  useEffect(() => { centerRefreshRef.current = centerHook.refresh }, [centerHook.refresh])
  const openCenter = useCallback(reason => setCenter(c => (c.open ? { ...c, reason: c.reason } : { open: true, reason })), [])
  const closeCenter = useCallback(() => setCenter(c => ({ ...c, open: false })), [])

  // The top-right notice. The list comes from the same slice the badge counts: the caller's own digests newer than
  // this browser's cursor (scope=mine, after_id), so "N new alerts" and the rows under it agree even for an admin.
  const loadUnreadEntries = useCallback(async (count, afterId) => {
    if (count === 0) return []
    const key = `${afterId}:${count}`   // the log is only re-read when the cursor or the count moved
    if (unreadEntriesRef.current.key === key) return unreadEntriesRef.current.entries
    const url = v41 ? `${ep.log}${s2Query({ scope: 'mine', after_id: afterId, limit: 200 })}` : ep.log
    const payload = await s2Get(url)
    const entries = newEntries(payload?.log, afterId, { limit: 200, onlyDigests: v41 })
    unreadEntriesRef.current = { key, entries }
    return entries
  }, [v41, ep])

  const showPopupFor = useCallback(async (count, afterId, reason, isCurrent) => {
    let entries = []
    let loaded = count === 0
    if (count > 0) {
      try { entries = await loadUnreadEntries(count, afterId); loaded = true } catch { /* the count alone is still worth showing */ }
    }
    if (!isCurrent()) return
    const today = todayOf(entries)
    if (loaded) setTodayUnread(today.length)
    if (reason === 'bell') {
      setPopup(popupModel(loaded
        ? { count: today.length, entries: today.slice(0, MAX_POPUP_ENTRIES), reason, older: Math.max(0, count - today.length), v41 }
        : { failed: true, reason }))
    } else {
      setPopup(popupModel({ count, entries: entries.slice(0, MAX_POPUP_ENTRIES), reason, v41 }))
    }
  }, [v41, loadUnreadEntries])
  const showPopupRef = useRef(showPopupFor)
  useEffect(() => { showPopupRef.current = showPopupFor }, [showPopupFor])

  // Once per sign-in (the login audit id changes every time), as soon as the alert system is known.
  const loginPopupDone = useRef(null)
  useEffect(() => {
    if (!user?.id || !ep.unread || !ready) return undefined
    let logId = null
    try { logId = localStorage.getItem('intel_ops_log_id') } catch { /* storage may be unavailable */ }
    const key = loginPopupKey(`${v41 ? 'v41' : 'v1'}.${user.id}`, logId)
    if (loginPopupDone.current === key) return undefined
    try { if (localStorage.getItem(key)) { loginPopupDone.current = key; return undefined } } catch { /* show it anyway */ }
    loginPopupDone.current = key
    const isCurrent = requestGuard()
    const afterId = v41 ? 0 : readSeenCursor(seenCursorKey)
    readUnread(ep, afterId).then(result => {
      if (!result || !isCurrent()) { loginPopupDone.current = null; return }   // not shown: try again on the next run
      try { localStorage.setItem(key, '1') } catch { /* storage may be unavailable */ }
      lastCountRef.current = v41 ? (result.today ?? result.count) : result.count
      if (v41) {
        setUnreadCount(result.count)
        setTodayUnread(result.today ?? 0)
        if ((result.today ?? 0) > 0) openCenter('login')   // only when today has something unseen
      } else showPopupFor(result.count, afterId, 'login', isCurrent)
    })
    return undefined
  }, [user?.id, ep, ready, v41, seenCursorKey, requestGuard, showPopupFor, openCenter])

  useEffect(() => {
    if (!user?.id || !ep.unread || !ready) return undefined
    let active = true
    let inFlight = false
    let timer
    const isCurrent = requestGuard()
    const poll = async () => {
      if (inFlight) return
      inFlight = true
      if (document.visibilityState === 'visible' && (v41 || !panelOpenRef.current)) {
        try {
          const afterId = v41 ? 0 : readSeenCursor(seenCursorKey)
          const result = await readUnread(ep, afterId)
          if (active && isCurrent() && result) {
            setUnreadCount(result.count)
            setUnreadError(false)
            const rose = countRose(lastCountRef.current, v41 ? (result.today ?? result.count) : result.count)
            if (v41) {
              setTodayUnread(result.today ?? 0)
              if (rose) { openCenter('arrived'); centerRefreshRef.current?.() }
            } else {
              if (rose) showPopupRef.current?.(result.count, afterId, 'arrived', isCurrent)
              if (result.count === 0) setTodayUnread(0)
              else loadUnreadEntries(result.count, afterId).then(es => { if (active && isCurrent()) setTodayUnread(todayOf(es).length) }).catch(() => {})
            }
            lastCountRef.current = v41 ? (result.today ?? result.count) : result.count
          }
          if (active && isCurrent() && !result) setUnreadError(true)
        } catch (err) {
          if (!isAbort(err)) console.warn('Unable to refresh S2 alert count:', err)
        }
      }
      inFlight = false
      if (active) timer = window.setTimeout(poll, 30000)
    }
    const onVisibility = () => {
      window.clearTimeout(timer)
      if (document.visibilityState === 'visible' && (v41 || !panelOpenRef.current)) poll()
    }
    poll()
    document.addEventListener('visibilitychange', onVisibility)
    return () => {
      active = false
      window.clearTimeout(timer)
      document.removeEventListener('visibilitychange', onVisibility)
    }
  }, [user?.id, seenCursorKey, requestGuard, ep, ready, loadUnreadEntries, v41, openCenter])

  // Thematic only: opening the settings panel marks everything seen (v4.1 never does; opening an alert does).
  const markPanelOpened = useCallback(async () => {
    if (!user?.id || v41) return
    const isCurrent = requestGuard()
    const result = await requestUnreadCount(
      s2Get,
      `${ep.unread}${s2Query({ after_id: readSeenCursor(seenCursorKey) })}`,
    )
    if (!isCurrent()) return
    if (!result) { setUnreadError(true); return }
    setUnreadError(false)
    try { localStorage.setItem(seenCursorKey, String(result.maxId)) } catch { /* storage may be unavailable */ }
    setUnreadCount(0)
    lastCountRef.current = 0   // the badge restarts from 0, so the next rise is detected from here
    setTodayUnread(0)
    unreadEntriesRef.current = { key: '', entries: [] }
    setPopup(null)
  }, [user?.id, seenCursorKey, requestGuard, ep, v41])

  // The top-bar bell: a fresh unread reading, then today's unread alerts in the popup (pressing it again closes it).
  const onBellClick = useCallback(async () => {
    if (v41) {                                       // the notification centre: pressing the bell again closes it
      if (center.open) closeCenter()
      else { setCenter({ open: true, reason: 'bell' }); refreshUnread() }
      return
    }
    if (popup) { setPopup(null); return }
    if (!user?.id || !ep.unread) return
    const isCurrent = requestGuard()
    const afterId = readSeenCursor(seenCursorKey)
    const result = await requestUnreadCount(s2Get, `${ep.unread}${s2Query({ after_id: afterId })}`)
    if (!isCurrent()) return
    if (result) { setUnreadCount(result.count); lastCountRef.current = result.count }
    showPopupFor(result ? result.count : unreadCount, afterId, 'bell', isCurrent)
  }, [v41, center.open, closeCenter, refreshUnread, popup, user?.id, ep, requestGuard, seenCursorKey, unreadCount, showPopupFor])

  const onDismissPopup = useCallback(() => setPopup(null), [])

  return {
    v41, ep, requestGuard, seenCursorKey, panelOpenRef,
    unreadCount, unreadError, popup, todayUnread, center, centerHook,
    openCenter, closeCenter, refreshUnread, markPanelOpened, onBellClick, onDismissPopup,
  }
}
