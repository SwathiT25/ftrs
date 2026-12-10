export default function SystemAlerts() {
  return (
    <div className="sa-panel">
      <div className="sa-header">
        <div className="sa-header-left">
          <span className="pulse-dot" />
          <span className="sa-title">System Alerts</span>
        </div>
      </div>
      <div className="sa-list">
        <div className="sa-empty">No system alert feed is connected. Alert status is unavailable.</div>
      </div>
    </div>
  )
}
