import React, { useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { useApiResource } from '../hooks/useApiResource'
import { tsApi } from '../api/tsClient'
import SectionHeader from '../components/SectionHeader'
import Badge from '../../components/ui/Badge'

const SEVERITY_BADGE = { info: 'processing', warning: 'stopped', error: 'failed' }

export default function NotificationsPage() {
  const [unreadOnly, setUnreadOnly] = useState(false)
  const navigate = useNavigate()
  const notifs = useApiResource(() => tsApi.listNotifications({ limit: 100, unread_only: unreadOnly }), [unreadOnly])

  const markRead = async (n) => {
    if (n.read_at) return
    await tsApi.markNotificationRead(n.id).catch(() => {})
    notifs.refetch()
  }

  const markAll = async () => {
    await tsApi.markAllNotificationsRead().catch(() => {})
    notifs.refetch()
  }

  const dismiss = async (n) => {
    await tsApi.deleteNotification(n.id).catch(() => {})
    notifs.refetch()
  }

  const openLink = (n) => {
    markRead(n)
    if (n.link_path) navigate(n.link_path)
  }

  const items = notifs.data?.items || []

  return (
    <section className="view-section active">
      <div className="content-card">
        <SectionHeader
          title="Notifications"
          actions={
            <>
              <label style={{ display: 'flex', alignItems: 'center', gap: '6px', fontSize: '0.85rem' }}>
                <input type="checkbox" checked={unreadOnly} onChange={(e) => setUnreadOnly(e.target.checked)} />
                Unread only
              </label>
              <button className="btn btn-sm btn-outline" onClick={markAll}>Mark all read</button>
              <button className="btn btn-sm btn-outline" onClick={notifs.refetch} disabled={notifs.loading}>
                <i className={`fa-solid fa-arrows-rotate ${notifs.loading ? 'fa-spin' : ''}`}></i> Refresh
              </button>
            </>
          }
        />
        <div className="card-body p-0">
          {notifs.loading && <div className="text-center py-5 text-muted">Loading...</div>}
          {notifs.error && <div className="text-center py-5 text-muted">Failed to load notifications.</div>}
          {!notifs.loading && items.length === 0 && (
            <div className="text-center py-5 text-muted">No notifications.</div>
          )}
          {items.map((n) => (
            <div
              key={n.id}
              className="card-body border-bottom"
              style={{
                display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start', gap: '12px',
                borderLeft: n.read_at ? 'none' : '3px solid var(--accent-cyan)',
                cursor: n.link_path ? 'pointer' : 'default',
              }}
              onClick={() => n.link_path && openLink(n)}
            >
              <div>
                <div style={{ display: 'flex', alignItems: 'center', gap: '8px', marginBottom: '4px' }}>
                  <Badge status={SEVERITY_BADGE[n.severity] || 'pending'} label={n.severity} />
                  <strong>{n.title}</strong>
                </div>
                {n.body && <p className="text-muted" style={{ margin: '0 0 4px' }}>{n.body}</p>}
                <span className="text-muted" style={{ fontSize: '0.75rem' }}>
                  {n.created_at ? new Date(n.created_at).toLocaleString() : ''}
                </span>
              </div>
              <div style={{ display: 'flex', gap: '6px', flexShrink: 0 }}>
                {!n.read_at && (
                  <button className="btn btn-xs btn-outline" onClick={(e) => { e.stopPropagation(); markRead(n) }}>
                    Mark read
                  </button>
                )}
                <button className="btn btn-xs btn-outline" title="Dismiss" onClick={(e) => { e.stopPropagation(); dismiss(n) }}>
                  <i className="fa-solid fa-xmark"></i>
                </button>
              </div>
            </div>
          ))}
        </div>
      </div>
    </section>
  )
}
