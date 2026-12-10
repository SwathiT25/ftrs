import test from 'node:test';
import assert from 'node:assert/strict';
import { createGeofenceId } from './geofenceIds.js';

test('uses randomUUID when available', () => {
  assert.equal(createGeofenceId({ randomUUID: () => 'fixture-id' }), 'fixture-id');
});

test('falls back to getRandomValues when randomUUID is unavailable', () => {
  const id = createGeofenceId({ getRandomValues(bytes) {
    bytes.fill(0xab);
    return bytes;
  } });
  assert.match(id, /^[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$/);
  assert.equal(id[14], '4');
  assert.match(id[19], /[89ab]/);
});

test('falls back to bounded Math.random bytes when crypto APIs are absent', () => {
  let calls = 0;
  const id = createGeofenceId(null, () => {
    calls += 1;
    return 0.5;
  });
  assert.match(id, /^[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$/);
  assert.equal(calls, 16);
  assert.equal(id[14], '4');
  assert.match(id[19], /[89ab]/);
});
