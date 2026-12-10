import React, { useEffect, useRef, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { tsApi } from '../api/tsClient'

const POLL_MS = 45000

export default function NotificationBell() {
  const [unread, setUnread] = useState(0)
  const [open, setOpen] = useState(false)
  const [items, setItems] = useState([])
  const [loading, setLoading] = useState(false)
  const ref = useRef(null)
  const navigate = useNavigate()

  useEffect(() => {
    let cancelled = false
    const poll = () => {
      tsApi.notificationsCount().then((d) => {
        if (!cancelled) setUnread(d.unread || 0)
      }).catch(() => {})
    }
    poll()
    const id = setInterval(poll, POLL_MS)
    return () => { cancelled = true; clearInterval(id) }
  }, [])

  useEffect(() => {
    function onClickOutside(e) {
      if (ref.current && !ref.current.contains(e.target)) setOpen(false)
    }
    document.addEventListener('mousedown', onClickOutside)
    return () => document.removeEventListener('mousedown', onClickOutside)
  }, [])

  const togglePopover = () => {
    const next = !open
    setOpen(next)
    if (next) {
      setLoading(true)
      tsApi.listNotifications({ limit: 10 }).then((d) => setItems(d.items || [])).finally(() => setLoading(false))
    }
  }

  const handleItemClick = async (n) => {
    if (!n.read_at) {
      await tsApi.markNotificationRead(n.id).catch(() => {})
      setUnread((u) => Math.max(0, u - 1))
    }
    setOpen(false)
    if (n.link_path) navigate(n.link_path)
  }

  const markAllRead = async () => {
    await tsApi.markAllNotificationsRead().catch(() => {})
    setUnread(0)
    setItems((its) => its.map((n) => ({ ...n, read_at: n.read_at || new Date().toISOString() })))
  }

  return (
    <div className="ts-notif-bell-wrap" ref={ref}>
      <button className="btn btn-xs btn-outline ts-notif-bell" onClick={togglePopover} title="Notifications">
        <i className="fa-solid fa-bell"></i>
        {unread > 0 && <span className="ts-notif-badge">{unread > 99 ? '99+' : unread}</span>}
      </button>
      {open && (
        <div className="ts-notif-popover">
          <div className="ts-notif-popover-header">
            <span>Notifications</span>
            <button className="btn btn-xs btn-outline" onClick={markAllRead}>Mark all read</button>
          </div>
          <div className="ts-notif-popover-list">
            {loading && <div className="ts-notif-empty">Loading...</div>}
            {!loading && items.length === 0 && <div className="ts-notif-empty">No notifications yet.</div>}
            {items.map((n) => (
              <div
                key={n.id}
                className={`ts-notif-item ts-notif-${n.severity} ${!n.read_at ? 'unread' : ''}`}
                onClick={() => handleItemClick(n)}
              >
                <div className="ts-notif-item-title">{n.title}</div>
                {n.body && <div className="ts-notif-item-body">{n.body}</div>}
                <div className="ts-notif-item-time">{new Date(n.created_at).toLocaleString()}</div>
              </div>
            ))}
          </div>
          <div className="ts-notif-popover-footer">
            <button className="btn btn-xs btn-outline" onClick={() => { setOpen(false); navigate('/ts/notifications') }}>
              View all
            </button>
          </div>
        </div>
      )}
    </div>
  )
}
