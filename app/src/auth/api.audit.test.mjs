import assert from 'node:assert/strict'
import test from 'node:test'
import { authDownload, authFetch, setUnauthorizedHandler, TOKEN_KEY } from './api.js'

function deferred() {
  let resolve
  const promise = new Promise(done => { resolve = done })
  return { promise, resolve }
}

function fixture() {
  const originals = { fetch: globalThis.fetch, localStorage: globalThis.localStorage, document: globalThis.document,
    createObjectURL: URL.createObjectURL, revokeObjectURL: URL.revokeObjectURL }
  let token = 'fixture-account-A'
  let logouts = 0
  const downloads = []
  let objectUrls = 0
  let bodyReads = 0
  globalThis.localStorage = { getItem: key => key === TOKEN_KEY ? token : null }
  setUnauthorizedHandler(() => { logouts += 1 })
  URL.createObjectURL = () => { objectUrls += 1; return 'blob:fixture-export' }
  URL.revokeObjectURL = () => {}
  globalThis.document = {
    body: { appendChild() {} },
    createElement: () => ({ click() { downloads.push(this.download) }, remove() {} }),
  }
  return {
    setToken(value) { token = value },
    get logouts() { return logouts },
    get objectUrls() { return objectUrls },
    get bodyReads() { return bodyReads },
    downloads,
    response(status = 200, message = '', blobPromise = Promise.resolve(new Blob(['fixture CSV']))) {
      return {
        status, ok: status >= 200 && status < 300,
        text: async () => JSON.stringify({ detail: message }),
        blob() { bodyReads += 1; return blobPromise },
      }
    },
    restore() {
      globalThis.fetch = originals.fetch
      globalThis.localStorage = originals.localStorage
      globalThis.document = originals.document
      URL.createObjectURL = originals.createObjectURL
      URL.revokeObjectURL = originals.revokeObjectURL
      setUnauthorizedHandler(null)
    },
  }
}

for (const status of [503, 403]) {
  test(`HTTP ${status} preserves the current session`, async () => {
    const f = fixture()
    try {
      globalThis.fetch = async () => f.response(status, `fixture HTTP ${status}`)
      await assert.rejects(authFetch('/api/fixture'), new RegExp(`fixture HTTP ${status}`))
      assert.equal(f.logouts, 0)
    } finally { f.restore() }
  })
}

test('a network failure preserves the current session', async () => {
  const f = fixture()
  try {
    globalThis.fetch = async () => { throw new Error('fixture network failure') }
    await assert.rejects(authFetch('/api/fixture'), /fixture network failure/)
    assert.equal(f.logouts, 0)
  } finally { f.restore() }
})

test('HTTP 401 for the current token logs out once', async () => {
  const f = fixture()
  try {
    globalThis.fetch = async () => f.response(401, 'fixture unauthorized')
    await assert.rejects(authFetch('/api/fixture'), /fixture unauthorized/)
    assert.equal(f.logouts, 1)
  } finally { f.restore() }
})

test('a delayed old-token HTTP 401 preserves the new account', async () => {
  const f = fixture()
  const response = deferred()
  try {
    globalThis.fetch = () => response.promise
    const request = authFetch('/api/fixture')
    f.setToken('fixture-account-B')
    response.resolve(f.response(401, 'fixture old-token unauthorized'))
    await assert.rejects(request, /fixture old-token unauthorized/)
    assert.equal(f.logouts, 0)
  } finally { f.restore() }
})

test('a switch during export fetch prevents body read and download', async () => {
  const f = fixture()
  const response = deferred()
  try {
    globalThis.fetch = () => response.promise
    const request = authDownload('/api/fixture.csv', 'fixture.csv')
    f.setToken('fixture-account-B')
    response.resolve(f.response())
    await request
    assert.equal(f.bodyReads, 0)
    assert.equal(f.objectUrls, 0)
    assert.deepEqual(f.downloads, [])
    assert.equal(f.logouts, 0)
  } finally { f.restore() }
})

test('a switch during export blob read prevents URL creation and download', async () => {
  const f = fixture()
  const body = deferred()
  try {
    globalThis.fetch = async () => f.response(200, '', body.promise)
    const request = authDownload('/api/fixture.csv', 'fixture.csv')
    await Promise.resolve()
    assert.equal(f.bodyReads, 1)
    f.setToken('fixture-account-B')
    body.resolve(new Blob(['old account CSV']))
    await request
    assert.equal(f.objectUrls, 0)
    assert.deepEqual(f.downloads, [])
    assert.equal(f.logouts, 0)
  } finally { f.restore() }
})

test('an export completes for the unchanged account', async () => {
  const f = fixture()
  try {
    globalThis.fetch = async () => f.response()
    await authDownload('/api/fixture.csv', 'fixture.csv')
    assert.equal(f.bodyReads, 1)
    assert.equal(f.objectUrls, 1)
    assert.deepEqual(f.downloads, ['fixture.csv'])
    assert.equal(f.logouts, 0)
  } finally { f.restore() }
})
