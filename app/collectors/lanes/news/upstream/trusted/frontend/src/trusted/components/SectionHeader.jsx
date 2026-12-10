import React from 'react'

// Mirrors the existing .card-header markup (e.g. views/HistoryView.jsx) --
// title + optional subtitle + right-aligned action buttons (refresh, add,
// etc.), reused across every new page instead of each page rolling its own.
export default function SectionHeader({ title, subtitle, actions }) {
  return (
    <div className="card-header border-bottom">
      <div>
        <h2>{title}</h2>
        {subtitle && <p className="text-muted" style={{ margin: '4px 0 0' }}>{subtitle}</p>}
      </div>
      {actions && <div style={{ display: 'flex', gap: '8px' }}>{actions}</div>}
    </div>
  )
}
