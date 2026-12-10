import assert from 'node:assert/strict'
import { test } from 'node:test'
import { isInside, placePopup, popupSize } from './popupPlacement.js'

const bounds = { width: 1000, height: 700 }
const size = { w: 372, h: 300 }

test('opens to the right of the click, near its height', () => {
  const p = placePopup({ x: 300, y: 350 }, size, bounds)
  assert.equal(p.side, 'right')
  assert.equal(p.left, 316)
  assert.equal(p.top, 322)
  assert.equal(p.arrowTop, 28)
})

test('flips to the left when there is no room on the right', () => {
  const p = placePopup({ x: 900, y: 350 }, size, bounds)
  assert.equal(p.side, 'left')
  assert.equal(p.left, 900 - 16 - 372)
})

test('never leaves the map: clamped at the edges, arrow keeps pointing at the click', () => {
  const top = placePopup({ x: 300, y: 5 }, size, bounds)
  assert.equal(top.top, 10)
  assert.equal(top.arrowTop, 18)                       // the click is above the popup's top edge: arrow pinned at the minimum
  const bottom = placePopup({ x: 300, y: 690 }, size, bounds)
  assert.equal(bottom.top, 700 - 300 - 10)
  assert.equal(bottom.arrowTop, 300 - 18)
  const tiny = placePopup({ x: 50, y: 50 }, { w: 372, h: 300 }, { width: 300, height: 200 })
  assert.ok(tiny.left >= 10 && tiny.top >= 10)
})

test('popup size adapts to a small map', () => {
  assert.deepEqual(popupSize({ width: 1400, height: 900 }), { w: 372, maxH: 460 })
  assert.deepEqual(popupSize({ width: 320, height: 300 }), { w: 300, maxH: 280 })
  assert.equal(popupSize({ width: 100, height: 100 }).w, 240)
})

test('isInside', () => {
  assert.equal(isInside({ x: 10, y: 10 }, bounds), true)
  assert.equal(isInside({ x: -1, y: 10 }, bounds), false)
  assert.equal(isInside({ x: 10, y: 701 }, bounds), false)
})
