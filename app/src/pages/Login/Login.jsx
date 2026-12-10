import { useCallback, useEffect, useState } from 'react'
import { useLocation, useNavigate } from 'react-router-dom'
import { useAuth } from '../../auth/AuthContext'
import { getPasswordError, PASSWORD_MAX_LENGTH } from '../../lib/passwordValidator'

export default function Login() {
  const { login, register, user, ready } = useAuth()
  const navigate = useNavigate()
  const location = useLocation()

  const [isRegister, setIsRegister] = useState(false)
  const [username, setUsername] = useState('')
  const [email, setEmail] = useState('')
  const [fullName, setFullName] = useState('')
  const [phone, setPhone] = useState('')
  const [password, setPassword] = useState('')
  const [showPassword, setShowPassword] = useState(false)
  const [error, setError] = useState('')
  const [loading, setLoading] = useState(false)

  // Only same-origin app paths are honoured as a post-login destination:
  // a string must start with a single '/' (not '//' or '/\\'), an object needs such a pathname.
  const safePath = (p) => typeof p === 'string' && /^\/(?![/\\])/.test(p)
  const fromState = location.state?.from
  const rawDest = (safePath(fromState) || (fromState && typeof fromState === 'object' && safePath(fromState.pathname)))
    ? fromState
    : undefined
  const destination = (rawDest && rawDest !== '/login') ? rawDest : '/'
  const goToDestination = useCallback(() => navigate(
    typeof rawDest === 'string' ? rawDest : rawDest?.pathname
      ? { pathname: rawDest.pathname, search: rawDest.search || '', hash: rawDest.hash || '' }
      : destination,
    { replace: true },
  ), [navigate, rawDest, destination])

  // Someone who is already signed in has no business on this page - e.g.
  // after hitting Back from the dashboard or visiting /login directly.
  useEffect(() => {
    if (ready && user) {
      goToDestination()
    }
  }, [ready, user, goToDestination])

  const handleSubmit = async (e) => {
    e.preventDefault()
    if (loading || !username.trim() || !password) return
    if (isRegister && (!email.trim() || !fullName.trim())) return
    if (isRegister) {
      const passwordError = getPasswordError(password)
      if (passwordError) { setError(passwordError); return }
    }
    setError('')
    setLoading(true)
    try {
      if (isRegister) {
        await register(username.trim(), email.trim(), password, fullName.trim(), phone.trim())
      } else {
        await login(username.trim(), password)
      }
      goToDestination()
    } catch (err) {
      setError(err.message || (isRegister ? 'Registration failed.' : 'Sign-in failed.'))
      setPassword('')
      setLoading(false)
    }
  }

  return (
    <div className="lg-page">
      <form className="lg-card" onSubmit={handleSubmit}>
        <div className="lg-brand">
          <div className="lg-brand-mark">
            <span className="lg-brand-icon">◈</span>
          </div>
          <div className="lg-brand-text">
            <span className="lg-brand-name">FORTRESS</span>
            <span className="lg-brand-sub">INTELLIGENCE PLATFORM</span>
          </div>
        </div>

        <div className="lg-title">{isRegister ? 'CREATE ACCOUNT' : 'SIGN IN'}</div>
        <div className="lg-subtitle">
          {isRegister ? 'Register as a system user for platform access.' : 'Authorised personnel only.'}
        </div>

        {error && <div className="lg-error" role="alert">{error}</div>}

        {isRegister && (
          <>
            <label className="lg-label" htmlFor="lg-fullname">FULL NAME *</label>
            <input
              id="lg-fullname"
              className="lg-input"
              type="text"
              value={fullName}
              onChange={e => setFullName(e.target.value)}
              placeholder="e.g. John Doe"
              required
              disabled={loading}
            />

            <label className="lg-label" htmlFor="lg-email">EMAIL ADDRESS *</label>
            <input
              id="lg-email"
              className="lg-input"
              type="email"
              value={email}
              onChange={e => setEmail(e.target.value)}
              placeholder="user@example.com"
              autoComplete="email"
              required
              disabled={loading}
            />

            <label className="lg-label" htmlFor="lg-phone">PHONE (OPTIONAL)</label>
            <div style={{ display: 'flex', gap: '0' }}>
              <span style={{ display: 'flex', alignItems: 'center', padding: '0 10px', background: 'rgba(56,189,248,0.1)', border: '1px solid rgba(56,189,248,0.3)', borderRight: 'none', borderRadius: '6px 0 0 6px', color: '#38bdf8', fontSize: '14px', fontWeight: 600, whiteSpace: 'nowrap' }}>Intl.</span>
              <input
                id="lg-phone"
                className="lg-input"
                type="tel"
                value={phone}
                onChange={e => {
                  setPhone(e.target.value.slice(0, 20))
                }}
                placeholder="+1 555 123 4567"
                disabled={loading}
                style={{ borderRadius: '0 6px 6px 0' }}
              />
            </div>
          </>
        )}

        <label className="lg-label" htmlFor="lg-username">USERNAME</label>
        <input
          id="lg-username"
          className="lg-input"
          type="text"
          value={username}
          onChange={e => setUsername(e.target.value)}
          autoComplete="username"
          autoFocus
          disabled={loading}
        />

        <label className="lg-label" htmlFor="lg-password">PASSWORD</label>
        <div className="lg-password-wrap">
          <input
            id="lg-password"
            className="lg-input"
            type={showPassword ? 'text' : 'password'}
            value={password}
            onChange={e => setPassword(e.target.value)}
            autoComplete={isRegister ? 'new-password' : 'current-password'}
            disabled={loading}
            maxLength={PASSWORD_MAX_LENGTH * 2}
          />
          <button
            type="button"
            className="lg-password-toggle"
            onClick={() => setShowPassword(v => !v)}
            disabled={loading}
            aria-label={showPassword ? 'Hide password' : 'Show password'}
            aria-pressed={showPassword}
            tabIndex={0}
          >
            {showPassword ? (
              <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
                <path d="M9.88 9.88a3 3 0 1 0 4.24 4.24" />
                <path d="M10.73 5.08A10.43 10.43 0 0 1 12 5c7 0 10 7 10 7a13.16 13.16 0 0 1-1.67 2.68" />
                <path d="M6.61 6.61A13.526 13.526 0 0 0 2 12s3 7 10 7a9.74 9.74 0 0 0 5.39-1.61" />
                <line x1="2" y1="2" x2="22" y2="22" />
              </svg>
            ) : (
              <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
                <path d="M1 12s4-7 11-7 11 7 11 7-4 7-11 7-11-7-11-7Z" />
                <circle cx="12" cy="12" r="3" />
              </svg>
            )}
          </button>
        </div>
        {isRegister && <p className="lg-subtitle" aria-live="polite">Password: 8–128 characters; no character-class rules.</p>}
        {isRegister && password && <p className="lg-subtitle" aria-live="polite">{getPasswordError(password) || 'Password meets the policy.'}</p>}

        <button
          className="lg-submit"
          type="submit"
          disabled={loading || !username.trim() || !password || (isRegister && (!email.trim() || !fullName.trim() || Boolean(getPasswordError(password))))}
        >
          {loading ? (isRegister ? 'REGISTERING…' : 'SIGNING IN…') : (isRegister ? 'REGISTER & SIGN IN' : 'SIGN IN')}
        </button>

      </form>
    </div>
  )
}
