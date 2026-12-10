export async function copyText(
  text,
  {
    navigatorObject = typeof navigator === 'undefined' ? undefined : navigator,
    documentObject = typeof document === 'undefined' ? undefined : document,
  } = {},
) {
  try {
    const clipboard = navigatorObject?.clipboard
    if (typeof clipboard?.writeText === 'function') {
      try {
        await clipboard.writeText(text)
        return true
      } catch {
        // Fall through to the legacy path when the async clipboard is denied
        // or unavailable in the current browser context.
      }
    }
  } catch {
    // Accessing browser APIs can itself fail in restricted contexts.
  }

  let textarea
  let parent
  let activeElement
  try {
    if (
      !documentObject
      || typeof documentObject.createElement !== 'function'
      || typeof documentObject.execCommand !== 'function'
    ) return false

    parent = documentObject.body || documentObject.documentElement
    if (!parent || typeof parent.appendChild !== 'function') return false

    activeElement = documentObject.activeElement
    textarea = documentObject.createElement('textarea')
    textarea.value = text
    textarea.setAttribute('readonly', '')
    textarea.setAttribute('aria-hidden', 'true')
    textarea.style.position = 'fixed'
    textarea.style.opacity = '0'
    textarea.style.pointerEvents = 'none'
    parent.appendChild(textarea)
    textarea.focus()
    textarea.select()
    return documentObject.execCommand('copy') === true
  } catch {
    return false
  } finally {
    try {
      if (textarea?.parentNode?.removeChild) textarea.parentNode.removeChild(textarea)
    } catch {
      // Cleanup must never turn a failed copy into an uncaught exception.
    }
    try {
      if (activeElement && typeof activeElement.focus === 'function') activeElement.focus()
    } catch {
      // The previously focused element may no longer be focusable.
    }
  }
}
