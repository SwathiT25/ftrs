#!/usr/bin/env node
// Dedicated AM25/AL12 tests against an existing local dist. No forwarding,
// production backend, dependency installation, or product-source mutation.
import assert from 'node:assert/strict'
import { createServer, request as httpRequest } from 'node:http'
import { readFile, stat, mkdtemp, rm } from 'node:fs/promises'
import { spawn } from 'node:child_process'
import { tmpdir } from 'node:os'
import { dirname, extname, join, normalize, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import { createHash } from 'node:crypto'

const root = resolve(dirname(fileURLToPath(import.meta.url)), '..')
const fixtureText = await readFile(join(root, 'scripts/frontend-audit-fixtures/adsb-mounted.json'), 'utf8')
const fixture = JSON.parse(fixtureText)
const fleet = Array.from({ length: fixture.fleetCount }, (_, index) => ({
  ...fixture.flight,
  id: (0x400100 + index).toString(16).toUpperCase(),
  hex: (0x400100 + index).toString(16).toUpperCase(),
  callsign: 'MOUNTED-' + String(index).padStart(3, '0'),
  lat: fixture.flight.lat + index * 0.002,
  lon: fixture.flight.lon + index * 0.002,
  border_zone: index % 3 === 0 ? 'OUTER' : 'NONE',
  border_proximity_km: 40,
}))
let geofences = structuredClone(fixture.geofences)
let watchlist = []
let rejectedGeofenceMethod = null
const blockedProxy = [], blockedCdp = [], requests = [], identities = [], outcomes = [], cases = []
const dialogs = []
const plannedMountedCases = [
  ['AM25', 'nonadmin has no drawing control and cannot enter Rule Builder'],
  ['AM25', 'admin draws and POSTs one geofence; committed cache-false warning'],
  ['AM25', 'admin DELETE is per-zone and warns that cache-false deletion is saved'],
  ['AM25', 'rejected POST shows error and retains mounted existing zones without success warning'],
  ['AM25', 'rejected DELETE shows error and retains targeted and unrelated mounted zones'],
  ['AL12', 'mounted live fleet renders only a measured window'],
  ['AL12', 'list keyboard reaches last/first rows and retains valid active selection'],
  ['AL12', 'interactive star keeps row selection and does not consume list navigation keys'],
  ['AL12', 'viewport resize remeasures the mounted window and keeps active row reachable'],
  ['AL12', 'historical fleet also mounts a bounded keyboard-accessible window'],
]
const mime = { '.html': 'text/html', '.js': 'text/javascript', '.css': 'text/css', '.svg': 'image/svg+xml', '.png': 'image/png', '.json': 'application/json', '.woff2': 'font/woff2' }
const server = createServer(async (req, res) => {
  try {
    const origin = 'http://127.0.0.1:' + server.address().port
    const url = new URL(req.url, origin)
    if (url.origin !== origin || req.headers.host !== '127.0.0.1:' + server.address().port) {
      blockedProxy.push(url.href)
      res.writeHead(403, { 'access-control-allow-origin': '*' }).end('offline proxy denies forwarding')
      return
    }
    if (url.pathname === '/__audit_guard__') {
      res.writeHead(200, { 'content-type': 'text/html' }).end('<!doctype html><title>Offline guard probe</title>')
      return
    }
    const path = normalize(decodeURIComponent(url.pathname)).replace(/^([/\\]|\.\.(?:[/\\]|$))+/, '')
    let target = join(root, 'dist', path || 'index.html')
    try { if ((await stat(target)).isDirectory()) target = join(target, 'index.html') }
    catch { target = join(root, 'dist/index.html') }
    const body = await readFile(target)
    res.writeHead(200, { 'content-type': mime[extname(target)] || 'application/octet-stream', 'cache-control': 'no-store' }).end(body)
  } catch { res.writeHead(404).end('missing offline artifact') }
})
server.on('connect', (req, socket) => {
  socket.on('error', () => {}) // The probe/client may reset immediately after the rejection.
  blockedProxy.push('https://' + req.url)
  socket.end('HTTP/1.1 403 Forbidden\r\nConnection: close\r\nContent-Length: 0\r\n\r\n')
})
let browser, ws, profile, port, nextId = 0, stopping = false, timeout
const pending = new Map()
const delay = ms => new Promise(resolveDelay => setTimeout(resolveDelay, ms))
function send(method, params = {}, timeoutMs = 15000) {
  if (stopping) return Promise.reject(new Error('harness stopped'))
  return new Promise((resolveCommand, rejectCommand) => {
    const id = ++nextId
    const timer = setTimeout(() => { pending.delete(id); rejectCommand(new Error('CDP timeout: ' + method)) }, timeoutMs)
    pending.set(id, {
      resolve: value => { clearTimeout(timer); resolveCommand(value) },
      reject: error => { clearTimeout(timer); rejectCommand(error) },
    })
    ws.send(JSON.stringify({ id, method, params }))
  })
}
async function evaluate(fn, argument = null) {
  const result = await send('Runtime.evaluate', { expression: '(' + fn.toString() + ')(' + JSON.stringify(argument) + ')', awaitPromise: true, returnByValue: true })
  if (result.exceptionDetails) throw new Error(result.exceptionDetails.exception?.description || result.exceptionDetails.text)
  return result.result?.value
}
async function waitFor(fn, argument = null, timeoutMs = 6000) {
  const until = Date.now() + timeoutMs
  let result
  do {
    result = await evaluate(fn, argument)
    if (result) return result
    await delay(100)
  } while (Date.now() < until)
  throw new Error('mounted control/state missing: ' + fn.toString().slice(0, 160))
}
const frames = () => evaluate(() => new Promise(resolveFrame => requestAnimationFrame(() => requestAnimationFrame(resolveFrame))))
async function navigate(path) {
  const url = 'http://127.0.0.1:' + port + path
  try { await send('Page.navigate', { url }, 12000) }
  catch { await evaluate(value => { location.href = value }, url) }
  await waitFor(value => location.pathname === value && document.readyState !== 'loading', path)
}
function record(id, name, status, detail) {
  cases.push({ id, name, status, detail })
  process.stderr.write('[adsb-mounted] ' + status + ' ' + id + ' ' + name + '\n')
}
async function runCase(id, name, operation) {
  try { record(id, name, 'PASS', await operation()) }
  catch (error) {
    const page = await evaluate(() => ({ path: location.pathname, text: document.body.innerText.slice(0, 240) })).catch(() => null)
    record(id, name, 'FAIL', { error: error.message, page })
  }
}
function proxyProbe(method, path) {
  return new Promise((resolveProbe, rejectProbe) => {
    const req = httpRequest({ hostname: '127.0.0.1', port, method, path }, response => {
      response.resume()
      response.on('end', () => resolveProbe(response.statusCode))
    })
    req.on('connect', (response, socket) => { socket.destroy(); resolveProbe(response.statusCode) })
    req.on('error', rejectProbe)
    req.setTimeout(3000, () => req.destroy(new Error('local proxy probe timeout')))
    req.end()
  })
}
async function switchIdentity(role) {
  const identity = fixture[role]
  const before = identities.length
  await evaluate(value => {
    localStorage.setItem('intel_ops_token', value.token)
    localStorage.setItem('intel_ops_user', JSON.stringify(value.identity))
  }, { token: role === 'admin' ? 'offline-mounted-admin-token' : 'offline-mounted-analyst-token', identity })
  await navigate('/adsb-data/')
  await waitFor(() => !!document.querySelector('.leaflet-container'))
  for (let attempt = 0; attempt < 30 && !identities.slice(before).some(item => item.id === identity.id); attempt++) await delay(100)
  assert.ok(identities.slice(before).some(item => item.id === identity.id && item.role === identity.role), 'auth/me fixture identity must be revalidated')
  assert.equal(await evaluate(() => JSON.parse(localStorage.getItem('intel_ops_user')).id), identity.id)
  return identity
}
async function clickAt(x, y) {
  await send('Input.dispatchMouseEvent', { type: 'mouseMoved', x, y })
  await send('Input.dispatchMouseEvent', { type: 'mousePressed', x, y, button: 'left', clickCount: 1 })
  await send('Input.dispatchMouseEvent', { type: 'mouseReleased', x, y, button: 'left', clickCount: 1 })
  await frames()
}
async function key(keyName) {
  const codes = { ArrowDown: 40, ArrowUp: 38, Home: 36, End: 35, Enter: 13, ' ': 32 }
  const params = { key: keyName, code: keyName === ' ' ? 'Space' : keyName, windowsVirtualKeyCode: codes[keyName], nativeVirtualKeyCode: codes[keyName] }
  await send('Input.dispatchKeyEvent', { type: 'keyDown', ...params, ...(keyName === 'Enter' ? { text: '\r', unmodifiedText: '\r' } : keyName === ' ' ? { text: ' ', unmodifiedText: ' ' } : {}) })
  await send('Input.dispatchKeyEvent', { type: 'keyUp', ...params })
  await frames()
}
async function listSnapshot(label = 'Live aircraft') {
  return evaluate(value => {
    const list = [...document.querySelectorAll('[role="listbox"]')].find(node => node.getAttribute('aria-label')?.startsWith(value))
    if (!list) return null
    const activeId = list.getAttribute('aria-activedescendant')
    const active = activeId ? document.getElementById(activeId) : null
    const bounds = list.getBoundingClientRect()
    return {
      total: Number(list.dataset.totalCount), rendered: list.querySelectorAll('[role="option"]').length,
      height: list.clientHeight, scrollTop: list.scrollTop, activeIndex: active?.getAttribute('aria-posinset'),
      activePresent: !!active, activeSelected: active?.getAttribute('aria-selected'), activeText: active?.innerText.split('\n')[0],
      focused: document.activeElement === list,
      childFocused: list.contains(document.activeElement) && document.activeElement?.tagName === 'BUTTON',
      selectedIndices: [...list.querySelectorAll('[role="option"][aria-selected="true"]')].map(node => Number(node.getAttribute('aria-posinset'))),
      bottom: bounds.bottom, viewport: innerHeight,
      rowsHaveSetSize: [...list.querySelectorAll('[role="option"]')].every(node => Number(node.getAttribute('aria-setsize')) === Number(list.dataset.totalCount)),
    }
  }, label)
}
async function openList() {
  await waitFor(() => [...document.querySelectorAll('button')].some(node => node.title.startsWith('Expand Filter')))
  await evaluate(() => [...document.querySelectorAll('button')].find(node => node.title.startsWith('Expand Filter')).click())
  await waitFor(() => !!document.querySelector('[role="listbox"][aria-label^="Live aircraft"]'))
  await delay(400)
}

async function main() {
  await new Promise((resolveListen, rejectListen) => { server.once('error', rejectListen); server.listen(0, '127.0.0.1', resolveListen) })
  port = server.address().port
  const http = await proxyProbe('GET', 'http://local-proxy-probe.invalid/offline')
  const connect = await proxyProbe('CONNECT', 'local-connect-probe.invalid:443')
  assert.equal(http, 403); assert.equal(connect, 403)
  record('GUARD', 'local proxy rejects forwarding and CONNECT before Chrome starts', 'PASS', { http, connect })
  profile = await mkdtemp(join(tmpdir(), 'adsb-mounted-chrome-'))
  browser = spawn('/usr/bin/google-chrome', [
    '--headless=new', '--no-sandbox', '--disable-gpu', '--disable-background-networking',
    '--disable-component-update', '--disable-sync', '--disable-default-apps', '--no-first-run',
    '--no-default-browser-check', '--disable-quic', '--force-webrtc-ip-handling-policy=disable_non_proxied_udp',
    '--proxy-bypass-list=<-loopback>', '--proxy-server=http://127.0.0.1:' + port,
    '--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE localhost, EXCLUDE 127.0.0.1',
    '--remote-debugging-port=0', '--user-data-dir=' + profile, 'about:blank',
  ], { stdio: 'ignore' })
  let debug
  for (let i = 0; i < 100; i++) {
    try { debug = 'http://127.0.0.1:' + (await readFile(join(profile, 'DevToolsActivePort'), 'utf8')).trim().split('\n')[0]; break }
    catch { await delay(100) }
  }
  assert.ok(debug, 'Chrome CDP startup missing')
  const target = await (await fetch(debug + '/json/new?about:blank', { method: 'PUT', signal: AbortSignal.timeout(3000) })).json()
  ws = new WebSocket(target.webSocketDebuggerUrl)
  await new Promise((resolveOpen, rejectOpen) => { ws.addEventListener('open', resolveOpen, { once: true }); ws.addEventListener('error', rejectOpen, { once: true }) })
  ws.addEventListener('message', async event => {
    try {
      const message = JSON.parse(typeof event.data === 'string' ? event.data : await event.data.text())
      if (message.id) {
        const command = pending.get(message.id)
        if (command) {
          pending.delete(message.id)
          if (message.error) command.reject(new Error(message.error.message))
          else command.resolve(message.result)
        }
        return
      }
      if (message.method === 'Page.javascriptDialogOpening') {
        dialogs.push({ type: message.params.type, message: message.params.message })
        await send('Page.handleJavaScriptDialog', { accept: true }).catch(() => {})
        return
      }
      if (message.method !== 'Fetch.requestPaused') return
      const { requestId, request } = message.params
      const url = new URL(request.url), path = url.pathname
      const origin = 'http://127.0.0.1:' + port
      if (url.origin === origin && !path.startsWith('/api/')) { await send('Fetch.continueRequest', { requestId }); return }
      let status = 200, body = {}
      const token = Object.entries(request.headers).find(([name]) => name.toLowerCase() === 'authorization')?.[1]
      const isAdmin = token === 'Bearer offline-mounted-admin-token'
      if (path.startsWith('/api/')) requests.push({ path, method: request.method, body: request.postData ? JSON.parse(request.postData) : null, identity: isAdmin ? fixture.admin.id : fixture.analyst.id })
      if (path === '/api/auth/me') { body = isAdmin ? fixture.admin : fixture.analyst; identities.push(body) }
      else if (path === '/api/auth/sessions/activity') body = {}
      else if (path === '/api/adsb/api/flights' || path === '/api/adsb/api/flights/history/search' || path === '/api/adsb/api/flights/historical') body = fleet
      else if (path === '/api/adsb/api/flights/history/range') body = { min: '2026-10-01T00:00:00Z', max: '2026-10-04T08:00:00Z' }
      else if (path === '/api/adsb/api/rules') body = { rules: [{ ...fixture.rule, monitored_geofences: geofences }] }
      else if (path === '/api/adsb/api/geofences' && request.method === 'POST') {
        if (!isAdmin) { status = 403; body = { detail: 'offline admin required' } }
        else if (rejectedGeofenceMethod === 'POST') { status = fixture.mutationFailure.status; body = { detail: fixture.mutationFailure.postDetail } }
        else {
          const zone = JSON.parse(request.postData)
          geofences = [...geofences, zone]
          body = { status: 'success', monitored_geofences: geofences, cache_refreshed: false, cache_refresh_action: 'scheduled' }
        }
      } else if (path.startsWith('/api/adsb/api/geofences/') && request.method === 'DELETE') {
        if (!isAdmin) { status = 403; body = { detail: 'offline admin required' } }
        else if (rejectedGeofenceMethod === 'DELETE') { status = fixture.mutationFailure.status; body = { detail: fixture.mutationFailure.deleteDetail } }
        else {
          geofences = geofences.filter(zone => zone.id !== decodeURIComponent(path.split('/').pop()))
          body = { status: 'success', monitored_geofences: geofences, cache_refreshed: false, cache_refresh_action: 'scheduled' }
        }
      } else if (path === '/api/adsb/api/watchlist') {
        if (request.method === 'POST') watchlist.push({ ...JSON.parse(request.postData), id: watchlist.length + 1 })
        body = request.method === 'GET' ? { watchlist } : { status: 'success' }
      } else if (/\/flights\/[^/]+\/position$/.test(path)) body = fleet.find(row => row.hex === path.split('/').at(-2)) || null
      else if (path.endsWith('/active-dates')) body = { dates: [] }
      else if (path === '/api/adsb/api/predictions') body = { predictions: [] }
      else if (path.startsWith('/api/adsb/api/')) body = []
      else if (path.startsWith('/api/')) { status = 404; body = { detail: 'unconfigured offline fixture' } }
      else { blockedCdp.push(request.url); status = 403; body = { detail: 'external target blocked' } }
      const fulfilled = await send('Fetch.fulfillRequest', { requestId, responseCode: status, responseHeaders: [{ name: 'content-type', value: 'application/json' }, { name: 'access-control-allow-origin', value: '*' }], body: Buffer.from(JSON.stringify(body)).toString('base64') }).then(() => true, () => false)
      if (path.includes('/geofences') || path.includes('/watchlist')) outcomes.push({ path, method: request.method, status, fulfilled, cache_refreshed: body.cache_refreshed })
    } catch (error) { process.stderr.write('[adsb-mounted] fixture handler error: ' + error.message + '\n') }
  })
  await send('Page.enable'); await send('Runtime.enable')
  await send('Emulation.setDeviceMetricsOverride', { width: 1366, height: 900, deviceScaleFactor: 1, mobile: false })
  await navigate('/__audit_guard__')
  const probe = await evaluate(() => new Promise(resolveProbe => {
    let workerStatus = 'pending'
    const source = "fetch('http://mounted-worker-probe.invalid/offline').then(r=>postMessage(r.status)).catch(()=>postMessage('blocked'))"
    const blobUrl = URL.createObjectURL(new Blob([source], { type: 'text/javascript' }))
    const worker = new Worker(blobUrl)
    worker.onmessage = event => { workerStatus = event.data }
    worker.onerror = () => { workerStatus = 'blocked' }
    const iframe = document.createElement('iframe'); iframe.src = 'https://mounted-oopif-probe.invalid/offline'; iframe.hidden = true; document.body.append(iframe)
    setTimeout(() => { worker.terminate(); URL.revokeObjectURL(blobUrl); iframe.remove(); resolveProbe({ workerStatus }) }, 1600)
  }))
  assert.ok(probe.workerStatus === 403 || probe.workerStatus === 'blocked')
  assert.ok(blockedProxy.some(target => target.includes('mounted-worker-probe.invalid')))
  assert.ok(blockedProxy.some(target => target.includes('mounted-oopif-probe.invalid')))
  record('GUARD', 'unattached worker and HTTPS iframe blocked before app fixtures', 'PASS', probe)
  await send('Fetch.enable', { patterns: [{ urlPattern: '*', requestStage: 'Request' }] })

  await runCase('AM25', 'nonadmin has no drawing control and cannot enter Rule Builder', async () => {
    const identity = await switchIdentity('analyst')
    const draw = await evaluate(() => [...document.querySelectorAll('button')].some(node => node.textContent.includes('DRAW GEOFENCE')))
    assert.equal(draw, false)
    await navigate('/adsb-data/rule-builder')
    await waitFor(() => location.pathname.replace(/\/$/, '') === '/adsb-data' && !!document.querySelector('.leaflet-container'))
    assert.equal(await evaluate(() => [...document.querySelectorAll('button')].some(node => node.textContent.includes('DRAW GEOFENCE'))), false)
    assert.equal(requests.filter(item => item.path.includes('/geofences') && item.method !== 'GET').length, 0)
    return { identity: identity.id, role: identity.role, drawingControl: draw, ruleBuilderRedirect: true, mutationRequests: 0 }
  })
  await runCase('AM25', 'admin draws and POSTs one geofence; committed cache-false warning', async () => {
    await switchIdentity('admin')
    await waitFor(() => [...document.querySelectorAll('button')].some(node => node.textContent.includes('DRAW GEOFENCE')))
    await evaluate(() => [...document.querySelectorAll('button')].find(node => node.textContent.includes('DRAW GEOFENCE')).click())
    await frames()
    const map = await evaluate(() => { const r = document.querySelector('.leaflet-container').getBoundingClientRect(); return { x: r.left + r.width * 0.45, y: r.top + r.height * 0.55 } })
    await clickAt(map.x, map.y)
    await clickAt(map.x + 65, map.y + 20)
    await waitFor(() => !!document.getElementById('drawn-geofence-name-input'))
    await evaluate(() => {
      const input = document.getElementById('drawn-geofence-name-input')
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set.call(input, 'Created mounted fixture zone')
      input.dispatchEvent(new Event('input', { bubbles: true }))
      ;[...document.querySelectorAll('button')].find(node => node.textContent.trim() === 'Save geofence').click()
    })
    await waitFor(() => document.body.innerText.includes('Geofence saved, but alert cache refresh failed') && document.body.innerText.includes('The save is committed; do not retry.'))
    const mutation = requests.find(item => item.path === '/api/adsb/api/geofences' && item.method === 'POST')
    assert.ok(mutation)
    assert.equal(mutation.identity, fixture.admin.id)
    assert.ok(mutation.body.id && mutation.body.name === 'Created mounted fixture zone')
    assert.ok(Number.isFinite(mutation.body.lat) && Number.isFinite(mutation.body.lon) && mutation.body.radius_km > 0)
    assert.equal(Object.hasOwn(mutation.body, 'monitored_geofences'), false)
    assert.ok(geofences.some(zone => zone.id === 'keep-zone') && geofences.some(zone => zone.id === 'remove-zone'))
    assert.equal(requests.some(item => item.path.includes('/rules/') && item.method === 'PUT'), false)
    assert.ok(outcomes.some(item => item.method === 'POST' && item.status === 200 && item.fulfilled && item.cache_refreshed === false))
    return { identity: mutation.identity, bodyKeys: Object.keys(mutation.body).sort(), radiusKm: mutation.body.radius_km, preservedZones: geofences.length, cacheFalseWarning: true }
  })
  await runCase('AM25', 'admin DELETE is per-zone and warns that cache-false deletion is saved', async () => {
    await navigate('/adsb-data/rule-builder')
    await waitFor(() => document.body.innerText.includes('Delete fixture zone'))
    await evaluate(() => {
      const label = [...document.querySelectorAll('div')].find(node => node.textContent.trim() === 'Delete fixture zone')
      const button = label?.parentElement?.parentElement?.querySelector('button')
      if (!button || button.textContent.trim() !== 'Remove') throw Error('per-zone Remove control missing')
      button.click()
    })
    await waitFor(() => document.body.innerText.includes('Geofence deleted, but alert cache refresh failed') && document.body.innerText.includes('The deletion is saved; do not retry.'))
    await waitFor(() => !document.body.innerText.includes('Delete fixture zone') && document.body.innerText.includes('Keep unrelated fixture zone'))
    const mutation = requests.find(item => item.path === '/api/adsb/api/geofences/remove-zone' && item.method === 'DELETE')
    assert.ok(mutation && mutation.identity === fixture.admin.id)
    assert.equal(geofences.some(zone => zone.id === 'remove-zone'), false)
    assert.ok(geofences.some(zone => zone.id === 'keep-zone'))
    assert.ok(outcomes.some(item => item.method === 'DELETE' && item.status === 200 && item.fulfilled && item.cache_refreshed === false))
    assert.ok(dialogs.some(item => item.type === 'confirm' && item.message.includes('Delete fixture zone')))
    return { path: mutation.path, identity: mutation.identity, remainingZones: geofences.length, cacheFalseWarning: true }
  })
  await runCase('AM25', 'rejected POST shows error and retains mounted existing zones without success warning', async () => {
    const before = structuredClone(geofences), start = requests.length, outcomeStart = outcomes.length
    assert.ok(before.length >= 2, 'failure test requires existing and unrelated saved zones')
    rejectedGeofenceMethod = 'POST'
    try {
      await navigate('/adsb-data/')
      await waitFor(() => [...document.querySelectorAll('button')].some(node => node.textContent.includes('DRAW GEOFENCE')))
      await evaluate(() => [...document.querySelectorAll('button')].find(node => node.textContent.includes('DRAW GEOFENCE')).click())
      await frames()
      await waitFor(names => names.every(name => [...document.querySelectorAll('.leaflet-tooltip')].some(node => node.textContent.includes(name))), before.map(zone => zone.name))
      const map = await evaluate(() => { const r = document.querySelector('.leaflet-container').getBoundingClientRect(); return { x: r.left + r.width * 0.45, y: r.top + r.height * 0.55 } })
      await clickAt(map.x, map.y); await clickAt(map.x + 65, map.y + 20)
      await waitFor(() => !!document.getElementById('drawn-geofence-name-input'))
      await evaluate(() => {
        const input = document.getElementById('drawn-geofence-name-input')
        Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set.call(input, 'Rejected mounted fixture zone')
        input.dispatchEvent(new Event('input', { bubbles: true }))
        ;[...document.querySelectorAll('button')].find(node => node.textContent.trim() === 'Save geofence').click()
      })
      await waitFor(detail => document.body.innerText.includes('Could not save geofence:') && document.body.innerText.includes(detail), fixture.mutationFailure.postDetail)
      const ui = await evaluate(names => ({
        modalValue: document.getElementById('drawn-geofence-name-input')?.value,
        retainedNames: names.filter(name => [...document.querySelectorAll('.leaflet-tooltip')].some(node => node.textContent.includes(name))),
        falseSuccess: /Geofence saved|cache refresh failed|save is committed/.test(document.body.innerText),
        saveEnabled: [...document.querySelectorAll('button')].some(node => node.textContent.trim() === 'Save geofence' && !node.disabled),
      }), before.map(zone => zone.name))
      assert.equal(ui.modalValue, 'Rejected mounted fixture zone'); assert.ok(ui.saveEnabled)
      assert.deepEqual(ui.retainedNames, before.map(zone => zone.name)); assert.equal(ui.falseSuccess, false)
      assert.deepEqual(geofences, before)
      const mutations = requests.slice(start).filter(item => item.path.includes('/geofences') && item.method !== 'GET')
      assert.equal(mutations.length, 1); assert.equal(mutations[0].method, 'POST'); assert.equal(mutations[0].path, '/api/adsb/api/geofences')
      assert.equal(mutations[0].identity, fixture.admin.id); assert.equal(mutations[0].body.name, 'Rejected mounted fixture zone')
      assert.equal(requests.some(item => item.path.includes('/rules/') && item.method === 'PUT'), false)
      assert.ok(outcomes.slice(outcomeStart).some(item => item.method === 'POST' && item.status === 500 && item.fulfilled))
      return { status: 500, mutations: mutations.length, retainedNames: ui.retainedNames, modalRetained: true, falseSuccess: false, rulePut: false }
    } finally { rejectedGeofenceMethod = null }
  })
  await runCase('AM25', 'rejected DELETE shows error and retains targeted and unrelated mounted zones', async () => {
    const before = structuredClone(geofences), start = requests.length, outcomeStart = outcomes.length, dialogStart = dialogs.length
    assert.ok(before.some(zone => zone.id === 'keep-zone') && before.length >= 2)
    rejectedGeofenceMethod = 'DELETE'
    try {
      await navigate('/adsb-data/rule-builder')
      await waitFor(names => names.every(name => document.body.innerText.includes(name)), before.map(zone => zone.name))
      await evaluate(() => {
        const label = [...document.querySelectorAll('div')].find(node => node.textContent.trim() === 'Keep unrelated fixture zone')
        const button = label?.parentElement?.parentElement?.querySelector('button')
        if (!button || button.textContent.trim() !== 'Remove') throw Error('targeted Remove control missing')
        button.click()
      })
      await waitFor(detail => document.body.innerText.includes('Could not delete geofence:') && document.body.innerText.includes(detail), fixture.mutationFailure.deleteDetail)
      const ui = await evaluate(names => ({
        retainedNames: names.filter(name => document.body.innerText.includes(name)),
        removableNames: names.filter(name => {
          const label = [...document.querySelectorAll('div')].find(node => node.textContent.trim() === name)
          const button = label?.parentElement?.parentElement?.querySelector('button')
          return button?.textContent.trim() === 'Remove' && !button.disabled
        }),
        falseSuccess: /Geofence deleted|cache refresh failed|deletion is saved/.test(document.body.innerText),
      }), before.map(zone => zone.name))
      assert.deepEqual(ui.retainedNames, before.map(zone => zone.name)); assert.deepEqual(ui.removableNames, before.map(zone => zone.name))
      assert.equal(ui.falseSuccess, false); assert.deepEqual(geofences, before)
      const mutations = requests.slice(start).filter(item => item.path.includes('/geofences') && item.method !== 'GET')
      assert.equal(mutations.length, 1); assert.equal(mutations[0].method, 'DELETE'); assert.equal(mutations[0].path, '/api/adsb/api/geofences/keep-zone')
      assert.equal(mutations[0].identity, fixture.admin.id)
      assert.equal(requests.some(item => item.path.includes('/rules/') && item.method === 'PUT'), false)
      assert.ok(outcomes.slice(outcomeStart).some(item => item.method === 'DELETE' && item.status === 500 && item.fulfilled))
      assert.ok(dialogs.slice(dialogStart).some(item => item.type === 'confirm' && item.message.includes('Keep unrelated fixture zone')))
      return { status: 500, mutations: mutations.length, retainedNames: ui.retainedNames, removableNames: ui.removableNames, falseSuccess: false, rulePut: false }
    } finally { rejectedGeofenceMethod = null }
  })
  await navigate('/adsb-data/')
  await runCase('AL12', 'mounted live fleet renders only a measured window', async () => {
    await openList()
    const state = await listSnapshot()
    assert.equal(state.total, fleet.length); assert.ok(state.rendered > 0 && state.rendered < fleet.length)
    assert.ok(state.height > 0 && state.rowsHaveSetSize)
    return state
  })
  await runCase('AL12', 'list keyboard reaches last/first rows and retains valid active selection', async () => {
    await evaluate(() => document.querySelector('[role="listbox"][aria-label^="Live aircraft"]').focus())
    await key('End')
    const end = await listSnapshot()
    assert.equal(Number(end.activeIndex), fleet.length); assert.equal(end.activeSelected, 'true'); assert.ok(end.focused && end.activePresent && end.scrollTop > 0)
    await key('Home'); await key('ArrowDown'); await key('ArrowUp'); await key('Enter'); await key(' ')
    const first = await listSnapshot()
    assert.equal(Number(first.activeIndex), 1); assert.equal(first.activeSelected, 'true'); assert.ok(first.focused && first.activePresent)
    return { end, first }
  })
  await runCase('AL12', 'interactive star keeps row selection and does not consume list navigation keys', async () => {
    const before = await listSnapshot()
    const start = requests.length
    await evaluate(() => {
      const button = document.querySelector('[role="listbox"] [data-virtual-index="2"] button')
      if (!button) throw Error('interactive star button missing')
      button.focus()
    })
    await frames()
    assert.ok((await listSnapshot()).childFocused, 'fixture must focus the mounted star before sending child keys')
    await key('ArrowDown')
    assert.equal((await listSnapshot()).activeIndex, before.activeIndex)
    await key('Enter')
    try {
      await waitFor(() => !!document.querySelector('[data-virtual-index="2"] button[title="Remove from Flights of Interest"]'))
    } catch {
      const child = await evaluate(() => ({ focusedTag: document.activeElement?.tagName, focusedTitle: document.activeElement?.title, title: document.querySelector('[data-virtual-index="2"] button')?.title }))
      throw new Error('watchlist child activation diagnostic: ' + JSON.stringify({ child, fixtureWatchlist: watchlist.map(item => item.icao_hex), requests: requests.slice(start).filter(item => item.path.includes('/watchlist')), outcomes: outcomes.filter(item => item.path.includes('/watchlist')).slice(-5) }))
    }
    const after = await listSnapshot()
    assert.deepEqual(after.selectedIndices, before.selectedIndices)
    assert.ok(after.childFocused, 'watchlist button must retain keyboard focus')
    const mutations = requests.slice(start).filter(item => item.path === '/api/adsb/api/watchlist' && item.method === 'POST')
    assert.equal(mutations.length, 1); assert.equal(mutations[0].body.icao_hex, fleet[2].hex)
    return { selectedIndicesBefore: before.selectedIndices, selectedIndicesAfter: after.selectedIndices, childFocused: after.childFocused, watchlistedHex: mutations[0].body.icao_hex, mutations: mutations.length }
  })
  await runCase('AL12', 'viewport resize remeasures the mounted window and keeps active row reachable', async () => {
    await evaluate(() => document.querySelector('[role="listbox"][aria-label^="Live aircraft"]').focus())
    await key('End')
    const before = await listSnapshot()
    await send('Emulation.setDeviceMetricsOverride', { width: 1366, height: 768, deviceScaleFactor: 1, mobile: false })
    await delay(350); await frames()
    await key('Home'); await key('End')
    const after = await listSnapshot()
    assert.ok(after.height > 0 && after.height < before.height)
    assert.ok(after.rendered < fleet.length && after.bottom <= after.viewport + 1)
    assert.ok(after.activePresent && after.focused); assert.equal(Number(after.activeIndex), fleet.length)
    return { before, after }
  })
  await runCase('AL12', 'historical fleet also mounts a bounded keyboard-accessible window', async () => {
    await navigate('/adsb-data/')
    await openList()
    await evaluate(() => {
      const buttons = [...document.querySelectorAll('button')]
      const history = buttons.find(node => node.textContent.trim().toUpperCase() === 'HIST')
      if (!history) throw Error('History list mode control missing')
      history.click()
    })
    await waitFor(() => !!document.querySelector('[role="listbox"][aria-label^="Historical aircraft"]'))
    const initial = await listSnapshot('Historical aircraft')
    assert.equal(initial.total, fleet.length); assert.ok(initial.rendered > 0 && initial.rendered < fleet.length)
    await evaluate(() => document.querySelector('[role="listbox"][aria-label^="Historical aircraft"]').focus())
    await key('End')
    const end = await listSnapshot('Historical aircraft')
    assert.equal(Number(end.activeIndex), fleet.length); assert.ok(end.activePresent && end.focused); assert.equal(end.activeSelected, 'true')
    return { initial, end }
  })
}
function summary() {
  return {
    suite: 'AM25/AL12 dedicated mounted fixtures',
    counts: { total: cases.length, pass: cases.filter(item => item.status === 'PASS').length, fail: cases.filter(item => item.status === 'FAIL').length, notImplemented: cases.filter(item => item.status === 'NOT_IMPLEMENTED').length },
    fixture: { sha256: createHash('sha256').update(fixtureText).digest('hex'), fleetCount: fleet.length },
    guard: { workerBlocked: blockedProxy.some(target => target.includes('mounted-worker-probe.invalid')), httpsConnectDenied: blockedProxy.some(target => target.includes('mounted-oopif-probe.invalid')), blockedProxyTargets: new Set(blockedProxy).size, blockedCdpTargets: new Set(blockedCdp).size, liveServicesUsed: false },
    cases,
  }
}
async function cleanup() {
  stopping = true
  for (const command of pending.values()) command.reject(new Error('harness cleanup'))
  pending.clear()
  try { ws?.close() } catch {}
  if (browser && browser.exitCode == null) {
    browser.kill('SIGTERM')
    await Promise.race([new Promise(resolveExit => browser.once('exit', resolveExit)), delay(2000)])
    if (browser.exitCode == null) browser.kill('SIGKILL')
  }
  server.closeAllConnections()
  if (server.listening) await new Promise(resolveClose => server.close(resolveClose))
  if (profile) await rm(profile, { recursive: true, force: true, maxRetries: 3, retryDelay: 100 })
}
process.once('SIGTERM', async () => {
  record('HARNESS', 'terminated by outer bound', 'FAIL', 'SIGTERM')
  process.stdout.write(JSON.stringify(summary(), null, 2) + '\n')
  await cleanup(); process.exit(124)
})
try {
  await Promise.race([main(), new Promise((_, rejectBound) => {
    timeout = setTimeout(() => { stopping = true; rejectBound(new Error('105s overall harness bound')) }, 105000)
  })])
} catch (error) { record('HARNESS', 'startup / bounded suite', 'FAIL', error.message) }
finally {
  clearTimeout(timeout)
  for (const [id, name] of plannedMountedCases) {
    if (!cases.some(item => item.name === name)) record(id, name, 'NOT_IMPLEMENTED', 'Suite stopped before this mounted check executed.')
  }
  process.stdout.write(JSON.stringify(summary(), null, 2) + '\n')
  process.exitCode = cases.some(item => item.status === 'FAIL') ? 1 : 0
  await cleanup()
}
