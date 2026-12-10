import { formatTime as formatClock } from '../../lib/dateFormat'
function formatTime(iso) {
  if (!iso) return '--'
  return formatClock(iso, undefined, { seconds: true })
}

/**
 * Every currently active session (login_sessions row with no logged_out_at,
 * not expired, seen within AUTH_ACTIVE_WINDOW_SECONDS), one row per session --
 * not per user. Complements RosterTable's per-user active_session_count: this
 * is the drill-down that shows which device/IP each of those sessions is.
 */
export default function ActiveSessionsPanel({ sessions }) {
  return (
    <section className="um-panel">
      <h2 className="um-panel-title">
        ACTIVE SESSIONS <span className="um-count">{sessions.length}</span>
      </h2>
      <div className="um-table-scroll">
        <table className="intel-table">
          <thead>
            <tr>
              <th>USERNAME</th>
              <th>SESSION</th>
              <th>CURRENT MODULE</th>
              <th>IP ADDRESS</th>
              <th>DEVICE</th>
              <th>SIGNED IN</th>
              <th>LAST SEEN</th>
            </tr>
          </thead>
          <tbody>
            {sessions.map(s => (
              <tr key={s.id}>
                <td className="um-cell-mono">{s.username}</td>
                <td>
                  {/* Which of this account's concurrent logins this is -- the
                      same numbering used in the history feed and the
                      concurrency alert, so a session can be tracked across
                      all three views. */}
                  <span className="badge badge-cyan">#{s.session_seq}</span>
                </td>
                <td>
                  {s.current_module ? (
                    <span className="badge badge-blue" title={s.current_path || ''}>{s.current_module}</span>
                  ) : (
                    <span className="um-empty">--</span>
                  )}
                </td>
                <td className="um-cell-mono">{s.ip_address || 'unknown'}</td>
                <td className="um-cell-mono">{s.user_agent || 'unknown'}</td>
                <td className="um-cell-mono">{formatTime(s.login_at)}</td>
                <td className="um-cell-mono">{formatTime(s.last_seen_at)}</td>
              </tr>
            ))}
            {sessions.length === 0 && (
              <tr><td colSpan={7} className="um-empty">No active sessions right now.</td></tr>
            )}
          </tbody>
        </table>
      </div>
    </section>
  )
}
