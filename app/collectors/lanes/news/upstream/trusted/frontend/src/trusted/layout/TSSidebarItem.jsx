import React from 'react'
import { Link, useLocation } from 'react-router-dom'

export default function TSSidebarItem({ item, indent }) {
  const location = useLocation()
  const isActive = item.path && (
    location.pathname === item.path ||
    location.pathname.startsWith(item.path + '/') ||
    (item.path === '/ts/dashboard' && (location.pathname === '/' || location.pathname === '/dashboard'))
  )

  if (!item.path) {
    return (
      <div className="menu-item ts-menu-parent">
        <i className={`fa-solid ${item.icon}`}></i>
        <span>{item.label}</span>
        <i className="fa-solid fa-chevron-down ts-menu-chevron"></i>
      </div>
    )
  }

  return (
    <Link
      to={item.path}
      className={`menu-item ${isActive ? 'active' : ''}`}
      style={indent ? { paddingLeft: '2.75rem' } : undefined}
    >
      <i className={`fa-solid ${item.icon}`}></i>
      <span>{item.label}</span>
    </Link>
  )
}
