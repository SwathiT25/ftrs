import { formatDateTime } from '../../lib/dateFormat'
function formatTime(iso) {
  if (!iso) return '--'
  return formatDateTime(iso, undefined, { seconds: true })
}

/**
 * Groups the flat, newest-first event list into user -> session -> events,
 * preserving each list's original (newest-first) order. Plain object keyed
 * by user_id/session_seq rather than a Map so insertion order (== first-seen
 * == most-recent, since input is already newest-first) is what iteration
 * below relies on.
 */
function groupByUserThenSession(events) {
  const users = new Map()
  for (const e of events) {
    if (!users.has(e.user_id)) {
      users.set(e.user_id, { userId: e.user_id, username: e.username, sessions: new Map() })
    }
    const user = users.get(e.user_id)
    if (!user.sessions.has(e.session_seq)) {
      user.sessions.set(e.session_seq, { sessionSeq: e.session_seq, events: [] })
    }
    user.sessions.get(e.session_seq).events.push(e)
  }
  return Array.from(users.values()).map(u => ({
    ...u,
    sessions: Array.from(u.sessions.values()),
  }))
}

/**
 * Which module/page each account has navigated to -- fed by the app's own
 * router pinging POST /api/auth/sessions/activity on every route change.
 * Grouped by user, then by which of that user's sessions did the navigating
 * (session_seq -- the same numbering used in the history feed and the
 * concurrency alert), each collapsed by default and expandable on click, so
 * a busy log doesn't turn into an unreadable wall of rows.
 */
export default function ModuleActivityFeed({ events }) {
  const grouped = groupByUserThenSession(events)

  return (
    <section className="um-panel">
      <h2 className="um-panel-title">MODULE NAVIGATION LOG</h2>
      {grouped.length === 0 && <p className="um-empty">No navigation recorded yet.</p>}
      <div className="aut-module-log">
        {grouped.map(user => (
          <details key={user.userId} className="aut-module-user-group">
            <summary>
              <span className="um-cell-mono">{user.username}</span>
              <span className="aut-module-log-count">
                {user.sessions.reduce((n, s) => n + s.events.length, 0)} events across{' '}
                {user.sessions.length} session{user.sessions.length === 1 ? '' : 's'}
              </span>
            </summary>
            <div className="aut-module-session-list">
              {user.sessions.map(session => (
                <details key={session.sessionSeq} className="aut-module-session-group">
                  <summary>
                    <span className="badge badge-cyan">Session #{session.sessionSeq}</span>
                    <span className="aut-module-log-count">{session.events.length} events</span>
                  </summary>
                  <ul className="aut-module-event-list">
                    {session.events.map(e => (
                      <li key={e.id}>
                        <span className="badge badge-blue">{e.module}</span>
                        <span className="aut-history-meta">
                          {e.path || '/'} -- {formatTime(e.visited_at)}
                        </span>
                      </li>
                    ))}
                  </ul>
                </details>
              ))}
            </div>
          </details>
        ))}
      </div>
    </section>
  )
}
