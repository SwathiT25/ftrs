import { useState } from 'react'
import { createPortal } from 'react-dom'

export default function LeftSubMenu({ items = [], activeId, onSelect, module }) {
  const [collapsed, setCollapsed] = useState(false)
  // .lsm-sidebar has overflow:hidden (needed for its width-collapse
  // animation), so a tooltip positioned relative to the nav item would be
  // clipped at the sidebar's own edge. Portaled to <body> as position:fixed
  // instead, same fix shape as SideNavBar's tooltip but JS-positioned since
  // CSS alone can't escape an ancestor's overflow:hidden.
  const [hovered, setHovered] = useState(null) // { label, top, left }
  const moduleColor = module?.color || 'var(--blue-electric)'
  const moduleGlow = module?.glow || 'var(--blue-glow)'

  const showTooltip = (event, label) => {
    if (!collapsed) return
    const rect = event.currentTarget.getBoundingClientRect()
    setHovered({ label, top: rect.top + rect.height / 2, left: rect.right + 10 })
  }
  const hideTooltip = () => setHovered(null)

  return (
    <aside className={`lsm-sidebar${collapsed ? ' collapsed' : ''}`}>
      <div className="lsm-mod-header">
        {!collapsed && (
          <>
            <div className="lsm-mod-icon" style={{ color: moduleColor, background: moduleGlow, borderColor: moduleColor + '40' }}>
              {module?.icon || '◈'}
            </div>
            <div className="lsm-mod-info">
              <div className="lsm-mod-name" style={{ color: moduleColor }}>{module?.shortName || 'MOD'}</div>
              <div className="lsm-mod-label">Active Module</div>
            </div>
          </>
        )}
        <button className="lsm-collapse-btn" onClick={() => setCollapsed(!collapsed)}>
          {collapsed ? '›' : '‹'}
        </button>
      </div>

      <nav className="lsm-nav">
        {!collapsed && <div className="lsm-nav-section-label">Navigation</div>}
        {items.map((item, i) => (
          <button
            type="button"
            key={item.id}
            disabled={Boolean(item.disabled)}
            aria-label={item.disabled ? `${item.label} — unavailable` : item.label}
            className={`lsm-nav-item${activeId === item.id ? ' active' : ''}`}
            onClick={() => onSelect && onSelect(item.id)}
            title={item.disabled ? `${item.label} — unavailable` : undefined}
            onMouseEnter={(e) => showTooltip(e, item.label)}
            onMouseLeave={hideTooltip}
            onFocus={(e) => showTooltip(e, item.label)}
            onBlur={hideTooltip}
            style={{ animationDelay: `${i * 30}ms`, ...(item.disabled ? { opacity: 0.55, cursor: 'not-allowed' } : {}) }}
          >
            <span className="lsm-nav-icon" style={{ color: moduleColor }}>{item.icon}</span>
            {!collapsed && <span className="lsm-nav-label">{item.label}{item.disabled ? ' (unavailable)' : ''}</span>}
            {activeId === item.id && !collapsed && (
              <span className="lsm-active-bar" style={{ background: moduleColor }} />
            )}
          </button>
        ))}
      </nav>

      {hovered && createPortal(
        <div className="lsm-tooltip" style={{ top: hovered.top, left: hovered.left }}>
          {hovered.label}
        </div>,
        document.body,
      )}
    </aside>
  )
}
