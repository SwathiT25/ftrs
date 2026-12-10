import React from 'react'
import { useLocation } from 'react-router-dom'
import TSSidebarItem from './TSSidebarItem'

export default function TSSidebarSection({ section }) {
  const location = useLocation()
  const [manualOpen, setManualOpen] = React.useState(null)

  // Default to expanded so all sections and sub-items are immediately visible in the unified sidebar.
  // Users can click the section header to collapse/expand at will.
  const expanded = manualOpen !== null ? manualOpen : true

  return (
    <div className="ts-sidebar-section">
      <button
        type="button"
        className="menu-item ts-menu-parent-btn"
        onClick={() => setManualOpen(!expanded)}
      >
        <i className={`fa-solid ${section.icon}`}></i>
        <span>{section.label}</span>
        <i className={`fa-solid fa-chevron-${expanded ? 'up' : 'down'} ts-menu-chevron`}></i>
      </button>
      {expanded && (
        <div className="ts-sidebar-children">
          {(section.children || []).map((child) => (
            <TSSidebarItem key={child.path} item={child} indent />
          ))}
        </div>
      )}
    </div>
  )
}
