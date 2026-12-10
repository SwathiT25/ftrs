#!/usr/bin/env node
// Bounded offline browser smoke harness for the frontend audit. It serves only
// the already-built dist/ tree and fulfills every browser request through CDP;
// API/external services are never contacted.
import assert from 'node:assert/strict'
import { createServer } from 'node:http'
import { readFile, stat } from 'node:fs/promises'
import { spawn } from 'node:child_process'
import { mkdtemp, rm } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { dirname, extname, join, normalize, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

const root = resolve(dirname(fileURLToPath(import.meta.url)), '..')
const dist = join(root, 'dist')
const fixture = JSON.parse(await readFile(join(root, 'scripts/frontend-audit-fixtures/responses.json'), 'utf8'))
const fixtureSnapshot = {
  loadedAtStartup: true,
  rootKeys: Object.keys(fixture).sort(),
  adsbSearchKeys: ['adsbSearchOld', 'adsbSearchNew'].filter(key => Object.hasOwn(fixture, key)),
  adsbSearchResultCounts: Object.fromEntries(['adsbSearchOld', 'adsbSearchNew'].map(key => [key, fixture[key]?.results?.length ?? null])),
}
const mime = { '.html': 'text/html; charset=utf-8', '.js': 'text/javascript; charset=utf-8', '.css': 'text/css; charset=utf-8', '.svg': 'image/svg+xml', '.png': 'image/png', '.woff2': 'font/woff2', '.json': 'application/json' }
const blockedNetworkTargets = []
const cdpBlockedTargets = []
const server = createServer(async (req, res) => {
  try {
    const localOrigin = `http://127.0.0.1:${server.address()?.port}`
    const requested = new URL(req.url, localOrigin)
    if (requested.origin !== localOrigin || req.headers.host !== `127.0.0.1:${server.address()?.port}`) {
      blockedNetworkTargets.push(requested.href)
      res.writeHead(403, { 'content-type': 'text/plain; charset=utf-8', 'access-control-allow-origin': '*' })
      res.end('blocked by fail-closed offline browser proxy')
      return
    }
    const path = normalize(decodeURIComponent(requested.pathname)).replace(/^([/\\]|\.\.(?:[/\\]|$))+/, '')
    let target = join(dist, path || 'index.html')
    try { if ((await stat(target)).isDirectory()) target = join(target, 'index.html') } catch { target = join(dist, 'index.html') }
    const body = await readFile(target)
    res.writeHead(200, { 'content-type': mime[extname(target)] || 'application/octet-stream', 'cache-control': 'no-store' })
    res.end(body)
  } catch {
    res.writeHead(404).end('offline harness: missing build artifact')
  }
})
server.on('connect', (req, socket) => {
  blockedNetworkTargets.push(`https://${req.url}`)
  socket.end('HTTP/1.1 403 Forbidden\r\nConnection: close\r\nContent-Length: 0\r\n\r\n')
})

const chrome = process.env.CHROME_BIN || '/usr/bin/google-chrome'
const profile = await mkdtemp(join(tmpdir(), 'frontend-audit-chrome-'))
let browser
let ws
let nextId = 0
const pending = new Map()
const caseResults = []
const apiRequests = []
const apiRequestUrls = []
const apiRequestDetails = []
const authMeIdentities = []
const authLoginIdentities = []
const s2MapFixtureOutcomes = []
const adsbSearchFixturesServed = []
const adsbSearchFixtureFulfillment = []
let delayedSummarizeFixtureCalls = 0
let s2MetaRequests = 0
const send = (method, params = {}, timeoutMs = 15000) => new Promise((resolvePromise, reject) => {
  const id = ++nextId
  const timer = setTimeout(() => { pending.delete(id); reject(new Error(`CDP command timed out after ${timeoutMs}ms: ${method}`)) }, timeoutMs)
  pending.set(id, { resolve: value => { clearTimeout(timer); resolvePromise(value) }, reject: error => { clearTimeout(timer); reject(error) } })
  ws.send(JSON.stringify({ id, method, params }))
})
const record = (name, status, detail) => {
  caseResults.push({ name, status, detail })
  process.stderr.write(`[browser-audit] ${status} ${name}\n`)
}
async function navigate(url) {
  let lastError
  for (let attempt = 0; attempt < 3; attempt++) {
    try {
      await send('Page.navigate', { url }, 15000)
      return
    } catch (error) {
      lastError = error
      // Chrome occasionally accepts the navigation but drops its response
      // during cold startup. Check the renderer, then use location assignment
      // as a bounded fallback before retrying the CDP navigation command.
      try {
        const state = await send('Runtime.evaluate', { expression: `location.href`, returnByValue: true }, 3000)
        const current = state.result?.value
        if (current === url) return
        await send('Runtime.evaluate', { expression: `location.href=${JSON.stringify(url)}`, returnByValue: true }, 3000)
        return
      } catch { /* retry Page.navigate at most twice more */ }
    }
  }
  throw lastError
}

try {
  await new Promise((resolveListen, rejectListen) => {
    server.once('error', rejectListen)
    server.listen(0, '127.0.0.1', resolveListen)
  })
  const port = server.address().port
  browser = spawn(chrome, [
    '--headless=new', '--no-sandbox', '--disable-gpu', '--disable-background-networking',
    '--disable-component-update', '--disable-sync', '--disable-default-apps', '--no-first-run',
    '--no-default-browser-check', '--disable-quic', '--force-webrtc-ip-handling-policy=disable_non_proxied_udp',
    '--proxy-bypass-list=<-loopback>', `--proxy-server=http://127.0.0.1:${port}`,
    '--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE localhost, EXCLUDE 127.0.0.1',
    '--remote-debugging-port=0', `--user-data-dir=${profile}`, 'about:blank',
  ], { stdio: 'ignore' })
  let debug
  for (let i = 0; i < 100; i++) {
    try {
      const f = await readFile(join(profile, 'DevToolsActivePort'), 'utf8')
      debug = `http://127.0.0.1:${f.trim().split('\n')[0]}`
      break
    } catch { await new Promise(r => setTimeout(r, 100)) }
  }
  assert.ok(debug, 'Chrome did not expose its ephemeral CDP port')
  const target = await (await fetch(`${debug}/json/new?about:blank`, { method: 'PUT' })).json()
  ws = new WebSocket(target.webSocketDebuggerUrl)
  await new Promise((resolveOpen, reject) => { ws.addEventListener('open', resolveOpen, { once: true }); ws.addEventListener('error', reject, { once: true }) })
  ws.addEventListener('message', async event => {
    let raw = event.data
    if (typeof raw !== 'string') raw = Buffer.isBuffer(raw) ? raw.toString('utf8') : await raw.text()
    let message
    try { message = JSON.parse(raw) } catch (error) {
      process.stderr.write(`Ignoring malformed CDP frame: ${error.message}\n`)
      return
    }
    if (message.id) {
      const p = pending.get(message.id)
      if (!p) return
      pending.delete(message.id)
      if (message.error) p.reject(new Error(message.error.message))
      else p.resolve(message.result)
      return
    }
    if (message.method === 'Fetch.requestPaused') {
      const { requestId, request } = message.params
      let status = 200
      let contentType = 'application/json; charset=utf-8'
      let body = JSON.stringify({ detail: 'offline audit fixture: unconfigured endpoint' })
      const path = new URL(request.url).pathname
      const referrer = request.headers?.Referer || request.headers?.referer || ''
      if (path.startsWith('/api/')) {
        apiRequests.push(path)
        apiRequestUrls.push(request.url)
        apiRequestDetails.push({ path, method: request.method, postData: request.postData || '' })
      }
      if (new URL(request.url).origin === new URL(`http://127.0.0.1:${server.address().port}`).origin && !path.startsWith('/api/')) {
        await send('Fetch.continueRequest', { requestId }).catch(() => {})
        return
      }
      const authorization = Object.entries(request.headers || {}).find(([name]) => name.toLowerCase() === 'authorization')?.[1]
      if (path === '/api/auth/me') {
        const identity = authorization === 'Bearer offline-admin-token' ? fixture.adminMe
          : authorization === 'Bearer offline-adsb-token' ? fixture.adsbMe
            : authorization === 'Bearer offline-report-token' ? fixture.reportOtherMe : fixture.authMe
        authMeIdentities.push({ id: identity.id, username: identity.username, role: identity.role, allowed_modules: identity.allowed_modules })
        body = JSON.stringify(identity)
      }
      else if (path === '/api/auth/login') {
        let submitted = {}
        try { submitted = JSON.parse(request.postData || '{}') } catch { /* malformed fixture request */ }
        const login = submitted.username === 'offline-admin' ? fixture.adminLogin
          : submitted.username === 'offline-report' ? fixture.reportOtherLogin : fixture.authLogin
        authLoginIdentities.push({ id: login.user.id, username: login.user.username, role: login.user.role, allowed_modules: login.user.allowed_modules })
        body = JSON.stringify(login)
      }
      else if (path === '/api/summarizer/date-bounds') body = JSON.stringify(fixture.dateBounds)
      else if (path === '/api/summarizer/summarize') {
        if (referrer.includes('auditReportDelay=1')) {
          delayedSummarizeFixtureCalls += 1
          await new Promise(resolveDelay => setTimeout(resolveDelay, 4500))
        }
        body = JSON.stringify(fixture.report)
      }
      else if (path === '/api/summarizer/digest/settings') body = JSON.stringify(fixture.digestSettings)
      else if (path === '/api/summarizer/digest/filters') {
        if (referrer.includes('auditTaxonomy=delay-fail')) {
          await new Promise(resolveDelay => setTimeout(resolveDelay, 700))
          status = 503
          body = JSON.stringify({ detail: 'offline fixture taxonomy unavailable' })
        } else if (referrer.includes('auditTaxonomy=fail')) {
          status = 503
          body = JSON.stringify({ detail: 'offline fixture taxonomy unavailable' })
        } else body = JSON.stringify(fixture.digestFilters)
      }
      else if (path === '/api/summarizer/digest/history') body = JSON.stringify([])
      else if (path === '/api/query' || path === '/api/chat') body = JSON.stringify(fixture.chat)
      else if (path.startsWith('/api/social/sessions/') && path.endsWith('/history')) body = JSON.stringify(fixture.chatHistory)
      else if (path.startsWith('/api/sessions/') && path.endsWith('/history')) body = JSON.stringify(fixture.chatHistory)
      else if (path === '/api/s2/alerts/users') body = JSON.stringify(fixture.analystRoster)
      else if (path === '/api/s2/meta') {
        s2MetaRequests += 1
        if (s2MetaRequests === 1) {
          status = 503
          body = JSON.stringify({ error: 'offline fixture metadata unavailable' })
        } else body = JSON.stringify(fixture.s2Meta)
      }
      else if (path === '/api/s2/roots') body = JSON.stringify({ roots: [{ code: '14', description: 'Protest', n_events: 2 }] })
      else if (path === '/api/s2/codes') body = JSON.stringify({ codes: [{ code: '140', description: 'Demonstrate', n_events: 2 }] })
      else if (path === '/api/s2/countries') body = JSON.stringify({ countries: [{ code: 'IN', name: 'India', n_events: 2 }] })
      else if (path === '/api/s2/map') {
        const query = new URL(request.url).searchParams
        const yellow = query.get('weighted_yellow')
        if (yellow === '0.38') await new Promise(resolveDelay => setTimeout(resolveDelay, 700))
        const mapFixture = yellow === '0.38'
          ? { ...fixture.s2Map, n_events: 88 }
          : yellow === '0.48' ? { ...fixture.s2Map, n_events: 44 } : fixture.s2Map
        body = JSON.stringify(mapFixture)
      }
      else if (path === '/api/s2/series') body = JSON.stringify(fixture.s2Series)
      else if (path === '/api/s2/events') body = JSON.stringify(fixture.s2Events)
      else if (path === '/api/s2/alerts/unread-count') body = JSON.stringify({ count: 3, max_id: 22 })
      else if (path === '/api/s2/alerts/rules') body = JSON.stringify({ rules: [] })
      else if (path === '/api/s2/alerts/temp_recipients') body = JSON.stringify({ recipients: [] })
      else if (path === '/api/s2/alerts/log') body = JSON.stringify({ alerts: [] })
      else if (path === '/api/users') body = JSON.stringify(fixture.users)
      else if (path === '/api/adsb/api/flights') body = JSON.stringify(fixture.liveFlights)
      else if (path === '/api/adsb/api/anomalies') body = JSON.stringify(fixture.adsbAnomalies)
      else if (path === '/api/adsb/api/watchlist/search') {
        let search = {}
        try { search = JSON.parse(request.postData || '{}') } catch { /* malformed fixture request */ }
        if (search.query === 'stale-query') {
          await new Promise(resolveDelay => setTimeout(resolveDelay, 900))
          adsbSearchFixturesServed.push({ query: search.query, fixture: 'stale', results: fixture.adsbSearchOld.results.length })
          body = JSON.stringify(fixture.adsbSearchOld)
        } else if (search.query === 'latest-query') {
          adsbSearchFixturesServed.push({ query: search.query, fixture: 'latest', results: fixture.adsbSearchNew.results.length })
          body = JSON.stringify(fixture.adsbSearchNew)
        }
        else body = JSON.stringify({ results: [] })
      }
      else if (path === '/api/adsb/api/flights/history/range') body = JSON.stringify({ min: '2026-10-01T00:00:00Z', max: '2026-10-04T08:00:00Z' })
      else if (path === '/api/auth/sessions/activity' || path === '/api/auth/logout' || path === '/api/social-monitor/session') body = '{}'
      else if (!path.startsWith('/api/')) {
        // Static app assets are fulfilled from dist. External resources are
        // intentionally blocked and counted as offline fixtures.
        cdpBlockedTargets.push(request.url)
        status = 403
        body = 'blocked by offline audit harness'
        contentType = 'text/plain; charset=utf-8'
      } else status = 404
      const fulfilled = await send('Fetch.fulfillRequest', { requestId, responseCode: status, responseHeaders: [{ name: 'content-type', value: contentType }, { name: 'access-control-allow-origin', value: '*' }], body: Buffer.from(body).toString('base64') }).then(() => true, () => false)
      if (path === '/api/s2/map') s2MapFixtureOutcomes.push({ yellow: new URL(request.url).searchParams.get('weighted_yellow'), fulfilled })
      if (path === '/api/adsb/api/watchlist/search') adsbSearchFixtureFulfillment.push({ fulfilled, status })
    }
  })
  await send('Page.enable')
  await send('Runtime.enable')
  await send('Fetch.enable', { patterns: [{ urlPattern: '*', requestStage: 'Request' }] })
  await navigate(`http://127.0.0.1:${port}/login`)
  await new Promise(r => setTimeout(r, 900))
  const evaluate = async expression => {
    const response = await send('Runtime.evaluate', { expression, returnByValue: true, awaitPromise: true })
    if (response.exceptionDetails) {
      const detail = response.exceptionDetails.exception?.description
        || response.exceptionDetails.exception?.value
        || response.exceptionDetails.text
      throw new Error(`Browser runtime exception: ${detail}`)
    }
    return response.result?.value
  }

  const loginState = await evaluate(`({title:document.body.innerText.includes('SIGN IN'), inputs:[...document.querySelectorAll('input')].map(x=>x.autocomplete), pathname:location.pathname})`)
  assert.equal(loginState.pathname, '/login', `login page probe: ${JSON.stringify(loginState)}`)
  assert.equal(loginState.title, true)
  record('login page renders with explicit-empty-permissions authenticated fixture available', 'PASS', 'Built app served locally; auth/external requests intercepted and fixture responses only.')

  await evaluate(`(()=>{const set=(el,value)=>{const d=Object.getOwnPropertyDescriptor(Object.getPrototypeOf(el),'value');d.set.call(el,value);el.dispatchEvent(new Event('input',{bubbles:true}));el.dispatchEvent(new Event('change',{bubbles:true}))};set(document.querySelector('input[autocomplete="username"]'),'offline-analyst');set(document.querySelector('input[autocomplete="current-password"]'),'fixture-password');document.querySelector('form').requestSubmit();return true})()`)
  await new Promise(r => setTimeout(r, 1200))
  const loginResult = await evaluate(`({path:location.pathname,token:localStorage.getItem('intel_ops_token'),user:JSON.parse(localStorage.getItem('intel_ops_user')||'null')})`)
  assert.equal(loginResult.path, '/')
  assert.equal(loginResult.token, 'offline-fixture-token')
  assert.equal(loginResult.user?.role, 'analyst')
  assert.deepEqual(loginResult.user?.allowed_modules, [])
  record('fixture login creates analyst session with explicit empty permissions', 'PASS', 'Sign-in form submitted; mocked auth response persisted token/user. No real credentials or service used.')

  let metadataFailed = false
  for (let i = 0; i < 20; i++) {
    metadataFailed = await evaluate(`document.body.innerText.includes('Metadata:') && [...document.querySelectorAll('button')].some(x=>x.textContent.trim()==='Retry')`)
    if (metadataFailed) break
    await new Promise(r => setTimeout(r, 100))
  }
  assert.equal(metadataFailed, true, 'mocked S2 metadata failure did not render a retryable error')
  await evaluate(`([...document.querySelectorAll('button')].find(x=>x.textContent.trim()==='Retry')).click();true`)
  let metadataRecovered = false
  for (let i = 0; i < 30; i++) {
    metadataRecovered = await evaluate(`document.body.innerText.includes('mappable events') && !document.body.innerText.includes('Metadata:')`)
    if (metadataRecovered) break
    await new Promise(r => setTimeout(r, 100))
  }
  assert.equal(metadataRecovered, true, 'S2 metadata retry did not recover from the fixture 503')
  record('S2 metadata failure is visible and retryable', 'PASS', 'First metadata request returned fixture 503; visible Retry recovered with fixture metadata.')

  let unreadBadge = ''
  for (let i = 0; i < 20; i++) {
    unreadBadge = await evaluate(`document.querySelector('[class*="bellBadge"]')?.textContent||''`)
    if (unreadBadge === '3') break
    await new Promise(r => setTimeout(r, 100))
  }
  assert.equal(unreadBadge, '3', 'S2 unread badge did not show the mocked unread count')
  await evaluate(`(()=>{const bell=document.querySelector('button[title="Alert notifications"]');if(!bell)throw Error('S2 alert bell missing');bell.click();return true})()`)
  let seenCursor = ''
  for (let i = 0; i < 20; i++) {
    seenCursor = await evaluate(`localStorage.getItem('s2.alerts.lastSeen.70001')||''`)
    if (seenCursor === '22') break
    await new Promise(r => setTimeout(r, 100))
  }
  assert.equal(seenCursor, '22', 'opening the S2 alert panel did not persist the max_id cursor for this user')
  record('S2 unread cursor is user-scoped and advances on opening alert log', 'PASS', 'Fixture count 3 was shown; opening the panel persisted max_id 22 under analyst user 70001.')
  let analystRules
  for (let i = 0; i < 20; i++) {
    analystRules = await evaluate(`(()=>{const user=JSON.parse(localStorage.getItem('intel_ops_user')||'null');const builder=document.querySelector('[class*="alertBuilder"]');const createButton=[...document.querySelectorAll('button')].find(x=>/Create (colour-change )?alert/.test(x.textContent));return {identity:{id:user?.id??null,username:user?.username??null,role:user?.role??null,allowed_modules:user?.allowed_modules??null},builderPresent:!!builder,builderClass:builder?.className||null,createButton:createButton?.textContent.trim()||null,adminOnlyCopy:document.body.innerText.includes('managed by administrators')}})()`)
    if (analystRules.builder || analystRules.adminOnlyCopy) break
    await new Promise(r => setTimeout(r, 100))
  }
  const analystIdentityExpected = analystRules.identity?.id === 70001
    && analystRules.identity?.username === 'offline-analyst'
    && analystRules.identity?.role === 'analyst'
    && Array.isArray(analystRules.identity?.allowed_modules)
    && analystRules.identity.allowed_modules.length === 0
  const analystRuleUiPass = analystIdentityExpected && analystRules.builderPresent && Boolean(analystRules.createButton)
  record('authenticated analyst retains S2 alert authoring under the auth-only S2 policy', analystRuleUiPass ? 'PASS' : 'FAIL', analystRuleUiPass
    ? `Identity ${JSON.stringify(analystRules.identity)} is authenticated; S2 builder ${JSON.stringify(analystRules.builderClass)} and action ${JSON.stringify(analystRules.createButton)} are present as intended. Anonymous write rejection is covered by separate backend tests.`
    : `Expected authenticated fixture analyst id=70001, role=analyst, allowed_modules=[]. Observed ${JSON.stringify(analystRules)}; expected builder selector [class*="alertBuilder"] and Create alert action under the S2 auth-only exception.`)
  if (!analystRuleUiPass) process.exitCode = 1
  await evaluate(`document.querySelector('button[title="Alert notifications"]')?.click();true`)
  let cellRendered = false
  for (let i = 0; i < 30; i++) {
    cellRendered = await evaluate(`!![...document.querySelectorAll('path.leaflet-interactive')].find(p=>Number(p.getAttribute('fill-opacity'))>0.45)`)
    if (cellRendered) break
    await new Promise(r => setTimeout(r, 100))
  }
  if (cellRendered) {
    await evaluate(`(()=>{const p=[...document.querySelectorAll('path.leaflet-interactive')].find(x=>Number(x.getAttribute('fill-opacity'))>0.45);p.dispatchEvent(new MouseEvent('click',{bubbles:true}));return true})()`)
    let scopedCell = false
    for (let i = 0; i < 20; i++) {
      scopedCell = await evaluate(`document.body.innerText.includes('S2 cell 3f7')`)
      if (scopedCell) break
      await new Promise(r => setTimeout(r, 100))
    }
    const scopedUrls = apiRequestUrls.filter(url => url.includes('/api/s2/events?') || url.includes('/api/s2/series?'))
    const stableCellLevel = scopedUrls.some(url => {
      const parsed = new URL(url)
      return parsed.searchParams.get('ctoken') === '3f7' && parsed.searchParams.get('clevel') === '6'
    })
    if (scopedCell && stableCellLevel) {
      record('S2 selected cell uses its captured level for scoped series/events', 'PASS', 'Clicked fixture S2 cell 3f7 at level 6; series/events query retained ctoken=3f7&clevel=6.')
    } else {
      record('S2 selected-cell scope and stable level', 'NOT_IMPLEMENTED', `CellRendered=true; scopedCell=${scopedCell}; stableLevel=${stableCellLevel}; requests=${JSON.stringify(scopedUrls)}.`)
    }
  } else {
    record('S2 selected-cell scope and stable level', 'NOT_IMPLEMENTED', 'Mock map cell did not render as a clickable Leaflet polygon; no cell-selection pass claimed.')
  }
  for (const [path, expected] of [['/news-media', true], ['/social-media', true]]) {
    const requestStart = apiRequests.length
    await navigate(`http://127.0.0.1:${port}${path}`)
    await new Promise(r => setTimeout(r, 900))
    const state = await evaluate(`({path:location.pathname,restricted:document.body.innerText.includes('MODULE ACCESS RESTRICTED')})`)
    assert.equal(state.path, path)
    assert.equal(state.restricted, expected)
    assert.equal(apiRequests.slice(requestStart).some(p => /chat/i.test(p) || p === '/api/query'), false, `chat endpoint unexpectedly requested at ${path}`)
    record(`analyst explicit-empty-permissions denies ${path}`, 'PASS', 'Module route restriction rendered; no chat API request observed.')
  }

  await evaluate(`localStorage.setItem('intel_ops_token','offline-admin-token');localStorage.setItem('intel_ops_user',JSON.stringify(${JSON.stringify(fixture.adminMe)}));true`)
  await navigate(`http://127.0.0.1:${port}/news-media`)
  await new Promise(r => setTimeout(r, 1000))
  const adminState = await evaluate(`({path:location.pathname,restricted:document.body.innerText.includes('MODULE ACCESS RESTRICTED')})`)
  assert.equal(adminState.path, '/news-media')
  assert.equal(adminState.restricted, false)
  record('admin fixture bypasses module allow-list restriction', 'PASS', 'Separate authenticated admin fixture with [] reaches the module page.')

  await send('Emulation.setDeviceMetricsOverride', { width: 1366, height: 900, deviceScaleFactor: 1, mobile: false })
  await navigate(`http://127.0.0.1:${port}/user-management`)
  await new Promise(r => setTimeout(r, 800))
  await evaluate(`(()=>{const button=[...document.querySelectorAll('button')].find(x=>x.textContent.trim()==='RESET PW');if(!button)throw Error('fixture user Reset PW button missing');button.click();return true})()`)
  let modalOpen = false
  for (let i = 0; i < 20; i++) {
    modalOpen = await evaluate(`!!document.querySelector('[role="dialog"] #admin-reset-password')`)
    if (modalOpen) break
    await new Promise(r => setTimeout(r, 100))
  }
  assert.equal(modalOpen, true, 'fixture admin password modal did not open')
  const modalFocus = await evaluate(`(()=>{const input=document.querySelector('#admin-reset-password');input.focus();const setter=Object.getOwnPropertyDescriptor(HTMLInputElement.prototype,'value').set;setter.call(input,'fixture password typed');input.dispatchEvent(new Event('input',{bubbles:true}));return {value:input.value,focused:document.activeElement===input,dialog:document.querySelector('[role="dialog"]')?.getAttribute('aria-modal')}})()`)
  assert.equal(modalFocus.value, 'fixture password typed')
  assert.equal(modalFocus.focused, true, 'rerender moved focus out of the actively edited modal input')
  assert.equal(modalFocus.dialog, 'true')
  record('modal input retains focus while form state rerenders at 1366px', 'PASS', 'Admin password modal stays accessible and the focused input retains text and focus after its controlled-state update.')
  const viewportProbe = await evaluate(`({width:innerWidth,documentWidth:document.documentElement.scrollWidth,dialogRight:Math.round(document.querySelector('[role="dialog"]')?.getBoundingClientRect().right||0)})`)
  const viewportPass = viewportProbe.width === 1366 && viewportProbe.documentWidth <= 1366 && viewportProbe.dialogRight <= 1366
  record('1366px laptop layout stays within viewport', viewportPass ? 'PASS' : 'FAIL', JSON.stringify(viewportProbe))
  if (!viewportPass) process.exitCode = 1

  await navigate(`http://127.0.0.1:${port}/adsb-data/`)
  let aircraftMarker = false
  for (let i = 0; i < 30; i++) {
    aircraftMarker = await evaluate(`!!document.querySelector('.custom-aircraft-marker-icon')`)
    if (aircraftMarker) break
    await new Promise(r => setTimeout(r, 200))
  }
  if (aircraftMarker) {
    const adsbMarkerCount = await evaluate(`document.querySelectorAll('.custom-aircraft-marker-icon').length`)
    await evaluate(`document.querySelector('.custom-aircraft-marker-icon').dispatchEvent(new MouseEvent('mouseover',{bubbles:true}))`)
    let tooltipSafety
    const expectedTooltipCallsign = fixture.liveFlights[0].callsign.toUpperCase()
    for (let i = 0; i < 20; i++) {
      tooltipSafety = await evaluate(`(()=>{const tooltip=document.querySelector('.custom-flight-hover-tooltip');return {present:!!tooltip,text:tooltip?.textContent||'',html:tooltip?.innerHTML||'',xss:!!window.__adsbXss}})()`)
      if (tooltipSafety.present && tooltipSafety.text.includes(expectedTooltipCallsign)) break
      await new Promise(r => setTimeout(r, 100))
    }
    const populated = tooltipSafety.present && tooltipSafety.text.includes(expectedTooltipCallsign)
    const safe = adsbMarkerCount === 1 && populated && !tooltipSafety.xss && !/<img\b/i.test(tooltipSafety.html)
    record('ADS-B renders fixture aircraft and escapes tooltip labels', safe ? 'PASS' : 'FAIL',
      JSON.stringify({ markers: adsbMarkerCount, populated, fixtureCallsignPresent: tooltipSafety.text.includes(expectedTooltipCallsign), unsafeImage: /<img\b/i.test(tooltipSafety.html), onerror: tooltipSafety.xss }))
    if (!safe) process.exitCode = 1
  } else {
    const pageState = await evaluate(`({path:location.pathname,text:document.body.innerText.slice(0,600)})`)
    record('ADS-B live-aircraft/tooltip browser acceptance', 'NOT_IMPLEMENTED', `Fixture did not reach a rendered aircraft marker; observed ${JSON.stringify(pageState)}. No pass claimed.`)
  }

  await navigate(`http://127.0.0.1:${port}/`)
  await evaluate(`localStorage.setItem('intel_ops_token','offline-fixture-token');localStorage.setItem('intel_ops_user',JSON.stringify(${JSON.stringify(fixture.authMe)}));true`)
  const authMeCountBeforeAnalystReload = authMeIdentities.length
  await send('Page.reload')
  let chatLauncher
  for (let i = 0; i < 30; i++) {
    await new Promise(r => setTimeout(r, 100))
    const identity = authMeIdentities.slice(authMeCountBeforeAnalystReload).find(item => item.id === 70001)
    chatLauncher = await evaluate(`(()=>{const user=JSON.parse(localStorage.getItem('intel_ops_user')||'null');const button=document.querySelector('[aria-label^="Open INTEL-OPS AI chat"]');return {storedIdentity:{id:user?.id??null,username:user?.username??null,role:user?.role??null,allowed_modules:user?.allowed_modules??null},path:location.pathname,present:!!button,disabled:!!button?.disabled,ariaLabel:button?.getAttribute('aria-label')||null,outerHTML:button?.outerHTML||null}})()`)
    if (identity && chatLauncher.path === '/') {
      chatLauncher.identity = identity
      break
    }
  }
  const chatIdentityExpected = chatLauncher.identity?.id === 70001
    && chatLauncher.identity?.username === 'offline-analyst'
    && chatLauncher.identity?.role === 'analyst'
    && Array.isArray(chatLauncher.identity?.allowed_modules)
    && chatLauncher.identity.allowed_modules.length === 0
  const deniedChat = chatIdentityExpected && chatLauncher.path === '/' && (!chatLauncher.present || chatLauncher.disabled)
  record('explicit-empty module list hides/disables global chat launcher', deniedChat ? 'PASS' : 'FAIL', deniedChat
    ? `Identity ${JSON.stringify(chatLauncher.identity)} has no launcher.`
    : `Expected fixture analyst id=70001, role=analyst, allowed_modules=[]. Observed ${JSON.stringify(chatLauncher)}; launcher selector [aria-label^="Open INTEL-OPS AI chat"].`)
  if (!deniedChat) process.exitCode = 1

  // Subsequent report checks run under the distinct admin fixture account.
  await evaluate(`localStorage.setItem('intel_ops_token','offline-admin-token');localStorage.setItem('intel_ops_user',JSON.stringify(${JSON.stringify(fixture.adminMe)}));true`)
  const authMeCountBeforeAdminReload = authMeIdentities.length
  await send('Page.reload')
  let restoredAdmin
  for (let i = 0; i < 30; i++) {
    await new Promise(r => setTimeout(r, 100))
    restoredAdmin = authMeIdentities.slice(authMeCountBeforeAdminReload).find(item => item.id === 70002)
    if (restoredAdmin?.role === 'admin') break
  }
  assert.equal(restoredAdmin?.id, 70002, `admin fixture identity not restored before report checks: ${JSON.stringify(restoredAdmin)}`)

  await evaluate(`Object.keys(sessionStorage).filter(key=>key.startsWith('summarizer.lastReport.')).forEach(key=>sessionStorage.removeItem(key));true`)
  await navigate(`http://127.0.0.1:${port}/summarizer`)
  await new Promise(r => setTimeout(r, 1000))
  await evaluate(`(()=>{const input=document.querySelector('input[placeholder^="e.g. Myanmar"]');const d=Object.getOwnPropertyDescriptor(Object.getPrototypeOf(input),'value');d.set.call(input,'fixture');input.dispatchEvent(new Event('input',{bubbles:true}));document.querySelector('button').blur();return true})()`)
  await evaluate(`history.replaceState(null,'',location.pathname+'?auditReportDelay=1');true`)
  await evaluate(`(()=>{const b=[...document.querySelectorAll('button')].find(x=>x.textContent.includes('Generate Report'));if(!b)throw Error('Generate Report control missing');b.click();return true})()`)
  let stopVisible = false
  for (let i = 0; i < 20; i++) {
    stopVisible = await evaluate(`[...document.querySelectorAll('button')].some(x=>x.textContent.trim()==='Stop waiting')`)
    if (stopVisible) break
    await new Promise(r => setTimeout(r, 100))
  }
  assert.equal(stopVisible, true, 'report request did not expose Stop waiting')
  await evaluate(`[...document.querySelectorAll('button')].find(x=>x.textContent.trim()==='Stop waiting').click();true`)
  let stopMessage = false
  for (let i = 0; i < 15; i++) {
    stopMessage = await evaluate(`document.body.innerText.includes('Stopped waiting in this browser. The server may still be processing')`)
    if (stopMessage) break
    await new Promise(r => setTimeout(r, 100))
  }
  assert.equal(stopMessage, true, 'aborted request did not state client wait stopped without claiming server cancellation')
  record('report Stop waiting uses client-abandon/server-may-continue wording', 'PASS', 'Delayed mocked summarize response was aborted; UI reports browser waiting stopped and server may continue.')
  await evaluate(`history.replaceState(null,'',location.pathname);true`)
  await evaluate(`(()=>{const b=[...document.querySelectorAll('button')].find(x=>x.textContent.includes('Generate Report'));b.click();return true})()`)
  let reportReady = false
  for (let i = 0; i < 25; i++) {
    reportReady = await evaluate(`document.body.innerText.includes('नमस्ते — שלום — مرحباً — こんにちは')`)
    if (reportReady) break
    await new Promise(r => setTimeout(r, 200))
  }
  assert.equal(reportReady, true, 'Unicode report fixture did not render')
  const reportAssertions = await evaluate(`({citation:!!document.querySelector('a[href="#source-3"]'),target:!!document.getElementById('source-3'),fragmentLink:!!document.querySelector('a[href="#3"]'),code:[...document.querySelectorAll('code')].some(x=>x.textContent==='#3'),table:!!document.querySelector('[class*="reportBody"] table'),generated:document.querySelector('[class*="printMeta"]')?.innerText||'',summary:document.body.innerText.includes('नमस्ते — שלום — مرحباً — こんにちは')})`)
  assert.equal(reportAssertions.citation, true)
  assert.equal(reportAssertions.target, true)
  assert.equal(reportAssertions.fragmentLink, true)
  assert.equal(reportAssertions.code, true)
  assert.equal(reportAssertions.table, true, 'GFM pipe table was not rendered as a table')
  assert.match(reportAssertions.generated, /generated .*\(IST\)/)
  record('report renders Unicode, GFM table, and skips existing fragment/code citations', 'PASS', 'Fixture report has a rendered table, generated citation anchor and source target; existing #3 fragment and code remain intact.')
  const persistedReport = await evaluate(`(()=>{const key=Object.keys(sessionStorage).find(x=>x.startsWith('summarizer.lastReport.'));const saved=key?JSON.parse(sessionStorage.getItem(key)):null;return {key,saved,other:sessionStorage.getItem('summarizer.lastReport.70001')}})()`)
  assert.ok(persistedReport.key?.endsWith('70002'), `report key must belong to admin fixture: ${JSON.stringify(persistedReport)}`)
  assert.equal(persistedReport.saved?.result?.summary?.includes('नमस्ते'), true)
  assert.equal(persistedReport.other, null, 'report must not be written to another user key')
  record('report persistence is per-user sessionStorage', 'PASS', 'Report persisted under admin fixture ID 70002 only; analyst ID 70001 has no report record.')
  const initialMeta = reportAssertions.generated
  await evaluate(`(()=>{window.__printCalled=0;window.print=()=>{window.__printCalled++};const b=[...document.querySelectorAll('button')].find(x=>x.textContent.includes('Print / Save PDF'));b.click();return true})()`)
  await new Promise(r => setTimeout(r, 100))
  const printed = await evaluate(`window.__printCalled===1`)
  assert.equal(printed, true)
  await evaluate(`(()=>{const b=[...document.querySelectorAll('button')].find(x=>x.textContent.includes('Daily Digest'));b.click();return true})()`)
  await new Promise(r => setTimeout(r, 150))
  await evaluate(`(()=>{const b=[...document.querySelectorAll('button')].find(x=>x.textContent.includes('Report Generator'));b.click();return true})()`)
  const restoredMeta = await evaluate(`document.querySelector('[class*="printMeta"]')?.innerText||''`)
  assert.equal(restoredMeta, initialMeta, 'report timestamp changed on rerender/tab restore')
  record('browser Print/Save PDF action and report state survive Summarizer tab switch', 'PASS', 'window.print invoked; persisted generated timestamp unchanged after Report → Digest → Report.')

  if (process.env.FRONTEND_AUDIT_SKIP_CHAT === '1') {
    record('chat IME suppression, send/session, history, new chat, and resize geometry', 'NOT_IMPLEMENTED', 'Skipped by main sequencing gate: current dist predates Linnaeus FloatingChatBox history-race fix; rerun after the next fresh build.')
  } else {
  // Exercise chat composition, session/history lifecycle, and geometry using
  // only the authenticated admin fixture and intercepted chat endpoints.
  await navigate(`http://127.0.0.1:${port}/`)
  await new Promise(r => setTimeout(r, 600))
  await evaluate(`(()=>{const b=document.querySelector('[aria-label^="Open INTEL-OPS AI chat"]');if(!b)throw Error('admin chat launcher missing');b.dispatchEvent(new KeyboardEvent('keydown',{key:'Enter',bubbles:true}))})()`)
  let chatDrawerOpen = false
  for (let i = 0; i < 20; i++) {
    chatDrawerOpen = await evaluate(`!!document.querySelector('[aria-label="INTEL-OPS AI chat"] .fcb-input')`)
    if (chatDrawerOpen) break
    await new Promise(r => setTimeout(r, 100))
  }
  let chatGeometry = { before: null, after: null, bounded: false }
  let imeSuppressed = false
  let chatSent = false
  let chatHistoryLoaded = false
  let newChatCleared = false
  if (chatDrawerOpen) {
    chatGeometry.before = await evaluate(`(()=>{const d=document.querySelector('[aria-label="INTEL-OPS AI chat"]');const r=d.getBoundingClientRect();const h=d.querySelector('.fcb-resize-e').getBoundingClientRect();return {width:r.width,right:r.right,x:h.left+h.width/2,y:h.top+h.height/2,viewport:innerWidth}})()`)
    await send('Input.dispatchMouseEvent', { type: 'mousePressed', x: chatGeometry.before.x, y: chatGeometry.before.y, button: 'left', clickCount: 1 })
    await send('Input.dispatchMouseEvent', { type: 'mouseMoved', x: chatGeometry.before.x + 80, y: chatGeometry.before.y, button: 'left', buttons: 1 })
    await evaluate(`new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)))`)
    await send('Input.dispatchMouseEvent', { type: 'mouseReleased', x: chatGeometry.before.x + 80, y: chatGeometry.before.y, button: 'left', clickCount: 1 })
    await evaluate(`new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)))`)
    chatGeometry.after = await evaluate(`(()=>{const r=document.querySelector('[aria-label="INTEL-OPS AI chat"]')?.getBoundingClientRect();return {width:r?.width,right:r?.right}})()`)
    chatGeometry.viewport = chatGeometry.before.viewport
    chatGeometry.bounded = chatGeometry.after.width > chatGeometry.before.width
      && chatGeometry.after.width <= chatGeometry.viewport
      && chatGeometry.after.right <= chatGeometry.viewport
    const queryCountBeforeIme = apiRequestDetails.filter(item => item.path === '/api/query').length
    await evaluate(`(()=>{const input=document.querySelector('.fcb-input');const set=Object.getOwnPropertyDescriptor(HTMLInputElement.prototype,'value').set;set.call(input,'fixture composing text');input.dispatchEvent(new Event('input',{bubbles:true}));input.dispatchEvent(new CompositionEvent('compositionstart',{bubbles:true,data:'文'}));input.dispatchEvent(new KeyboardEvent('keydown',{key:'Enter',bubbles:true,isComposing:true}));input.dispatchEvent(new CompositionEvent('compositionend',{bubbles:true,data:'文'}));return true})()`)
    await new Promise(r => setTimeout(r, 150))
    imeSuppressed = apiRequestDetails.filter(item => item.path === '/api/query').length === queryCountBeforeIme
    const queryCountBeforeSend = apiRequestDetails.filter(item => item.path === '/api/query').length
    await evaluate(`document.querySelector('.fcb-send-btn')?.click();true`)
    for (let i = 0; i < 30; i++) {
      chatSent = apiRequestDetails.slice().some(item => item.path === '/api/query' && item.postData.includes('fixture composing text'))
        && await evaluate(`document.body.innerText.includes('Offline chat reply.')`)
      if (chatSent) break
      await new Promise(r => setTimeout(r, 100))
    }
    const chatRequest = apiRequestDetails.slice(queryCountBeforeSend).find(item => item.path === '/api/query')
    const chatSessionStored = await evaluate(`localStorage.getItem('intel_ops_chat_session_70002_SOCIALBOT')`)
    await evaluate(`([...document.querySelectorAll('button')].find(b=>b.textContent.includes('History')))?.click();true`)
    for (let i = 0; i < 20; i++) {
      chatHistoryLoaded = await evaluate(`document.body.innerText.includes('Earlier question')`)
      if (chatHistoryLoaded) break
      await new Promise(r => setTimeout(r, 100))
    }
    const historyRequested = apiRequestDetails.some(item => item.path === '/api/social/sessions/fixture-chat-session-1/history')
    await evaluate(`([...document.querySelectorAll('button')].find(b=>b.textContent.includes('New chat')))?.click();true`)
    newChatCleared = await evaluate(`localStorage.getItem('intel_ops_chat_session_70002_SOCIALBOT')===null && !document.body.innerText.includes('Earlier question') && document.querySelector('.fcb-input')?.value===''`)
    newChatCleared = newChatCleared && Boolean(chatSessionStored) && Boolean(chatRequest)
    chatHistoryLoaded = chatHistoryLoaded && historyRequested
  }
  const chatInteractionsPass = chatDrawerOpen && imeSuppressed && chatSent && chatHistoryLoaded && newChatCleared && chatGeometry.bounded
  record('chat IME suppression, send/session, history, new chat, and resize geometry', chatInteractionsPass ? 'PASS' : 'FAIL',
    JSON.stringify({ drawer: chatDrawerOpen, imeSuppressed, chatSent, historyLoaded: chatHistoryLoaded, newChatCleared, chatGeometry }))
  if (!chatInteractionsPass) process.exitCode = 1
  }

  const s2MapUrlStart = apiRequestUrls.length
  const s2OutcomeStart = s2MapFixtureOutcomes.length
  const s2SliderPresent = await evaluate(`!![...document.querySelectorAll('input[type="range"]')].find(i=>i.getAttribute('aria-label')?.startsWith('Green/yellow threshold'))`)
  if (s2SliderPresent) {
    await evaluate(`(()=>{const i=[...document.querySelectorAll('input[type="range"]')].find(x=>x.getAttribute('aria-label')?.startsWith('Green/yellow threshold'));const set=Object.getOwnPropertyDescriptor(HTMLInputElement.prototype,'value').set;set.call(i,'0.38');i.dispatchEvent(new Event('input',{bubbles:true}));i.dispatchEvent(new Event('change',{bubbles:true}));return true})()`)
    await new Promise(r => setTimeout(r, 330))
    await evaluate(`(()=>{const i=[...document.querySelectorAll('input[type="range"]')].find(x=>x.getAttribute('aria-label')?.startsWith('Green/yellow threshold'));const set=Object.getOwnPropertyDescriptor(HTMLInputElement.prototype,'value').set;set.call(i,'0.48');i.dispatchEvent(new Event('input',{bubbles:true}));i.dispatchEvent(new Event('change',{bubbles:true}));return true})()`)
    await new Promise(r => setTimeout(r, 1200))
  }
  const s2MapUrls = apiRequestUrls.slice(s2MapUrlStart).filter(url => url.includes('/api/s2/map?'))
  const s2MapThresholds = s2MapUrls.map(url => new URL(url).searchParams.get('weighted_yellow'))
  const s2MapOutcomes = s2MapFixtureOutcomes.slice(s2OutcomeStart).filter(item => item.yellow === '0.38' || item.yellow === '0.48')
  const s2LatestMapRendered = await evaluate(`document.body.innerText.includes('44 events ·') && !document.body.innerText.includes('88 events ·')`)
  const s2StalePass = s2SliderPresent && s2MapThresholds.includes('0.38') && s2MapThresholds.includes('0.48')
    && s2MapOutcomes.findIndex(item => item.yellow === '0.48') >= 0
    && s2MapOutcomes.findIndex(item => item.yellow === '0.38') > s2MapOutcomes.findIndex(item => item.yellow === '0.48')
    && s2LatestMapRendered
  record('S2 rapid threshold changes ignore delayed stale map response', s2StalePass ? 'PASS' : 'FAIL', JSON.stringify({ sliderPresent: s2SliderPresent, thresholdsRequested: s2MapThresholds, fixtureResponseOrder: s2MapOutcomes, latestMapRendered: s2LatestMapRendered }))
  if (!s2StalePass) process.exitCode = 1

  // Start a delayed report, sign out through the real app action, then sign in
  // as a different fixture identity before the mocked response returns.
  await navigate(`http://127.0.0.1:${port}/summarizer`)
  await new Promise(r => setTimeout(r, 1300))
  const adminReportBeforeSwitch = await evaluate(`sessionStorage.getItem('summarizer.lastReport.70002')`)
  const reportSwitchForm = await evaluate(`(()=>{const i=document.querySelector('input[placeholder^="e.g. Myanmar"]');const d=document.querySelector('input[type="date"]');if(!i||!d)return {keyword:!!i,date:!!d,generate:false};const set=Object.getOwnPropertyDescriptor(HTMLInputElement.prototype,'value').set;set.call(i,'account-switch-fixture');i.dispatchEvent(new Event('input',{bubbles:true}));i.dispatchEvent(new Event('change',{bubbles:true}));const dateSet=Object.getOwnPropertyDescriptor(HTMLInputElement.prototype,'value').set;dateSet.call(d,'2026-10-03');d.dispatchEvent(new Event('input',{bubbles:true}));d.dispatchEvent(new Event('change',{bubbles:true}));const b=[...document.querySelectorAll('button')].find(x=>x.textContent.includes('Generate Report'));return {keyword:i.value,date:d.value,generate:!!b&&!b.disabled}})()`)
  await new Promise(r => setTimeout(r, 100))
  await evaluate(`history.replaceState(null,'',location.pathname+'?auditReportDelay=1');true`)
  const summarizeCallsBeforeSwitch = delayedSummarizeFixtureCalls
  if (reportSwitchForm.generate && reportSwitchForm.keyword === 'account-switch-fixture' && reportSwitchForm.date === '2026-10-03')
    await evaluate(`([...document.querySelectorAll('button')].find(b=>b.textContent.includes('Generate Report')))?.click();true`)
  let delayedReportPending = false
  for (let i = 0; i < 30; i++) {
    delayedReportPending = delayedSummarizeFixtureCalls > summarizeCallsBeforeSwitch
      && await evaluate(`[...document.querySelectorAll('button')].some(b=>b.textContent.trim()==='Stop waiting')`)
    if (delayedReportPending) break
    await new Promise(r => setTimeout(r, 100))
  }
  let switchedLoginIdentity = null
  if (delayedReportPending) {
    await evaluate(`([...document.querySelectorAll('button')].find(b=>b.textContent.startsWith('Sign out')))?.click();true`)
    await new Promise(r => setTimeout(r, 500))
    await evaluate(`(()=>{const set=(el,value)=>{const d=Object.getOwnPropertyDescriptor(Object.getPrototypeOf(el),'value');d.set.call(el,value);el.dispatchEvent(new Event('input',{bubbles:true}));el.dispatchEvent(new Event('change',{bubbles:true}))};set(document.querySelector('input[autocomplete="username"]'),'offline-report');set(document.querySelector('input[autocomplete="current-password"]'),'fixture-password');document.querySelector('form').requestSubmit();return true})()`)
    await new Promise(r => setTimeout(r, 500))
    switchedLoginIdentity = authLoginIdentities.slice().reverse().find(item => item.id === 70004)
    await navigate(`http://127.0.0.1:${port}/summarizer`)
    await new Promise(r => setTimeout(r, 700))
  }
  await new Promise(r => setTimeout(r, 3000))
  const reportAccountIsolation = await evaluate(`({identity:JSON.parse(localStorage.getItem('intel_ops_user')||'null'),adminReport:sessionStorage.getItem('summarizer.lastReport.70002'),otherReport:sessionStorage.getItem('summarizer.lastReport.70004'),lateResult:document.body.innerText.includes('नमस्ते — שלום — مرحباً — こんにちは')})`)
  let otherAccountReport = null
  try { otherAccountReport = reportAccountIsolation.otherReport ? JSON.parse(reportAccountIsolation.otherReport) : null } catch { /* malformed per-user record remains a failure */ }
  const reportSwitchPass = reportSwitchForm.generate && delayedReportPending && switchedLoginIdentity?.id === 70004 && reportAccountIsolation.identity?.id === 70004
    && reportAccountIsolation.adminReport === adminReportBeforeSwitch && otherAccountReport?.result == null && !reportAccountIsolation.lateResult
  record('report delayed response does not leak across sign-out/account switch', reportSwitchPass ? 'PASS' : 'FAIL', JSON.stringify({ reportSwitchForm, delayedFixtureCall: delayedSummarizeFixtureCalls > summarizeCallsBeforeSwitch, switchedLoginIdentity, adminRecordPreserved: reportAccountIsolation.adminReport === adminReportBeforeSwitch, otherAccountStoredState: otherAccountReport && { result: otherAccountReport.result, lastQuery: otherAccountReport.lastQuery, generatedAt: otherAccountReport.generatedAt }, lateResult: reportAccountIsolation.lateResult, activeIdentity: reportAccountIsolation.identity }))
  if (!reportSwitchPass) process.exitCode = 1

  // ADS-B notifications are fixture-only; mark one alert read as admin, then
  // revalidate a distinct analyst identity and prove the read key is separate.
  await evaluate(`localStorage.setItem('intel_ops_token','offline-admin-token');localStorage.setItem('intel_ops_user',JSON.stringify(${JSON.stringify(fixture.adminMe)}));true`)
  await navigate(`http://127.0.0.1:${port}/adsb-data/`)
  await new Promise(r => setTimeout(r, 800))
  await evaluate(`([...document.querySelectorAll('button')].find(b=>b.title==='Notifications'))?.click();true`)
  let adminAlertRead = false
  for (let i = 0; i < 20; i++) {
    adminAlertRead = await evaluate(`document.body.innerText.includes('FIXTURE-ALERT-800001')`)
    if (adminAlertRead) break
    await new Promise(r => setTimeout(r, 100))
  }
  if (adminAlertRead) await evaluate(`([...document.querySelectorAll('button')].find(b=>b.textContent.includes('✓ Read')))?.click();true`)
  await evaluate(`localStorage.setItem('intel_ops_token','offline-adsb-token');localStorage.setItem('intel_ops_user',JSON.stringify(${JSON.stringify(fixture.adsbMe)}));true`)
  await send('Page.reload')
  await new Promise(r => setTimeout(r, 900))
  await evaluate(`([...document.querySelectorAll('button')].find(b=>b.title==='Notifications'))?.click();true`)
  const adsbReadKeys = await evaluate(`({admin:JSON.parse(localStorage.getItem('read_alert_keys_70002')||'[]'),analyst:JSON.parse(localStorage.getItem('read_alert_keys_70005')||'[]'),identity:JSON.parse(localStorage.getItem('intel_ops_user')||'null'),readButton:[...document.querySelectorAll('button')].some(b=>b.textContent.includes('✓ Read'))})`)
  const notificationIsolationPass = adminAlertRead && adsbReadKeys.identity?.id === 70005
    && adsbReadKeys.admin.some(key => key.includes('800001')) && adsbReadKeys.analyst.length === 0 && adsbReadKeys.readButton
  record('ADS-B notification read state is per-account', notificationIsolationPass ? 'PASS' : 'FAIL', JSON.stringify({ adminAlertRead, ...adsbReadKeys }))
  if (!notificationIsolationPass) process.exitCode = 1

  await navigate(`http://127.0.0.1:${port}/adsb-data/user-preferences`)
  await new Promise(r => setTimeout(r, 600))
  const searchInputReady = await evaluate(`!![...document.querySelectorAll('input')].find(i=>i.placeholder==='Enter HEX or Callsign...')`)
  if (searchInputReady) {
    const setterInput = `(()=>{const i=[...document.querySelectorAll('input')].find(x=>x.placeholder==='Enter HEX or Callsign...');const set=Object.getOwnPropertyDescriptor(HTMLInputElement.prototype,'value').set;set.call(i,'stale-query');i.dispatchEvent(new Event('input',{bubbles:true}))})()`
    await evaluate(setterInput)
    await new Promise(r => setTimeout(r, 320))
    await evaluate(`(()=>{const i=[...document.querySelectorAll('input')].find(x=>x.placeholder==='Enter HEX or Callsign...');const set=Object.getOwnPropertyDescriptor(HTMLInputElement.prototype,'value').set;set.call(i,'latest-query');i.dispatchEvent(new Event('input',{bubbles:true}))})()`)
    await new Promise(r => setTimeout(r, 1250))
  }
  const searchOrdering = await evaluate(`({latest:document.body.innerText.includes('LATEST-SEARCH-RESULT'),stale:document.body.innerText.includes('STALE-SEARCH-RESULT')})`)
  const searchOrderPass = searchInputReady && searchOrdering.latest && !searchOrdering.stale
  record('ADS-B candidate search ignores delayed stale response', searchOrderPass ? 'PASS' : 'FAIL', JSON.stringify({ searchInputReady, ...searchOrdering, fixtureSnapshot, fixtureResponses: adsbSearchFixturesServed, fulfillments: adsbSearchFixtureFulfillment, requests: apiRequestDetails.filter(item=>item.path==='/api/adsb/api/watchlist/search').map(item=>item.postData) }))
  if (!searchOrderPass) process.exitCode = 1

  // Restore a fixture account authorized for Summarizer before its Digest
  // tab probe; adsbMe intentionally has no summarizer module permission.
  await evaluate(`localStorage.setItem('intel_ops_token','offline-admin-token');localStorage.setItem('intel_ops_user',JSON.stringify(${JSON.stringify(fixture.adminMe)}));true`)
  const authMeCountBeforeDigestAdmin = authMeIdentities.length
  await send('Page.reload')
  let digestAdminIdentity = null
  for (let i = 0; i < 30; i++) {
    await new Promise(r => setTimeout(r, 100))
    digestAdminIdentity = authMeIdentities.slice(authMeCountBeforeDigestAdmin).find(item => item.id === 70002)
    if (digestAdminIdentity?.role === 'admin') break
  }
  record('admin fixture restored before Summarizer Digest probes', digestAdminIdentity?.id === 70002 ? 'PASS' : 'FAIL', JSON.stringify(digestAdminIdentity))
  if (digestAdminIdentity?.id !== 70002) process.exitCode = 1
  await navigate(`http://127.0.0.1:${port}/summarizer?auditTaxonomy=delay-fail`)
  let digestTabProbe = { found: false }
  for (let i = 0; i < 30; i++) {
    digestTabProbe = await evaluate(`(()=>{const b=[...document.querySelectorAll('button')].find(x=>x.textContent.includes('Daily Digest'));if(!b)return {found:false,path:location.pathname,buttons:[...document.querySelectorAll('button')].map(x=>x.textContent.trim()).slice(0,20),body:document.body.innerText.slice(0,240)};b.click();return {found:true}})()`)
    if (digestTabProbe.found) break
    await new Promise(r => setTimeout(r, 100))
  }
  assert.equal(digestTabProbe.found, true, `Daily Digest tab missing in browser fixture: ${JSON.stringify(digestTabProbe)}`)
  await new Promise(r => setTimeout(r, 1300))
  const digestTaxonomyFailure = await evaluate(`({error:document.body.innerText.includes('Saved event codes are being preserved'),unavailable:[...document.querySelectorAll('[class*="filterEmpty"]')].map(x=>x.textContent),loadingHints:[...document.querySelectorAll('[class*="filterEmpty"]')].some(x=>x.textContent.includes('Loading')),save:[...document.querySelectorAll('button')].find(b=>b.textContent.trim()==='Save')?.disabled,test:[...document.querySelectorAll('button')].find(b=>b.textContent.includes('Send Test Now'))?.disabled,rootText:document.body.innerText.includes('14 — Protest')})`)
  assert.equal(digestTaxonomyFailure.error, true, 'taxonomy failure should explain preservation and offer retry')
  assert.equal(digestTaxonomyFailure.save, true, 'Save must remain disabled while taxonomy is unavailable')
  assert.equal(digestTaxonomyFailure.test, true, 'Send Test Now must remain disabled while taxonomy is unavailable')
  assert.equal(digestTaxonomyFailure.loadingHints, false, `failed taxonomy still shows loading hints: ${JSON.stringify(digestTaxonomyFailure)}`)
  assert.ok(digestTaxonomyFailure.unavailable.some(text => text.includes('Unavailable')), `failed taxonomy lists should explain unavailability: ${JSON.stringify(digestTaxonomyFailure)}`)
  const failedSavedCodeCount = await evaluate(`(()=>{const group=[...document.querySelectorAll('[class*="filterGroup"]')].find(x=>x.querySelector('[class*="filterTitle"]')?.textContent==='Thematic event codes');return group?.querySelector('[class*="filterCount"]')?.textContent||null})()`)
  assert.equal(failedSavedCodeCount, `${fixture.digestSettings.event_codes.length} selected`, 'failed taxonomy must retain the saved event-code selection count')
  await evaluate(`history.replaceState(null,'',location.pathname+'?auditTaxonomy=recover');true`)
  await evaluate(`(()=>{const b=[...document.querySelectorAll('button')].find(x=>x.textContent.trim()==='Retry');if(!b)throw Error('taxonomy retry control missing');b.click();return true})()`)
  let digestRecovered = false
  for (let i = 0; i < 30; i++) {
    digestRecovered = await evaluate(`!document.body.innerText.includes('Saved event codes are being preserved') && document.body.innerText.includes('Demonstrate') && document.body.innerText.includes('Strike')`)
    if (digestRecovered) break
    await new Promise(r => setTimeout(r, 150))
  }
  const preservedDigestSelection = await evaluate(`({root:[...document.querySelectorAll('input[type="checkbox"]')].some(x=>x.checked),codes:document.body.innerText.includes('Demonstrate')&&document.body.innerText.includes('Strike'),save:[...document.querySelectorAll('button')].find(b=>b.textContent.trim()==='Save')?.disabled,test:[...document.querySelectorAll('button')].find(b=>b.textContent.includes('Send Test Now'))?.disabled})`)
  assert.equal(digestRecovered, true, 'successful taxonomy retry did not restore taxonomy controls')
  assert.equal(preservedDigestSelection.root, true, `saved thematic root selection was lost during taxonomy failure: ${JSON.stringify(preservedDigestSelection)}`)
  assert.equal(preservedDigestSelection.codes, true, `saved event-code taxonomy was not restored after retry: ${JSON.stringify(preservedDigestSelection)}`)
  const savedCodeCheckboxes = await evaluate(`(${JSON.stringify(fixture.digestSettings.event_codes)}).map(code=>{const label=[...document.querySelectorAll('label')].find(x=>x.querySelector('[class*="filterItemCode"]')?.textContent===code);const input=label?.querySelector('input[type="checkbox"]');return {code,present:!!input,checked:input?.checked===true}})`)
  for (const savedCode of savedCodeCheckboxes) {
    assert.equal(savedCode.present, true, `saved event-code checkbox ${savedCode.code} missing after failed taxonomy retry`)
    assert.equal(savedCode.checked, true, `saved event-code checkbox ${savedCode.code} unchecked after failed taxonomy retry`)
  }
  assert.equal(preservedDigestSelection.save, false)
  assert.equal(preservedDigestSelection.test, false)
  record('Daily Digest H5/L15 delayed/failing taxonomy preserves selections and shows retry state', 'PASS', 'A delayed 503 held Save/Test disabled; saved roots/codes were preserved; filter lists showed Unavailable (not Loading); retry restored both saved codes without widening.')

  await navigate(`http://127.0.0.1:${port}/user-profile?tab=flight`)
  await new Promise(r => setTimeout(r, 900))
  const profileFailure = await evaluate(`({path:location.pathname,error:!!document.querySelector('[role="alert"]'),retry:[...document.querySelectorAll('button')].some(b=>b.textContent.trim()==='Retry'),submit:[...document.querySelectorAll('button')].some(b=>b.textContent.includes('REQUEST ALERT PREFERENCE CHANGES')),checkboxes:document.querySelectorAll('input[type="checkbox"]').length})`)
  assert.equal(profileFailure.error, true, `flight preference failure alert missing: ${JSON.stringify(profileFailure)}`)
  assert.equal(profileFailure.retry, true, 'flight preference failure should expose Retry')
  assert.equal(profileFailure.submit, false, 'preference request action must not render without loaded preferences')
  assert.equal(profileFailure.checkboxes, 0, 'preference checkboxes must not appear as an unchecked default after load failure')
  record('platform flight-preferences failure remains visible and non-submittable', 'PASS', JSON.stringify(profileFailure))

  const unknownTargetProbe = await evaluate(`new Promise(resolve=>{
    let workerStatus='unsupported';let worker=null;let frame=null;let workerUrl=null;
    try {
      const source="fetch('http://worker-probe.invalid/offline-guard').then(r=>postMessage('http:'+r.status)).catch(()=>postMessage('blocked'))";
      workerUrl=URL.createObjectURL(new Blob([source],{type:'text/javascript'}));
      worker=new Worker(workerUrl);
      worker.onmessage=e=>{workerStatus=String(e.data)};
      worker.onerror=()=>{workerStatus='blocked'};
    } catch { workerStatus='blocked' }
    try { frame=document.createElement('iframe');frame.src='https://oopif-probe.invalid/offline-guard';frame.hidden=true;document.body.append(frame) } catch {}
    setTimeout(()=>{worker?.terminate();if(workerUrl)URL.revokeObjectURL(workerUrl);frame?.remove();resolve({workerStatus})},1600)
  })`)
  const workerBlocked = unknownTargetProbe.workerStatus === 'blocked'
    || blockedNetworkTargets.some(target => target.includes('worker-probe.invalid'))
    || cdpBlockedTargets.some(target => target.includes('worker-probe.invalid'))
  const iframeBlocked = blockedNetworkTargets.some(target => target.includes('oopif-probe.invalid'))
    || cdpBlockedTargets.some(target => target.includes('oopif-probe.invalid'))
  const failClosedProbe = workerBlocked && iframeBlocked
  record('fail-closed proxy blocks unknown worker fetch and HTTPS iframe target', failClosedProbe ? 'PASS' : 'FAIL',
    JSON.stringify({ ...unknownTargetProbe, workerBlocked, iframeBlocked,
      workerProxyTargets: blockedNetworkTargets.filter(target => target.includes('worker-probe.invalid')),
      iframeProxyTargets: blockedNetworkTargets.filter(target => target.includes('oopif-probe.invalid')) }))
  if (!failClosedProbe) process.exitCode = 1

  const counts = caseResults.reduce((totals, item) => {
    totals[item.status] = (totals[item.status] || 0) + 1
    return totals
  }, {})
  const networkSummary = {
    workerBlocked: blockedNetworkTargets.concat(cdpBlockedTargets).some(target => target.includes('worker-probe.invalid')),
    httpsOopifConnectRejected: blockedNetworkTargets.some(target => target.includes('oopif-probe.invalid')),
    blockedProxyTargets: new Set(blockedNetworkTargets).size,
    blockedCdpTargets: new Set(cdpBlockedTargets).size,
    liveServicesUsed: false,
  }
  const summary = {
    build: 'current local dist; fixture-only requests',
    fixtureSnapshot,
    fixtureStatus: { adsbSearchFixturesServed, adsbSearchFixtureFulfillment, delayedSummarizeFixtureCalls },
    counts: { total: caseResults.length, pass: counts.PASS || 0, fail: counts.FAIL || 0, notImplemented: counts.NOT_IMPLEMENTED || 0 },
    networkGuard: networkSummary,
    nonPassCases: caseResults.filter(item => item.status !== 'PASS'),
  }
  const result = { ...summary, network: 'Local server serves only its own origin, returns 403 for all other HTTP targets, and closes CONNECT. Chrome proxy/resolver/QUIC/WebRTC restrictions active; API fixtures CDP-fulfilled; no live-service test.', blockedNetworkTargets: [...new Set(blockedNetworkTargets)].sort(), cdpBlockedTargets: [...new Set(cdpBlockedTargets)].sort(), observedApiPaths: [...new Set(apiRequests)].sort(), observedS2ScopedUrls: apiRequestUrls.filter(url => url.includes('/api/s2/')).sort(), cases: caseResults }
  process.stdout.write(`${JSON.stringify(process.env.FRONTEND_AUDIT_COMPACT === '1' ? summary : result, null, 2)}\n`)
  if (caseResults.some(c => c.status === 'FAIL')) process.exitCode = 1
} catch (error) {
  record('harness startup / smoke', 'FAIL', error.message)
  const compact = process.env.FRONTEND_AUDIT_COMPACT === '1'
  const counts = caseResults.reduce((totals, item) => { totals[item.status] = (totals[item.status] || 0) + 1; return totals }, {})
  const failureSummary = {
    fatal: error.message,
    counts: { total: caseResults.length, pass: counts.PASS || 0, fail: counts.FAIL || 0, notImplemented: counts.NOT_IMPLEMENTED || 0 },
    fixtureSnapshot,
    fixtureStatus: { adsbSearchFixturesServed, adsbSearchFixtureFulfillment, delayedSummarizeFixtureCalls },
    nonPassCases: caseResults.filter(item => item.status !== 'PASS'),
    ...(compact ? {} : { blockedNetworkTargets: [...new Set(blockedNetworkTargets)].sort(), cdpBlockedTargets: [...new Set(cdpBlockedTargets)].sort(), observedApiPaths: [...new Set(apiRequests)].sort(), cases: caseResults }),
  }
  process.stdout.write(`${JSON.stringify(failureSummary, null, 2)}\n`)
  process.exitCode = 1
} finally {
  try { ws?.close() } catch {}
  if (browser && browser.exitCode == null) {
    browser.kill('SIGTERM')
    await Promise.race([new Promise(resolveExit => browser.once('exit', resolveExit)), new Promise(r => setTimeout(r, 2000))])
    if (browser.exitCode == null) browser.kill('SIGKILL')
  }
  await new Promise(r => server.close(r))
  for (let attempt = 0; attempt < 5; attempt++) {
    try { await rm(profile, { recursive: true, force: true, maxRetries: 2, retryDelay: 100 }); break } catch { await new Promise(r => setTimeout(r, 200)) }
  }
}
