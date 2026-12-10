import { useCallback, useRef, useState } from 'react'
import styles from './customer.module.css'

const MIN_WIDTH = 64

function readWidths(storageKey, defaults) {
  try {
    const saved = JSON.parse(localStorage.getItem(storageKey) || 'null')
    if (Array.isArray(saved) && saved.length === defaults.length && saved.every((n) => Number.isFinite(n) && n >= MIN_WIDTH)) {
      return saved.map((n) => Math.round(n))
    }
  } catch {
    /* keep defaults */
  }
  return defaults
}

/**
 * Pixel widths for one table, restored from localStorage.
 * Dragging a header edge updates that column only.
 */
export function useColumnWidths(storageKey, defaults) {
  const [widths, setWidths] = useState(() => readWidths(storageKey, defaults))
  const widthsRef = useRef(widths)
  widthsRef.current = widths

  const startResize = useCallback((index, event) => {
    if (event.button != null && event.button !== 0) return
    event.preventDefault()
    event.stopPropagation()
    const startX = event.clientX
    const startW = widthsRef.current[index] ?? defaults[index] ?? MIN_WIDTH

    const move = (e) => {
      const next = Math.max(MIN_WIDTH, Math.round(startW + e.clientX - startX))
      const current = widthsRef.current
      if (current[index] === next) return
      const copy = current.slice()
      copy[index] = next
      widthsRef.current = copy
      setWidths(copy)
    }
    const end = () => {
      window.removeEventListener('pointermove', move)
      window.removeEventListener('pointerup', end)
      window.removeEventListener('pointercancel', end)
      document.body.style.cursor = ''
      document.body.style.userSelect = ''
      try {
        localStorage.setItem(storageKey, JSON.stringify(widthsRef.current))
      } catch {
        /* storage full or blocked */
      }
    }

    window.addEventListener('pointermove', move)
    window.addEventListener('pointerup', end)
    window.addEventListener('pointercancel', end)
    document.body.style.cursor = 'col-resize'
    document.body.style.userSelect = 'none'
  }, [defaults, storageKey])

  const tableWidth = widths.reduce((sum, width) => sum + width, 0)
  return { widths, startResize, tableWidth }
}

export function HeadCell({ width, onResize, children }) {
  return (
    <th style={{ width }}>
      {children}
      <ResizeHandle onPointerDown={onResize} />
    </th>
  )
}

export function ResizeHandle({ onPointerDown }) {
  return (
    <span
      className={styles.colResize}
      role="separator"
      aria-orientation="vertical"
      aria-label="Drag to resize column"
      title="Drag to resize"
      onPointerDown={onPointerDown}
      onClick={(e) => e.stopPropagation()}
    />
  )
}
