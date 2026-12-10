import test from 'node:test';
import assert from 'node:assert/strict';
import { visibleCenterOffset } from './visibleCenter.js';

test('half the overlay when it fits', () => assert.equal(visibleCenterOffset(1200, 420), 210));
test('clamped to 60% of the map width', () => assert.equal(visibleCenterOffset(500, 420), 150));
test('zero for missing or invalid input', () => {
  assert.equal(visibleCenterOffset(1200, 0), 0);
  assert.equal(visibleCenterOffset(0, 420), 0);
  assert.equal(visibleCenterOffset(1200, NaN), 0);
});
