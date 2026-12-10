import test from 'node:test';
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import vm from 'node:vm';
import { compileToCjs } from '../../../../test-support/compileToCjs.mjs';

const code = await compileToCjs(new URL('./api.js', import.meta.url));
const requests = [];
const responses = [];
const module = { exports: {} };
vm.runInNewContext(code, {
  module,
  exports: module.exports,
  require(name) {
    if (name === '../apiBase') return {
      ADSB_API_BASE: '/api/adsb/api',
      adsbAuthHeaders: () => ({ Authorization: 'Bearer fixture-token' }),
    };
    throw new Error(`Unexpected import: ${name}`);
  },
  fetch: async (url, options) => {
    requests.push({ url, options });
    return { ok: true, json: async () => responses.shift() };
  },
});

test('atomic geofence API uses admin per-zone POST and encoded DELETE contracts', async () => {
  const geofence = { id: 'zone-one', name: 'West', lat: 12.5, lon: 77.6, radius_km: 8 };
  const saved = { status: 'success', monitored_geofences: [geofence], cache_refreshed: false, cache_refresh_action: 'scheduled' };
  responses.push(saved);
  assert.deepEqual(await module.exports.api.rules.addGeofence(geofence), saved);
  assert.equal(requests[0].url, '/api/adsb/api/geofences');
  assert.equal(requests[0].options.method, 'POST');
  assert.equal(requests[0].options.headers.Authorization, 'Bearer fixture-token');
  assert.deepEqual(JSON.parse(requests[0].options.body), geofence);

  const deleted = { status: 'success', monitored_geofences: [], cache_refreshed: true, cache_refresh_action: 'complete' };
  responses.push(deleted);
  assert.deepEqual(await module.exports.api.rules.deleteGeofence('zone-one'), deleted);
  assert.equal(requests[1].url, '/api/adsb/api/geofences/zone-one');
  assert.equal(requests[1].options.method, 'DELETE');
  assert.equal(requests[1].options.headers.Authorization, 'Bearer fixture-token');
});

test('both UI mutation callers consume server state and never use GEO-001 list replacement', async () => {
  const map = await readFile(new URL('../components/Map/WorldMap.jsx', import.meta.url), 'utf8');
  const rules = await readFile(new URL('../pages/RuleBuilder.jsx', import.meta.url), 'utf8');
  assert.match(map, /api\.rules\.addGeofence\(\{[\s\S]*?id:\s*createGeofenceId\(\)[\s\S]*?radius_km:\s*geofenceModal\.radius_km/);
  assert.match(map, /result\?\.status !== 'success'[\s\S]*?!Array\.isArray\(result\.monitored_geofences\)/);
  assert.match(rules, /api\.rules\.deleteGeofence\(gf\.id\)/);
  assert.match(rules, /result\?\.status !== 'success'[\s\S]*?!Array\.isArray\(result\.monitored_geofences\)/);
  assert.match(rules, /Geofence deleted, but alert cache refresh failed[\s\S]*?do not retry/);
  assert.doesNotMatch(rules, /api\.rules\.update\(['"]GEO-001['"]/);
  const genericSave = rules.match(/const handleSaveRule = async \(rule\) => \{([\s\S]*?)\n  \};/);
  assert.ok(genericSave, 'general rule save handler exists');
  assert.match(genericSave[1], /monitored_airports:\s*rule\.monitored_airports/);
  assert.doesNotMatch(genericSave[1], /monitored_geofences/);
  const api = await readFile(new URL('./api.js', import.meta.url), 'utf8');
  assert.match(api, /`\$\{API_BASE\}\/geofences\/\$\{encodeURIComponent\(geofenceId\)\}`/);
});
