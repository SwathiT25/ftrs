import { useCallback, useEffect, useRef, useState } from 'react'
import { isAbort, s2Get, s2Post, s2Query } from './api'
import { isoDayIn } from '../../lib/dateFormat'
import { DAY_WINDOW, applyDaySeen, applySeen, mergeDaysBySource, mergeSources } from './lib/alertCenter'

const EMPTY = { unseen: [], seen: [], dayItems: [], days: [], unseenCount: 0 }
const LIMIT = 200

/**
 * Data and actions of the notification centre. Two sources feed it: the instability-analysis digests (`ep`, the v4.1 alert
 * routes) and the Report Generator alerts (`ep.report`). The server keeps who has seen what, so the lists agree on every
 * browser. Unseen and Seen hold TODAY only (older alerts are under By date).
 * `unseenTotal` = today's unseen count the page already polls; `onCounts()` asks the page to re-read it after a change.
 */
export function useAlertCenter({ ep, enabled, unseenTotal, onCounts }) {
  const [tab, setTab] = useState('unseen')
  const [data, setData] = useState({ ...EMPTY, unseenCount: unseenTotal || 0 })
  const [status, setStatus] = useState({ unseen: 'idle', seen: 'idle', days: 'idle', day: 'idle' })
  const [selectedDay, setSelectedDay] = useState('')
  const [tz, setTz] = useState('Asia/Kolkata')
  const gen = useRef(0)
  const dayOf = useCallback(iso => isoDayIn(iso, tz), [tz])      // the S2 day of a timestamp, in the zone the server groups by
  const today = isoDayIn(new Date(), tz)

  useEffect(() => { setData(d => ({ ...d, unseenCount: unseenTotal || 0 })) }, [unseenTotal])

  const setSt = (key, value) => setStatus(s => ({ ...s, [key]: value }))

  /** One list from both sources, merged; a source that fails is left out (the other still shows). */
  const fetchItems = useCallback(async ({ state, date }) => {
    const [a, b] = await Promise.allSettled([
      s2Get(`${ep.log}${s2Query({ scope: 'mine', status: state, date, limit: LIMIT })}`),
      ep.report ? s2Get(`${ep.report.feed}${s2Query({ status: state, date, limit: LIMIT })}`) : Promise.resolve({ items: [] }),
    ])
    if (a.status === 'rejected' && b.status === 'rejected') throw a.reason
    return mergeSources(a.status === 'fulfilled' ? a.value?.log : [], b.status === 'fulfilled' ? b.value?.items : [], dayOf)
  }, [ep, dayOf])

  const load = useCallback(async (kind, { day } = {}) => {
    if (!enabled) return
    const mine = ++gen.current
    setSt(kind, 'loading')
    try {
      if (kind === 'days') {
        const [a, b] = await Promise.allSettled([
          s2Get(`${ep.logDays}${s2Query({ days: DAY_WINDOW })}`),
          ep.report ? s2Get(`${ep.report.days}${s2Query({ days: DAY_WINDOW })}`) : Promise.resolve({ days: [] }),
        ])
        if (a.status === 'rejected' && b.status === 'rejected') throw a.reason
        setData(d => ({ ...d, days: mergeDaysBySource(a.value?.days, b.value?.days) }))
        if (a.value?.tz) setTz(a.value.tz)
      } else if (kind === 'day') {
        setData(d => ({ ...d, dayItems: [] }))
        const items = await fetchItems({ state: 'all', date: day })
        setData(d => ({ ...d, dayItems: items }))
      } else {
        const items = await fetchItems({ state: kind, date: today })             // Unseen / Seen: today only
        if (mine !== gen.current && kind !== 'unseen') return
        setData(d => ({ ...d, [kind]: items, ...(kind === 'unseen' ? { unseenCount: items.length } : {}) }))
      }
      setSt(kind, 'done')
    } catch (err) {
      if (!isAbort(err)) setSt(kind, 'error')
    }
  }, [enabled, ep, fetchItems, today])

  /** Opening the centre: refresh Unseen and the day list (Seen and a day load when their session is shown). */
  const refresh = useCallback(() => {
    load('unseen')
    load('days')
    if (tab === 'seen') load('seen')
    if (tab === 'date' && selectedDay) load('day', { day: selectedDay })
  }, [load, tab, selectedDay])

  const selectTab = useCallback(next => {
    setTab(next)
    if (next === 'seen') load('seen')
    if (next === 'unseen') load('unseen')
    if (next === 'date') { load('days'); if (selectedDay) load('day', { day: selectedDay }) }
  }, [load, selectedDay])

  const selectDay = useCallback(day => {
    setSelectedDay(day)
    if (day) load('day', { day })
  }, [load])

  const post = useCallback(async (keys, body, kind) => {
    const s2Ids = keys.filter(k => k.startsWith('s2:')).map(k => Number(k.slice(3)))
    const reportKeys = keys.filter(k => !k.startsWith('s2:'))
    const calls = []
    if (body?.all) {
      if (kind !== 'report') calls.push(s2Post(ep.seen, body))
      if (ep.report && kind !== 's2') calls.push(s2Post(ep.report.seen, body))
    } else {
      if (s2Ids.length) calls.push(s2Post(ep.seen, { ids: s2Ids }))
      if (reportKeys.length && ep.report) calls.push(s2Post(ep.report.seen, { keys: reportKeys }))
    }
    await Promise.all(calls)
  }, [ep])

  /** Mark alerts seen (keys like 's2:12' or 'news:7'). Local lists move at once; the server is told; a failure re-reads. */
  const markSeen = useCallback(async keys => {
    if (!keys.length) return
    setData(d => applySeen(d, keys, today))
    try { await post(keys); onCounts?.() } catch { refresh() }
  }, [post, onCounts, refresh, today])

  /** Mark one whole day seen (today's Unseen list, or a day chosen under By date), optionally only one kind of alert. */
  const markDay = useCallback(async (day, kind) => {
    setData(d => applyDaySeen(d, day, kind))
    try { await post([], { all: true, date: day }, kind); onCounts?.() } catch { refresh() }
  }, [post, onCounts, refresh])

  return { tab, selectTab, data, status, selectedDay, selectDay, tz, today, dayOf, refresh, markSeen, markDay }
}
