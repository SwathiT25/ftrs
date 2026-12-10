// Address for an iframe of a separately hosted app: http(s) only, and never
// with credentials embedded in the URL (they would ship in the bundle).
export function safeFrameUrl(value) {
  if (!value) return null
  try {
    const url = new URL(value)
    return ['http:', 'https:'].includes(url.protocol) && !url.username && !url.password ? url.href : null
  } catch {
    return null
  }
}
