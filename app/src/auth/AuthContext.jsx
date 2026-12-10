import { createContext, useCallback, useContext, useEffect, useRef, useState } from 'react'
import { TOKEN_KEY, USER_KEY, authFetch, getToken, setUnauthorizedHandler } from './api'
import { clearChatSessionIds } from '../data/chatEndpoints'

const AuthContext = createContext(null)

function readStoredUser() {
  try {
    const raw = localStorage.getItem(USER_KEY)
    return raw ? JSON.parse(raw) : null
  } catch {
    return null
  }
}

export function AuthProvider({ children }) {
  // Lazy initialisers read localStorage synchronously (same shape as the
  // theme in TopBar), so the very first paint already knows whether a session
  // exists. Without this, every refresh flashes the login page.
  const [token, setToken] = useState(() => localStorage.getItem(TOKEN_KEY))
  const [user, setUser] = useState(readStoredUser)
  const [ready, setReady] = useState(false)
  const identityRequest = useRef({ generation: 0, mounted: true })
  useEffect(() => {
    const lifecycle = identityRequest.current
    lifecycle.mounted = true
    return () => { lifecycle.mounted = false; lifecycle.generation += 1 }
  }, [])

  const logout = useCallback(() => {
    identityRequest.current.generation += 1
    // A pending sign-in must not cancel the queued removal of the old
    // identity. Only an installed replacement token supersedes this clear.
    const shouldClear = () => identityRequest.current.mounted && getToken() === null
    // Captured before clearing localStorage below -- authFetch reads its
    // bearer token from localStorage at call time, so calling it after the
    // removeItem()s here would send the request with no Authorization
    // header, and the backend's logout endpoint no-ops on a missing token.
    const outgoingToken = getToken()
    const logId = localStorage.getItem('intel_ops_log_id')
    clearChatSessionIds()
    if (outgoingToken) {
      fetch('/api/social-monitor/session', {
        method: 'DELETE',
        headers: { Authorization: `Bearer ${outgoingToken}` },
      }).catch(() => {})
    }
    // The retired iframe login stored an upstream bearer directly in the
    // shared origin. The current broker uses a parent-held in-memory
    // capability; never retain the retired upstream bearer.
    localStorage.removeItem('auth_token')
    sessionStorage.removeItem('auth_token')
    localStorage.removeItem(TOKEN_KEY)
    localStorage.removeItem(USER_KEY)
    localStorage.removeItem('intel_ops_log_id')
    setToken(previous => shouldClear() ? null : previous)
    setUser(previous => shouldClear() ? null : previous)
    setReady(previous => shouldClear() ? true : previous)
    // Best-effort: close both session-tracking rows server-side too -- the
    // login-audit row (user_login_logs, via log_id) that feeds User
    // Management's Audit Logs tab, and the live-user-tracking dashboard's
    // session row (login_sessions, via the bearer token) -- so both reflect
    // the sign-out immediately instead of waiting for the token to expire
    // (up to 8h). Fire and forget -- the client is discarding its token
    // regardless of whether this call succeeds.
    if (outgoingToken || logId) {
      fetch('/api/auth/logout', {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          ...(outgoingToken ? { Authorization: `Bearer ${outgoingToken}` } : {}),
        },
        body: JSON.stringify(logId ? { log_id: parseInt(logId, 10) } : {}),
      }).catch(() => {})
    }
  }, [])

  // Any 401 from anywhere in the app clears the session.
  useEffect(() => {
    setUnauthorizedHandler(logout)
    return () => setUnauthorizedHandler(null)
  }, [logout])

  // Revalidate a stored token on mount: it may have expired, or the account
  // may have been disabled or deleted since it was issued. StrictMode runs
  // this twice in dev - harmless, it is an idempotent GET.
  useEffect(() => {
    let cancelled = false
    const stored = localStorage.getItem(TOKEN_KEY)
    const generation = identityRequest.current.generation
    const isCurrent = () => !cancelled && identityRequest.current.mounted
      && generation === identityRequest.current.generation && getToken() === stored
    if (!stored) {
      setReady(previous => isCurrent() ? true : previous)
      return undefined
    }
    authFetch('/api/auth/me')
      .then(fresh => {
        if (!isCurrent()) return
        setUser(previous => isCurrent() ? fresh : previous)
        localStorage.setItem(USER_KEY, JSON.stringify(fresh))
      })
      .catch(() => {
        // authFetch logs out on 401 only. Network errors and 5xx keep the
        // cached identity so a transient outage can be retried.
      })
      .finally(() => {
        if (isCurrent()) setReady(previous => isCurrent() ? true : previous)
      })
    return () => {
      cancelled = true
    }
  }, [logout])

  const login = useCallback(async (username, password) => {
    const generation = ++identityRequest.current.generation
    const startingToken = getToken()
    const isCurrent = () => identityRequest.current.mounted && identityRequest.current.generation === generation
    const data = await authFetch('/api/auth/login', {
      method: 'POST',
      body: JSON.stringify({ username, password }),
    }).catch(error => {
      setReady(previous => isCurrent() && getToken() === startingToken ? true : previous)
      throw error
    })
    if (!isCurrent() || getToken() !== startingToken) throw new Error('Sign-in was superseded by an account change.')
    localStorage.setItem(TOKEN_KEY, data.access_token)
    localStorage.setItem(USER_KEY, JSON.stringify(data.user))
    if (data.log_id) {
      localStorage.setItem('intel_ops_log_id', data.log_id.toString())
    } else {
      localStorage.removeItem('intel_ops_log_id')
    }
    const installed = () => isCurrent() && getToken() === data.access_token
    setToken(previous => installed() ? data.access_token : previous)
    setUser(previous => installed() ? data.user : previous)
    setReady(previous => installed() ? true : previous)
    return data.user
  }, [])

  const register = useCallback(async (username, email, password, fullName = '', phone = '') => {
    const generation = ++identityRequest.current.generation
    const startingToken = getToken()
    const isCurrent = () => identityRequest.current.mounted && identityRequest.current.generation === generation
    const data = await authFetch('/api/auth/register', {
      method: 'POST',
      body: JSON.stringify({ username, email, password, full_name: fullName, phone }),
    }).catch(error => {
      setReady(previous => isCurrent() && getToken() === startingToken ? true : previous)
      throw error
    })
    if (!isCurrent() || getToken() !== startingToken) throw new Error('Registration was superseded by an account change.')
    localStorage.setItem(TOKEN_KEY, data.access_token)
    localStorage.setItem(USER_KEY, JSON.stringify(data.user))
    if (data.log_id) {
      localStorage.setItem('intel_ops_log_id', data.log_id.toString())
    } else {
      localStorage.removeItem('intel_ops_log_id')
    }
    const installed = () => isCurrent() && getToken() === data.access_token
    setToken(previous => installed() ? data.access_token : previous)
    setUser(previous => installed() ? data.user : previous)
    setReady(previous => installed() ? true : previous)
    return data.user
  }, [])

  const value = {
    user,
    token,
    ready,
    login,
    register,
    logout,
    isAdmin: user?.role === 'admin',
  }

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>
}

export function useAuth() {
  const ctx = useContext(AuthContext)
  if (ctx === null) {
    throw new Error('useAuth must be used inside <AuthProvider>')
  }
  return ctx
}
