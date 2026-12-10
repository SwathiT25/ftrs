import { useCallback, useEffect, useRef, useState } from 'react'
import { authFetch } from '../../auth/api'
import HistoryFeed from './HistoryFeed'
import ModuleTimeTable from './ModuleTimeTable'
import ExportButtons from './ExportButtons'
import { dateDaysAgoIST, todayIST } from '../../lib/platformDateHelpers'
import DateInput from '../../components/DateInput'
import { formatDateTime } from '../../lib/dateFormat'

function formatTime(iso) {
  if (!iso) return '--'
  return formatDateTime(iso, undefined, { seconds: true })
}

// Generous, not "unlimited" -- an admin looking at one account's own history over a
// bounded date range never realistically has more rows than this; the backend's own
// EXPORT_ROW_LIMIT (100,000) is the real, deliberately-higher ceiling for CSV export.
const DETAIL_ROW_LIMIT = 2000

/**
 * Per-account drill-down: login/logout timeline, navigation log, and time spent per
 * module per day, all scoped to one account and a date range -- replaces the
 * roster/feed columns on the main dashboard while active (see AdminUserTracking.jsx's
 * `selectedUser` state). Owns its own date range and fetches independently of the
 * dashboard's fast unfiltered poll, since this is a different query shape (filtered,
 * potentially wider date range) that has no reason to run every 5s.
 */
export default function UserDetailView({ user, onBack }) {
  const [dateFrom, setDateFrom] = useState(() => dateDaysAgoIST(7))
  const [dateTo, setDateTo] = useState(() => todayIST())
  const [history, setHistory] = useState([])
  const [navLog, setNavLog] = useState([])
  const [timeEntries, setTimeEntries] = useState([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const latestLoad = useRef(0)
  const queryKey = JSON.stringify([user.user_id, dateFrom, dateTo])
  const currentQuery = useRef(queryKey)
  currentQuery.current = queryKey

  const load = useCallback(async () => {
    const loadId = ++latestLoad.current
    const isCurrentRequest = () => loadId === latestLoad.current && currentQuery.current === queryKey
    setLoading(true)
    try {
      const qs = `user_id=${user.user_id}&date_from=${dateFrom}&date_to=${dateTo}`
      const results = await Promise.allSettled([
        authFetch(`/api/auth/sessions/history?${qs}&limit=${DETAIL_ROW_LIMIT}`),
        authFetch(`/api/auth/sessions/module-activity?${qs}&limit=${DETAIL_ROW_LIMIT}`),
        authFetch(`/api/auth/sessions/module-time-summary?${qs}`),
      ])
      if (!isCurrentRequest()) return
      const panels = [
        { name: 'Login history', field: 'events', set: setHistory },
        { name: 'Navigation log', field: 'events', set: setNavLog },
        { name: 'Module time', field: 'entries', set: setTimeEntries },
      ]
      const failures = []
      results.forEach((result, index) => {
        const panel = panels[index]
        if (result.status === 'fulfilled') {
          panel.set(previous => isCurrentRequest() ? result.value[panel.field] : previous)
        } else {
          failures.push(`${panel.name}: ${result.reason?.message || 'request failed'}`)
        }
      })
      setError(previous => isCurrentRequest() ? failures.join(' · ') : previous)
    } finally {
      if (isCurrentRequest()) setLoading(previous => isCurrentRequest() ? false : previous)
    }
  }, [user.user_id, dateFrom, dateTo, queryKey])

  useEffect(() => {
    setHistory([])
    setNavLog([])
    setTimeEntries([])
    setError('')
    void load()
    return () => { latestLoad.current += 1 }
  }, [load])

  return (
    <div className="aut-user-detail">
      <div className="um-header">
        <div>
          <h1 className="um-title">
            {user.username}
            <span className={`badge ${user.is_online ? 'badge-green' : 'badge-red'} aut-inline-tag`}>
              {user.is_online ? 'active now' : 'not active'}
            </span>
          </h1>
          <p className="um-subtitle">{user.full_name} &middot; {user.role}</p>
        </div>
        <button type="button" className="theme-toggle-btn" onClick={onBack}>
          <span>&larr; BACK TO ALL USERS</span>
        </button>
      </div>

      <div className="aut-daterange-row">
        <label>
          From
          <DateInput type="date" value={dateFrom} max={dateTo} onChange={e => setDateFrom(e.target.value)} />
        </label>
        <label>
          To
          <DateInput type="date" value={dateTo} min={dateFrom} max={todayIST()} onChange={e => setDateTo(e.target.value)} />
        </label>
        <button type="button" className="theme-toggle-btn" onClick={load} disabled={loading}>
          <span>{loading ? 'LOADING…' : 'REFRESH'}</span>
        </button>
      </div>

      <ExportButtons userId={user.user_id} dateFrom={dateFrom} dateTo={dateTo} />

      {error && <div className="um-alert-error" role="alert">{error}</div>}

      <HistoryFeed events={history} />

      <section className="um-panel">
        <h2 className="um-panel-title">NAVIGATION LOG</h2>
        <ul className="aut-history-feed">
          {navLog.map(e => (
            <li key={e.id} className="aut-history-item">
              <span className="badge badge-blue">{e.module}</span>
              <div className="aut-history-body">
                <span className="aut-history-meta">
                  <span className="badge badge-cyan aut-inline-tag">Session #{e.session_seq}</span>
                  {' '}{e.path || '/'} &middot; {formatTime(e.visited_at)}
                </span>
              </div>
            </li>
          ))}
          {navLog.length === 0 && <li className="um-empty">No navigation recorded in this range.</li>}
        </ul>
      </section>

      <ModuleTimeTable entries={timeEntries} />
    </div>
  )
}
