import { useState } from 'react'
import { authDownload } from '../../auth/api'

const EXPORTS = [
  { key: 'login-history', label: 'Login History' },
  { key: 'navigation-log', label: 'Navigation Log' },
  { key: 'module-time', label: 'Time Spent' },
]

/**
 * Three CSV download buttons for one (userId, dateFrom, dateTo) scope -- shared by
 * the per-user detail view and the roster-level "export all users" controls, so the
 * three /api/auth/sessions/export/*.csv routes have exactly one caller shape.
 *
 * `userId` omitted (undefined/null) exports every account for the given range.
 */
export default function ExportButtons({ userId, dateFrom, dateTo }) {
  const [pending, setPending] = useState(null)

  const onExport = async (key) => {
    setPending(key)
    try {
      const params = new URLSearchParams()
      if (userId != null) params.set('user_id', String(userId))
      if (dateFrom) params.set('date_from', dateFrom)
      if (dateTo) params.set('date_to', dateTo)
      const qs = params.toString()
      const scope = userId != null ? `user${userId}` : 'all-users'
      await authDownload(
        `/api/auth/sessions/export/${key}.csv${qs ? `?${qs}` : ''}`,
        `${key}_${scope}.csv`,
      )
    } catch (err) {
      window.alert(`Export failed: ${err.message || err}`)
    } finally {
      setPending(null)
    }
  }

  return (
    <div className="aut-export-row">
      {EXPORTS.map(e => (
        <button
          key={e.key}
          type="button"
          className="theme-toggle-btn"
          onClick={() => onExport(e.key)}
          disabled={pending !== null}
        >
          <span>{pending === e.key ? 'EXPORTING…' : `EXPORT ${e.label.toUpperCase()}`}</span>
        </button>
      ))}
    </div>
  )
}
