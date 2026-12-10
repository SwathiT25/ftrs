// Where the events popup sits relative to the clicked point, inside the map. Pure, so it is tested without a browser.

const clamp = (v, lo, hi) => Math.min(Math.max(v, lo), Math.max(lo, hi))

export const POPUP_WIDTH = 372
export const POPUP_MAX_HEIGHT = 460
export const POPUP_GAP = 16
export const POPUP_MARGIN = 10

/** Size the popup can have in a map of `bounds` ({width, height}). */
export function popupSize(bounds) {
  return {
    w: Math.min(POPUP_WIDTH, Math.max(240, bounds.width - 2 * POPUP_MARGIN)),
    maxH: Math.max(160, Math.min(POPUP_MAX_HEIGHT, bounds.height - 2 * POPUP_MARGIN)),
  }
}

/**
 * Position of the popup for a click at (x, y) in the map's own pixel space.
 * It opens to the right of the point, flips to the left when there is no room, and is clamped so it never leaves the
 * map. `arrowTop` is where the pointer sits on the popup's near edge (it keeps pointing at the click even when the
 * popup had to slide up or down to fit).
 */
export function placePopup({ x, y }, { w, h }, bounds, { gap = POPUP_GAP, margin = POPUP_MARGIN } = {}) {
  let side = 'right'
  let left = x + gap
  if (left + w + margin > bounds.width) {
    side = 'left'
    left = x - gap - w
  }
  left = clamp(left, margin, bounds.width - w - margin)
  const top = clamp(y - 28, margin, bounds.height - h - margin)
  const arrowTop = clamp(y - top, 18, h - 18)
  return { left, top, side, arrowTop }
}

/** Is the point (x, y) inside the map? A click that scrolled out of view should not keep a popup floating. */
export function isInside({ x, y }, bounds) {
  return x >= 0 && y >= 0 && x <= bounds.width && y <= bounds.height
}
