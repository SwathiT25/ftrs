import test from 'node:test'
import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import vm from 'node:vm'
import { compileToCjs } from '../test-support/compileToCjs.mjs'

const code = await compileToCjs(new URL('./FloatingChatBox.jsx', import.meta.url))

function deferred() {
  let resolve
  let reject
  const promise = new Promise((yes, no) => { resolve = yes; reject = no })
  return { promise, resolve, reject }
}

function fixture() {
  const slots = []
  const effects = []
  const deferredUpdates = []
  let cursor = 0
  let dirty = false
  let deferUpdates = false
  let activeUser = { id: 'user-A', role: 'user' }
  const pendingDeletes = []
  const pendingLists = []
  const persisted = []
  let deferLists = false
  let deferHistory = false
  const pendingHistories = []
  const pendingChats = []
  const calls = []
  const sessions = { 'user-A': 'session-A', 'user-B': 'session-B' }
  const noOp = () => {}

  const setState = (index, next) => {
    if (deferUpdates && typeof next === 'function' && index === 5) {
      deferredUpdates.push({ index, update: next })
      return
    }
    const previous = slots[index]
    const value = typeof next === 'function' ? next(previous) : next
    if (!Object.is(previous, value)) {
      slots[index] = value
      dirty = true
    }
  }
  const hooks = {
    useState(initial) {
      const index = cursor++
      if (!(index in slots)) slots[index] = typeof initial === 'function' ? initial() : initial
      return [slots[index], next => setState(index, next)]
    },
    useRef(initial) {
      const index = cursor++
      return slots[index] ||= { current: initial }
    },
    useMemo(callback, deps) {
      const index = cursor++
      const previous = slots[index]
      if (!previous || !deps.every((dep, i) => Object.is(dep, previous.deps[i]))) {
        slots[index] = { value: callback(), deps }
      }
      return slots[index].value
    },
    useCallback(callback) { cursor += 1; return callback },
    useEffect(callback, deps) {
      const index = cursor++
      const previous = slots[index]
      if (!previous || !deps?.every((dep, i) => Object.is(dep, previous.deps?.[i]))) {
        effects.push(() => {
          previous?.cleanup?.()
          const cleanup = callback()
          slots[index] = { deps, cleanup }
        })
      }
    },
  }
  const jsx = (type, props, key) => ({ type, props: { ...props, ...(key == null ? {} : { key }) } })
  const module = { exports: {} }
  const authFetch = (path, options = {}) => {
    calls.push({ path, method: options.method || 'GET', userId: activeUser.id })
    if ((options.method || 'GET') === 'DELETE') {
      const pending = deferred()
      pendingDeletes.push(pending)
      return pending.promise
    }
    if (/\/sessions\?limit=50$/.test(path)) {
      const owner = activeUser.id === 'user-A' ? 'A' : 'B'
      const payload = { sessions: [
        { session_id: `session-${owner}`, title: `title-${owner}`, turn_count: 2, updated_at: '', last_question: `last-${owner}` },
        { session_id: `old-${owner}`, title: `older-${owner}`, turn_count: 1, updated_at: '', last_question: `older-last-${owner}` },
      ] }
      if (!deferLists) return Promise.resolve(payload)
      const pending = deferred()
      pendingLists.push({ ...pending, payload })
      return pending.promise
    }
    if (path.startsWith('/api/auth/sessions/')) return Promise.resolve({ id: null })
    if (path === '/api/query' || path === '/api/chat') {
      const pending = deferred()
      pendingChats.push({ ...pending, path, body: JSON.parse(options.body) })
      return pending.promise
    }
    if (path.endsWith('/history')) {
      const prefix = path.includes('-A') ? 'A' : 'B'
      const payload = { messages: ['1', '2'].flatMap(n => [
        { turn_id: `${prefix}${n}`, role: 'user', content: `q-${prefix}${n}` },
        { turn_id: `${prefix}${n}`, role: 'assistant', content: `a-${prefix}${n}` },
      ]) }
      if (!deferHistory) return Promise.resolve(payload)
      const pending = deferred()
      pendingHistories.push({ ...pending, path, payload })
      return pending.promise
    }
    throw new Error(`Unexpected fixture request: ${path}`)
  }

  vm.runInNewContext(code, {
    module,
    exports: module.exports,
    require(name) {
      if (name === 'react') return hooks
      if (name === 'react/jsx-runtime') return { jsx, jsxs: jsx, Fragment: Symbol.for('fixture.fragment') }
      if (name === 'react-router-dom') return { useLocation: () => ({ pathname: '/' }) }
      if (name === '../auth/api') return { authFetch }
      if (name === '../auth/AuthContext') return { useAuth: () => ({ user: activeUser }) }
      if (name === '../auth/modulePermissions') return {
        isModuleAllowed: (user, key) => !!user && (!Array.isArray(user.allowed_modules) || user.allowed_modules.includes(key)),
      }
      if (name === '../components/ui/ConfirmAction') return { default: () => null }
      if (name === '../components/ui/MarkdownMessage') return () => null
      if (name === '../copyText') return { copyText: async () => true }
      if (name === '../data/chatEndpoints') return {
        CHAT_ENDPOINTS: { 'social-media': '/api/query', 'news-media': '/api/chat' },
        CHAT_MODES: [
          { key: 'social-media', label: 'Social Media' },
          { key: 'news-media', label: 'News Media' },
        ],
        HISTORY_PATHS: {
          'social-media': id => `/api/social/sessions/${id}/history`,
          'news-media': id => `/api/sessions/${id}/history`,
        },
        SESSION_LIST_PATHS: {
          'social-media': limit => `/api/social/sessions?limit=${limit}`,
          'news-media': limit => `/api/sessions?limit=${limit}`,
        },
        SESSION_DELETE_PATHS: {
          'social-media': id => `/api/social/sessions/${id}`,
          'news-media': id => `/api/sessions/${id}`,
        },
        chatKeyForPath: () => 'social-media',
        formatHistoryTime: () => '',
        normaliseHistory: payload => {
          const turns = new Map()
          for (const message of payload.messages || []) {
            const turn = turns.get(message.turn_id) || { id: message.turn_id, question: '', answer: '', createdAt: '' }
            if (message.role === 'user') turn.question = message.content
            else turn.answer = message.content
            turns.set(message.turn_id, turn)
          }
          return [...turns.values()]
        },
        persistSessionId: (key, owner, id) => { persisted.push({ key, owner, id }) },
        readSessionId: (key, userId) => sessions[userId] || null,
      }
      if (name === './ChatModePicker' || name === './UnifiedSources') return { default: () => null }
      if (name === '../lib/dateFormat') return { formatTime: () => '' }
      if (name === './useChatGeometry') return () => ({ rect: null, startDrag: noOp, startResize: noOp, reset: noOp })
      if (name === './useDraggableBubble') return () => ({ pos: null, dragging: false, onPointerDown: noOp })
      throw new Error(`Unexpected import: ${name}`)
    },
    window: { addEventListener: noOp, removeEventListener: noOp },
    setTimeout,
    clearTimeout,
    console,
  })

  const findAll = (tree, predicate, found = []) => {
    if (Array.isArray(tree)) { for (const child of tree) findAll(child, predicate, found); return found }
    if (!tree || typeof tree !== 'object') return found
    if (predicate(tree)) found.push(tree)
    findAll(tree.props?.children, predicate, found)
    return found
  }
  const render = ({ flushEffects = true } = {}) => {
    let tree
    for (let i = 0; i < 12; i += 1) {
      dirty = false
      cursor = 0
      tree = module.exports.default({})
      if (flushEffects) while (effects.length) effects.shift()()
      if (!dirty || !flushEffects) return tree
    }
    throw new Error('fixture render did not settle')
  }
  const click = (tree, predicate) => {
    const node = findAll(tree, predicate)[0]
    assert.ok(node, 'expected control is present')
    return node.props.onClick?.()
  }
  const openAndLoadHistory = async () => {
    let tree = render()
    const launcher = findAll(tree, node => node.props?.className === 'fcb-launcher')[0]
    assert.ok(launcher)
    launcher.props.onKeyDown({ key: 'Enter', preventDefault() {} })
    tree = render()
    await click(tree, node => node.props?.title === 'Conversation history')
    tree = render()
    return tree
  }
  const cards = tree => findAll(tree, node => node.props?.className === 'fcb-conv-main')
  const trash = (tree, i = 0) => findAll(tree, node => node.props?.className === 'fcb-conv-delete')[i]
  const confirm = tree => findAll(tree, node => typeof node.props?.onConfirm === 'function')[0]
  const bubbles = tree => findAll(tree, node => node.props?.className === 'fcb-bubble')
    .map(node => typeof node.props.children === 'string' ? node.props.children : node.props.children.props.children)
  return {
    calls, pendingDeletes, pendingLists, persisted, pendingHistories, pendingChats, deferredUpdates, slots, render, findAll, click,
    openAndLoadHistory, cards, trash, confirm, bubbles,
    deferLists(value) { deferLists = value },
    deferHistory(value) { deferHistory = value },
    setUser(user) { activeUser = user },
    deferFunctionalUpdates(value) { deferUpdates = value },
    applyDeferredUpdates() {
      for (const { index, update } of deferredUpdates.splice(0)) slots[index] = update(slots[index])
    },
  }
}

const sessionsIn = f => f.slots[5].sessions.map(c => c.session_id)

test('history lists conversations as cards; opening one sets the session and loads its turns', async () => {
  const f = fixture()
  let tree = await f.openAndLoadHistory()
  assert.ok(f.calls.some(c => c.path === '/api/social/sessions?limit=50' && c.method === 'GET'))
  const cards = f.cards(tree)
  assert.equal(cards.length, 2)
  assert.equal(f.findAll(tree, node => node.props?.className === 'fcb-conv-current').length, 1, 'only the active session is marked Current')
  assert.ok(cards.every(card => card.props.role === 'button' && card.props.tabIndex === 0))

  await cards[1].props.onClick()
  tree = f.render()
  assert.deepEqual(f.persisted.at(-1), { key: 'social-media', owner: 'user-A', id: 'old-A' })
  assert.ok(f.calls.some(c => c.path === '/api/social/sessions/old-A/history'))
  assert.deepEqual(f.bubbles(tree), ['q-A1', 'a-A1', 'q-A2', 'a-A2'])
  assert.equal(f.cards(tree).length, 0, 'panel closes')
})

test('an account switch during the list load drops the old account list', async () => {
  const f = fixture()
  f.deferLists(true)
  let tree = f.render()
  f.findAll(tree, node => node.props?.className === 'fcb-launcher')[0].props.onKeyDown({ key: 'Enter', preventDefault() {} })
  tree = f.render()
  const loading = f.click(tree, node => node.props?.title === 'Conversation history')
  assert.equal(f.pendingLists.length, 1)
  f.setUser({ id: 'user-B', role: 'user' })
  f.render()
  f.pendingLists[0].resolve(f.pendingLists[0].payload)
  await loading
  assert.equal(f.slots[5].sessions.length, 0)
  assert.equal(f.slots[5].loading, false, 'account reset already cleared the loading state')
})

test('deferred list state updaters return the new account state unchanged', async () => {
  const f = fixture()
  f.deferLists(true)
  let tree = f.render()
  f.findAll(tree, node => node.props?.className === 'fcb-launcher')[0].props.onKeyDown({ key: 'Enter', preventDefault() {} })
  tree = f.render()
  const loading = f.click(tree, node => node.props?.title === 'Conversation history')
  f.deferFunctionalUpdates(true)
  f.pendingLists[0].resolve(f.pendingLists[0].payload)
  await loading
  assert.ok(f.deferredUpdates.length >= 1)
  f.deferFunctionalUpdates(false)
  f.setUser({ id: 'user-B', role: 'user' })
  f.render()
  const nextAccountHistory = f.slots[5]
  f.applyDeferredUpdates()
  assert.strictEqual(f.slots[5], nextAccountHistory)
})

test('an account switch while opening a conversation never sets the old session', async () => {
  const f = fixture()
  let tree = await f.openAndLoadHistory()
  f.persisted.length = 0
  const opening = f.cards(tree)[1].props.onClick()
  f.setUser({ id: 'user-B', role: 'user' })
  f.render()
  await opening
  assert.equal(f.persisted.filter(p => p.id === 'old-A').length, 0)
})

test('deleting the current conversation confirms, deletes the whole session and clears it', async () => {
  const f = fixture()
  let tree = await f.openAndLoadHistory()
  f.trash(tree, 0).props.onClick({ stopPropagation() {} })
  tree = f.render()
  assert.equal(f.calls.filter(c => c.method === 'DELETE').length, 0, 'nothing is deleted before confirmation')
  const deleting = f.confirm(tree).props.onConfirm()
  assert.equal(f.pendingDeletes.length, 1)
  assert.equal(f.calls.find(c => c.method === 'DELETE').path, '/api/social/sessions/session-A')
  f.pendingDeletes[0].resolve({})
  await deleting
  f.render()
  assert.deepEqual(f.persisted.at(-1), { key: 'social-media', owner: 'user-A', id: null })
  assert.deepEqual(sessionsIn(f), ['old-A'])
})

test('an account switch during a conversation delete leaves the new account state untouched', async () => {
  const f = fixture()
  let tree = await f.openAndLoadHistory()
  f.trash(tree, 0).props.onClick({ stopPropagation() {} })
  tree = f.render()
  const deleting = f.confirm(tree).props.onConfirm()
  f.setUser({ id: 'user-B', role: 'user' })
  f.render()
  const before = f.slots[5]
  f.persisted.length = 0
  f.pendingDeletes[0].resolve({})
  await deleting
  assert.strictEqual(f.slots[5], before)
  assert.equal(f.persisted.length, 0)
  assert.equal(f.calls.filter(c => c.method === 'DELETE').length, 1)
})

test('mode switch and New Chat each invalidate a pending conversation delete', async t => {
  for (const change of ['mode-switch', 'new-chat']) {
    await t.test(change, async () => {
      const f = fixture()
      let tree = await f.openAndLoadHistory()
      f.trash(tree, 1).props.onClick({ stopPropagation() {} })
      tree = f.render()
      const deleting = f.confirm(tree).props.onConfirm()
      if (change === 'mode-switch') f.findAll(tree, node => Array.isArray(node.props?.modes))[0].props.onChange('news-media')
      else f.click(tree, node => node.props?.title === 'Start a new chat')
      f.render()
      const before = f.slots[5]
      f.pendingDeletes[0].resolve({})
      await deleting
      assert.strictEqual(f.slots[5], before, 'a late delete reply does not edit the list')
      assert.equal(f.calls.filter(c => c.method === 'DELETE').length, 1)
    })
  }
})

const flush = () => new Promise(resolve => setImmediate(resolve))
const hasText = (f, tree, text) => f.findAll(tree, node => node.props?.content === text || node.props?.children === text).length > 0

test('opening conversation A then B shows B whichever reply lands first', async t => {
  for (const order of ['B-first', 'A-first']) {
    await t.test(order, async () => {
      const f = fixture()
      let tree = await f.openAndLoadHistory()
      f.deferHistory(true)
      const [cardA, cardB] = f.cards(tree)
      const openA = cardA.props.onClick()
      const openB = cardB.props.onClick()
      const [a, b] = f.pendingHistories
      for (const pending of order === 'B-first' ? [b, a] : [a, b]) {
        pending.resolve(pending.payload)
        await flush()
      }
      await Promise.all([openA, openB])
      f.render()
      assert.deepEqual(f.persisted.map(p => p.id), ['old-A'], 'only the last-clicked conversation is opened')
    })
  }
})

test('a reply still running survives a mode switch and lands in its own mode', async () => {
  const f = fixture()
  let tree = f.render()
  f.findAll(tree, node => node.props?.className === 'fcb-launcher')[0].props.onKeyDown({ key: 'Enter', preventDefault() {} })
  tree = f.render()
  f.findAll(tree, node => Array.isArray(node.props?.modes))[0].props.onChange('news-media')
  tree = f.render()
  f.findAll(tree, node => node.props?.className === 'fcb-input')[0].props.onChange({ target: { value: 'news question' } })
  tree = f.render()
  const sending = f.click(tree, node => node.props?.className === 'fcb-send-btn')
  await flush()
  assert.equal(f.pendingChats.length, 1)
  assert.equal(f.pendingChats[0].path, '/api/chat')

  f.findAll(f.render(), node => Array.isArray(node.props?.modes))[0].props.onChange('social-media')
  tree = f.render()
  assert.equal(f.findAll(tree, node => node.props?.className === 'fcb-send-btn')[0].props.disabled, false,
    'the other mode stays usable while News is busy')

  f.pendingChats[0].resolve({ session_id: 'news-new', answer: 'news answer' })
  await sending
  tree = f.render()
  assert.ok(!hasText(f, tree, 'news answer'), 'the News reply is not shown in the Social thread')
  assert.deepEqual(f.persisted.at(-1), { key: 'news-media', owner: 'user-A', id: 'news-new' })

  f.findAll(tree, node => Array.isArray(node.props?.modes))[0].props.onChange('news-media')
  tree = f.render()
  assert.ok(hasText(f, tree, 'news answer'), 'switching back shows the reply')
  assert.equal(f.findAll(tree, node => node.props?.className === 'fcb-send-btn')[0].props.disabled, false,
    'News is no longer stuck busy')
})
