import { Fragment, useEffect, useState } from 'react'
import { authFetch } from '../../auth/api'
import { dateDaysAgoIST, todayIST } from '../../lib/platformDateHelpers'
import DateInput from '../../components/DateInput'
import { formatDateTime } from '../../lib/dateFormat'

function formatTime(iso) {
  if (!iso) return 'never'
  return formatDateTime(iso, undefined, { seconds: true })
}

/** Expandable per-chatbot daily query count -- fetched only once a chatbot's
 * "HISTORY" toggle is open, since it's a separate date-ranged query the fast
 * 5s poll driving the rest of this panel has no reason to run. */
function ChatHistoryPanel({ chatbot }) {
  const [dateFrom, setDateFrom] = useState(() => dateDaysAgoIST(7))
  const [dateTo, setDateTo] = useState(() => todayIST())
  const [entries, setEntries] = useState([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')

  useEffect(() => {
    let cancelled = false
    setLoading(true)
    authFetch(
      `/api/auth/sessions/chat-usage-history?chatbot=${encodeURIComponent(chatbot)}`
      + `&date_from=${dateFrom}&date_to=${dateTo}`,
    )
      .then(res => { if (!cancelled) { setEntries(res.entries); setError('') } })
      .catch(err => { if (!cancelled) setError(err.message || String(err)) })
      .finally(() => { if (!cancelled) setLoading(false) })
    return () => { cancelled = true }
  }, [chatbot, dateFrom, dateTo])

  return (
    <tr>
      <td colSpan={5} className="aut-chat-history-cell">
        <div className="aut-daterange-row">
          <label>
            From
            <DateInput type="date" value={dateFrom} max={dateTo} onChange={e => setDateFrom(e.target.value)} />
          </label>
          <label>
            To
            <DateInput type="date" value={dateTo} min={dateFrom} max={todayIST()} onChange={e => setDateTo(e.target.value)} />
          </label>
        </div>
        {error && <div className="um-alert-error" role="alert">{error}</div>}
        {loading ? (
          <p className="um-empty">Loading…</p>
        ) : (
          <table className="intel-table">
            <thead>
              <tr><th>DATE</th><th>QUERIES</th></tr>
            </thead>
            <tbody>
              {entries.map(e => (
                <tr key={e.date}>
                  <td className="um-cell-mono">{e.date}</td>
                  <td className="um-cell-mono">{e.questions}</td>
                </tr>
              ))}
              {entries.length === 0 && (
                <tr><td colSpan={2} className="um-empty">No queries in this range.</td></tr>
              )}
            </tbody>
          </table>
        )}
      </td>
    </tr>
  )
}

/**
 * Per-chatbot query counts -- today's and all-time -- answering "how much is the
 * News Media / Social Media chatbot actually being used" directly, rather than
 * making an admin infer it from the navigation log.
 *
 * "LIVE NOW" is a separate, real-time signal: how many questions are
 * currently in flight (asked, not yet answered) for that chatbot, polled
 * every 5s same as everything else on this page -- distinct from the
 * today/all-time totals in the other columns, which never go down.
 */
export default function ChatUsageSummary({ chatbots, liveCounts }) {
  const [expanded, setExpanded] = useState(null)
  const liveByChatbot = new Map(liveCounts.map(c => [c.chatbot, c.live_count]))
  // Union, not just chatbots.map: a brand-new chatbot's first-ever question
  // can show up in liveCounts (it's in flight right now) before the
  // all-time summary table has a row for it yet.
  const allNames = Array.from(new Set([...chatbots.map(c => c.chatbot), ...liveCounts.map(c => c.chatbot)]))
  const summaryByChatbot = new Map(chatbots.map(c => [c.chatbot, c]))

  return (
    <section className="um-panel">
      <h2 className="um-panel-title">CHATBOT USAGE</h2>
      <div className="um-table-scroll">
        <table className="intel-table">
          <thead>
            <tr>
              <th>CHATBOT</th>
              <th>LIVE NOW</th>
              <th>QUERIES TODAY</th>
              <th>LAST ASKED</th>
              <th>HISTORY</th>
            </tr>
          </thead>
          <tbody>
            {allNames.map(name => {
              const summary = summaryByChatbot.get(name)
              const live = liveByChatbot.get(name) || 0
              const isOpen = expanded === name
              return (
                <Fragment key={name}>
                  <tr>
                    <td className="um-cell-mono">{name}</td>
                    <td>
                      {live > 0 ? (
                        <span className="badge badge-green aut-live-badge">
                          <span className="pulse-dot" /> {live} LIVE
                        </span>
                      ) : (
                        <span className="um-empty">--</span>
                      )}
                    </td>
                    <td><span className="badge badge-blue">{summary?.questions_today ?? 0}</span></td>
                    <td className="um-cell-mono">{formatTime(summary?.last_asked_at)}</td>
                    <td>
                      <button
                        type="button"
                        className="theme-toggle-btn"
                        onClick={() => setExpanded(isOpen ? null : name)}
                      >
                        <span>{isOpen ? 'HIDE' : 'HISTORY'}</span>
                      </button>
                    </td>
                  </tr>
                  {isOpen && <ChatHistoryPanel chatbot={name} />}
                </Fragment>
              )
            })}
            {allNames.length === 0 && (
              <tr><td colSpan={5} className="um-empty">No chatbot questions recorded yet.</td></tr>
            )}
          </tbody>
        </table>
      </div>
    </section>
  )
}
