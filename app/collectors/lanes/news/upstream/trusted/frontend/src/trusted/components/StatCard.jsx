import React from 'react'

// Mirrors the existing .metric-card markup (views/DashboardView.jsx) so
// the new section's KPI rows look identical to the legacy app's, with no
// new CSS needed.
export default function StatCard({ icon, bg = 'bg-cyan', label, value, loading, onClick, style, title }) {
  return (
    <div className="metric-card" onClick={onClick} style={style} title={title}>
      <div className={`metric-icon ${bg}`}>
        <i className={`fa-solid ${icon}`}></i>
      </div>
      <div className="metric-info">
        <span className="metric-label">{label}</span>
        <h3 className="metric-val">{loading ? '--' : value}</h3>
      </div>
    </div>
  )
}

