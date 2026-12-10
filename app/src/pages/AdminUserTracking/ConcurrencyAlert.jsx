import { formatTime } from '../../lib/dateFormat'
/**
 * The literal "same login credentials used from multiple places" signal:
 * every account currently holding more than one active session, with the
 * IP/device pair behind each one drilled in from the active-sessions list.
 */
export default function ConcurrencyAlert({ users, sessions }) {
  return (
    <section className="aut-concurrency-alert" role="alert">
      <h2 className="um-panel-title">SHARED-CREDENTIAL LOGINS</h2>
      <p className="um-subtitle">These accounts are signed in from more than one place right now.</p>
      <ul className="aut-concurrency-list">
        {users.map(u => {
          const theirSessions = sessions.filter(s => s.user_id === u.user_id)
          return (
            <li key={u.user_id}>
              <div className="aut-concurrency-user">
                <strong className="um-cell-mono">{u.username}</strong>
                <span className="badge badge-amber">{u.active_session_count} active sessions</span>
              </div>
              <ul className="aut-concurrency-sessions">
                {theirSessions.map(s => (
                  <li key={s.id} className="um-cell-mono">
                    #{s.session_seq} -- {s.ip_address || 'unknown IP'} -- {s.user_agent || 'unknown device'}
                    {' '}(last seen {s.last_seen_at ? formatTime(s.last_seen_at, undefined, { seconds: true }) : '--'})
                  </li>
                ))}
              </ul>
            </li>
          )
        })}
      </ul>
    </section>
  )
}
