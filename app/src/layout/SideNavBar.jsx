import { useState } from 'react'
import { createPortal } from 'react-dom'
import { useNavigate, useLocation } from 'react-router-dom'
import { useAuth } from '../auth/AuthContext'
import { isModuleAllowed } from '../auth/modulePermissions'
import styles from './SideNavBar.module.css'
import TimezonePicker from './TimezonePicker'
import dashboardIcon from '../assets/dashboard.png'
import flightIcon from '../assets/flight.png'
import satelliteIcon from '../assets/sattilte.png'
import reportIcon from '../assets/report.png'
import circleIcon from '../assets/circle.png'
import dashboard2Icon from '../assets/dashbaord2.png'
import settingIcon from '../assets/setting.png'

export default function SideNavBar() {
  const navigate = useNavigate()
  const location = useLocation()
  const { isAdmin, user, logout } = useAuth()
  // .navItems got overflow-y:auto (scrollable icon list, see its own
  // comment below) so a tooltip can be clipped -- overflow-y non-visible
  // clips the x-axis too, not just y, cutting off every absolutely-
  // positioned tooltip that used to escape to the right of the icon.
  // Portaled to <body> as position:fixed instead, same fix as
  // LeftSubMenu's and Feedback's collapsed-icon tooltips.
  const [hovered, setHovered] = useState(null) // { label, top, left }

  const handleLogout = () => {
    logout()
    navigate('/login', { replace: true })
  }

  const showTooltip = (event, label) => {
    const rect = event.currentTarget.getBoundingClientRect()
    setHovered({ label, top: rect.top + rect.height / 2, left: rect.right + 8 })
  }
  const hideTooltip = () => setHovered(null)

  const navItems = [
    // S2 Grid is the dashboard, so it leads the rail and owns the site root.
    {
      id: 's2-grid',
      label: 'Instability Analysis',
      route: '/',
      icon: <img src={dashboardIcon} alt="" className={styles.navIcon} />
    },
    {
      id: 'adsb',
      label: 'ADS-B Flight Tracking',
      route: '/adsb-data',
      icon: <img src={flightIcon} alt="" className={styles.navIcon} />
    },
    {
      id: 'satellite',
      label: 'Satellite Imagery',
      route: '/satellite-imagery',
      icon: <img src={satelliteIcon} alt="" className={styles.navIcon} />
    },
    {
      id: 'nightlight',
      label: 'Nightlight',
      route: '/nightlight',
      icon: <img src="/icon_1_orbit.png" alt="" className={styles.navIcon} />
    },
    {
      id: 'summarizer',
      // Covers both tab sets on that page now (News Media / Social Media switch, 2026-10-21) --
      // this is the one label, not role- or source-conditional, so it reads correctly for every
      // account that can see the item at all (isModuleAllowed below still gates visibility).
      label: 'News / Social Media Summarizer',
      route: '/summarizer',
      icon: <img src={reportIcon} alt="" className={styles.navIcon} />
    },
    {
      id: 'social-monitor',
      label: 'Social Media',
      route: '/social-monitor',
      // Every signed-in user (the Social embed signs admins in as the upstream admin
      // account and everyone else as its user-role account). News Monitoring is not
      // here: it opens from the Instability Analysis top bar.
      icon: <img src={circleIcon} alt="" className={styles.navIcon} />
    },
    {
      id: 'propaganda-detection',
      label: 'Fake News & Propaganda',
      route: '/fake-news-propaganda',
      // the id doubles as the module key (isAllowed below falls back to it), so the account's module permissions apply
      icon: (
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
          <path d="M12 3l7 3v5c0 4.5-3 8-7 10-4-2-7-5.5-7-10V6l7-3z" />
          <path d="M9 12l2 2 4-4" />
        </svg>
      )
    },
    {
      id: 'translator',
      label: 'Translator',
      route: '/translator',
      // Inline SVG, not a PNG import -- same treatment as 'profile'/
      // 'user-tracking' below: one glyph, no new binary asset needed.
      icon: (
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
          <path d="M4 5h9M8.5 3v2.5M4 11l3.5-6 3.5 6M5 9h5" />
          <path d="M13 20l4-9 4 9M14.3 17.5h5.4" />
        </svg>
      )
    },
    {
      id: 'feedback',
      label: 'Feedback',
      route: '/feedback',
      icon: <img src={dashboard2Icon} alt="" className={styles.navIcon} />
    },
    {
      id: 'profile',
      label: 'User Profile',
      route: '/user-profile',
      icon: (
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" style={{ width: 22, height: 22 }}>
          <path d="M20 21v-2a4 4 0 0 0-4-4H8a4 4 0 0 0-4 4v2" />
          <circle cx="12" cy="7" r="4" />
        </svg>
      )
    },
    {
      id: 'users',
      label: 'User Management & Admin Panel',
      route: '/user-management',
      // Hidden from non-admins below. The backend's require_admin guard is
      // the real gate; this only keeps a dead-end page out of the way.
      adminOnly: true,
      icon: <img src={settingIcon} alt="" className={styles.navIcon} />
    },
    {
      id: 'user-tracking',
      label: 'Live User Tracking',
      route: '/admin-usermanagement-tracking',
      adminOnly: true,
      // Inline SVG, not a PNG import -- matches the sign-in/sign-out icons
      // below (bare <svg>, no styles.navIcon className: that class is the
      // PNG-icon treatment, opacity/filter-based since PNGs don't take
      // currentColor; plain SVGs here instead get their color from
      // .navItem/.activeItem's own `color` via the .navItem svg CSS rule).
      // No new binary asset needed for one glyph.
      icon: (
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
          <path d="M12 8v4l3 2" />
          <circle cx="12" cy="13" r="8" />
          <path d="M9 3h6M12 3v2" />
        </svg>
      )
    }
  ]

  // Module entries share the router/chat permission policy. The S2 dashboard
  // requires a platform session, but its route has no module allowlist gate.
  // Standalone account/admin pages keep their existing exceptions below.
  const isAllowed = (item) => {
    if (item.adminOnly && !isAdmin) return false
    // User Tracking retains its admin-only route gate.
    if (item.id === 'profile' || item.id === 'feedback' || item.id === 'translator' || item.id === 'users' || item.id === 's2-grid' || item.id === 'social-monitor' || item.id === 'user-tracking') return true
    const keyMap = {
      'adsb': 'adsb-data',
      'satellite': 'satellite-imagery',
      'nightlight': 'night-light-satellite',   // the Night Light module's key, so an account's module permissions apply
      'summarizer': 'summarizer',
    }
    const moduleKey = keyMap[item.id] || item.id
    return isModuleAllowed(user, moduleKey)
  }

  const isActive = (route) => {
    if (route === '/') {
      return location.pathname === '/'
    }
    return location.pathname.startsWith(route)
  }

  return (
    <aside className={styles.sidebar}>
      <nav className={styles.navItems}>
        {navItems.filter(isAllowed).map((item) => {
          const active = isActive(item.route)
          return (
            <button
              key={item.id}
              onClick={() => navigate(item.route)}
              className={`${styles.navItem} ${active ? styles.activeItem : ''}`}
              onMouseEnter={(e) => showTooltip(e, item.label)}
              onMouseLeave={hideTooltip}
              onFocus={(e) => showTooltip(e, item.label)}
              onBlur={hideTooltip}
            >
              {item.icon}
            </button>
          )
        })}
      </nav>

      {/* Pinned to the bottom. The sidebar is the only chrome present on
          every protected page - AdsBData composes its own layout and never
          renders TopBar - so sign-out has to live here to be reachable. */}
      <div className={styles.navFooter}>
        {user && <TimezonePicker itemClassName={styles.navItem} onHover={showTooltip} onLeave={hideTooltip} />}
        {user ? (
          <button
            onClick={handleLogout}
            className={styles.navItem}
            aria-label="Sign out"
            onMouseEnter={(e) => showTooltip(e, `Sign out (${user.full_name || user.username})`)}
            onMouseLeave={hideTooltip}
            onFocus={(e) => showTooltip(e, `Sign out (${user.full_name || user.username})`)}
            onBlur={hideTooltip}
          >
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
              <path d="M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4" />
              <path d="M16 17l5-5-5-5M21 12H9" />
            </svg>
          </button>
        ) : (
          // The layout can render during authentication or a login redirect.
          <button
            onClick={() => navigate('/login')}
            className={styles.navItem}
            aria-label="Sign in"
            onMouseEnter={(e) => showTooltip(e, 'Sign in')}
            onMouseLeave={hideTooltip}
            onFocus={(e) => showTooltip(e, 'Sign in')}
            onBlur={hideTooltip}
          >
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
              <path d="M15 3h4a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2h-4" />
              <path d="M10 17l5-5-5-5M15 12H3" />
            </svg>
          </button>
        )}
      </div>

      {hovered && createPortal(
        <div className={styles.tooltipPortal} style={{ top: hovered.top, left: hovered.left }}>
          {hovered.label}
        </div>,
        document.body,
      )}
    </aside>
  )
}
