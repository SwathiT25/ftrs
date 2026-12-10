import { useEffect, useRef, useState } from 'react'
import { NavLink, Navigate, Route, Routes, useLocation } from 'react-router-dom'
import './fcd.css'
import { api } from './api'
import { BASE } from './base'
import { useAuth } from './auth'
import AboutPage from './pages/AboutPage'
import AdminPage from './pages/AdminPage'
import CheckPage from './pages/CheckPage'
import FactchecksPage from './pages/FactchecksPage'
import FeedPage from './pages/FeedPage'
import ReviewPage from './pages/ReviewPage'

// Fake News & Propaganda: check a claim against fact-checks and trusted news, browse the live social and news feed, review and label
// posts. The pages come from the Evidence Desk app and talk to its service through /api/factcheck (see api.js).
//
// Like the ADS-B module it keeps its own tab bar and runs inside the platform shell. The .fcd wrapper is load-bearing: the
// stylesheet is scoped to it (fcd.css), and it is also the scroll container, because the platform's main area does not scroll.

/** Marks a minute as active while the tab is visible and the person is using it, so an administrator can see active time. */
function useHeartbeat(enabled) {
  const { pathname } = useLocation()
  const page = useRef(pathname)
  const lastInput = useRef(Date.now())
  page.current = pathname
  useEffect(() => {
    if (!enabled) return undefined
    const touch = () => { lastInput.current = Date.now() }
    const events = ['pointerdown', 'keydown', 'scroll', 'wheel', 'touchstart']
    events.forEach((e) => window.addEventListener(e, touch, { passive: true, capture: true }))
    const beat = () => {
      if (document.visibilityState === 'visible' && Date.now() - lastInput.current < 120000) api.heartbeat(page.current).catch(() => {})
    }
    const timer = setInterval(beat, 60000)
    beat()
    return () => { clearInterval(timer); events.forEach((e) => window.removeEventListener(e, touch, { capture: true })) }
  }, [enabled])
}

/** 'checking' | 'ok' | 'unavailable': whether this server has the module's service (Evidence Desk) connected. */
function useServiceState() {
  const [state, setState] = useState('checking')
  useEffect(() => {
    let live = true
    api.me().then(() => live && setState('ok'), (e) => live && setState(e?.unavailable ? 'unavailable' : 'ok'))
    return () => { live = false }
  }, [])
  return state
}

export default function FakeNewsPropaganda() {
  const auth = useAuth()
  const isAdmin = auth.user?.role === 'admin'
  const service = useServiceState()
  useHeartbeat(service === 'ok')

  if (service === 'unavailable') {
    return (
      <div className="fcd">
        <div className="fcd-body" role="status" style={{ padding: '48px 32px', maxWidth: 720 }}>
          <h2 style={{ marginTop: 0 }}>Fake News &amp; Propaganda is not connected on this server yet</h2>
          <p>This module runs on its own service (the Evidence Desk), which is not deployed here. The rest of the platform is not
            affected, and you stay signed in.</p>
          <p>It will appear here once its service is installed on this server.</p>
        </div>
      </div>
    )
  }

  return (
    <div className="fcd">
      <nav className="fcd-tabs" aria-label="Fake News and Propaganda">
        <NavLink to={BASE} end>Check a claim</NavLink>
        <NavLink to={`${BASE}/feed`}>Live feed</NavLink>
        <NavLink to={`${BASE}/fact-checks`}>Fact-checks</NavLink>
        <NavLink to={`${BASE}/review`}>Review</NavLink>
        {isAdmin && <NavLink to={`${BASE}/admin`}>Team</NavLink>}
        <NavLink to={`${BASE}/about`}>About</NavLink>
        {auth.user && <span className="fcd-who">Reviewing as {String(auth.user.username).toLowerCase()}</span>}
      </nav>
      <div className="fcd-body">
        <Routes>
          <Route index element={<CheckPage />} />
          <Route path="feed" element={<FeedPage />} />
          <Route path="fact-checks" element={<FactchecksPage />} />
          <Route path="review" element={<ReviewPage />} />
          {isAdmin && <Route path="admin" element={<AdminPage />} />}
          <Route path="about" element={<AboutPage />} />
          <Route path="*" element={<Navigate to={BASE} replace />} />
        </Routes>
      </div>
    </div>
  )
}
