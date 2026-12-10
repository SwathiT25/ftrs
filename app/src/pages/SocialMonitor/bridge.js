const MAX_RPC_BODY_BYTES = 10 * 1024 * 1024
const MAX_PENDING_RPC = 16
const RPC_TIMEOUT_MS = 30_000

export function generateHandshakeNonce(cryptoImpl = globalThis.crypto) {
  if (typeof cryptoImpl?.randomUUID === 'function') return cryptoImpl.randomUUID().replaceAll('-', '')
  if (typeof cryptoImpl?.getRandomValues !== 'function') {
    throw new Error('Secure random generation is unavailable; isolated bridge cannot start')
  }
  const bytes = cryptoImpl.getRandomValues(new Uint8Array(16))
  return Array.from(bytes, byte => byte.toString(16).padStart(2, '0')).join('')
}

function boundedPath(path) {
  if (typeof path !== 'string' || path.length > 2048 || path.startsWith('//') || path.includes('\\')) {
    throw new TypeError('Invalid broker API path')
  }
  const normalized = path.replace(/^\/+/, '')
  if (!normalized || normalized.split('/').some(part => part === '.' || part === '..')) {
    throw new TypeError('Invalid broker API path')
  }
  return normalized
}

async function readBounded(response, signal) {
  if (signal?.aborted) throw new Error('Social Monitoring request cancelled')
  const declared = Number(response.headers.get('content-length'))
  if (Number.isFinite(declared) && declared > MAX_RPC_BODY_BYTES) {
    throw new Error('Social Monitoring response exceeded the broker limit')
  }
  if (!response.body?.getReader) {
    const bytes = await response.arrayBuffer()
    if (bytes.byteLength > MAX_RPC_BODY_BYTES) throw new Error('Social Monitoring response exceeded the broker limit')
    return bytes
  }
  const reader = response.body.getReader()
  const chunks = []
  let size = 0
  const abort = () => reader.cancel().catch(() => {})
  signal?.addEventListener('abort', abort, { once: true })
  try {
    while (true) {
      const { done, value } = await reader.read()
      if (signal?.aborted) throw new Error('Social Monitoring request cancelled')
      if (done) break
      size += value.byteLength
      if (size > MAX_RPC_BODY_BYTES) {
        await reader.cancel()
        throw new Error('Social Monitoring response exceeded the broker limit')
      }
      chunks.push(value)
    }
  } finally {
    signal?.removeEventListener('abort', abort)
    reader.releaseLock?.()
  }
  const result = new Uint8Array(size)
  let offset = 0
  for (const chunk of chunks) {
    result.set(chunk, offset)
    offset += chunk.byteLength
  }
  return result.buffer
}

function postRpcError(port, id, message) {
  try { port.postMessage({ type: 'social-monitor:response', id, error: message }) } catch { /* closed port */ }
}

/** Parent-only API bridge; credentials remain in this closure, never in child messages. */
export function createParentBridge({
  iframe,
  capability,
  platformToken,
  frameId,
  fetchImpl = fetch,
  windowImpl = window,
  cryptoImpl = globalThis.crypto,
  onConnected,
  onPlatformUnauthorized,
}) {
  if (!iframe?.contentWindow || !capability || !platformToken || !frameId) {
    throw new TypeError('A frame and authenticated broker session are required')
  }
  const sandbox = iframe.getAttribute?.('sandbox') ?? iframe.sandbox?.toString?.() ?? ''
  const sandboxTokens = sandbox.trim().split(/\s+/).filter(Boolean)
  if (sandboxTokens.length !== 1 || sandboxTokens[0] !== 'allow-scripts') {
    throw new TypeError('Social Monitoring iframe must use sandbox="allow-scripts" only')
  }

  const nonce = generateHandshakeNonce(cryptoImpl)
  const channel = new MessageChannel()
  let connected = false
  let closed = false
  let portTransferred = false
  let renewUsed = false
  let renewPromise = null
  let lastRequestId = 0
  let parentCapability = capability
  let parentPlatformToken = platformToken
  const pending = new Map()

  const revoke = () => {
    if (closed) return
    const revokeHeaders = {
      Authorization: `Bearer ${parentPlatformToken}`,
      'X-Social-Monitor-Capability': parentCapability,
      'X-Social-Monitor-Frame': frameId,
    }
    closed = true
    try { channel.port1.postMessage({ type: 'social-monitor:bridge-closed' }) } catch { /* closed port */ }
    channel.port1.close()
    if (!portTransferred) channel.port2.close()
    for (const entry of pending.values()) {
      clearTimeout(entry.timer)
      entry.controller.abort()
    }
    pending.clear()
    Promise.resolve().then(() => fetchImpl('/api/social-monitor/session', {
      method: 'DELETE',
      credentials: 'omit',
      signal: AbortSignal.timeout(RPC_TIMEOUT_MS),
      headers: revokeHeaders,
    })).catch(() => {})
    parentCapability = ''
    parentPlatformToken = ''
    windowImpl.removeEventListener('message', onWindowMessage)
    iframe.removeEventListener?.('load', onFrameLoad)
  }

  const prepareRequest = request => {
    const serialized = JSON.stringify(request)
    if (typeof serialized !== 'string' || new TextEncoder().encode(serialized).byteLength > MAX_RPC_BODY_BYTES) {
      throw new Error('Social Monitoring request exceeded the broker limit')
    }
    const path = boundedPath(request?.path)
    const method = String(request?.method || 'GET').toUpperCase()
    if (method !== 'GET') throw new TypeError('Social Monitoring mutations are disabled pending upstream contract verification')
    return { path, method }
  }

  const sendBrokerRequest = ({ path, method }, signal) => fetchImpl(`/api/social-monitor/proxy/${path}`, {
    method,
    credentials: 'omit',
    signal,
    headers: {
      Authorization: `Bearer ${parentPlatformToken}`,
      'X-Social-Monitor-Capability': parentCapability,
      'X-Social-Monitor-Frame': frameId,
    },
  })

  const renewCapability = async signal => {
    const response = await fetchImpl('/api/social-monitor/session', {
      method: 'POST',
      credentials: 'omit',
      signal,
      headers: {
        Authorization: `Bearer ${parentPlatformToken}`,
        'X-Social-Monitor-Frame': frameId,
      },
    })
    if (closed || signal.aborted) throw new Error('Social Monitoring bridge closed')
    if (response.status === 401) {
      onPlatformUnauthorized?.()
      throw new Error('Platform session expired')
    }
    let body = null
    try { body = JSON.parse(new TextDecoder().decode(await readBounded(response, signal))) } catch { /* sanitized renewal error below */ }
    if (closed || signal.aborted) throw new Error('Social Monitoring bridge closed')
    if (!response.ok || typeof body?.capability !== 'string' || !body.capability) {
      throw new Error('Social Monitoring broker session could not be renewed')
    }
    parentCapability = body.capability
  }

  const callBroker = async (request, signal) => {
    const prepared = prepareRequest(request)
    let response = await sendBrokerRequest(prepared, signal)
    if (closed || signal.aborted) throw new Error('Social Monitoring bridge closed')
    if (response.status === 401) {
      onPlatformUnauthorized?.()
      return { status: 401, contentType: response.headers.get('content-type') || '', body: await readBounded(response, signal) }
    }
    const responseBody = await readBounded(response, signal)
    let errorCode = ''
    if (response.status === 410 || response.status === 502) {
      try {
        const payload = JSON.parse(new TextDecoder().decode(responseBody))
        errorCode = payload?.detail?.error || payload?.error || ''
      } catch { /* preserve the sanitized response as-is */ }
    }
    if (['broker_capability_expired', 'upstream_session_expired'].includes(errorCode) && (!renewUsed || renewPromise)) {
      if (!renewUsed) renewUsed = true
      if (!renewPromise) renewPromise = renewCapability(signal).finally(() => { renewPromise = null })
      await renewPromise
      if (closed || signal.aborted) throw new Error('Social Monitoring bridge closed')
      response = await sendBrokerRequest(prepared, signal)
      if (closed || signal.aborted) throw new Error('Social Monitoring bridge closed')
      if (response.status === 401) onPlatformUnauthorized?.()
      return {
        status: response.status,
        contentType: response.headers.get('content-type') || '',
        body: await readBounded(response, signal),
      }
    }
    return { status: response.status, contentType: response.headers.get('content-type') || '', body: responseBody }
  }

  const onPortMessage = async event => {
    const message = event.data
    if (message?.type === 'social-monitor:bridge-closed') {
      revoke()
      return
    }
    if (!connected || closed || message?.type !== 'social-monitor:request' || !Number.isSafeInteger(message.id)) return
    if (message.id <= lastRequestId) {
      postRpcError(channel.port1, message.id, 'Duplicate or out-of-order request id')
      return
    }
    lastRequestId = message.id
    if (pending.size >= MAX_PENDING_RPC) {
      postRpcError(channel.port1, message.id, 'Too many Social Monitoring requests')
      return
    }
    const controller = new AbortController()
    const entry = { controller, timer: setTimeout(() => controller.abort(), RPC_TIMEOUT_MS) }
    pending.set(message.id, entry)
    try {
      const result = await callBroker(message.request, controller.signal)
      if (!closed) channel.port1.postMessage({ type: 'social-monitor:response', id: message.id, result })
    } catch (error) {
      if (!closed) postRpcError(channel.port1, message.id, error instanceof Error ? error.message : 'Broker request failed')
    } finally {
      clearTimeout(entry.timer)
      if (pending.get(message.id) === entry) pending.delete(message.id)
    }
  }

  const onWindowMessage = event => {
    // Opaque frames report origin "null"; bind on WindowProxy source and nonce instead.
    if (event.source !== iframe.contentWindow || event.data?.type !== 'social-monitor:ready' || event.data?.nonce !== nonce) return
    connected = true
    windowImpl.removeEventListener('message', onWindowMessage)
    channel.port1.onmessage = onPortMessage
    channel.port1.start?.()
    onConnected?.()
  }

  const onFrameLoad = () => {
    if (!closed && iframe.contentWindow) {
      if (portTransferred) {
        revoke()
        return
      }
      try {
        iframe.contentWindow.postMessage({ type: 'social-monitor:init', nonce }, '*', [channel.port2])
        portTransferred = true
      } catch {
        revoke()
      }
    }
  }
  windowImpl.addEventListener('message', onWindowMessage)
  iframe.addEventListener('load', onFrameLoad)

  return { close: revoke, get connected() { return connected }, get capability() { return parentCapability } }
}

/** Bootstrap-side contract; the transferred port is the frame's only RPC authority. */
export function acceptParentBridge({ windowImpl = window, parentWindow = window.parent, onReady } = {}) {
  let port
  let nextId = 1
  const pending = new Map()

  const close = () => {
    windowImpl.removeEventListener('message', onMessage)
    port?.close()
    port = undefined
    for (const entry of pending.values()) {
      clearTimeout(entry.timer)
      entry.reject(new Error('Social Monitoring bridge closed'))
    }
    pending.clear()
  }

  const onMessage = event => {
    if (port || event.source !== parentWindow || event.data?.type !== 'social-monitor:init' || !event.ports?.[0]) return
    event.stopImmediatePropagation?.()
    port = event.ports[0]
    const nonce = event.data.nonce
    port.onmessage = portEvent => {
      const message = portEvent.data
      if (message?.type === 'social-monitor:bridge-closed') {
        close()
        return
      }
      const entry = pending.get(message?.id)
      if (!entry || message.type !== 'social-monitor:response') return
      pending.delete(message.id)
      clearTimeout(entry.timer)
      if (message.error) entry.reject(new Error(message.error))
      else entry.resolve(message.result)
    }
    port.start?.()
    parentWindow.postMessage({ type: 'social-monitor:ready', nonce }, '*')
    Promise.resolve(onReady?.({ nonce, messageKeys: Object.keys(event.data).sort() })).catch(() => {})
  }
  windowImpl.addEventListener('message', onMessage)

  return {
    request(request) {
      if (!port) return Promise.reject(new Error('Social Monitoring bridge is not connected'))
      if (pending.size >= MAX_PENDING_RPC) return Promise.reject(new Error('Too many Social Monitoring requests'))
      const id = nextId++
      return new Promise((resolve, reject) => {
        const entry = { resolve, reject, timer: setTimeout(() => {
          pending.delete(id)
          reject(new Error('Social Monitoring request timed out'))
        }, RPC_TIMEOUT_MS) }
        pending.set(id, entry)
        try {
          port.postMessage({ type: 'social-monitor:request', id, request })
        } catch (error) {
          clearTimeout(entry.timer)
          pending.delete(id)
          reject(error)
        }
      })
    },
    close,
  }
}

/** Optional compatibility shim: volatile, constant-only, and not enabled without fixture proof. */
export function createBrokerPlaceholderStorage() {
  const key = 'social_monitor_broker_capability'
  const value = 'broker-managed'
  return Object.freeze({
    get length() { return 1 },
    key(index) { return index === 0 ? key : null },
    getItem(name) { return name === key ? value : null },
    setItem(name, newValue) {
      if (name !== key || newValue !== value) throw new DOMException('Only the broker placeholder is available', 'SecurityError')
    },
    removeItem(name) {
      if (name !== key) throw new DOMException('Only the broker placeholder is available', 'SecurityError')
    },
    clear() {},
  })
}
