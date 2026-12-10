import { useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { MODULES } from '../data/modules'

export default function RightMenu({ currentModuleId }) {
  const navigate = useNavigate()
  const [mobileOpen, setMobileOpen] = useState(false)
  const go = route => { navigate(route); setMobileOpen(false) }
  const currentIndex = MODULES.findIndex(m => m.id === currentModuleId)
  const prevModule = currentIndex > 0 ? MODULES[currentIndex - 1] : null
  const nextModule = currentIndex < MODULES.length - 1 ? MODULES[currentIndex + 1] : null

  return (
    <>
    <button type="button" className="rm-mobile-toggle" aria-expanded={mobileOpen} aria-controls="module-navigation" onClick={() => setMobileOpen(open => !open)}>
      {mobileOpen ? 'Close navigation' : 'Module navigation'}
    </button>
    {mobileOpen && <button type="button" className="rm-mobile-backdrop" aria-label="Close module navigation" onClick={() => setMobileOpen(false)} />}
    <aside id="module-navigation" className={`rm-panel${mobileOpen ? ' rm-panel-open' : ''}`}>
      <div className="rm-panel-label">Navigation</div>
      <button type="button" className="rm-close-mobile" onClick={() => setMobileOpen(false)}>Close navigation</button>

      <button className="rm-home-btn" onClick={() => go('/')}>
        <span className="rm-home-icon">⌂</span>
        <div className="rm-btn-text">
          <span className="rm-btn-label">Main Menu</span>
          {/* `/` is the S2 grid dashboard; the globe view this used to name
              was deleted along with the old Home page. */}
          <span className="rm-btn-sub">Dashboard · Instability Analysis</span>
        </div>
      </button>

      <div className="rm-nav-section">
        <div className="rm-nav-label">Module Nav</div>
        {prevModule && (
          <button className="rm-nav-btn" onClick={() => go(prevModule.route)}>
            <span className="rm-nav-btn-meta" style={{ color: prevModule.color }}>PREV · MOD-{String(prevModule.id).padStart(2, '0')}</span>
            <span className="rm-nav-arrow" style={{ color: prevModule.color }} aria-hidden="true">‹</span>
            <div className="rm-nav-btn-content">
              <span className="rm-nav-btn-name">{prevModule.name}</span>
            </div>
          </button>
        )}
        {nextModule && (
          <button className="rm-nav-btn" onClick={() => go(nextModule.route)}>
            <div className="rm-nav-btn-content">
              <span className="rm-nav-btn-meta" style={{ color: nextModule.color }}>NEXT · MOD-{String(nextModule.id).padStart(2, '0')}</span>
              <span className="rm-nav-btn-name">{nextModule.name}</span>
            </div>
            <span className="rm-nav-arrow" style={{ color: nextModule.color }}>›</span>
          </button>
        )}
      </div>

      <div className="rm-all-modules">
        <div className="rm-nav-label">All Modules</div>
        {MODULES.map(m => (
          <button
            key={m.id}
            className={`rm-module-btn${m.id === currentModuleId ? ' active-module' : ''}`}
            onClick={() => go(m.route)}
            aria-current={m.id === currentModuleId ? 'page' : undefined}
          >
            <span className="rm-module-num" style={{ color: m.color }}>{m.id.toString().padStart(2, '0')}</span>
            <span className="rm-module-name">{m.name}</span>
            {m.id === currentModuleId && <span className="rm-active-dot" style={{ background: m.color }} />}
          </button>
        ))}
      </div>

    </aside>
    </>
  )
}
