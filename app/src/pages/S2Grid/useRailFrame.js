import { useCallback, useEffect, useRef, useState } from 'react'

// State of the dashboard frame: which rails are collapsed (remembered across visits, the pair is stored under
// one key, as the standalone UI's dock.js did) and the drag-resizable width of the left rail. Shared by the
// S2 page and the EVG view so both open with the same panels the way the viewer left them.
export const RAILS_KEY = 's2grid.panels.v1'
export const LEFT_W_KEY = 's2grid.leftWidth.v1'
export const LEFT_W_DEFAULT = 320
export const LEFT_W_MIN = 240
export const LEFT_W_MAX = 1600            // what a saved width may be; while dragging, the real limit is the window (see CENTER_MIN)
export const RIGHT_W_KEY = 'instability.rightWidth.v1'
export const RIGHT_W_DEFAULT = 400
export const RIGHT_W_MIN = 240
export const RIGHT_W_MAX = 1600
export const CENTER_MIN = 220             // the map always keeps at least this much, however wide the rails are dragged

export function readLeftWidth() {
  try {
    const v = Number(localStorage.getItem(LEFT_W_KEY))
    return Number.isFinite(v) && v >= LEFT_W_MIN && v <= LEFT_W_MAX ? v : LEFT_W_DEFAULT
  } catch {
    return LEFT_W_DEFAULT
  }
}

export function readRightWidth() {
  try {
    const v = Number(localStorage.getItem(RIGHT_W_KEY))
    return Number.isFinite(v) && v >= RIGHT_W_MIN && v <= RIGHT_W_MAX ? v : RIGHT_W_DEFAULT
  } catch {
    return RIGHT_W_DEFAULT
  }
}

export function readRails() {
  try {
    return { left: false, right: false, ...(JSON.parse(localStorage.getItem(RAILS_KEY)) || {}) }
  } catch {
    return { left: false, right: false }
  }
}

/** Rail state + the handlers DashboardFrame needs. `resizeSignal` is bumped on every toggle / resize end so a map can re-measure itself. */
export function useRailFrame() {
  const [rails, setRails] = useState(readRails)
  const [leftWidth, setLeftWidth] = useState(readLeftWidth)
  const [rightWidth, setRightWidth] = useState(readRightWidth)
  const [resizing, setResizing] = useState(false)
  const sideRef = useRef('left')           // which rail the current drag moves
  const bodyRef = useRef(null)
  const [resizeSignal, setResizeSignal] = useState(0)

  const toggleRail = useCallback((side) => {
    setRails(prev => {
      const next = { ...prev, [side]: !prev[side] }
      try { localStorage.setItem(RAILS_KEY, JSON.stringify(next)) } catch { /* private mode */ }
      return next
    })
    setResizeSignal(n => n + 1)
  }, [])

  useEffect(() => {
    try { localStorage.setItem(LEFT_W_KEY, String(leftWidth)) } catch { /* private mode */ }
  }, [leftWidth])

  useEffect(() => {
    try { localStorage.setItem(RIGHT_W_KEY, String(rightWidth)) } catch { /* private mode */ }
  }, [rightWidth])

  // `side` = 'left' | 'right': the handle on that rail's edge. Either rail can be dragged as far as the window allows: the map keeps CENTER_MIN
  // and the other rail keeps the width it has (a collapsed rail takes none).
  const startResize = useCallback((e, side = 'left') => {
    e.preventDefault()
    e.currentTarget.setPointerCapture?.(e.pointerId)
    sideRef.current = side
    setResizing(true)
  }, [])
  const doResize = useCallback(e => {
    if (!bodyRef.current) return
    const box = bodyRef.current.getBoundingClientRect()
    if (sideRef.current === 'right') {
      const other = rails.left ? 0 : leftWidth
      const max = Math.max(RIGHT_W_MIN, box.width - other - CENTER_MIN)
      setRightWidth(Math.round(Math.min(max, Math.max(RIGHT_W_MIN, box.right - e.clientX))))
    } else {
      const other = rails.right ? 0 : rightWidth
      const max = Math.max(LEFT_W_MIN, box.width - other - CENTER_MIN)
      setLeftWidth(Math.round(Math.min(max, Math.max(LEFT_W_MIN, e.clientX - box.left))))
    }
  }, [rails.left, rails.right, leftWidth, rightWidth])
  const endResize = useCallback(() => {
    setResizing(false)
    setResizeSignal(n => n + 1)               // the map was sized for the old width
  }, [])
  const resetWidth = useCallback((side = 'left') => { if (side === 'right') setRightWidth(RIGHT_W_DEFAULT); else setLeftWidth(LEFT_W_DEFAULT); setResizeSignal(n => n + 1) }, [])

  return { rails, toggleRail, leftWidth, rightWidth, resizing, bodyRef, resizeSignal, startResize, doResize, endResize, resetWidth }
}
