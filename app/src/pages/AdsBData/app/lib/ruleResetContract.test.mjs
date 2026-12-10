import test from 'node:test';
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';

const read = (path) => readFile(new URL(path, import.meta.url), 'utf8');

test('M14 reset-all uses authenticated API wrapper, real POST route, and verified refresh', async () => {
  const [api, page, backend] = await Promise.all([
    read('./api.js'),
    read('../pages/RuleBuilder.jsx'),
    read('../../../../../backend/adsb_backend/main_v3.py'),
  ]);
  assert.match(api, /resetAll\(\)\s*\{\s*return fetchJSON\(`\$\{API_BASE\}\/rules\/reset`,\s*\{\s*method:\s*'POST'/);
  assert.match(api, /headers:\s*\{\s*\.\.\.adsbAuthHeaders\(\),\s*\.\.\.options\.headers/);
  assert.match(api, /if\s*\(!res\.ok\)\s*\{/);
  assert.match(backend, /@app\.post\("\/api\/rules\/reset"\)/);
  assert.match(page, /await api\.rules\.resetAll\(\)/);
  assert.match(page, /result\?\.status\s*!==\s*'success'/);
  assert.match(page, /await fetchAllRules\(\{\s*strict:\s*true\s*\}\)/);
  assert.doesNotMatch(page, /fetch\(['"]\/api\/rules\/reset/);
  assert.match(page, /Reset failed: \$\{err\.message\}/);
});
