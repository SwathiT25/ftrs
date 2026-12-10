import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { authFetch } from '../../auth/api'
import Sparkline from './Sparkline'
import RosterTable from './RosterTable'
import ActiveSessionsPanel from './ActiveSessionsPanel'
import ConcurrencyAlert from './ConcurrencyAlert'
import HistoryFeed from './HistoryFeed'
import ModuleActivityFeed from './ModuleActivityFeed'
import ChatUsageSummary from './ChatUsageSummary'
import ChatActivityFeed from './ChatActivityFeed'
import UserDetailView from './UserDetailView'
import ExportButtons from './ExportButtons'
import { dateDaysAgoIST, todayIST } from '../../lib/platformDateHelpers'
import { startVisiblePolling } from '../../lib/visiblePollingLoop'
import DateInput from '../../components/DateInput'
import { formatTime } from '../../lib/dateFormat'

const POLL_INTERVAL_MS = 5_000
const TREND_BUCKETS = 12
const TREND_BUCKET_MINUTES = 5

/** Login count per BUCKET_MINUTES-wide bucket over the last BUCKETS*BUCKET_MINUTES
 * minutes, oldest first -- the stat tile's trend sparkline, computed
 * client-side from the same history feed already being polled rather than a
 * dedicated timeseries endpoint. */
function loginTrend(historyEvents) {
  const now = Date.now()
  const bucketMs = TREND_BUCKET_MINUTES * 60_000
  const buckets = new Array(TREND_BUCKETS).fill(0)
  for (const e of historyEvents) {
    if (!e.login_at) continue
    const age = now - new Date(e.login_at).getTime()
    const idx = TREND_BUCKETS - 1 - Math.floor(age / bucketMs)
    if (idx >= 0 && idx < TREND_BUCKETS) buckets[idx] += 1
  }
  return buckets
}

export default function AdminUserTracking() {
  const [roster, setRoster] = useState([])
  const [activeSessions, setActiveSessions] = useState([])
  const [history, setHistory] = useState([])
  const [moduleActivity, setModuleActivity] = useState([])
  const [chatUsage, setChatUsage] = useState([])
  const [chatActivity, setChatActivity] = useState([])
  const [chatLiveCounts, setChatLiveCounts] = useState([])
  const [error, setError] = useState('')
  const [loading, setLoading] = useState(true)
  const [lastUpdated, setLastUpdated] = useState(null)
  const [panelFreshness, setPanelFreshness] = useState({})
  // Set by clicking a roster row -- while non-null, UserDetailView replaces the
  // roster/feed columns below with that one account's timeline, navigation log and
  // time-spent breakdown. The fast unfiltered poll above keeps running underneath
  // (it's what keeps the roster itself, and the summary tiles, fresh for when the
  // admin backs out of the detail view).
  const [selectedUser, setSelectedUser] = useState(null)
  // Date range for the roster-level "every account" export -- independent of
  // UserDetailView's own range, which only applies once a single account is selected.
  const [exportFrom, setExportFrom] = useState(() => dateDaysAgoIST(7))
  const [exportTo, setExportTo] = useState(() => todayIST())

  // Guards against out-of-order responses: four requests fire every poll
  // tick, and under any network jitter an OLDER tick's response can arrive
  // AFTER a newer tick's, silently overwriting fresh state (e.g. a just-
  // recorded logout) with a stale snapshot from before it happened. Each
  // poll() call claims the next id; a response is only applied if no newer
  // poll has started since -- a stale response is discarded instead.
  const latestPollId = useRef(0)
  const pollInFlight = useRef(false)

  const poll = useCallback(async () => {
    if (document.visibilityState !== 'visible' || selectedUser || pollInFlight.current) return
    pollInFlight.current = true
    const pollId = ++latestPollId.current
    try {
      const results = await Promise.allSettled([
        authFetch('/api/auth/sessions/roster'),
        authFetch('/api/auth/sessions/active'),
        authFetch('/api/auth/sessions/history?limit=50'),
        authFetch('/api/auth/sessions/module-activity?limit=50'),
        authFetch('/api/auth/sessions/chat-usage-summary'),
        authFetch('/api/auth/sessions/chat-activity?limit=50'),
        authFetch('/api/auth/sessions/chat-live-counts'),
      ])
      if (pollId !== latestPollId.current) return
      const setters = [
        value => setRoster(value.users), value => setActiveSessions(value.sessions),
        value => setHistory(value.events), value => setModuleActivity(value.events),
        value => setChatUsage(value.chatbots), value => setChatActivity(value.events),
        value => setChatLiveCounts(value.chatbots),
      ]
      const failures = []
      const panelNames = ['Roster', 'Active sessions', 'Login history', 'Module activity', 'Chat usage', 'Chat activity', 'Chat live counts']
      const completedAt = new Date()
      let successfulPanels = 0
      results.forEach((result, index) => {
        if (result.status === 'fulfilled') {
          setters[index](result.value)
          successfulPanels += 1
          setPanelFreshness(previous => ({ ...previous, [panelNames[index]]: { at: completedAt, error: '' } }))
        } else {
          const message = result.reason?.message || 'request failed'
          failures.push(`${panelNames[index]}: ${message}`)
          setPanelFreshness(previous => ({ ...previous, [panelNames[index]]: { ...previous[panelNames[index]], error: message } }))
        }
      })
      setError(failures.join(' · '))
      if (successfulPanels) setLastUpdated(completedAt)
    } finally {
      if (pollId === latestPollId.current) setLoading(false)
      pollInFlight.current = false
    }
  }, [selectedUser])

  useEffect(() => {
    const stop = startVisiblePolling(poll, { intervalMs: POLL_INTERVAL_MS, shouldPause: () => Boolean(selectedUser) })
    return () => { stop(); latestPollId.current += 1 }
  }, [poll, selectedUser])

  const onlineCount = roster.filter(u => u.is_online).length
  const concurrentUsers = roster.filter(u => u.active_session_count > 1)
  const trend = useMemo(() => loginTrend(history), [history])

  return (
    <div className="um-page">
      <div className="um-header">
        <div>
          <h1 className="um-title">LIVE USER TRACKING</h1>
          <p className="um-subtitle">
            Login/logout activity, active vs. inactive accounts, and shared-credential
            concurrency for every account managed in User Management.
          </p>
        </div>
        <div className="aut-header-actions">
          <button className="theme-toggle-btn" onClick={poll} disabled={loading}>
            <span>{loading ? 'LOADING…' : 'REFRESH'}</span>
          </button>
        </div>
      </div>

      {error && <div className="um-alert-error" role="alert">{error}</div>}

      <section className="aut-summary-row">
        <div className="aut-stat-tile">
          <div className="aut-stat-body">
            <span className="aut-stat-value">{onlineCount}</span>
            <span className="aut-stat-label">Active users</span>
          </div>
        </div>

        <div className="aut-stat-tile aut-stat-tile-trend">
          <div className="aut-stat-body">
            {/* Distinct from "Active users": a session count, not a user
                count -- one online user with two devices signed in counts
                once there, twice here. The gap IS the shared-credential
                signal. */}
            <span className="aut-stat-value">{activeSessions.length}</span>
            <span className="aut-stat-label">Active sessions</span>
          </div>
          <Sparkline values={trend} />
        </div>

        <div className="aut-stat-tile">
          <div className="aut-stat-body">
            <span className="aut-stat-value">{roster.length - onlineCount}</span>
            <span className="aut-stat-label">Inactive users</span>
          </div>
        </div>

        <div className="aut-stat-tile aut-stat-tile-warn">
          <div className="aut-stat-body">
            <span className="aut-stat-value">{concurrentUsers.length}</span>
            <span className="aut-stat-label">Shared-credential logins</span>
          </div>
        </div>

        <div className="aut-stat-meta">
          {loading ? 'Loading…' : lastUpdated && `Most recent successful panel update: ${formatTime(lastUpdated, undefined, { seconds: true })}`}
        </div>
        <div className="aut-stat-meta" aria-label="Panel freshness" style={{ gridColumn: '1 / -1' }}>
          {Object.entries(panelFreshness).map(([name, state]) => `${name}: ${state.error ? `error — ${state.error}` : `updated ${formatTime(state.at, undefined, { seconds: true })}`}`).join(' · ')}
        </div>
      </section>

      {concurrentUsers.length > 0 && (
        <ConcurrencyAlert users={concurrentUsers} sessions={activeSessions} />
      )}

      <ActiveSessionsPanel sessions={activeSessions} />

      <ChatUsageSummary chatbots={chatUsage} liveCounts={chatLiveCounts} />

      {selectedUser ? (
        <UserDetailView user={selectedUser} onBack={() => setSelectedUser(null)} />
      ) : (
        <>
          <section className="um-panel">
            <h2 className="um-panel-title">EXPORT -- ALL ACCOUNTS</h2>
            <div className="aut-daterange-row">
              <label>
                From
                <DateInput type="date" value={exportFrom} max={exportTo} onChange={e => setExportFrom(e.target.value)} />
              </label>
              <label>
                To
                <DateInput
                  type="date"
                  value={exportTo}
                  min={exportFrom}
                  max={todayIST()}
                  onChange={e => setExportTo(e.target.value)}
                />
              </label>
            </div>
            <ExportButtons dateFrom={exportFrom} dateTo={exportTo} />
          </section>

          <div className="aut-columns">
            <RosterTable users={roster} onSelectUser={setSelectedUser} />
            <div className="aut-column-stack">
              <HistoryFeed events={history} />
              <ModuleActivityFeed events={moduleActivity} />
              <ChatActivityFeed events={chatActivity} />
            </div>
          </div>
        </>
      )}
    </div>
  )
}
