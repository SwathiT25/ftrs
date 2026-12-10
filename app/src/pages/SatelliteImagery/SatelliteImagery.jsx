import { useEffect, useMemo, useRef } from 'react'
import { safeFrameUrl } from '../../lib/safeFrameUrl'
import { useAuth } from '../../auth/AuthContext'

const configuredUrl = import.meta.env.VITE_SATELLITE_IMAGERY_URL

const currentTheme = () => (document.documentElement.getAttribute('data-theme') === 'light' ? 'light' : 'dark')

export default function SatelliteImagery() {
  const { user } = useAuth()
  const frameRef = useRef(null)
  const base = safeFrameUrl(configuredUrl)
  const frameOrigin = base ? new URL(base).origin : null

  // The theme (the 🌙 DARK / ☀️ LIGHT switch in the top bar) belongs to SNSF: GeoInt follows it. It is sent to the framed GeoInt, and only to
  // GeoInt's own address, when the frame loads, when GeoInt asks for it, and whenever the switch is used.
  useEffect(() => {
    if (!frameOrigin) return undefined
    const send = () => {
      try { frameRef.current?.contentWindow?.postMessage({ type: 'snsf:theme', theme: currentTheme() }, frameOrigin) } catch { /* frame not ready */ }
    }
    const onAsk = (event) => {
      if (event.origin === frameOrigin && event.source === frameRef.current?.contentWindow && event.data?.type === 'geoint:theme-request') send()
    }
    window.addEventListener('themechange', send)
    window.addEventListener('message', onAsk)
    return () => { window.removeEventListener('themechange', send); window.removeEventListener('message', onAsk) }
  }, [frameOrigin])
  // Tells the embedded GeoInt which SNSF person is signed in here (not a secret, and not trusted for access): if its own session belongs to
  // someone else, GeoInt drops it and signs the right person in through SNSF. The address is built once per person, so a change of theme
  // (which arrives by message) never reloads the frame.
  const src = useMemo(() => {
    if (!base) return null
    if (user?.id == null) return base
    const u = new URL(base)
    u.searchParams.set('sso_as', String(user.id))
    u.searchParams.set('theme', currentTheme())      // first paint already in SNSF's theme
    return u.href
  }, [base, user?.id])
  if (!src) {
    return <section role="status" style={{ padding: 24 }}>
      <h1>Satellite imagery unavailable</h1>
      <p>Set VITE_SATELLITE_IMAGERY_URL to the imagery service's http(s) address and rebuild.</p>
    </section>
  }

  return <section style={{ height: '100%', minHeight: '70vh', display: 'flex', flexDirection: 'column' }}>
    <iframe
      key={src}
      ref={frameRef}
      src={src}
      onLoad={() => { try { frameRef.current?.contentWindow?.postMessage({ type: 'snsf:theme', theme: currentTheme() }, frameOrigin) } catch { /* ignore */ } }}
      title="Satellite Imagery"
      // allow-same-origin keeps the remote app's own origin (its storage and API calls);
      // it is a different host, so this grants no access to the platform.
      sandbox="allow-scripts allow-same-origin allow-forms allow-downloads"
      referrerPolicy="no-referrer"
      style={{ width: '100%', flex: 1, minHeight: '65vh', display: 'block', border: 'none' }}
    />
  </section>
}
