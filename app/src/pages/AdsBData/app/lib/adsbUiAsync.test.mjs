import test from 'node:test';
import assert from 'node:assert/strict';
import vm from 'node:vm';
import { compileToCjs } from '../../../../test-support/compileToCjs.mjs';

const compiled = {};
// Real (pure) polling helper that Navbar imports; run inside each fixture's own sandbox.
compiled.polling = await compileToCjs(new URL('../../../../lib/visiblePollingLoop.js', import.meta.url));
for (const [name, path] of Object.entries({
  navbar: '../components/Navbar.jsx', preferences: '../pages/UserPreferencesWindow.jsx',
})) {
  compiled[name] = await compileToCjs(new URL(path, import.meta.url));
}

function deferred() {
  let resolve;
  const promise = new Promise(yes => { resolve = yes; });
  return { promise, resolve };
}

function nodes(tree) {
  if (Array.isArray(tree)) return tree.flatMap(nodes);
  if (!tree || typeof tree !== 'object') return [];
  return [tree, ...nodes(tree.props?.children)];
}

function textOf(tree) {
  if (Array.isArray(tree)) return tree.map(textOf).join(' ');
  if (tree && typeof tree === 'object') return textOf(tree.props?.children);
  return typeof tree === 'string' || typeof tree === 'number' ? String(tree) : '';
}

function fixture(name, initialProps = {}, stored = {}) {
  const slots = [];
  const effects = [];
  const requests = [];
  const timers = new Map();
  const intervals = new Map();
  const storage = new Map(Object.entries(stored));
  let cursor = 0;
  let dirty = false;
  let timerId = 0;
  let props = initialProps;
  const hooks = {
    useState(initial) {
      const index = cursor++;
      if (!(index in slots)) slots[index] = typeof initial === 'function' ? initial() : initial;
      return [slots[index], next => {
        const value = typeof next === 'function' ? next(slots[index]) : next;
        if (!Object.is(value, slots[index])) { slots[index] = value; dirty = true; }
      }];
    },
    useRef(initial) { return slots[cursor++] ||= { current: initial }; },
    useMemo(callback, deps) {
      const index = cursor++;
      const previous = slots[index];
      if (!previous || !deps.every((dep, i) => Object.is(dep, previous.deps[i]))) {
        slots[index] = { value: callback(), deps };
      }
      return slots[index].value;
    },
    useEffect(callback, deps) {
      const index = cursor++;
      const previous = slots[index];
      if (!previous || !deps.every((dep, i) => Object.is(dep, previous.deps[i]))) {
        effects.push(() => {
          previous?.cleanup?.();
          slots[index] = { deps, cleanup: callback() };
        });
      }
    },
  };
  const element = (type, props) => ({ type, props });
  const request = details => {
    const pending = deferred();
    requests.push({ ...details, ...pending });
    return pending.promise;
  };
  const module = { exports: {} };
  const sandbox = {
    module, exports: module.exports,
    require(path) {
      if (path === 'react') return hooks;
      if (path === 'react/jsx-runtime') return { jsx: element, jsxs: element };
      if (path === '../routes') return { adsbPath: path => `/adsb-data${path}` };
      if (path === 'react-router-dom') return { Link: 'a', useLocation: () => ({ pathname: '/adsb-data/' }), useNavigate: () => () => {} };
      if (path === './ui/PlaneIcon') return () => null;
      if (path === '../context/ThemeContext') return { useTheme: () => ({ isDark: true, toggleTheme() {} }) };
      if (path === '../context/FlightContext') return { useFlight: () => ({ selectFlight() {} }) };
      if (path === '../lib/api') return { api: { anomalies: { getAll: (_, hours) => request({ hours }) } } };
      if (path === '../apiBase') return { ADSB_API_BASE: '/api/adsb/api', adsbAuthHeaders: () => ({}) };
      if (path === '../lib/flightUtils') return { MIN_DB_DATE: '2026-06-27' };
      if (path === '../lib/displayFormat') return { formatNumber: v => String(v ?? ''), formatType: v => String(v ?? ''), isPlaceholder: v => v == null || v === '' };
      if (path === '../../../../lib/dateFormat') return { formatDate: v => String(v ?? ''), formatDateTime: v => String(v ?? ''), formatTime: v => String(v ?? '') };
      if (path === '../../../../lib/visiblePollingLoop') {
        const pollingModule = { exports: {} };
        vm.runInNewContext(compiled.polling, { module: pollingModule, exports: pollingModule.exports, document: sandbox.document, setTimeout: sandbox.setTimeout, clearTimeout: sandbox.clearTimeout });
        return pollingModule.exports;
      }
      throw new Error(`Unexpected fixture import: ${path}`);
    },
    fetch: (url, options) => url.endsWith('/watchlist/search')
      ? request({ query: JSON.parse(options.body).query })
      : Promise.resolve({ ok: true, json: async () => ({ watchlist: [], overrides: [], flights: [] }) }),
    localStorage: { getItem: key => storage.get(key) ?? null, setItem: (key, value) => storage.set(key, value) },
    document: { visibilityState: 'visible', addEventListener() {}, removeEventListener() {} },
    setTimeout: (callback, delay) => { const id = ++timerId; timers.set(id, { callback, delay }); return id; },
    clearTimeout: id => timers.delete(id),
    setInterval: callback => { const id = ++timerId; intervals.set(id, callback); return id; },
    clearInterval: id => intervals.delete(id),
    console,
  };
  vm.runInNewContext(compiled[name], sandbox);
  let tree;
  const render = changes => {
    props = { ...props, ...changes };
    for (let iteration = 0; iteration < 20; iteration += 1) {
      dirty = false;
      cursor = 0;
      tree = module.exports.default(props);
      while (effects.length) effects.shift()();
      if (!dirty) return tree;
    }
    throw new Error('Fixture did not settle');
  };
  const settle = async () => { for (let i = 0; i < 5; i += 1) await Promise.resolve(); return render(); };
  const runDebounce = () => {
    const work = [];
    for (const [id, timer] of [...timers]) if (timer.delay === 250) { timers.delete(id); work.push(timer.callback()); }
    return Promise.all(work);
  };
  const poll = () => { for (const callback of intervals.values()) callback(); };
  return { render, settle, runDebounce, poll, requests, storage };
}

const account = id => ({ id, allowed_menus: ['alerts'] });
const alert = callsign => ({ hex: callsign, callsign, anomaly_type: 'boundary_violation', severity_level: 'high', detected_at: new Date(Date.now() + 60000).toISOString() });
const bell = tree => nodes(tree).find(node => node.props?.title === 'Notifications');

test('AM10 switching accounts loads the saved toast preference without overwriting it', () => {
  const f = fixture('navbar', { currentUser: account('A') }, { alert_toasts_disabled_A: 'false', alert_toasts_disabled_B: 'true' });
  let tree = f.render();
  bell(tree).props.onClick();
  tree = f.render({ currentUser: account('B') });
  assert.equal(f.storage.get('alert_toasts_disabled_B'), 'true');
  const checkbox = nodes(tree).find(node => node.type === 'input' && node.props.type === 'checkbox');
  assert.equal(checkbox.props.checked, true);
  checkbox.props.onChange({ target: { checked: false } });
  assert.equal(f.storage.get('alert_toasts_disabled_B'), 'false');
  assert.equal(f.storage.get('alert_toasts_disabled_A'), 'false');
});

test('AM10 stale account alert completion cannot publish alerts or toasts into the next account', async () => {
  const f = fixture('navbar', { currentUser: account('A') });
  let tree = f.render();
  const oldRequest = f.requests.at(-1);
  tree = f.render({ currentUser: account('B') });
  f.requests.at(-1).resolve([alert('CURRENT-B')]);
  await f.settle();
  oldRequest.resolve([alert('STALE-A')]);
  tree = await f.settle();
  bell(tree).props.onClick();
  tree = f.render();
  assert.match(textOf(tree), /CURRENT-B/);
  assert.doesNotMatch(textOf(tree), /STALE-A/);
});

test('AM10 a stale empty response does not start the fallback request after an account switch', async () => {
  const f = fixture('navbar', { currentUser: account('A') });
  f.render();
  const oldRequest = f.requests.at(-1);
  f.render({ currentUser: account('B') });
  const count = f.requests.length;
  oldRequest.resolve([]);
  await f.settle();
  assert.equal(f.requests.length, count);
});

test('AM10 older overlapping poll cannot overwrite a newer response', async () => {
  const f = fixture('navbar', { currentUser: account('A') });
  f.render();
  const older = f.requests.at(-1);
  f.poll();
  f.requests.at(-1).resolve([alert('LATEST')]);
  await f.settle();
  older.resolve([alert('OUTDATED')]);
  let tree = await f.settle();
  bell(tree).props.onClick();
  tree = f.render();
  assert.match(textOf(tree), /LATEST/);
  assert.doesNotMatch(textOf(tree), /OUTDATED/);
});

for (const registry of [false, true]) {
  const label = registry ? 'registry' : 'watchlist';
  const input = tree => nodes(tree).find(node => node.type === 'input' && node.props.placeholder === (registry ? 'Enter HEX or Callsign to query DB...' : 'Enter HEX or Callsign...'));
  const prepare = async () => {
    const f = fixture('preferences');
    let tree = f.render();
    if (registry) {
      nodes(tree).find(node => node.type === 'button' && textOf(node).includes('Registry')).props.onClick();
      tree = f.render();
    }
    await f.settle();
    return f;
  };

  test(`AM26 ${label} typing invalidates the old response before the new debounce runs`, async () => {
    const f = await prepare();
    input(f.render()).props.onChange({ target: { value: 'old' } });
    const oldWork = f.runDebounce();
    const oldRequest = f.requests.at(-1);
    input(f.render()).props.onChange({ target: { value: 'new' } });
    oldRequest.resolve({ ok: true, json: async () => ({ results: [{ callsign: 'STALE-RESULT', source: 'Live', icao_hex: 'ABC123' }] }) });
    await oldWork;
    let tree = await f.settle();
    assert.doesNotMatch(textOf(tree), /STALE-RESULT/);
    const newWork = f.runDebounce();
    assert.equal(f.requests.at(-1).query, 'new');
    f.requests.at(-1).resolve({ ok: true, json: async () => ({ results: [{ callsign: 'LATEST-RESULT', source: 'Live', icao_hex: 'DEF123' }] }) });
    await newWork;
    tree = await f.settle();
    assert.match(textOf(tree), /LATEST-RESULT/);
  });

  test(`AM26 ${label} Enter consumes the scheduled debounce instead of submitting twice`, async () => {
    const f = await prepare();
    input(f.render()).props.onChange({ target: { value: 'typed' } });
    input(f.render()).props.onKeyDown({ key: 'Enter', preventDefault() {} });
    f.runDebounce();
    assert.equal(f.requests.length, 1);
    assert.equal(f.requests[0].query, 'typed');
  });
}
