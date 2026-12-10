import React from 'react'
import { useLocation } from 'react-router-dom'
import useAppStore from '../../store/appStore'
import { findNavEntry } from '../config/navigation'
import NotificationBell from './NotificationBell'

export default function TSTopBar() {
  const location = useLocation()
  const user = useAppStore((s) => s.user)
  const logout = useAppStore((s) => s.logout)

  // Title derived from the nav config against the current path -- fixes
  // the reference dashboard's hardcoded pageTitles map that silently
  // omitted most pages (app.md 3.2/8.2).
  const entry = findNavEntry(location.pathname)
  const title = entry.sectionLabel ? `${entry.sectionLabel} / ${entry.label}` : entry.label

  const userEmail = user?.email || 'operator'
  const userName = userEmail.split('@')[0]
  const userInitials = userName.slice(0, 2).toUpperCase()

  return (
    <header className="top-header">
      <div className="page-title-area">
        <h1>{title}</h1>
      </div>
      <div className="user-profile" style={{ display: 'flex', alignItems: 'center', gap: '16px' }}>
        <NotificationBell />
        <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
          <div className="user-avatar">{userInitials}</div>
          <div className="user-info">
            <span className="user-name" title={userEmail}>{userName}</span>
            <span className="user-role">Scout Operator</span>
          </div>
        </div>
        <button
          onClick={logout}
          className="btn btn-xs btn-outline"
          style={{ borderColor: 'rgba(239, 68, 68, 0.4)', color: '#ef4444', cursor: 'pointer' }}
        >
          <i className="fa-solid fa-right-from-bracket"></i> Logout
        </button>
      </div>
    </header>
  )
}
