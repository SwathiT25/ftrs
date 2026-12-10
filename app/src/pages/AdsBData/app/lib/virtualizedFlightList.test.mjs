import test from 'node:test';
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import vm from 'node:vm';
import { compileToCjs } from '../../../../test-support/compileToCjs.mjs';

// Execute the real JSX component with native hook/element fixtures. This verifies
// caller behavior without claiming a browser mount or adding a test dependency.
const code = await compileToCjs(new URL('../components/Sidebar/VirtualizedFlightList.jsx', import.meta.url));

function fixture(items) {
  const slots = [];
  let cursor = 0;
  const effects = [];
  const selections = [];
  const observers = [];
  const viewport = { clientHeight: 600, scrollTop: 0, focus() {} };
  const element = (type, props) => ({ type, props });
  const hooks = {
    useId: () => 'fixture-list',
    useRef(initial) {
      const index = cursor++;
      return slots[index] ||= { current: initial };
    },
    useState(initial) {
      const index = cursor++;
      if (!(index in slots)) slots[index] = typeof initial === 'function' ? initial() : initial;
      return [slots[index], value => { slots[index] = typeof value === 'function' ? value(slots[index]) : value; }];
    },
    useMemo: callback => callback(),
    useEffect(callback, deps) {
      const index = cursor++;
      if (!slots[index] || deps.some((value, i) => !Object.is(value, slots[index][i]))) effects.push(callback);
      slots[index] = deps;
    },
  };
  const module = { exports: {} };
  vm.runInNewContext(code, {
    module, exports: module.exports,
    require(name) {
      if (name === 'react') return hooks;
      if (name === 'react/jsx-runtime') return { jsx: element, jsxs: element };
      if (name === './FlightCard') return function FlightCard() {};
      throw new Error(`Unexpected import: ${name}`);
    },
    window: { addEventListener() {}, removeEventListener() {} },
    ResizeObserver: class {
      constructor(callback) { this.callback = callback; observers.push(this); }
      observe() {} unobserve() {} disconnect() {}
    },
  });
  let props = {
    items, selectedId: null, label: 'Fixture flights',
    selectFlight: (id, flight) => selections.push({ id, flight }),
    isWatchlisted: hex => hex === items[0]?.hex,
    toggleWatchlist() {},
  };
  const rows = tree => tree.props.children.props.children;
  const render = changes => {
    props = { ...props, ...changes };
    cursor = 0;
    const tree = module.exports.default(props);
    tree.props.ref.current = viewport;
    for (const row of rows(tree)) row.props.ref({ dataset: { virtualKey: row.props['data-virtual-key'] } });
    while (effects.length) effects.shift()();
    return tree;
  };
  const key = (tree, value, nested = false) => {
    let prevented = false;
    tree.props.onKeyDown({ key: value, currentTarget: viewport, target: nested ? {} : viewport,
      preventDefault() { prevented = true; } });
    return prevented;
  };
  return { render, rows, viewport, selections, key, observers };
}

const flights = Array.from({ length: 10000 }, (_, index) => ({
  id: `flight-${index}`, hex: index.toString(16).padStart(6, '0'), callsign: `TEST${index}`,
  raw: index % 2 ? { border_zone: 'INNER' } : {},
}));

test('actual list mounts a viewport plus overscan and preserves full counts through scrolling', () => {
  const f = fixture(flights);
  let tree = f.render();
  assert.ok(f.rows(tree).length < 20);
  assert.equal(tree.props['data-total-count'], 10000);
  assert.equal(tree.props['aria-label'], 'Fixture flights (10000)');
  assert.equal(f.rows(tree)[0].props.children.props.starred, true);
  f.viewport.scrollTop = 500000;
  tree.props.onScroll({ currentTarget: f.viewport });
  tree = f.render();
  assert.ok(f.rows(tree).length < 20);
  assert.ok(f.rows(tree)[0].props['data-virtual-index'] > 1000);
  for (const row of f.rows(tree)) {
    assert.equal(row.props.children.props['aria-setsize'], 10000);
    assert.equal(row.props.children.props['aria-posinset'], row.props['data-virtual-index'] + 1);
  }
});

test('keyboard End/Up/Home selects the actual aircraft and brings its option into the window', () => {
  const f = fixture(flights);
  let tree = f.render();
  assert.equal(f.key(tree, 'End'), true);
  tree = f.render();
  assert.equal(f.selections.at(-1).flight, flights[9999]);
  assert.ok(f.rows(tree).some(row => row.props['data-virtual-index'] === 9999));
  assert.equal(tree.props['aria-activedescendant'], 'fixture-list-option-9999');
  f.key(tree, 'ArrowUp');
  tree = f.render();
  assert.equal(f.selections.at(-1).id, 'flight-9998');
  f.key(tree, 'Home');
  tree = f.render();
  assert.equal(f.selections.at(-1).flight, flights[0]);
  assert.equal(f.viewport.scrollTop, 0);
});

test('nested watchlist button Enter/Space retains its own behavior without aircraft selection', () => {
  const f = fixture(flights);
  const tree = f.render();
  assert.equal(f.key(tree, 'Enter', true), false);
  assert.equal(f.key(tree, ' ', true), false);
  assert.equal(f.selections.length, 0);
});

test('filter shrink and empty fixtures retain a valid bounded window and keyboard selection', () => {
  const f = fixture(flights);
  let tree = f.render();
  f.key(tree, 'End');
  tree = f.render({ items: flights.slice(0, 3) });
  assert.deepEqual(Array.from(f.rows(tree), row => row.props['data-virtual-index']), [0, 1, 2]);
  f.key(tree, 'Enter');
  assert.equal(f.selections.at(-1).flight, flights[2]);
  tree = f.render({ items: [] });
  assert.equal(f.rows(tree).length, 0);
  const before = f.selections.length;
  f.key(tree, 'ArrowDown');
  assert.equal(f.selections.length, before);
});

test('measured card heights control actual row offsets without truncating border content', () => {
  const f = fixture(flights.slice(0, 10));
  f.render();
  f.observers[1].callback([{ target: { dataset: { virtualKey: 'flight-0' } }, borderBoxSize: [{ blockSize: 250 }] }]);
  const tree = f.render();
  assert.equal(f.rows(tree)[1].props.style.top, 260);
  assert.equal(f.rows(tree)[1].props.children.props.flight, flights[1]);
});
