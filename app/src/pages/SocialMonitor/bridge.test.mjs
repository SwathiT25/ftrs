import test from 'node:test'
import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { createBrokerPlaceholderStorage, createParentBridge, generateHandshakeNonce } from './bridge.js'

class FakeWindow {
  listeners = new Set()
  addEventListener(_type, handler) { this.listeners.add(handler) }
  removeEventListener(_type, handler) { this.listeners.delete(handler) }
  dispatch(event) { for (const handler of this.listeners) handler(event) }
}

test('parent bridge pins source and nonce, then mediates API with credentials only in parent fetch', async t => {
  const parentWindow = new FakeWindow()
  const frameWindow = { postMessage(data, targetOrigin, ports) { this.init = { data, targetOrigin, port: ports[0] } } }
  const iframe = {
    contentWindow: frameWindow,
    getAttribute(name) { return name === 'sandbox' ? 'allow-scripts' : null },
    addEventListener(_type, handler) { this.onLoad = handler },
  }
  const requests = []
  const bridge = createParentBridge({
    iframe,
    capability: 'opaque-parent-capability',
    platformToken: 'platform-jwt-parent-only',
    frameId: 'framefixture1234567890abcdef',
    windowImpl: parentWindow,
    fetchImpl: async (url, options) => {
      requests.push({ url, options })
      return new Response('{"ok":true}', { status: 200, headers: { 'content-type': 'application/json' } })
    },
  })
  t.after(() => {
    bridge.close()
    frameWindow.init?.port.close()
  })

  iframe.onLoad()
  assert.equal(frameWindow.init.targetOrigin, '*')
  assert.equal(frameWindow.init.data.type, 'social-monitor:init')
  const { nonce } = frameWindow.init.data
  parentWindow.dispatch({
    source: {}, origin: 'null', data: { type: 'social-monitor:ready', nonce },
  })
  assert.equal(bridge.connected, false)
  parentWindow.dispatch({
    source: frameWindow, origin: 'null', data: { type: 'social-monitor:ready', nonce: 'wrong' },
  })
  assert.equal(bridge.connected, false)
  parentWindow.dispatch({
    source: frameWindow, origin: 'null', data: { type: 'social-monitor:ready', nonce },
  })
  assert.equal(bridge.connected, true)

  const responsePromise = new Promise(resolve => {
    frameWindow.init.port.onmessage = event => resolve(event.data)
    frameWindow.init.port.start()
    setTimeout(() => resolve({ type: 'test-timeout' }), 1500)
  })
  frameWindow.init.port.postMessage({
    type: 'social-monitor:request', id: 1, request: { method: 'GET', path: 'platforms' },
  })
  const result = await responsePromise
  bridge.close()
  frameWindow.init.port.close()
  assert.notEqual(result.type, 'test-timeout', 'parent bridge response timed out')
  assert.equal(result.type, 'social-monitor:response')
  assert.equal(result.id, 1)
  assert.equal(result.result.status, 200)
  assert.equal(requests[0].url, '/api/social-monitor/proxy/platforms')
  assert.equal(requests[0].options.credentials, 'omit')
  assert.equal(requests[0].options.headers.Authorization, 'Bearer platform-jwt-parent-only')
  assert.equal(requests[0].options.headers['X-Social-Monitor-Capability'], 'opaque-parent-capability')
  assert.equal(requests[0].options.headers['X-Social-Monitor-Frame'], 'framefixture1234567890abcdef')
})

test('broker storage shim is volatile and exposes only a non-secret placeholder', () => {
  const storage = createBrokerPlaceholderStorage()
  assert.equal(storage.getItem('social_monitor_broker_capability'), 'broker-managed')
  assert.equal(storage.getItem('auth_token'), null)
  assert.equal(storage.getItem('intel_ops_token'), null)
  assert.equal(storage.key(0), 'social_monitor_broker_capability')
  assert.throws(() => storage.setItem('auth_token', 'jwt'), { name: 'SecurityError' })
  assert.throws(() => storage.setItem('social_monitor_broker_capability', 'actual-capability'), { name: 'SecurityError' })
})

test('secure handshake nonce uses getRandomValues when randomUUID is unavailable', () => {
  const nonce = generateHandshakeNonce({ getRandomValues(bytes) { bytes.fill(171); return bytes } })
  assert.equal(nonce, 'ab'.repeat(16))
  assert.throws(() => generateHandshakeNonce({}), /Secure random generation is unavailable/)
})

test('bridge refuses frames that grant same-origin or any extra sandbox permission', () => {
  const parentWindow = new FakeWindow()
  const iframe = {
    contentWindow: {},
    getAttribute() { return 'allow-scripts allow-same-origin' },
    addEventListener() {},
  }
  assert.throws(() => createParentBridge({
    iframe,
    capability: 'cap',
    platformToken: 'jwt',
    frameId: 'framefixture1234567890abcdef',
    windowImpl: parentWindow,
  }), /sandbox="allow-scripts" only/)
})

test('React frame wrapper renders the exact sandbox contract and installs bridge before navigation', async () => {
  const source = await readFile(new URL('./SocialMonitorFrame.jsx', import.meta.url), 'utf8')
  const iframeTag = source.match(/<iframe[\s\S]*?\/>/)?.[0] || ''
  assert.match(iframeTag, /sandbox="allow-scripts"/)
  assert.doesNotMatch(iframeTag, /allow-same-origin|allow-forms|allow-popups|allow-top-navigation/)
  assert.match(source, /createParentBridge\(/)
  assert.ok(source.indexOf('createParentBridge({') < source.indexOf('iframe.src = src'))
  assert.match(source, /bridge\.close\(\)[\s\S]*?removeAttribute\('src'\)/)
})

test('bridge renews an expired capability at most once and retries once', async t => {
  const parentWindow = new FakeWindow()
  const frameWindow = { postMessage(data, _targetOrigin, ports) { this.init = { data, port: ports[0] } } }
  const iframe = {
    contentWindow: frameWindow,
    getAttribute() { return 'allow-scripts' },
    addEventListener(_type, handler) { this.onLoad = handler },
  }
  const calls = []
  const fetchImpl = async (url, options) => {
    calls.push({ url, options })
    if (url.endsWith('/session') && options.method === 'POST') {
      return new Response(JSON.stringify({ capability: 'renewed-parent-capability' }), { status: 200 })
    }
    if (options.method === 'DELETE') return new Response('{}', { status: 200 })
    if (options.headers['X-Social-Monitor-Capability'] === 'initial-parent-capability') {
      return new Response(JSON.stringify({ detail: { error: 'broker_capability_expired', detail: 'expired' } }), { status: 410 })
    }
    if (calls.filter(call => call.url.endsWith('/proxy/platforms')).length > 2) {
      return new Response(JSON.stringify({ detail: { error: 'broker_capability_expired' } }), { status: 410 })
    }
    return new Response('{"ready":true}', { status: 200 })
  }
  const bridge = createParentBridge({
    iframe,
    capability: 'initial-parent-capability',
    platformToken: 'platform-token',
    frameId: 'framefixture1234567890abcdef',
    fetchImpl,
    windowImpl: parentWindow,
  })
  t.after(() => {
    bridge.close()
    frameWindow.init?.port.close()
  })
  iframe.onLoad()
  const { port } = frameWindow.init
  const nonce = frameWindow.init.data.nonce
  const responses = []
  port.onmessage = event => { responses.push(event.data) }
  port.start()
  parentWindow.dispatch({ source: frameWindow, origin: 'null', data: { type: 'social-monitor:ready', nonce } })

  port.postMessage({ type: 'social-monitor:request', id: 1, request: { method: 'GET', path: 'platforms' } })
  for (let i = 0; i < 50 && !responses.some(response => response.id === 1); i++) await new Promise(resolve => setTimeout(resolve, 10))
  const firstResponse = responses.find(response => response.id === 1)

  port.postMessage({ type: 'social-monitor:request', id: 2, request: { method: 'GET', path: 'platforms' } })
  for (let i = 0; i < 50 && !responses.some(response => response.id === 2); i++) await new Promise(resolve => setTimeout(resolve, 10))
  const secondResponse = responses.find(response => response.id === 2)
  bridge.close()
  port.close()
  assert.ok(firstResponse, `first bridge response missing: ${JSON.stringify({ responses, calls: calls.map(call => call.url) })}`)
  assert.ok(secondResponse, `second bridge response missing: ${JSON.stringify({ responses, calls: calls.map(call => call.url) })}`)
  assert.equal(firstResponse.result.status, 200)
  assert.equal(bridge.capability, '')
  assert.equal(calls[0].options.headers['X-Social-Monitor-Capability'], 'initial-parent-capability')
  assert.equal(calls[2].options.headers['X-Social-Monitor-Capability'], 'renewed-parent-capability')
  assert.equal(secondResponse.result.status, 410)
  assert.equal(calls.filter(call => call.url.endsWith('/session') && call.options.method === 'POST').length, 1)
})
