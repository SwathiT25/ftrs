import { useEffect, useId, useRef } from 'react'
import { getModalTabTarget, getVisibleModalControls } from './modalFocus.js'

/** Accessible modal primitive for feature owners to adopt after handoff. */
export default function AccessibleModal({ open, title, onClose, children, footer, closeLabel = 'Close dialog', closeDisabled = false }) {
  const generatedId = useId()
  const titleId = `accessible-modal-title-${generatedId}`
  const dialogRef = useRef(null)
  const onCloseRef = useRef(onClose)
  const closeDisabledRef = useRef(closeDisabled)
  onCloseRef.current = onClose
  closeDisabledRef.current = closeDisabled

  useEffect(() => {
    if (!open) return undefined
    const previousFocus = document.activeElement
    const previousOverflow = document.body.style.overflow
    document.body.style.overflow = 'hidden'
    const onKeyDown = event => {
      if (event.key === 'Escape' && !closeDisabledRef.current) {
        event.preventDefault()
        onCloseRef.current?.()
      } else if (event.key === 'Tab') {
        const target = getModalTabTarget(dialogRef.current, document.activeElement, event.shiftKey)
        if (target) { event.preventDefault(); target.focus() }
      }
    }
    document.addEventListener('keydown', onKeyDown)
    ;(getVisibleModalControls(dialogRef.current)[0] || dialogRef.current)?.focus()
    return () => {
      document.removeEventListener('keydown', onKeyDown)
      document.body.style.overflow = previousOverflow
      previousFocus?.focus?.()
    }
  }, [open])

  if (!open) return null
  return (
    <div className="ui-modal-backdrop" onMouseDown={event => { if (!closeDisabled && event.target === event.currentTarget) onCloseRef.current?.() }}>
      <section ref={dialogRef} className="ui-modal" role="dialog" aria-modal="true" aria-labelledby={titleId} tabIndex={-1}>
        <header className="ui-modal-header">
          <h2 className="ui-modal-title" id={titleId}>{title}</h2>
          <button className="ui-modal-close" type="button" disabled={closeDisabled} onClick={() => onCloseRef.current?.()} aria-label={closeLabel}>×</button>
        </header>
        <div className="ui-modal-body">{children}</div>
        {footer && <footer className="ui-modal-footer">{footer}</footer>}
      </section>
    </div>
  )
}
