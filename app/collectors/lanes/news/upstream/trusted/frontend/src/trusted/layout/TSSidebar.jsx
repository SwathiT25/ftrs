import React from 'react'
import { mainNav, sectionNav } from '../config/navigation'
import TSSidebarItem from './TSSidebarItem'
import TSSidebarSection from './TSSidebarSection'
import useAppStore from '../../store/appStore'
import { useApiStatus } from '../../hooks/useApiStatus'

export default function TSSidebar() {
  const apiConnected = useAppStore((s) => s.apiConnected)
  const clock = useApiStatus()

  return (
    <aside className="sidebar">
      <div className="sidebar-brand">
        <div className="brand-logo">
          <i className="fa-solid fa-shield-halved brand-icon"></i>
        </div>
        <div className="brand-text">
          <span className="brand-name">TRUSTED SOURCES</span>
          <span className="brand-sub">DASHBOARD</span>
        </div>
      </div>

      <nav className="sidebar-menu">
        {mainNav.map((item) => (
          <TSSidebarItem key={item.path} item={item} />
        ))}
        {sectionNav.map((section) => (
          <TSSidebarSection key={section.label} section={section} />
        ))}
      </nav>

      <div className="sidebar-footer">
        <div className="api-status">
          <span className={`status-indicator ${apiConnected ? 'online' : 'offline'}`}></span>
          <span className="status-text">
            {apiConnected ? 'API Connected' : 'API Disconnected'}
          </span>
        </div>
        <div className="system-time">
          <i className="fa-regular fa-clock"></i>
          <span>{clock}</span>
        </div>
      </div>
    </aside>
  )
}