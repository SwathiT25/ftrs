import { useCallback, useEffect, useRef, useState } from 'react'

const DEFAULT_STORAGE_KEY = 'intel_ops_chat_bubble_pos'
const SIZE = 56
const MARGIN = 20
// A pointer that moves less than this between down and up is a click, not a
// drag -- without it, the tiny jitter of a normal press would swallow the tap
// that opens the chat.
const DRAG_THRESHOLD = 4

function clamp(value, min, max) {
  return Math.min(Math.max(Number.isFinite(value) ? value : min, min), max)
}

function clampPos(pos, size = SIZE) {
  const axis = (value, viewport) => {
    const space = Math.max(0, viewport - size)
    const margin = Math.min(MARGIN, space / 2)
    return clamp(value, margin, Math.max(margin, space - margin))
  }
  return { left: axis(pos.left, window.innerWidth), top: axis(pos.top, window.innerHeight) }
}

/** Bottom-right, unless offsetLeft is set. offsetRight nudges a right-side bubble left. */
function defaultPos({ size = SIZE, offsetRight = 0, offsetBottom = 0, offsetLeft = null } = {}) {
  return clampPos({
    left: offsetLeft == null
      ? window.innerWidth - size - MARGIN - offsetRight
      : offsetLeft,
    top: window.innerHeight - size - MARGIN - offsetBottom,
  }, size)
}

function readStored(storageKey, size) {
  try {
    const raw = JSON.parse(localStorage.getItem(storageKey))
    if (!raw || !Number.isFinite(raw.left) || !Number.isFinite(raw.top)) return null
    return clampPos(raw, size)
  } catch {
    return null
  }
}

/**
 * Make a fixed launcher bubble draggable anywhere on screen.
 *
 * Drag and click share one pointer gesture, separated by distance: anything
 * under DRAG_THRESHOLD px still fires onClick, so the bubble does not stop
 * being a button by becoming draggable. `onClick` is not used on the element
 * itself -- a drag that ends over the button would otherwise fire it.
 *
 * @param {() => void} onClick
 * @param {{ storageKey?: string, size?: number, offsetRight?: number, offsetBottom?: number, offsetLeft?: number }} [options]
 */
export default function useDraggableBubble(onClick, options = {}) {
  const storageKey = options.storageKey || DEFAULT_STORAGE_KEY
  const size = options.size || SIZE
  const offsetRight = options.offsetRight || 0
  const offsetBottom = options.offsetBottom || 0
  const offsetLeft = Number.isFinite(options.offsetLeft) ? options.offsetLeft : null

  const [pos, setPos] = useState(() => (
    typeof window === 'undefined'
      ? null
      : (readStored(storageKey, size) || defaultPos({ size, offsetRight, offsetBottom, offsetLeft }))
  ))
  const dragRef = useRef(null)
  const [dragging, setDragging] = useState(false)

  useEffect(() => {
    if (!pos) return
    try { localStorage.setItem(storageKey, JSON.stringify(pos)) } catch { /* private mode */ }
  }, [pos, storageKey])

  // A window that shrinks can otherwise leave the bubble outside the viewport
  // with no way to reach it again.
  useEffect(() => {
    const onResize = () => setPos((prev) => (prev ? clampPos(prev, size) : prev))
    window.addEventListener('resize', onResize)
    return () => window.removeEventListener('resize', onResize)
  }, [size])

  const onPointerDown = useCallback((event) => {
    if (!pos || !Number.isFinite(event.clientX) || !Number.isFinite(event.clientY)
      || (event.button !== undefined && event.button !== 0)) return
    event.preventDefault()
    dragRef.current = {
      pointerId: event.pointerId,
      x: event.clientX,
      y: event.clientY,
      start: pos,
      moved: false,
    }
    setDragging(true)
  }, [pos])

  useEffect(() => {
    if (!dragging) return undefined

    const onMove = (event) => {
      const drag = dragRef.current
      if (!drag || event.pointerId !== drag.pointerId || !Number.isFinite(event.clientX) || !Number.isFinite(event.clientY)) return
      const dx = event.clientX - drag.x
      const dy = event.clientY - drag.y
      if (!drag.moved && Math.hypot(dx, dy) < DRAG_THRESHOLD) return
      drag.moved = true
      setPos(clampPos({ left: drag.start.left + dx, top: drag.start.top + dy }, size))
    }

    const onUp = (event) => {
      const drag = dragRef.current
      if (!drag || event.pointerId !== drag.pointerId) return
      dragRef.current = null
      setDragging(false)
      if (!drag.moved && Number.isFinite(event.clientX) && Number.isFinite(event.clientY)
        && Math.hypot(event.clientX - drag.x, event.clientY - drag.y) < DRAG_THRESHOLD) onClick()
    }
    const onCancel = (event) => {
      if (event.pointerId !== dragRef.current?.pointerId) return
      dragRef.current = null
      setDragging(false)
    }

    window.addEventListener('pointermove', onMove)
    window.addEventListener('pointerup', onUp)
    window.addEventListener('pointercancel', onCancel)
    return () => {
      window.removeEventListener('pointermove', onMove)
      window.removeEventListener('pointerup', onUp)
      window.removeEventListener('pointercancel', onCancel)
    }
  }, [dragging, onClick, size])

  return { pos, dragging, onPointerDown }
}
