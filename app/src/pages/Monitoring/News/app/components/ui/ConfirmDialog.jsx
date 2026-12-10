import { useEffect, useRef } from 'react'

/** A small centred question with Cancel and a confirm button. Esc and the backdrop cancel. Focus starts on Cancel. */
export function ConfirmDialog({ open, title, message, confirmLabel = 'Confirm', danger = false, busy = false, onConfirm, onCancel }) {
  const cancelRef = useRef(null)
  useEffect(() => {
    if (!open) return undefined
    const onKey = (e) => { if (e.key === 'Escape') onCancel() }
    document.addEventListener('keydown', onKey)
    cancelRef.current?.focus()
    return () => document.removeEventListener('keydown', onKey)
  }, [open, onCancel])
  if (!open) return null
  return (
    <div className="fixed inset-0 z-[60] flex items-center justify-center p-4" role="alertdialog" aria-modal="true" aria-label={title}>
      <div className="absolute inset-0" style={{ background: 'var(--newsmon-overlay)' }} onClick={onCancel} />
      <div className="relative w-full max-w-[440px] rounded-2xl p-6" style={{ background: 'var(--bg-elevated)', border: '1px solid var(--border)' }}>
        <h2 className="text-[16px] font-semibold mb-2">{title}</h2>
        <p className="text-[13.5px] mb-5" style={{ color: 'var(--text-secondary)' }}>{message}</p>
        <div className="flex justify-end gap-2">
          <button ref={cancelRef} type="button" onClick={onCancel} className="px-4 py-2 rounded-lg text-[13px] font-medium" style={{ background: 'var(--surface)', border: '1px solid var(--border)' }}>Cancel</button>
          <button type="button" disabled={busy} onClick={onConfirm} className="px-4 py-2 rounded-lg text-[13px] font-medium disabled:opacity-60"
            style={danger ? { background: 'var(--status-critical)', color: '#fff' } : { background: 'var(--accent)', color: '#fff' }}>{busy ? 'Working…' : confirmLabel}</button>
        </div>
      </div>
    </div>
  )
}
