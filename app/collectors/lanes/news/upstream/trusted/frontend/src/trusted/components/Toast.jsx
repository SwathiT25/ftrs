import React from 'react'

// Fixed-position, hard-to-miss notification -- replaces the old inline
// "small gray text above the table" toast every Trusted Sources page used
// to render locally, which was easy to miss (auto-dismissed in 3.5s, no
// icon/border/background, positioned above a horizontally-scrolled table).
export default function Toast({ toast, onClose }) {
  if (!toast) return null
  const color = toast.isError ? 'var(--accent-red)' : 'var(--accent-green)'
  return (
    <div
      role="status"
      style={{
        position: 'fixed', top: '20px', right: '20px', zIndex: 1000,
        minWidth: '260px', maxWidth: '420px',
        background: toast.isError ? 'rgba(239,68,68,0.12)' : 'rgba(34,197,94,0.12)',
        border: `1px solid ${color}`, color,
        borderRadius: '8px', padding: '12px 14px',
        boxShadow: '0 8px 24px rgba(0,0,0,0.4)',
        display: 'flex', alignItems: 'flex-start', gap: '10px',
        fontSize: '0.85rem', lineHeight: 1.4,
      }}
    >
      <i className={`fa-solid ${toast.isError ? 'fa-triangle-exclamation' : 'fa-circle-check'}`} style={{ marginTop: '2px' }}></i>
      <span style={{ flex: 1 }}>{toast.message}</span>
      <button
        onClick={onClose}
        aria-label="Dismiss"
        style={{ background: 'none', border: 'none', color: 'inherit', cursor: 'pointer', padding: 0, lineHeight: 1, opacity: 0.7 }}
      >
        <i className="fa-solid fa-xmark"></i>
      </button>
    </div>
  )
}
