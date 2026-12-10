import { formatDateTime } from '../../lib/dateFormat'
function formatTime(iso) {
  if (!iso) return '--'
  return formatDateTime(iso, undefined, { seconds: true })
}

/**
 * Three states, not two -- a session can have no logged_out_at yet and
 * still not be "active" (it just hasn't heartbeated within
 * AUTH_ACTIVE_WINDOW_SECONDS, e.g. an idle tab). Showing that plainly as
 * "Signed in" made this feed look like it disagreed with the Active
 * Sessions count/list, which use the same is_active predicate. is_active
 * comes straight from the backend so there's exactly one definition, not
 * one recomputed per view.
 */
function statusOf(e) {
  if (e.logged_out_at) return { label: 'logged out', badge: 'badge-red' }
  if (e.is_active) return { label: 'active now', badge: 'badge-green' }
  return { label: 'idle', badge: 'badge-amber' }
}

export default function HistoryFeed({ events }) {
  return (
    <section className="um-panel">
      <h2 className="um-panel-title">RECENT LOGIN / LOGOUT ACTIVITY</h2>
      <ul className="aut-history-feed">
        {events.map(e => {
          const status = statusOf(e)
          return (
            <li key={e.id} className="aut-history-item">
              <span className={`badge ${status.badge}`}>{status.label}</span>
              <div className="aut-history-body">
                <strong className="um-cell-mono">
                  {e.username}
                  <span className="badge badge-cyan aut-inline-tag">Session #{e.session_seq}</span>
                </strong>
                <span className="aut-history-meta">
                  {e.ip_address || 'unknown IP'} -- {e.user_agent || 'unknown device'}
                </span>
                <span className="aut-history-meta">
                  Signed in {formatTime(e.login_at)}
                  {e.logged_out_at && ` -- signed out ${formatTime(e.logged_out_at)}`}
                </span>
                {/* Without this, an "idle" badge next to a recent-looking
                    sign-in time reads as a contradiction -- it isn't: idle
                    means no request since last_seen_at, which is what
                    actually decides the badge, not login_at. */}
                {!e.logged_out_at && (
                  <span className="aut-history-meta">Last seen {formatTime(e.last_seen_at)}</span>
                )}
              </div>
            </li>
          )
        })}
        {events.length === 0 && <li className="um-empty">No activity yet.</li>}
      </ul>
    </section>
  )
}
