export default function NewsMediaNotifications() {
  return (
    <div className="nmn-panel">
      <div className="nmn-header">
        <div className="nmn-header-left">
          <span className="pulse-dot" />
          <span className="nmn-title">News Media Notifications</span>
        </div>
      </div>
      <div className="nmn-list">
        <div className="nmn-item">
          <div className="nmn-item-content">
            <div className="nmn-headline">No news notification feed is connected. Headlines and severity are unavailable.</div>
          </div>
        </div>
      </div>
    </div>
  )
}
