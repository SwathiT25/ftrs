import { useCallback, useEffect, useState } from 'react'
import { useAuth } from '../../auth/AuthContext'
import { SOCIAL_APP_API_PATH, SOCIAL_APP_TOKEN_KEY } from './endpoints'

/**
 * Single sign-on into the embedded Social Monitoring app: there is no second
 * account. The platform's own session token is handed to the iframe through
 * the localStorage key its tokenStorage module reads on boot, and
 * socialmon_backend accepts it directly (dependencies.py::_platform_user
 * resolves it against app_users and enforces the 'social-monitor' module
 * permission). So the embedded app sees the same person who signed in here.
 *
 * Before mounting, /auth/me is checked once so a missing module permission
 * (403) or an unavailable user directory (503) shows a clear notice instead
 * of an iframe full of errors.
 *
 * Returns one of:
 *   'signing-in' - still working it out, render nothing
 *   'ready'      - token handed over, mount the iframe
 *   'down'       - could not open the app; show the detail and let the user retry
 */
export default function useSocialAppSession() {
  const { token } = useAuth()
  const [state, setState] = useState({ status: 'signing-in', detail: '' })
  const [attempt, setAttempt] = useState(0)

  const retry = useCallback(() => setAttempt(n => n + 1), [])

  useEffect(() => {
    const controller = new AbortController()
    let done = false

    const settle = (status, detail = '') => {
      if (!done) setState({ status, detail })
    }

    setState({ status: 'signing-in', detail: '' })

    if (!token) {
      localStorage.removeItem(SOCIAL_APP_TOKEN_KEY)
      settle('down', 'You are not signed in to the platform.')
      return () => { done = true; controller.abort() }
    }

    let retryTimer = null

    const probe = (retriesLeft) => {
      fetch(`${SOCIAL_APP_API_PATH}/auth/me`, {
        signal: controller.signal,
        headers: { Authorization: `Bearer ${token}` },
        cache: 'no-store',
      })
        .then(async (response) => {
          if (done) return
          if (response.status === 503 && retriesLeft > 0) {
            retryTimer = setTimeout(() => { if (!done) probe(retriesLeft - 1) }, 1500)
            return
          }
          if (!response.ok) {
            const body = await response.json().catch(() => null)
            localStorage.removeItem(SOCIAL_APP_TOKEN_KEY)
            settle('down', body?.detail || `Social Media is unavailable (HTTP ${response.status}).`)
            return
          }
          localStorage.setItem(SOCIAL_APP_TOKEN_KEY, token)
          settle('ready')
        })
        .catch((err) => {
          if (err.name === 'AbortError') return
          if (retriesLeft > 0) {
            retryTimer = setTimeout(() => { if (!done) probe(retriesLeft - 1) }, 1500)
            return
          }
          settle('down', err.message || String(err))
        })
    }

    probe(2)

    return () => {
      done = true
      if (retryTimer) clearTimeout(retryTimer)
      controller.abort()
    }
  }, [attempt, token])

  return { ...state, retry }
}
