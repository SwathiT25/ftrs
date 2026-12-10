import { useEffect, useState } from 'react'
import { authFetch } from '../../auth/api'

// Where GeoInt sends a person to sign in with their SNSF session. It asks the backend for a one-time code and goes straight
// back; the backend only accepts the registered GeoInt address, so nothing here decides where the code is sent.
export default function SsoAuthorize() {
  const [error, setError] = useState('')

  useEffect(() => {
    const q = new URLSearchParams(window.location.search)
    const body = {
      client_id: q.get('client_id') || '',
      redirect_uri: q.get('redirect_uri') || '',
      state: q.get('state') || '',
      code_challenge: q.get('code_challenge') || '',
    }
    let cancelled = false
    authFetch('/api/auth/sso/code', { method: 'POST', body: JSON.stringify(body) })
      .then((r) => {
        if (cancelled) return
        if (typeof r?.redirect_to === 'string' && /^https?:\/\//i.test(r.redirect_to)) window.location.replace(r.redirect_to)
        else setError('The sign-in request was not accepted.')
      })
      .catch((e) => { if (!cancelled) setError(e.message || 'The sign-in request was not accepted.') })
    return () => { cancelled = true }
  }, [])

  return (
    <div className="lg-boot" role="status" aria-live="polite">
      {error ? <span>{error}</span> : <><span className="pulse-dot" /><span>SIGNING YOU IN…</span></>}
    </div>
  )
}
