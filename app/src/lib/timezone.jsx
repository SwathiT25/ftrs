// Per-module display time zone (Keshav, 2026-10-09; default UTC, IST for the Report Generator and S2 Grid). Each user picks a zone per module; it only
// changes how times are SHOWN in that module. Anything with its own zone -- an alert's schedule,
// the daily digest's send time -- keeps the zone it was set in and is converted for display.
// Stored per account in localStorage: a display preference, not data.
import { createContext, useCallback, useContext, useMemo, useState } from 'react'
import { useLocation } from 'react-router-dom'
import { useAuth } from '../auth/AuthContext'
import {
  DEFAULT_TZ, defaultTzFor, formatDate, formatDateTime, formatTime, isoDayIn, setDisplayTz, tzLabel,
} from './dateFormat'

/** The module a path belongs to. Sub-routes (ADS-B's /adsb-data/*) share their module's zone. */
export function moduleKeyForPath(pathname = '/') {
  if (pathname === '/' || pathname === '') return 'instability'
  const first = pathname.split('/').filter(Boolean)[0] || ''
  return first || 'instability'
}

export const MODULE_LABELS = {
  instability: 'Instability Analysis',
  'adsb-data': 'ADS-B',
  summarizer: 'Report Generator',
  evg: 'Event Intelligence (EVG)',
  translator: 'Translator',
  'trending-news': 'Trending News',
  feedback: 'Feedback',
  'user-management': 'User Management',
  'admin-usermanagement-tracking': 'User Tracking',
  'user-profile': 'User Profile',
}

const KEY_PREFIX = 'module_tz:'

function load(accountKey) {
  try {
    const raw = localStorage.getItem(KEY_PREFIX + accountKey)
    const parsed = raw ? JSON.parse(raw) : {}
    return parsed && typeof parsed === 'object' ? parsed : {}
  } catch {
    return {}
  }
}

function validZone(tz) {
  if (!tz || typeof tz !== 'string') return false // Intl accepts timeZone: undefined
  try {
    new Intl.DateTimeFormat('en-GB', { timeZone: tz })
    return true
  } catch {
    return false
  }
}

const TimezoneContext = createContext(null)

export function TimezoneProvider({ children }) {
  const { user } = useAuth()
  const { pathname } = useLocation()
  const accountKey = String(user?.id ?? 'anonymous')
  const [state, setState] = useState(() => ({ accountKey, zones: load(accountKey) }))
  // A different account signed in: switch to its saved zones.
  const zones = state.accountKey === accountKey ? state.zones : load(accountKey)
  if (state.accountKey !== accountKey) setState({ accountKey, zones })

  const moduleKey = moduleKeyForPath(pathname)
  const tz = validZone(zones[moduleKey]) ? zones[moduleKey] : defaultTzFor(moduleKey)
  setDisplayTz(tz) // before any child renders, so plain formatters see this module's zone

  const setModuleTz = useCallback((key, value) => {
    setState(prev => {
      const next = { ...prev.zones }
      if (!value || value === defaultTzFor(key)) delete next[key]
      else next[key] = value
      try { localStorage.setItem(KEY_PREFIX + prev.accountKey, JSON.stringify(next)) } catch { /* display-only */ }
      return { ...prev, zones: next }
    })
  }, [])

  const value = useMemo(() => ({ tz, moduleKey, setModuleTz }), [tz, moduleKey, setModuleTz])
  return <TimezoneContext.Provider value={value}>{children}</TimezoneContext.Provider>
}

/** The current module's display zone and setter. Outside the provider (login page): the platform default (UTC). */
export function useTimezone() {
  const ctx = useContext(TimezoneContext)
  return ctx || { tz: DEFAULT_TZ, moduleKey: 'instability', setModuleTz: () => {} }
}

/** Formatters bound to the current module's zone. */
export function useDateFormat() {
  const { tz } = useTimezone()
  return useMemo(() => ({
    tz,
    label: tzLabel(tz),
    date: (v, fallback) => formatDate(v, tz, fallback),
    dateTime: (v, opts) => formatDateTime(v, tz, opts),
    time: (v, opts) => formatTime(v, tz, opts),
    today: () => isoDayIn(new Date(), tz),
  }), [tz])
}
