import { useState, useRef, useEffect, useId } from 'react'

function Chevron() {
  return (
    <svg viewBox="0 0 12 12" width="10" height="10" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d="M3 4.5 6 7.5 9 4.5" />
    </svg>
  )
}

function Check() {
  return (
    <svg viewBox="0 0 12 12" width="12" height="12" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d="M2.5 6.5 5 9l4.5-5.5" />
    </svg>
  )
}

/**
 * Compact mode selector that lives in the chat input box (shared by
 * FloatingChatBox and ChatbotPanel). `modes` is [{key, label, description?}];
 * the caller owns validation and persistence inside `onChange(key)`.
 * With fewer than two modes there is nothing to choose, so it renders nothing.
 */
export default function ChatModePicker({ modes, value, onChange, ariaLabel = 'Chat source' }) {
  const list = Array.isArray(modes) ? modes : []
  const [open, setOpen] = useState(false)
  const [active, setActive] = useState(0)
  const rootRef = useRef(null)
  const triggerRef = useRef(null)
  const listRef = useRef(null)
  const uid = useId()
  const current = list.find(mode => mode.key === value)

  useEffect(() => {
    if (!open) return undefined
    listRef.current?.focus()
    const onPointerDown = event => {
      if (!rootRef.current?.contains(event.target)) setOpen(false)
    }
    document.addEventListener('pointerdown', onPointerDown)
    return () => document.removeEventListener('pointerdown', onPointerDown)
  }, [open])

  if (list.length < 2) return null

  const optionId = index => `${uid}-opt-${index}`
  const openMenu = () => {
    setActive(Math.max(0, list.findIndex(mode => mode.key === value)))
    setOpen(true)
  }
  const close = returnFocus => {
    setOpen(false)
    if (returnFocus) triggerRef.current?.focus()
  }
  const select = index => {
    const mode = list[index]
    if (mode) onChange?.(mode.key)
    close(true)
  }

  const onTriggerKeyDown = event => {
    if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
      event.preventDefault()
      if (!open) openMenu()
    } else if (event.key === 'Escape' && open) {
      event.preventDefault()
      event.stopPropagation()
      close(true)
    }
  }

  const onListKeyDown = event => {
    const last = list.length - 1
    switch (event.key) {
      case 'ArrowDown': event.preventDefault(); setActive(i => (i >= last ? 0 : i + 1)); break
      case 'ArrowUp': event.preventDefault(); setActive(i => (i <= 0 ? last : i - 1)); break
      case 'Home': event.preventDefault(); setActive(0); break
      case 'End': event.preventDefault(); setActive(last); break
      case 'Enter':
      case ' ': event.preventDefault(); select(active); break
      case 'Escape':
        // Stop here: the drawer closes itself on a window-level Escape.
        event.preventDefault(); event.stopPropagation(); close(true); break
      case 'Tab': setOpen(false); break
      default: break
    }
  }

  return (
    <div className="cmp" ref={rootRef}>
      <button
        ref={triggerRef}
        type="button"
        className="cmp-trigger"
        aria-haspopup="listbox"
        aria-expanded={open}
        aria-label={`${ariaLabel}: ${current?.label || 'none selected'}`}
        title={current?.description ? `${current.label} - ${current.description}` : undefined}
        onClick={() => (open ? close(false) : openMenu())}
        onKeyDown={onTriggerKeyDown}
      >
        <span className="cmp-trigger-label">{current?.label || 'Select source'}</span>
        <Chevron />
      </button>
      {open && (
        <div
          ref={listRef}
          className="cmp-menu"
          role="listbox"
          tabIndex={-1}
          aria-label={ariaLabel}
          aria-activedescendant={optionId(active)}
          onKeyDown={onListKeyDown}
          onBlur={event => { if (!rootRef.current?.contains(event.relatedTarget)) setOpen(false) }}
        >
          {list.map((mode, index) => (
            <div
              key={mode.key}
              id={optionId(index)}
              role="option"
              aria-selected={mode.key === value}
              className={`cmp-option${index === active ? ' active' : ''}${mode.key === value ? ' selected' : ''}`}
              // Keep focus on the listbox so its blur handler does not close the menu before the click lands.
              onMouseDown={event => event.preventDefault()}
              onMouseEnter={() => setActive(index)}
              onClick={() => select(index)}
            >
              <span className="cmp-option-text">
                <span className="cmp-option-label">{mode.label}</span>
                {mode.description && <span className="cmp-option-desc">{mode.description}</span>}
              </span>
              <span className="cmp-option-check">{mode.key === value && <Check />}</span>
            </div>
          ))}
        </div>
      )}
    </div>
  )
}
