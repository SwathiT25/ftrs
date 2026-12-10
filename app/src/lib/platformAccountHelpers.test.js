import assert from 'node:assert/strict'
import { test } from 'node:test'
import { dateDaysAgoIST, todayIST } from './platformDateHelpers.js'
import { validatePassword } from './passwordValidator.js'
import { startVisiblePolling } from './visiblePollingLoop.js'

test('IST calendar helpers remain correct around UTC midnight', () => {
  const now = new Date('2026-10-03T19:00:00.000Z') // 00:30 on 4 Oct in IST
  assert.equal(todayIST(now), '2026-10-04')
  assert.equal(dateDaysAgoIST(7, now), '2026-09-27')
})

test('platform password policy matches the backend length/nonblank contract', () => {
  assert.equal(validatePassword('12345678').valid, true)
  assert.equal(validatePassword('x'.repeat(128)).valid, true)
  assert.equal(validatePassword('x'.repeat(129)).valid, false)
  assert.equal(validatePassword('😀'.repeat(128)).valid, true)
  assert.equal(validatePassword('😀'.repeat(129)).valid, false)
  assert.equal(validatePassword('😀'.repeat(4)).valid, false)
  assert.equal(validatePassword('        ').valid, false)
})

function installDocumentStub() {
  const originalDocument = globalThis.document
  const listeners = new Set()
  const documentStub = {
    visibilityState: 'visible',
    addEventListener: (_name, listener) => listeners.add(listener),
    removeEventListener: (_name, listener) => listeners.delete(listener),
  }
  globalThis.document = documentStub
  return {
    documentStub,
    dispatchVisibility: () => { for (const listener of listeners) listener() },
    restore: () => { globalThis.document = originalDocument },
  }
}

const wait = duration => new Promise(resolve => setTimeout(resolve, duration))

test('a rejected poll reports the error and retries on the next cycle', async () => {
  const { restore } = installDocumentStub()
  let calls = 0
  const errors = []
  try {
    const stop = startVisiblePolling(async () => {
      calls += 1
      if (calls === 1) throw new Error('temporary failure')
    }, { intervalMs: 8, onError: error => errors.push(error.message) })
    await wait(35)
    stop()
    assert.ok(calls >= 2)
    assert.deepEqual(errors, ['temporary failure'])
  } finally {
    restore()
  }
})

test('polling pauses while hidden, never overlaps, and stop prevents rescheduling', async () => {
  const { documentStub, dispatchVisibility, restore } = installDocumentStub()
  let calls = 0
  let active = 0
  let maxActive = 0
  let release
  try {
    const stop = startVisiblePolling(async () => {
      calls += 1
      active += 1
      maxActive = Math.max(maxActive, active)
      if (calls === 1) await new Promise(resolve => { release = resolve })
      active -= 1
    }, { intervalMs: 5 })
    await wait(5)
    dispatchVisibility() // an eager visibility event while the first callback remains pending
    await wait(12)
    assert.equal(calls, 1)
    assert.equal(maxActive, 1)
    documentStub.visibilityState = 'hidden'
    release()
    await wait(18)
    assert.equal(calls, 1)
    documentStub.visibilityState = 'visible'
    dispatchVisibility()
    await wait(2)
    assert.equal(calls, 2)
    stop()
    await wait(18)
    assert.equal(calls, 2)
  } finally {
    restore()
  }
})
