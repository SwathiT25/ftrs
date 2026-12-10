import { useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { authFetch } from '../../auth/api'
import { getPasswordError, PASSWORD_MAX_LENGTH } from '../../lib/passwordValidator'

/**
 * Two steps on one page rather than two routes: requesting a code and
 * consuming it are really one flow, and a second URL would just be
 * something to lose on refresh mid-reset. Step 2 (code + new password)
 * only appears once step 1 has been submitted at least once -- the
 * email it needs travels forward as component state, not a query param,
 * so it never sits in browser history or a server log.
 *
 * Looked up by email, not username: the account's email is what receives
 * the code, so asking for the email up front is one fewer field the
 * backend has to cross-reference. The tradeoff is that an account with no
 * email on file (email is optional -- see app_users.sql) has no way back
 * in through this page; an admin has to reset it for them instead.
 */
export default function ForgotPassword() {
  const navigate = useNavigate()

  const [email, setEmail] = useState('')
  const [requested, setRequested] = useState(false)
  const [requesting, setRequesting] = useState(false)
  const [requestError, setRequestError] = useState('')

  const [otp, setOtp] = useState('')
  const [newPassword, setNewPassword] = useState('')
  const [confirmPassword, setConfirmPassword] = useState('')
  const [resetting, setResetting] = useState(false)
  const [resetError, setResetError] = useState('')
  const [done, setDone] = useState(false)

  const handleRequest = async (e) => {
    e.preventDefault()
    if (requesting || resetting || !email.trim()) return
    setRequestError('')
    setRequesting(true)
    try {
      await authFetch('/api/auth/forgot-password', {
        method: 'POST',
        body: JSON.stringify({ email: email.trim() }),
      })
      setRequested(true)
    } catch (err) {
      setRequestError(err.message || 'Could not reach the server.')
    } finally {
      setRequesting(false)
    }
  }

  const handleReset = async (e) => {
    e.preventDefault()
    if (requesting || resetting || otp.length !== 6 || !newPassword) return
    setResetError('')
    if (newPassword !== confirmPassword) {
      setResetError('Passwords do not match.')
      return
    }
    const passwordError = getPasswordError(newPassword)
    if (passwordError) { setResetError(passwordError); return }
    setResetting(true)
    try {
      await authFetch('/api/auth/reset-password', {
        method: 'POST',
        body: JSON.stringify({ email: email.trim(), otp, new_password: newPassword }),
      })
      setDone(true)
    } catch (err) {
      setResetError(err.message || 'Reset failed.')
    } finally {
      setResetting(false)
    }
  }

  if (done) {
    return (
      <div className="lg-page">
        <div className="lg-card">
          <div className="lg-brand">
            <div className="lg-brand-mark"><span className="lg-brand-icon">◈</span></div>
            <div className="lg-brand-text">
              <span className="lg-brand-name">FORTRESS</span>
              <span className="lg-brand-sub">INTELLIGENCE PLATFORM</span>
            </div>
          </div>
          <div className="lg-title">PASSWORD UPDATED</div>
          <div className="lg-subtitle">Sign in with your new password.</div>
          <button type="button" className="lg-submit" onClick={() => navigate('/login', { replace: true })}>
            BACK TO SIGN IN
          </button>
        </div>
      </div>
    )
  }

  return (
    <div className="lg-page">
      <div className="lg-card">
        <div className="lg-brand">
          <div className="lg-brand-mark"><span className="lg-brand-icon">◈</span></div>
          <div className="lg-brand-text">
            <span className="lg-brand-name">FORTRESS</span>
            <span className="lg-brand-sub">INTELLIGENCE PLATFORM</span>
          </div>
        </div>

        <div className="lg-title">FORGOT PASSWORD</div>
        <div className="lg-subtitle">
          {requested
            ? 'Enter the 6-digit code we emailed you, and a new password.'
            : 'Enter the email on your account and we’ll send a reset code to it.'}
        </div>

        <form className="lg-form" onSubmit={handleRequest}>
          {requestError && <div className="lg-error" role="alert">{requestError}</div>}
          {requested && <div className="lg-notice" role="status">If an active account matches that email, a reset code will be sent. If you don't receive one, check the address or contact your administrator.</div>}

          <label className="lg-label" htmlFor="fp-email">EMAIL</label>
          <input
            id="fp-email"
            className="lg-input"
            type="email"
            value={email}
            onChange={e => { setEmail(e.target.value); setRequested(false) }}
            autoComplete="email"
            autoFocus
            disabled={requesting || resetting}
          />

          {!requested && (
            <button className="lg-submit" type="submit" disabled={requesting || resetting || !email.trim()}>
              {requesting ? 'SENDING…' : 'SEND RESET CODE'}
            </button>
          )}
        </form>

        {requested && (
          <>
            <div className="lg-notice">Enter the 6-digit code if you receive one. Codes expire after 10 minutes.</div>

            <form className="lg-form" onSubmit={handleReset}>
              {resetError && <div className="lg-error" role="alert">{resetError}</div>}

              <label className="lg-label" htmlFor="fp-otp">6-DIGIT CODE</label>
              <input
                id="fp-otp"
                className="lg-input"
                type="text"
                inputMode="numeric"
                autoComplete="one-time-code"
                maxLength={6}
                value={otp}
                onChange={e => setOtp(e.target.value.replace(/\D/g, '').slice(0, 6))}
                disabled={resetting}
              />

              <label className="lg-label" htmlFor="fp-new-password">NEW PASSWORD</label>
              <input
                id="fp-new-password"
                className="lg-input"
                type="password"
                autoComplete="new-password"
                value={newPassword}
                onChange={e => setNewPassword(e.target.value)}
                disabled={resetting}
                maxLength={PASSWORD_MAX_LENGTH * 2}
              />
              <div className="lg-subtitle">Password must be 8–128 characters; no character-class rules.</div>
              {newPassword && <div className="lg-subtitle" aria-live="polite">{getPasswordError(newPassword) || 'Password meets the policy.'}</div>}

              <label className="lg-label" htmlFor="fp-confirm-password">CONFIRM NEW PASSWORD</label>
              <input
                id="fp-confirm-password"
                className="lg-input"
                type="password"
                autoComplete="new-password"
                value={confirmPassword}
                onChange={e => setConfirmPassword(e.target.value)}
                disabled={resetting}
                maxLength={PASSWORD_MAX_LENGTH * 2}
              />

              <button
                className="lg-submit"
                type="submit"
                disabled={requesting || resetting || otp.length !== 6 || Boolean(getPasswordError(newPassword)) || newPassword !== confirmPassword}
              >
                {resetting ? 'RESETTING…' : 'RESET PASSWORD'}
              </button>

              <button
                type="button"
                className="lg-resend"
                onClick={handleRequest}
                disabled={requesting || resetting}
              >
                {requesting ? 'SENDING…' : 'Resend code'}
              </button>
            </form>
          </>
        )}

        <Link to="/login" className="lg-forgot">Back to sign in</Link>
      </div>
    </div>
  )
}
