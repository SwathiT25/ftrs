import React, { useEffect, useRef, useState } from 'react'

function formatTime(ts) {
  return new Date(ts).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' })
}

const LEVEL_ICON = {
  info: 'fa-solid fa-circle-info',
  success: 'fa-solid fa-circle-check',
  error: 'fa-solid fa-triangle-exclamation'
}

export default function CrawlLogPanel({ logs, defaultOpen = false }) {
  const [isOpen, setIsOpen] = useState(defaultOpen)
  const bodyRef = useRef(null)

  useEffect(() => {
    if (isOpen && bodyRef.current) {
      bodyRef.current.scrollTop = bodyRef.current.scrollHeight
    }
  }, [logs, isOpen])

  return (
    <div className="content-card log-panel-card">
      <button
        type="button"
        className="log-panel-toggle"
        onClick={() => setIsOpen(!isOpen)}
      >
        <span>
          <i className="fa-solid fa-terminal"></i> Live Crawl Log
          <span className="log-panel-count">{logs.length}</span>
        </span>
        <i className={`fa-solid fa-chevron-${isOpen ? 'up' : 'down'}`}></i>
      </button>
      {isOpen && (
        <div className="log-panel-body" ref={bodyRef}>
          {logs.length === 0 ? (
            <div className="log-panel-empty">No activity logged yet.</div>
          ) : (
            logs.map((entry, idx) => (
              <div key={idx} className={`log-line log-line-${entry.level}`}>
                <span className="log-line-time">{formatTime(entry.ts)}</span>
                <i className={LEVEL_ICON[entry.level] || LEVEL_ICON.info}></i>
                <span className="log-line-msg">{entry.message}</span>
              </div>
            ))
          )}
        </div>
      )}
    </div>
  )
}