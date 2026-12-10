/**
 * Authenticated fetch wrapper.
 *
 * Relative /api/... URLs only: Vite proxies /api in dev (vite.config.js) and
 * nginx proxies it in prod (nginx.conf), so a hardcoded host would break one
 * of the two.
 */

export const TOKEN_KEY = 'intel_ops_token'
export const USER_KEY = 'intel_ops_user'

export function getToken() {
  return localStorage.getItem(TOKEN_KEY)
}

let onUnauthorized = () => {}

/** Registered by AuthProvider so a 401 anywhere clears the session. */
export function setUnauthorizedHandler(fn) {
  onUnauthorized = typeof fn === 'function' ? fn : () => {}
}

/**
 * The backend answers with three different error envelopes:
 *   {error, detail}          - the news app's handler (most endpoints)
 *   {detail: {...}}          - FastAPI's default, used by the social app
 *   {detail: [ {msg}, ... ]} - 422 request-validation errors
 * Flatten all three into one string the UI can show verbatim.
 */
function extractMessage(body, fallback) {
  if (!body || typeof body !== 'object') return fallback
  const detail = body.detail !== undefined ? body.detail : body
  if (typeof detail === 'string') return detail
  if (Array.isArray(detail)) {
    const messages = detail.map(d => d?.msg || d?.detail).filter(Boolean)
    if (messages.length) return messages.join('; ')
  }
  if (detail && typeof detail === 'object') {
    if (typeof detail.detail === 'string') return detail.detail
    if (typeof detail.error === 'string') return detail.error
  }
  if (typeof body.error === 'string') return body.error
  return fallback
}

export async function authFetch(path, options = {}) {
  const token = getToken()
  const headers = { 'Content-Type': 'application/json', ...(options.headers || {}) }
  if (token) headers.Authorization = `Bearer ${token}`

  const response = await fetch(path, { ...options, headers })

  // 204 and other empty bodies are valid; never let JSON parsing decide.
  let body = null
  const text = await response.text()
  if (text) {
    try {
      body = JSON.parse(text)
    } catch {
      body = null
    }
  }

  if (!response.ok) {
    // 401 means the session is gone (expired token, deleted or disabled
    // account) so sign out. 403 is deliberately NOT a logout: a signed-in
    // plain user who reaches an admin route should be told they lack
    // permission, not thrown back to the login screen.
    // A delayed response from a prior account must not invalidate the new
    // account that has since signed in in this tab.
    if (response.status === 401 && getToken() === token) onUnauthorized()
    throw new Error(extractMessage(body, `Request failed (HTTP ${response.status})`))
  }

  return body
}

/**
 * Authenticated POST whose answer is a server-sent event stream (`event:` / `data:` blocks).
 * Calls `onEvent(name, data)` for each event as it arrives and resolves when the stream ends.
 * A non-2xx answer is handled exactly like authFetch (401 signs out; the error text is flattened).
 * If the server answers with plain JSON instead (an older backend), that body is delivered as a
 * single 'final' event.
 */
export async function authStream(path, { body, signal, onEvent } = {}) {
  const token = getToken()
  const headers = { 'Content-Type': 'application/json', Accept: 'text/event-stream' }
  if (token) headers.Authorization = `Bearer ${token}`

  const response = await fetch(path, { method: 'POST', headers, body, signal })
  if (!response.ok || !(response.headers.get('content-type') || '').includes('text/event-stream')) {
    let parsed = null
    const text = await response.text()
    try { parsed = text ? JSON.parse(text) : null } catch { parsed = null }
    if (!response.ok) {
      if (response.status === 401 && getToken() === token) onUnauthorized()
      throw new Error(extractMessage(parsed, `Request failed (HTTP ${response.status})`))
    }
    onEvent?.('final', parsed)
    return
  }

  const reader = response.body.getReader()
  const decoder = new TextDecoder()
  let buffer = ''
  const dispatch = block => {
    let name = 'message'
    const data = []
    for (const line of block.split('\n')) {
      if (line.startsWith('event:')) name = line.slice(6).trim()
      else if (line.startsWith('data:')) data.push(line.slice(5).replace(/^ /, ''))
    }
    if (!data.length) return            // comment / keep-alive
    let payload = null
    try { payload = JSON.parse(data.join('\n')) } catch { payload = null }
    onEvent?.(name, payload)
  }
  for (;;) {
    const { value, done } = await reader.read()
    if (done) break
    buffer += decoder.decode(value, { stream: true }).replace(/\r\n/g, '\n')
    let cut
    while ((cut = buffer.indexOf('\n\n')) !== -1) {
      dispatch(buffer.slice(0, cut))
      buffer = buffer.slice(cut + 2)
    }
  }
  if (buffer.trim()) dispatch(buffer)
}

/**
 * Authenticated file download (CSV exports, live-user-tracking dashboard).
 *
 * A plain `<a href="/api/...">` can't carry the bearer token this backend
 * requires (it's a header, not a cookie, so the browser's own navigation
 * never sends it) -- fetching the bytes ourselves and handing them to the
 * browser as a synthetic download is the only way an authenticated GET can
 * still end up saved to disk with the server's own filename.
 */
export async function authDownload(path, filename) {
  const token = getToken()
  const headers = {}
  if (token) headers.Authorization = `Bearer ${token}`

  const response = await fetch(path, { headers })

  if (!response.ok) {
    let body = null
    try {
      body = JSON.parse(await response.text())
    } catch {
      body = null
    }
    if (response.status === 401 && getToken() === token) onUnauthorized()
    throw new Error(extractMessage(body, `Download failed (HTTP ${response.status})`))
  }

  // A pending export belongs to the account that requested it, even if the
  // user signs into another account while the response/body is arriving.
  if (getToken() !== token) return
  const blob = await response.blob()
  if (getToken() !== token) return
  const url = URL.createObjectURL(blob)
  const link = document.createElement('a')
  link.href = url
  link.download = filename
  document.body.appendChild(link)
  link.click()
  link.remove()
  URL.revokeObjectURL(url)
}
