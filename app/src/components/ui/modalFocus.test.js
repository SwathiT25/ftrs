import assert from 'node:assert/strict'
import { test } from 'node:test'
import { getModalTabTarget, getVisibleModalControls } from './modalFocus.js'

// DOM doubles keep native Node tests independent of browser/dependency setup.
// The harness owner covers these same controls in an actual rendered dialog.
function control({ tag = 'input', type = 'text', disabled = false, ancestorHidden = false, rects = 1, visibility = 'visible', display = 'block', tabIndex = 0 } = {}) {
  return {
    tabIndex,
    matches: () => disabled || (tag === 'input' && type === 'hidden'),
    closest: () => ancestorHidden ? {} : null,
    getClientRects: () => Array.from({ length: rects }, () => ({})),
    ownerDocument: { defaultView: { getComputedStyle: () => ({ visibility, display }) } },
  }
}

test('modal excludes hidden inputs, disabled buttons, hidden ancestry and invisible controls', () => {
  const visibleInput = control()
  const visibleButton = control({ tag: 'button' })
  const candidates = [
    control({ type: 'hidden' }), control({ tag: 'button', disabled: true }),
    control({ ancestorHidden: true }), control({ rects: 0 }),
    control({ visibility: 'hidden' }), control({ visibility: 'collapse' }),
    control({ display: 'none' }), control({ tabIndex: -1 }),
    visibleInput, visibleButton,
  ]
  assert.deepEqual(getVisibleModalControls({ querySelectorAll: () => candidates }), [visibleInput, visibleButton])
})

test('Tab wraps eligible controls and recovers outside or nonfocusable focus in both directions', () => {
  const first = control()
  const middle = control()
  const last = control({ tag: 'button' })
  const hidden = control({ type: 'hidden' })
  const disabled = control({ tag: 'button', disabled: true })
  const dialog = { querySelectorAll: () => [hidden, first, middle, disabled, last] }
  assert.equal(getModalTabTarget(dialog, last), first)
  assert.equal(getModalTabTarget(dialog, first, true), last)
  assert.equal(getModalTabTarget(dialog, middle), null)
  assert.equal(getModalTabTarget(dialog, middle, true), null)
  for (const landing of [{}, dialog, hidden, disabled]) {
    assert.equal(getModalTabTarget(dialog, landing), first)
    assert.equal(getModalTabTarget(dialog, landing, true), last)
  }
})

test('Tab stays on the dialog when every control is unavailable', () => {
  const dialog = { querySelectorAll: () => [control({ type: 'hidden' }), control({ disabled: true })] }
  assert.equal(getModalTabTarget(dialog, {}), dialog)
  assert.equal(getModalTabTarget(dialog, {}, true), dialog)
  assert.deepEqual(getVisibleModalControls(null), [])
})
