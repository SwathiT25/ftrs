const FOCUSABLE_SELECTOR = 'a[href], button, input, select, textarea, [tabindex]'

export function getVisibleModalControls(dialog) {
  if (!dialog) return []
  return [...dialog.querySelectorAll(FOCUSABLE_SELECTOR)].filter(element => {
    if (element.tabIndex < 0 || element.matches(':disabled, input[type="hidden"]')) return false
    if (element.closest('[hidden], [aria-hidden="true"], [inert]')) return false
    if (!element.getClientRects().length) return false
    const style = element.ownerDocument.defaultView.getComputedStyle(element)
    return style.visibility !== 'hidden' && style.visibility !== 'collapse' && style.display !== 'none'
  })
}

/** Return a target only when Tab must be intercepted; otherwise use native Tab. */
export function getModalTabTarget(dialog, activeElement, backwards = false) {
  const controls = getVisibleModalControls(dialog)
  if (!controls.length) return dialog
  const first = controls[0]
  const last = controls.at(-1)
  if (!controls.includes(activeElement)) return backwards ? last : first
  if (backwards && activeElement === first) return last
  if (!backwards && activeElement === last) return first
  return null
}
