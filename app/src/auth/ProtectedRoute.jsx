import { Navigate, useLocation } from 'react-router-dom'
import { useAuth } from './AuthContext'

/**
 * Gate for authenticated routes.
 *
 * `adminOnly` is defence in depth and UX, not security: the backend's
 * require_admin dependency is the only real gate on /api/users. Hiding the
 * page here just stops a plain user from reaching a screen whose every
 * request would 403.
 */
export default function ProtectedRoute({ adminOnly = false, children }) {
  const { user, ready, isAdmin } = useAuth()
  const location = useLocation()

  if (!ready) {
    return (
      <div className="lg-boot">
        <span className="pulse-dot" />
        <span>AUTHENTICATING…</span>
      </div>
    )
  }

  if (!user) {
    // Remember where they were headed so login can send them back.
    return (
      <Navigate
        to="/login"
        replace
        state={{ from: { pathname: location.pathname, search: location.search, hash: location.hash } }}
      />
    )
  }

  if (adminOnly && !isAdmin) {
    return <Navigate to="/" replace />
  }

  return children
}
