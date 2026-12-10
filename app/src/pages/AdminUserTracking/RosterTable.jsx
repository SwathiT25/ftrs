import { formatDateTime } from '../../lib/dateFormat'
function formatLastSeen(iso) {
  if (!iso) return 'never'
  return formatDateTime(iso, undefined, { seconds: true })
}

export default function RosterTable({ users, onSelectUser }) {
  return (
    <section className="um-panel">
      <h2 className="um-panel-title">ALL ACCOUNTS</h2>
      <div className="um-table-scroll">
        <table className="intel-table">
          <thead>
            <tr>
              <th>STATUS</th>
              <th>USERNAME</th>
              <th>ROLE</th>
              <th>ACTIVE SESSIONS</th>
              <th>LAST SEEN</th>
              {onSelectUser && <th>DETAIL</th>}
            </tr>
          </thead>
          <tbody>
            {users.map(u => (
              <tr key={u.user_id}>
                <td>
                  <span className={`badge ${u.is_online ? 'badge-green' : 'badge-red'}`}>
                    {u.is_online ? 'online' : 'offline'}
                  </span>
                  {!u.account_enabled && <span className="badge badge-red">disabled</span>}
                </td>
                <td className="um-cell-mono">{u.username}</td>
                <td>{u.role}</td>
                <td>
                  <span className={u.active_session_count > 1 ? 'badge badge-amber' : ''}>
                    {u.active_session_count}
                  </span>
                </td>
                <td className="um-cell-mono">{formatLastSeen(u.last_seen_at)}</td>
                {onSelectUser && (
                  <td>
                    <button type="button" className="theme-toggle-btn" onClick={() => onSelectUser(u)}>
                      <span>VIEW</span>
                    </button>
                  </td>
                )}
              </tr>
            ))}
            {users.length === 0 && (
              <tr><td colSpan={onSelectUser ? 6 : 5} className="um-empty">No accounts found.</td></tr>
            )}
          </tbody>
        </table>
      </div>
    </section>
  )
}
