import { useState, useEffect } from 'react'
import { useLocation, useNavigate } from 'react-router-dom'
import { formatDate, formatTime, tzLabel } from '../lib/dateFormat'
import { useAuth } from '../auth/AuthContext'
import { OPEN_RELEASE_NOTES, useUnseenRelease } from '../lib/releaseNotesSeen'

export default function TopBar({ pageTitle, module, actions = null }) {
  const navigate = useNavigate()
  const location = useLocation()
  const { user } = useAuth()
  const unseenRelease = useUnseenRelease(user?.id ?? null)
  const [time, setTime] = useState(new Date())
  const [theme, setTheme] = useState(() => {
    return document.documentElement.getAttribute('data-theme') === 'light' ? 'light' : 'dark'
  })

  useEffect(() => {
    const t = setInterval(() => setTime(new Date()), 1000)
    return () => clearInterval(t)
  }, [])

  useEffect(() => {
    document.documentElement.setAttribute('data-theme', theme)
    try { localStorage.setItem('intel_ops_theme', theme) } catch { /* theme still works with blocked storage */ }
    window.dispatchEvent(new CustomEvent('themechange', { detail: theme }))
  }, [theme])

  const toggleTheme = () => {
    setTheme(prev => (prev === 'light' ? 'dark' : 'light'))
  }

  return (
    <header className="topbar">
      <button type="button" className="tb-logo" onClick={() => navigate('/')} aria-label="Go to Fortress dashboard">
        <div className="tb-logo-mark">
          <span className="tb-logo-icon">◈</span>
        </div>
        <div className="tb-logo-text">
          <span className="tb-logo-name">FORTRESS</span>
          <span className="tb-logo-sub">INTELLIGENCE PLATFORM</span>
        </div>
      </button>

      <div className="tb-divider" />

      <div className="tb-page-area">
        {module && (
          <span className="tb-mod-num" style={{ color: module.color }}>
            MOD-{String(module.id).padStart(2, '0')}
          </span>
        )}
        <h1 className="tb-page-name">{pageTitle}</h1>
        {module && (
          <span className="tb-mod-tag" style={{ color: module.color, borderColor: module.color + '40', background: module.glow }}>
            {module.shortName}
          </span>
        )}
      </div>

      <div className="tb-spacer" />

      <div className="tb-status-area">
        {/* The chat drawer (FloatingChatBox) only mounts on '/', so the button is
            shown only there; it toggles the same drawer as the floating bubble. */}
        {location.pathname === '/' && (
          <button
            type="button"
            className="tb-chat-btn"
            onClick={() => window.dispatchEvent(new CustomEvent('toggle-intel-chat'))}
            title="Open INTEL-OPS AI chat"
          >
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
              <path d="M21 11.5a8.4 8.4 0 0 1-9 8.4 9 9 0 0 1-3.8-.8L3 21l1.9-5.2A8.4 8.4 0 0 1 4 11.5a8.4 8.4 0 0 1 8.5-8.4h.5a8.4 8.4 0 0 1 8 8.4z" />
            </svg>
            <span>AI CHAT</span>
          </button>
        )}

        {/* Release notes (ReleaseNotes.jsx, mounted in AppLayout); the dot means the latest release is unread. */}
        {user && (
          <button
            type="button"
            className="tb-whatsnew-btn"
            onClick={() => window.dispatchEvent(new CustomEvent(OPEN_RELEASE_NOTES))}
            title="Release notes: new features and bug fixes"
          >
            <span>WHAT&apos;S NEW</span>
            {unseenRelease && <span className="tb-whatsnew-dot" aria-label="unread" />}
          </button>
        )}

        <button className="theme-toggle-btn" onClick={toggleTheme} title="Toggle Light / Dark Theme" aria-label={`Switch to ${theme === 'light' ? 'dark' : 'light'} theme`} aria-pressed={theme === 'light'}>
          <span className="theme-toggle-icon">{theme === 'light' ? '☀️' : '🌙'}</span>
          <span>{theme === 'light' ? 'LIGHT' : 'DARK'}</span>
        </button>

        {actions}

        {/* The signed-in chip ("Bootstrap Admin · admin") and the LOGOUT button
            were removed from this header. Sign-out lives in the left nav rail,
            which is the one piece of chrome present on every page -- keeping a
            second copy here only made the account visible on pages that are now
            reachable without one. */}
      </div>

      <div className="tb-divider" />

      <div className="tb-clock-area">
        <div className="tb-clock-time">{formatTime(time, undefined, { seconds: true, label: false })}</div>
        <div className="tb-clock-date">{formatDate(time)} {tzLabel()}</div>
      </div>
    </header>
  )
}
