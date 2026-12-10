import assert from 'node:assert/strict'
import { test } from 'node:test'
import { copyText } from './copyText.js'

function fakeDocument({ execResult = true, execError = null } = {}) {
  const originalFocus = { focusCalls: 0, focus() { this.focusCalls += 1 } }
  const state = { appended: [], removed: [], activeElement: originalFocus }
  const documentObject = {
    body: {
      appendChild(element) {
        element.parentNode = this
        state.appended.push(element)
        state.activeElement = element
      },
      removeChild(element) {
        state.removed.push(element)
        element.parentNode = null
      },
    },
    get activeElement() { return state.activeElement },
    createElement() {
      return {
        style: {},
        setAttribute() {},
        focus() { state.activeElement = this },
        select() {},
        parentNode: null,
      }
    },
    execCommand() {
      if (execError) throw execError
      return execResult
    },
  }
  return { documentObject, originalFocus, state }
}

test('uses async clipboard and preserves the exact message content', async () => {
  let copied
  const result = await copyText('line 1\nline 2', {
    navigatorObject: { clipboard: { writeText: async value => { copied = value } } },
  })

  assert.equal(result, true)
  assert.equal(copied, 'line 1\nline 2')
})

test('falls back after async clipboard rejection and cleans up/restores focus', async () => {
  const { documentObject, originalFocus, state } = fakeDocument()
  const result = await copyText('fallback text', {
    navigatorObject: { clipboard: { writeText: async () => { throw new Error('denied') } } },
    documentObject,
  })

  assert.equal(result, true)
  assert.equal(state.appended.length, 1)
  assert.equal(state.appended[0].value, 'fallback text')
  assert.deepEqual(state.removed, state.appended)
  assert.equal(originalFocus.focusCalls, 1)
})

test('uses fallback when clipboard is absent', async () => {
  const { documentObject, state } = fakeDocument()
  assert.equal(await copyText('legacy copy', { documentObject }), true)
  assert.equal(state.appended[0].value, 'legacy copy')
})

test('returns false without throwing when every copy path fails', async () => {
  const { documentObject, state } = fakeDocument({ execResult: false })
  assert.equal(await copyText('not copied', { documentObject }), false)
  assert.equal(state.removed.length, 1)
  assert.equal(await copyText('no browser APIs'), false)
})
