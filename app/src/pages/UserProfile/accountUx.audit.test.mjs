import assert from 'node:assert/strict'
import test from 'node:test'
import { readFile } from 'node:fs/promises'
import vm from 'node:vm'
import { compileToCjs } from '../../test-support/compileToCjs.mjs'
import * as passwordPolicy from '../../lib/passwordValidator.js'
import * as dates from '../../lib/platformDateHelpers.js'

const components = new Map()
for (const path of ['./UserProfile.jsx', '../AdminUserTracking/UserDetailView.jsx']) {
  components.set(path, await compileToCjs(new URL(path, import.meta.url)))
}

function deferred() {
  let resolve
  let reject
  const promise = new Promise((yes, no) => { resolve = yes; reject = no })
  return { promise, resolve, reject }
}

const accountA = { id: 701, role: 'admin', username: 'fixture-A', full_name: 'Account A', email: 'a@example.test' }
const accountB = { id: 702, role: 'admin', username: 'fixture-B', full_name: 'Account B', email: 'b@example.test' }

// Small hook runner for the production components; child presentation components
// remain elements whose props can be checked. All requests and timers are fixtures.
function mount(path, { user = accountA, props = {}, authFetch = async () => ({ modules: [] }) } = {}) {
  const slots = []
  const effects = []
  const timers = new Map()
  let cursor = 0
  let dirty = false
  let currentUser = user
  let currentProps = props
  let nextTimer = 0
  const sameDeps = (left, right) => left && right && left.length === right.length && right.every((value, i) => Object.is(value, left[i]))
  const hooks = {
    useState(initial) {
      const index = cursor++
      if (!(index in slots)) slots[index] = { value: typeof initial === 'function' ? initial() : initial }
      return [slots[index].value, next => {
        const previous = slots[index].value
        const value = typeof next === 'function' ? next(previous) : next
        if (!Object.is(previous, value)) { slots[index].value = value; dirty = true }
      }]
    },
    useRef(initial) {
      const index = cursor++
      if (!(index in slots)) slots[index] = { current: initial }
      return slots[index]
    },
    useMemo(callback, deps) {
      const index = cursor++
      if (!sameDeps(slots[index]?.deps, deps)) slots[index] = { value: callback(), deps }
      return slots[index].value
    },
    useCallback(callback, deps) { return hooks.useMemo(() => callback, deps) },
    useEffect(callback, deps) {
      const index = cursor++
      const previous = slots[index]
      if (!sameDeps(previous?.deps, deps)) {
        const record = { deps }
        slots[index] = record
        effects.push(() => { previous?.cleanup?.(); record.cleanup = callback() })
      }
    },
  }
  const jsx = (type, props, key) => ({ type, props, key })
  const HistoryFeed = () => null
  const ModuleTimeTable = () => null
  const module = { exports: {} }
  vm.runInNewContext(components.get(path), {
    module, exports: module.exports, URLSearchParams, console,
    setTimeout(callback) { const id = ++nextTimer; timers.set(id, callback); return id },
    clearTimeout(id) { timers.delete(id) },
    require(name) {
      if (name === 'react') return hooks
      if (name === 'react/jsx-runtime') return { jsx, jsxs: jsx, Fragment: Symbol.for('fixture.fragment') }
      if (name === 'react-router-dom') return { useLocation: () => ({ search: '' }) }
      if (name === '../../layout/TopBar') return () => null
      if (name === '../../auth/AuthContext') return { useAuth: () => ({ user: currentUser }) }
      if (name === '../../auth/api') return { authFetch }
      if (name === '../../data/modules') return { MODULES: [] }
      if (name === '../../lib/passwordValidator') return passwordPolicy
      if (name === '../../lib/platformDateHelpers') return dates
      if (name === '../../lib/dateFormat') return { formatDate: v => String(v ?? ''), formatDateTime: v => String(v ?? ''), formatTime: v => String(v ?? '') }
      if (name === '../../components/DateInput') return () => null
      if (name === '../../lib/rasterImage.js') return { isSupportedRasterDataUrl: () => false, isSupportedRasterFile: () => false }
      if (name === '../AdsBData/app/lib/api') return { api: {} }
      if (name === './HistoryFeed') return HistoryFeed
      if (name === './ModuleTimeTable') return ModuleTimeTable
      if (name === './ExportButtons') return () => null
      if (name.endsWith('.module.css')) return { __esModule: true, default: new Proxy({}, { get: (_target, key) => String(key) }) }
      throw new Error(`Unexpected fixture import: ${name}`)
    },
  })
  const findAll = (tree, predicate, matches = []) => {
    if (Array.isArray(tree)) { for (const child of tree) findAll(child, predicate, matches); return matches }
    if (!tree || typeof tree !== 'object') return matches
    if (predicate(tree)) matches.push(tree)
    findAll(tree.props?.children, predicate, matches)
    return matches
  }
  const text = tree => {
    if (tree == null || typeof tree === 'boolean') return ''
    if (Array.isArray(tree)) return tree.map(text).join(' ')
    return typeof tree === 'object' ? text(tree.props?.children) : String(tree)
  }
  const render = () => {
    for (let count = 0; count < 12; count += 1) {
      dirty = false
      cursor = 0
      const tree = module.exports.default(currentProps)
      while (effects.length) effects.shift()()
      if (!dirty) return tree
    }
    throw new Error('fixture render did not settle')
  }
  return {
    render, findAll, text, HistoryFeed, ModuleTimeTable,
    setUser(next) { currentUser = next },
    setProps(next) { currentProps = next },
    fireTimers() { for (const [id, callback] of [...timers]) { timers.delete(id); void callback() } },
    async settle() { for (let i = 0; i < 12; i += 1) await Promise.resolve(); return render() },
  }
}

test('L17 same-account refresh preserves edits; an account switch resets drafts and dirty flags', async () => {
  const f = mount('./UserProfile.jsx')
  let tree = f.render()
  const name = f.findAll(tree, node => node.props?.placeholder === 'Enter full name')[0]
  const email = f.findAll(tree, node => node.props?.placeholder === 'Enter email address')[0]
  name.props.onChange({ target: { value: 'Unsaved A name' } })
  email.props.onChange({ target: { value: 'draft-a@example.test' } })
  f.setUser({ ...accountA, full_name: 'Refreshed A', email: 'refresh-a@example.test' })
  tree = await f.settle()
  assert.equal(f.findAll(tree, node => node.props?.placeholder === 'Enter full name')[0].props.value, 'Unsaved A name')
  assert.equal(f.findAll(tree, node => node.props?.type === 'email')[0].props.value, 'draft-a@example.test')

  f.setUser(accountB)
  tree = await f.settle()
  assert.equal(f.findAll(tree, node => node.props?.placeholder === 'Enter full name')[0].props.value, accountB.full_name)
  assert.equal(f.findAll(tree, node => node.props?.type === 'email')[0].props.value, accountB.email)
  f.setUser({ ...accountB, full_name: 'Refreshed B' })
  tree = await f.settle()
  assert.equal(f.findAll(tree, node => node.props?.placeholder === 'Enter full name')[0].props.value, 'Refreshed B')
})

test('L17 account switching clears the previous account password draft', async () => {
  const f = mount('./UserProfile.jsx')
  let tree = f.render()
  f.findAll(tree, node => node.type === 'button' && f.text(node) === 'PASSWORD & SECURITY')[0].props.onClick()
  tree = f.render()
  for (const input of f.findAll(tree, node => node.props?.type === 'password')) {
    input.props.onChange({ target: { value: 'fixture-password-draft' } })
  }
  f.setUser(accountB)
  tree = await f.settle()
  assert.ok(f.findAll(tree, node => node.props?.type === 'password').every(input => input.props.value === ''))
})

function detailFixture() {
  const requests = []
  const f = mount('../AdminUserTracking/UserDetailView.jsx', {
    props: { user: { user_id: 701, username: 'fixture-A' }, onBack() {} },
    authFetch: path => {
      const request = { path, ...deferred() }
      requests.push(request)
      return request.promise
    },
  })
  const resolveBatch = (offset, marker) => {
    requests[offset].resolve({ events: [{ id: marker }] })
    requests[offset + 1].resolve({ events: [{ id: marker, path: `/${marker}`, module: 'fixture' }] })
    requests[offset + 2].resolve({ entries: [{ marker }] })
  }
  return { f, requests, resolveBatch }
}



test('M30 an older date-range completion cannot overwrite the current drill-down', async () => {
  const { f, requests, resolveBatch } = detailFixture()
  let tree = f.render()
  assert.equal(requests.length, 3)
  f.findAll(tree, node => node.props?.type === 'date')[0].props.onChange({ target: { value: '2026-09-20' } })
  f.render()
  assert.equal(requests.length, 6)
  assert.match(requests[3].path, /date_from=2026-09-20/)
  resolveBatch(3, 'current-filter')
  tree = await f.settle()
  assert.equal(f.findAll(tree, node => node.type === f.HistoryFeed)[0].props.events[0].id, 'current-filter')
  requests[0].resolve({ events: [{ id: 'old-filter' }] })
  requests[1].reject(new Error('old-filter failure'))
  requests[2].resolve({ entries: [{ marker: 'old-filter' }] })
  tree = await f.settle()
  assert.equal(f.findAll(tree, node => node.type === f.HistoryFeed)[0].props.events[0].id, 'current-filter')
  assert.equal(f.findAll(tree, node => node.type === f.ModuleTimeTable)[0].props.entries[0].marker, 'current-filter')
  assert.doesNotMatch(f.text(tree), /old-filter/)
})

test('M30 one failed drill-down panel preserves it while successful panels refresh', async () => {
  const { f, requests, resolveBatch } = detailFixture()
  f.render()
  resolveBatch(0, 'previous-success')
  let tree = await f.settle()
  f.findAll(tree, node => node.type === 'button' && f.text(node) === 'REFRESH')[0].props.onClick()
  requests[3].resolve({ events: [{ id: 'fresh-history' }] })
  requests[4].reject(new Error('fixture HTTP 503'))
  requests[5].resolve({ entries: [{ marker: 'fresh-time' }] })
  tree = await f.settle()
  assert.equal(f.findAll(tree, node => node.type === f.HistoryFeed)[0].props.events[0].id, 'fresh-history')
  assert.equal(f.findAll(tree, node => node.type === f.ModuleTimeTable)[0].props.entries[0].marker, 'fresh-time')
  assert.match(f.text(tree), /previous-success/)
  assert.match(f.text(tree), /Navigation log: fixture HTTP 503/)
  assert.equal(f.findAll(tree, node => node.type === 'button' && f.text(node) === 'REFRESH')[0].props.disabled, false)
})
