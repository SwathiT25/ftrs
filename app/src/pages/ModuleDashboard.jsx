import AppShell from '../layout/AppShell'
import { MODULES } from '../data/modules'

export default function ModuleDashboard({ moduleId }) {
  const module = MODULES.find(m => m.id === moduleId)
  if (!module) return null
  return <AppShell moduleId={moduleId}><DashboardContent module={module} /></AppShell>
}

function DashboardContent({ module }) {
  return (
    <main className="md-content" aria-labelledby="module-dashboard-title">
      <section className="md-overview-card" style={{ border: `1px solid ${module.color}40` }}>
        <div className="md-overview-icon" aria-hidden="true">{module.icon}</div>
        <div className="md-overview-info">
          <h1 id="module-dashboard-title" className="md-overview-name" style={{ color: module.color }}>{module.name}</h1>
          <p className="md-overview-tagline">{module.tagline}</p>
        </div>
      </section>
      <section className="md-panel-card" aria-live="polite">
        <h2 className="md-panel-title">Operational data unavailable</h2>
        <p>Live statistics, alerts, detections, and pipeline health are not connected for this module. No sample values are shown.</p>
      </section>
    </main>
  )
}
