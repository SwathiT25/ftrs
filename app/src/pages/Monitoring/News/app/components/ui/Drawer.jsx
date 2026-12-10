import { useEffect, useRef } from 'react'
import { X } from 'lucide-react'

/** A panel that slides in from the right. Esc, the backdrop and the close button all close it. */
export function Drawer({ open, onClose, title, children, width = 560 }) {
  const closeRef = useRef(null)
  useEffect(() => {
    if (!open) return undefined
    const onKey = (e) => { if (e.key === 'Escape') onClose() }
    document.addEventListener('keydown', onKey)
    closeRef.current?.focus()
    return () => document.removeEventListener('keydown', onKey)
  }, [open, onClose])
  if (!open) return null
  return (
    <div className="fixed inset-0 z-50 flex justify-end" role="dialog" aria-modal="true" aria-label={title}>
      <div className="absolute inset-0" style={{ background: 'var(--newsmon-overlay)' }} onClick={onClose} />
      <aside className="relative h-full overflow-y-auto w-full" style={{ maxWidth: width, background: 'var(--bg-elevated)', borderLeft: '1px solid var(--border)' }}>
        <div className="sticky top-0 flex items-start gap-3 px-5 py-4 z-10" style={{ background: 'var(--bg-elevated)', borderBottom: '1px solid var(--border-soft)' }}>
          <h2 className="text-[15px] font-semibold flex-1 leading-snug">{title}</h2>
          <button ref={closeRef} type="button" onClick={onClose} aria-label="Close" className="p-1.5 rounded-lg" style={{ color: 'var(--text-secondary)', border: '1px solid var(--border-soft)' }}><X size={16} /></button>
        </div>
        <div className="px-5 py-4">{children}</div>
      </aside>
    </div>
  )
}
