import test from 'node:test'
import assert from 'node:assert/strict'
import { createServer, request as httpRequest } from 'node:http'
import { spawn } from 'node:child_process'
import { mkdtemp, readFile, rm } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'

const here = dirname(fileURLToPath(import.meta.url))
const chromePath = '/usr/bin/google-chrome'
const wait = ms => new Promise(resolve => setTimeout(resolve, ms))

async function stopChrome(child) {
  if (!child?.pid) return
  const killGroup = signal => {
    try { process.kill(-child.pid, signal) } catch (error) { if (error.code !== 'ESRCH') throw error }
  }
  killGroup('SIGTERM')
  if (child.exitCode === null) {
    await new Promise(resolve => {
      const finish = () => { clearTimeout(timer); child.removeListener('exit', finish); resolve() }
      const timer = setTimeout(finish, 1000)
      child.once('exit', finish)
    })
  }
  killGroup('SIGKILL')
  child.stderr?.destroy()
}

function probeDenyProxy(port, method) {
  return new Promise((resolve, reject) => {
    const request = httpRequest({
      hostname: '127.0.0.1', port, method,
      path: method === 'CONNECT' ? 'offline-denied.invalid:443' : 'http://offline-denied.invalid/probe',
      headers: { host: 'offline-denied.invalid' },
    })
    const timer = setTimeout(() => request.destroy(new Error('Local deny-proxy probe timed out')), 1500)
    request.on('response', response => { clearTimeout(timer); response.resume(); resolve(response.statusCode) })
    request.on('connect', (response, socket) => { clearTimeout(timer); socket.destroy(); resolve(response.statusCode) })
    request.on('error', error => { clearTimeout(timer); reject(error) })
    request.end()
  })
}

async function launchChrome(url, profile, proxyPort, fixtureOrigin, diagnosticSnapshot = () => ({}), onBlockedRequest = () => {}, deadline = Date.now() + 21_000) {
  const child = spawn(chromePath, [
    '--headless=new', '--no-sandbox', '--disable-gpu', '--disable-background-networking',
    '--disable-component-update', '--disable-sync', '--disable-default-apps', '--no-first-run',
    '--no-default-browser-check', '--disable-quic',
    '--force-webrtc-ip-handling-policy=disable_non_proxied_udp',
    '--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE localhost, EXCLUDE 127.0.0.1',
    `--proxy-server=http://127.0.0.1:${proxyPort}`,
    '--proxy-bypass-list=<-loopback>',
    '--remote-debugging-port=0', `--user-data-dir=${profile}`, 'about:blank',
  ], { detached: true, stdio: ['ignore', 'ignore', 'pipe'] })
  let chromeStderr = ''
  child.stderr.setEncoding('utf8')
  child.stderr.on('data', chunk => { chromeStderr = (chromeStderr + chunk).slice(-4096) })
  let socket
  let targetSummary = null
  const cdpTrace = []
  const spawnError = new Promise((_, reject) => child.once('error', reject))
  spawnError.catch(() => {})
  try {
    let debugUrl
    const activePort = join(profile, 'DevToolsActivePort')
    for (let i = 0; i < 100; i++) {
      try {
        const content = await readFile(activePort, 'utf8')
        debugUrl = `http://127.0.0.1:${content.trim().split('\n')[0]}`
        break
      } catch {
        if (child.exitCode !== null) throw new Error(`Chrome exited early with ${child.exitCode}`)
        await Promise.race([wait(100), spawnError])
      }
    }
    assert.ok(debugUrl, 'Chrome did not expose its ephemeral CDP port')
    const targetResponse = await fetch(`${debugUrl}/json/new?about:blank`, {
      method: 'PUT',
      signal: AbortSignal.timeout(3000),
    })
    const target = await targetResponse.json()
    targetSummary = { type: target.type, url: target.url, title: target.title }
    socket = new WebSocket(target.webSocketDebuggerUrl)
    await new Promise((resolve, reject) => {
      const timer = setTimeout(() => reject(new Error('CDP websocket open timed out')), 3000)
      socket.addEventListener('open', () => { clearTimeout(timer); resolve() }, { once: true })
      socket.addEventListener('error', error => { clearTimeout(timer); reject(error) }, { once: true })
    })
    let nextId = 0
    const pending = new Map()
    socket.addEventListener('close', () => {
      for (const entry of pending.values()) entry.reject(new Error('CDP socket closed'))
      pending.clear()
    })
    const commandNames = new Map()
    socket.addEventListener('message', async event => {
      const raw = typeof event.data === 'string' ? event.data : await event.data.text()
      let message
      try { message = JSON.parse(raw) } catch { return }
      if (cdpTrace.length < 40) {
        if (message.method === 'Network.loadingFailed') cdpTrace.push({ event: message.method, error: message.params.errorText })
        else if (message.method === 'Network.requestWillBeSent') cdpTrace.push({ event: message.method, url: message.params.request.url })
        else if (message.method) cdpTrace.push(`event:${message.method}`)
        else if (message.id) cdpTrace.push({ response: commandNames.get(message.id), error: message.error?.message || message.result?.errorText || null })
      }
      if (message.method === 'Fetch.requestPaused') {
        const { requestId, request } = message.params
        let origin = ''
        try { origin = new URL(request.url).origin } catch { /* invalid URL remains blocked */ }
        if (origin === fixtureOrigin) {
          await send('Fetch.continueRequest', { requestId }).catch(() => {})
        } else {
          onBlockedRequest()
          await send('Fetch.fulfillRequest', {
            requestId,
            responseCode: 403,
            responseHeaders: [{ name: 'content-type', value: 'text/plain; charset=utf-8' }],
            body: Buffer.from('blocked by offline CDP request guard').toString('base64'),
          }).catch(() => {})
        }
        return
      }
      if (!message.id) return
      const entry = pending.get(message.id)
      if (!entry) return
      pending.delete(message.id)
      if (message.error) entry.reject(new Error(message.error.message))
      else entry.resolve(message.result)
    })
    const send = (method, params = {}, timeoutMs = 5000) => new Promise((resolve, reject) => {
      const id = ++nextId
      commandNames.set(id, method)
      if (commandNames.size > 40) commandNames.delete(commandNames.keys().next().value)
      const timer = setTimeout(() => {
        pending.delete(id)
        reject(new Error(`CDP timeout: ${method}`))
      }, Math.max(1, Math.min(timeoutMs, deadline - Date.now())))
      pending.set(id, {
        method,
        resolve: value => { clearTimeout(timer); resolve(value) },
        reject: error => { clearTimeout(timer); reject(error) },
      })
      socket.send(JSON.stringify({ id, method, params }))
    })
    await send('Page.enable')
    await send('Runtime.enable')
    await send('Network.enable')
    await send('Fetch.enable', { patterns: [{ urlPattern: '*', requestStage: 'Request' }] })
    const evaluate = async expression => {
      const response = await send('Runtime.evaluate', { expression, returnByValue: true, awaitPromise: true })
      if (response.exceptionDetails) throw new Error(response.exceptionDetails.exception?.description || response.exceptionDetails.text)
      return response.result?.value
    }
    const navigate = async targetUrl => {
      try {
        // Use the proven launcher's allowance instead of repeatedly aborting
        // an in-flight cold navigation.
        const result = await send('Page.navigate', { url: targetUrl }, 15_000)
        if (result.errorText) throw new Error(`Chromium navigation failed: ${result.errorText}`)
      } catch (error) {
        if (!String(error?.message).startsWith('CDP timeout: Page.navigate')) throw error
        const state = await send('Runtime.evaluate', { expression: 'location.href', returnByValue: true }, 3000)
        if (state.result?.value !== targetUrl) {
          await send('Runtime.evaluate', { expression: `location.assign(${JSON.stringify(targetUrl)})`, returnByValue: true }, 3000)
        }
      }
    }
    await navigate(url)
    const browser = {
      child,
      socket,
      send,
      evaluate,
      navigate,
      async until(expression, predicate, label, timeoutMs = 8000) {
        const pollDeadline = Math.min(deadline, Date.now() + timeoutMs)
        while (Date.now() < pollDeadline) {
          const value = await evaluate(expression)
          if (predicate(value)) return value
          await wait(50)
        }
        throw new Error(`Timed out waiting for ${label}`)
      }
    }
    await browser.until('location.href', value => value === url, 'fixture document navigation', 3000)
    return browser
  } catch (error) {
    socket?.close()
    await stopChrome(child)
    error.message = `${error.message}; startup diagnostics=${JSON.stringify({ ...diagnosticSnapshot(), targetSummary, cdpTrace, chromeStderr })}`
    throw error
  }
}

test('native-DOM fixture mounts the opaque iframe; storage/DOM isolation and bridge exercise stay offline', async t => {
  const bridgeSource = await readFile(join(here, 'bridge.js'))
  const localRequests = []
  const serverSockets = new Set()
  let blockedExternalRequests = 0
  const proxyTargets = []
  const server = createServer((req, res) => {
    const fixtureOrigin = `http://127.0.0.1:${server.address().port}`
    let url
    try { url = new URL(req.url, fixtureOrigin) } catch { /* malformed targets stay denied */ }
    if (url?.origin !== fixtureOrigin || req.headers.host !== `127.0.0.1:${server.address().port}`) {
      blockedExternalRequests += 1
      if (proxyTargets.length < 20) proxyTargets.push(url?.host || 'invalid-target')
      res.writeHead(403, { 'content-type': 'text/plain' }).end('offline browser network guard')
      return
    }
    localRequests.push({ method: req.method, path: url.pathname })
    if (url.pathname === '/health') {
      res.writeHead(200, { 'content-type': 'text/html; charset=utf-8', 'cache-control': 'no-store' })
      res.end('<!doctype html><title>fixture health</title><p>local fixture ready</p>')
      return
    }
    if (url.pathname === '/bridge.js') {
      res.writeHead(200, {
        'content-type': 'text/javascript; charset=utf-8',
        'access-control-allow-origin': '*',
        'x-content-type-options': 'nosniff',
      })
      res.end(bridgeSource)
      return
    }
    if (url.pathname === '/frame' || url.pathname === '/csp-only') {
      const nonce = 'fixture-response-header-nonce'
      const script = url.pathname === '/csp-only'
        ? `<script nonce="${nonce}">try{localStorage.getItem('intel_ops_token');document.title='FAIL_STORAGE_ACCESS'}catch(e){document.title=e.name==='SecurityError'?'CSP_SANDBOX_PASS':'FAIL_'+e.name}</script>`
        : `<script type="module" nonce="${nonce}">
import { acceptParentBridge } from '/bridge.js'
const storageBlocked = (() => { try { localStorage.getItem('intel_ops_token'); return false } catch (error) { return error.name === 'SecurityError' } })()
const domBlocked = (() => { try { return parent.document.body != null } catch (error) { return error.name === 'SecurityError' } })()
let bridge
let bufferedInit
let initReleased=false
window.addEventListener('message',event=>{
  if(event.source!==parent)return
  if(event.data?.type==='social-monitor:init'&&!initReleased){
    event.stopImmediatePropagation()
    bufferedInit=event
    parent.postMessage({type:'social-monitor:ready',nonce:'incorrect-fixture-nonce'},'*')
    parent.postMessage({type:'offline-init-observed',nonce:event.data.nonce},'*')
  }else if(event.data?.type==='offline-release-init'&&bufferedInit){
    initReleased=true
    window.dispatchEvent(new MessageEvent('message',{source:parent,origin:bufferedInit.origin,data:bufferedInit.data,ports:bufferedInit.ports}))
  }else if(event.data?.type==='offline-pending-request'){
    bridge.request({method:'GET',path:'platforms'}).then(
      ()=>parent.postMessage({type:'offline-close-result',rejected:false},'*'),
      error=>parent.postMessage({type:'offline-close-result',rejected:true,error:error.message},'*'),
    )
  }
})
bridge = acceptParentBridge({ onReady: async ({ nonce: receivedNonce, messageKeys }) => {
  try {
    const result = await bridge.request({ method: 'GET', path: 'platforms' })
    const payload = JSON.parse(new TextDecoder().decode(result.body))
    const adminResult=await bridge.request({method:'GET',path:'users'})
    const mutationsDenied=await bridge.request({method:'POST',path:'users'}).then(()=>false,()=>true)
    const directApiDenied=await fetch('/api/users').then(()=>false,()=>true)
    parent.postMessage({ type: 'offline-bridge-result', storageBlocked, domBlocked, opaqueOrigin: window.origin === 'null', nonceBound: receivedNonce.length === 32, initKeysOnly: messageKeys.join(',') === 'nonce,type', adminDenied:adminResult.status===404,mutationsDenied,directApiDenied,payload }, '*')
  } catch (error) {
    parent.postMessage({ type: 'offline-bridge-result', error: error.message }, '*')
  }
} })
</script>`
      res.writeHead(200, {
        'content-type': 'text/html; charset=utf-8',
        'content-security-policy': `sandbox allow-scripts; default-src 'none'; script-src 'nonce-${nonce}' http://127.0.0.1:${server.address().port}; connect-src 'none'; worker-src 'none'; frame-src 'none'; object-src 'none'; base-uri 'none'; form-action 'none'; frame-ancestors 'self'`,
        'cache-control': 'no-store',
      })
      res.end(`<!doctype html><html><head><title>isolated dummy fixture</title></head><body>${script}</body></html>`)
      return
    }
    if (url.pathname === '/') {
      const nonce = 'fixture-parent-script-nonce'
      res.writeHead(200, {
        'content-type': 'text/html; charset=utf-8',
        'content-security-policy': `default-src 'none'; script-src 'nonce-${nonce}' http://127.0.0.1:${server.address().port}; frame-src 'self'; worker-src 'none'; connect-src 'none'; object-src 'none'; base-uri 'none'; form-action 'none'`,
        'cache-control': 'no-store',
      })
      res.end(`<!doctype html><html><body><iframe id="frame" sandbox="allow-scripts" referrerpolicy="no-referrer"></iframe><script type="module" nonce="${nonce}">
import { createParentBridge } from '/bridge.js'
window.fixturePolicyViolations=[]
window.addEventListener('securitypolicyviolation',event=>window.fixturePolicyViolations.push({directive:event.effectiveDirective,blocked:event.blockedURI}))
localStorage.setItem('intel_ops_token','fixture-platform-jwt-parent-only')
localStorage.setItem('auth_token','fixture-upstream-jwt-parent-only')
const frame=document.querySelector('#frame')
let parentCredentialsCorrect=false
let expectedCapability='fixture-parent-only-capability'
window.fixtureState={renewCount:0,revokeCount:0,pendingStarted:false,pendingAborted:false,holdPending:false,nonceRejected:false,sourceRejected:false}
const state=window.fixtureState
const bridge=createParentBridge({iframe:frame,platformToken:'fixture-platform-jwt-parent-only',capability:expectedCapability,frameId:'framefixture1234567890abcdef',fetchImpl:async(url,options)=>{
  const headers=options.headers
  const identityCorrect=headers.Authorization==='Bearer fixture-platform-jwt-parent-only'&&headers['X-Social-Monitor-Frame']==='framefixture1234567890abcdef'&&options.credentials==='omit'
  if(url.endsWith('/session')&&options.method==='POST'){
    state.renewCount++
    state.renewIdentityCorrect=identityCorrect&&!headers['X-Social-Monitor-Capability']
    expectedCapability='fixture-renewed-parent-only-capability'
    return new Response(JSON.stringify({capability:expectedCapability}),{status:200})
  }
  parentCredentialsCorrect=identityCorrect&&headers['X-Social-Monitor-Capability']===expectedCapability
  if(options.method==='DELETE'){
    state.revokeCount++
    state.revokeIdentityCorrect=parentCredentialsCorrect
    return new Response('{}',{status:200})
  }
  if(url.endsWith('/proxy/users'))return new Response('{}',{status:404})
  if(!url.endsWith('/proxy/platforms'))return new Response('{}',{status:404})
  if(expectedCapability==='fixture-parent-only-capability')return new Response(JSON.stringify({detail:{error:'broker_capability_expired',detail:'fixture TTL expired'}}),{status:410})
  if(state.holdPending){
    state.pendingStarted=true
    return new Promise((_resolve,reject)=>options.signal.addEventListener('abort',()=>{state.pendingAborted=true;reject(new DOMException('Fixture request aborted','AbortError'))},{once:true}))
  }
  return new Response(JSON.stringify({safeFixtureData:true,credentialSentToFrame:false}),{status:200,headers:{'content-type':'application/json'}})
}})
window.fixtureBridge=bridge
window.addEventListener('message',event=>{
  if(event.source!==frame.contentWindow||event.origin!=='null')return
  if(event.data?.type==='offline-init-observed'){
    state.nonceRejected=!bridge.connected
    window.dispatchEvent(new MessageEvent('message',{source:window,origin:'null',data:{type:'social-monitor:ready',nonce:event.data.nonce}}))
    state.sourceRejected=!bridge.connected
    frame.contentWindow.postMessage({type:'offline-release-init'},'*')
    return
  }
  if(event.data?.type==='offline-close-result'){state.childCloseResult=event.data;return}
  if(event.data?.type!=='offline-bridge-result')return
  document.body.dataset.fixtureResult=JSON.stringify({...event.data,parentCredentialsCorrect,bridgeConnected:bridge.connected})
})
frame.src='/frame'
</script></body></html>`)
      return
    }
    res.writeHead(404).end()
  })
  server.on('connection', socket => {
    serverSockets.add(socket)
    socket.once('close', () => serverSockets.delete(socket))
  })
  server.on('connect', (req, socket) => {
    blockedExternalRequests += 1
    if (proxyTargets.length < 20) proxyTargets.push(`CONNECT ${req.url}`)
    socket.end('HTTP/1.1 403 Forbidden\r\nConnection: close\r\nContent-Length: 0\r\n\r\n')
  })
  await new Promise((resolve, reject) => { server.once('error', reject); server.listen(0, '127.0.0.1', resolve) })
  const rootPort = server.address().port
  const fixtureOrigin = `http://127.0.0.1:${rootPort}`
  const profile = await mkdtemp(join(tmpdir(), 'social-monitor-bridge-chrome-'))
  let browser
  let cdpBlockedRequests = 0
  t.after(async () => {
    browser?.socket.close()
    await stopChrome(browser?.child)
    for (const socket of serverSockets) socket.destroy()
    server.closeAllConnections()
    server.close()
    await rm(profile, { recursive: true, force: true })
  })

  const rootUrl = `http://127.0.0.1:${rootPort}/`
  const healthUrl = `http://127.0.0.1:${rootPort}/health`
  assert.equal(await probeDenyProxy(rootPort, 'GET'), 403)
  assert.equal(await probeDenyProxy(rootPort, 'CONNECT'), 403)
  const healthResponse = await fetch(healthUrl, { signal: AbortSignal.timeout(1500) })
  assert.equal(healthResponse.status, 200)
  assert.match(await healthResponse.text(), /fixture health/)
  browser = await launchChrome(
    healthUrl,
    profile,
    rootPort,
    fixtureOrigin,
    () => ({ localRequests, blockedExternalRequests, proxyTargets, cdpBlockedRequests }),
    () => { cdpBlockedRequests += 1 },
  )
  try {
    await browser.navigate(rootUrl)
    await browser.until('location.href', value => value === rootUrl, 'root fixture document navigation', 3000)
  } catch (error) {
    error.message = `${error.message}; navigation diagnostics=${JSON.stringify({ localRequests, blockedExternalRequests })}`
    throw error
  }
  const resultText = await browser.until(
    `document.body.dataset.fixtureResult || ''`,
    value => Boolean(value),
    'mounted opaque-frame fixture result',
  )
  const result = JSON.parse(resultText)
  assert.equal(result.storageBlocked, true)
  assert.equal(result.domBlocked, true)
  assert.equal(result.opaqueOrigin, true)
  assert.equal(result.nonceBound, true)
  assert.equal(result.initKeysOnly, true)
  assert.equal(result.parentCredentialsCorrect, true)
  assert.equal(result.bridgeConnected, true)
  assert.equal(result.adminDenied, true)
  assert.equal(result.mutationsDenied, true)
  assert.equal(result.directApiDenied, true)
  const handshakeState = await browser.evaluate('window.fixtureState')
  assert.equal(handshakeState.nonceRejected, true)
  assert.equal(handshakeState.sourceRejected, true)
  assert.equal(handshakeState.renewCount, 1)
  assert.equal(handshakeState.renewIdentityCorrect, true)
  assert.deepEqual(result.payload, { safeFixtureData: true, credentialSentToFrame: false })
  assert.equal(await browser.evaluate(`document.querySelector('#frame').getAttribute('sandbox')`), 'allow-scripts')

  await browser.evaluate(`(() => {
    const workerUrl=URL.createObjectURL(new Blob(['fetch("https://social-monitor-egress.invalid/worker.js")'],{type:'text/javascript'}))
    try { new Worker(workerUrl) } catch {}
    URL.revokeObjectURL(workerUrl)
    const unknownOriginFrame=document.createElement('iframe')
    unknownOriginFrame.src='https://social-monitor-egress.invalid/oopif'
    document.body.append(unknownOriginFrame)
  })()`)
  const violationsText = await browser.until(
    `JSON.stringify(window.fixturePolicyViolations)`,
    value => {
      const violations = JSON.parse(value || '[]')
      return violations.some(item => item.directive === 'worker-src') && violations.some(item => item.directive === 'frame-src')
    },
    'CSP denial of external worker and out-of-process iframe',
  )
  const violations = JSON.parse(violationsText)
  assert.ok(violations.some(item => item.directive === 'worker-src'))
  assert.ok(violations.some(item => item.directive === 'frame-src'))
  // Chromium may speculatively attempt a CONNECT despite the frame CSP violation.
  // Every such attempt terminates at this local 403 proxy; it never forwards.
  assert.ok(blockedExternalRequests >= 2, 'HTTP and CONNECT deny probes were exercised')

  await browser.evaluate(`window.fixtureState.holdPending=true;document.querySelector('#frame').contentWindow.postMessage({type:'offline-pending-request'},'*')`)
  await browser.until('window.fixtureState.pendingStarted', value => value === true, 'pending frame RPC')
  assert.equal(await browser.evaluate(`window.fixtureBridge.close();window.fixtureBridge.capability`), '')
  const closedState = await browser.until(
    'JSON.stringify(window.fixtureState)',
    value => { const state=JSON.parse(value);return state.pendingAborted&&state.revokeCount===1&&state.childCloseResult?.rejected },
    'parent revoke and child pending rejection',
  )
  assert.equal(JSON.parse(closedState).revokeIdentityCorrect, true)

  await browser.navigate(`http://127.0.0.1:${rootPort}/csp-only`)
  const directTitle = await browser.until(`document.title`, value => value === 'CSP_SANDBOX_PASS', 'top-level CSP sandbox probe')
  assert.equal(directTitle, 'CSP_SANDBOX_PASS')
  t.diagnostic(JSON.stringify({mountedNativeDom:true,opaqueStorageAndDomDenied:true,sourceAndNoncePinned:true,parentOnlyCredentials:true,ttlRenewals:handshakeState.renewCount,teardownRevoked:true,pendingRpcRejected:true,cspWorkerAndFrameDenied:true,topLevelSandbox:true,denyProxyHttpAndConnect:403,blockedProxyRequests:blockedExternalRequests,blockedCdpRequests:cdpBlockedRequests,liveServicesUsed:false}))
})
