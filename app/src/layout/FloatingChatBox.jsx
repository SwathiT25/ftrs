import { useState, useRef, useEffect, useMemo, useCallback } from 'react'
import { useLocation } from 'react-router-dom'
import { authFetch, authStream } from '../auth/api'
import { useAuth } from '../auth/AuthContext'
import { isModuleAllowed } from '../auth/modulePermissions'
import ConfirmAction from '../components/ui/ConfirmAction'
import MarkdownMessage from '../components/ui/MarkdownMessage'
import { copyText } from '../copyText'
import {
  CHAT_ENDPOINTS,
  CHAT_MODES,
  HISTORY_PATHS,
  SESSION_DELETE_PATHS,
  SESSION_LIST_PATHS,
  chatKeyForPath,
  formatHistoryTime,
  normaliseHistory,
  persistSessionId,
  readSessionId,
  UNIFIED_TURNS_PATH,
  UNIFIED_SESSIONS_PATH,
  UNIFIED_SESSION_PATHS,
  UNIFIED_MODES,
  loadUnifiedCapabilities,
  getUnifiedModeChoices,
  isUnifiedModeAllowed,
  isUnifiedMode,
  createRequestId,
  readUnifiedSessionId,
  persistUnifiedSessionId,
  readUnifiedMode,
  persistUnifiedMode,
  normaliseUnifiedHistory,
  linkUnifiedCitations,
  safeCitationUrl,
  startUnifiedProgress,
  cancelUnifiedTurn,
  formatUnifiedProgress,
  unifiedErrorText,
  streamUnifiedTurn,
} from '../data/chatEndpoints'

// Same labels ChatbotPanel.jsx sends as `chatbot` (module?.name on the
// dedicated /social-media and /news-media pages) -- using anything else here
// would split one chatbot's usage across two rows on the tracking dashboard.
const CHAT_MODE_LABEL = Object.fromEntries(CHAT_MODES.map(m => [m.key, m.label]))
import ChatModePicker from './ChatModePicker'
import FactCheckSwitch from './factcheck/FactCheckSwitch'
import FactCheckCard from './factcheck/FactCheckCard'
import useFactCheckSwitch, { NOT_AN_ANSWER } from './factcheck/useFactCheckSwitch'
import { restoreFactChecks } from './factcheck/factCheckStore'
import UnifiedSources, { UnifiedAnswerTiming } from './UnifiedSources'
import useDraggableBubble from './useDraggableBubble'
import { formatTime } from '../lib/dateFormat'

// Dock states: full = window right of the nav rail; half = right 50% (min 420px);
// collapsed = drawer hidden (still mounted) with a slim tab at the right edge.
const DOCK_STEPS = ['collapsed', 'half', 'full']
const NARROW_PX = 768
const LEGACY_GEOMETRY_KEY = 'intel_ops_chat_geometry'

const EMPTY_HISTORY = { loading: false, sessions: [], error: null, actionError: null }
const UNIFIED_THREAD_KEY = '__unified_chat_thread__'

const now = () => formatTime(new Date())
const makeAbortController = () => (typeof AbortController === 'function'
  ? new AbortController()
  : { signal: undefined, abort() {} })

const greeting = () => ({
  id: 1,
  role: 'assistant',
  content: 'Welcome to INTEL-OPS Command Chat. I am your AI analyst assistant. How can I assist your multi-domain intelligence review?',
  time: now(),
})

/** Clock face — the history control's icon. */
function ClockIcon() {
  return (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <circle cx="12" cy="12" r="9" />
      <path d="M12 7v5l3 2" />
    </svg>
  )
}

/** Two overlapping sheets — the copy-conversation control's icon. */
function CopyIcon() {
  return (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <rect x="9" y="9" width="12" height="12" rx="2" />
      <path d="M5 15H4a1 1 0 0 1-1-1V4a1 1 0 0 1 1-1h10a1 1 0 0 1 1 1v1" />
    </svg>
  )
}

/** A bin — the delete-conversation control's icon. */
function TrashIcon() {
  return (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d="M4 7h16" />
      <path d="M9 7V5a1 1 0 0 1 1-1h4a1 1 0 0 1 1 1v2" />
      <path d="M6 7l1 13a1 1 0 0 0 1 1h8a1 1 0 0 0 1-1l1-13" />
    </svg>
  )
}

/**
 * The global AI chat drawer.
 *
 * Always opens `full` (the window right of the nav rail). The two arrow
 * buttons on its left edge step it full <-> half <-> collapsed; collapsed only
 * hides the drawer (CSS) so the conversation, draft and in-flight request
 * survive. Geometry is pure CSS (.floating-chat-drawer[data-dock]); there is
 * no drag/resize any more.
 *
 * The toolbar carries three controls and nothing else. The five canned prompt
 * chips ("Global Threat Summary", "Maritime Chokepoints", ...) are gone: they
 * fired fixed queries at whichever backend the route happened to select, which
 * is not something the switch below can express.
 *
 *   - a mode switch, social vs news, which picks the backend explicitly
 *   - new chat, which drops the session id so the backend starts a fresh one
 *   - history, which lists the user's past conversations and reopens one
 *
 * The mode defaults to the route (news pages -> /api/chat, everything else ->
 * /api/query) and stays wherever the user puts it until the route changes
 * again -- switching page should not silently strand them on a backend they
 * did not choose.
 */
export default function FloatingChatBox({ onActiveChange }) {
  const { user } = useAuth()
  const userId = user?.id ?? user?.user_id ?? null
  const location = useLocation()
  const routeKey = useMemo(() => chatKeyForPath(location.pathname), [location.pathname])
  const allowedChatModes = CHAT_MODES.filter(mode => isModuleAllowed(user, mode.key))
  const allowedChatModeSignature = allowedChatModes.map(mode => mode.key).join('|')
  const permissionSignature = `${isModuleAllowed(user, 'news-media')}:${isModuleAllowed(user, 'social-media')}`
  const initialChatKey = isModuleAllowed(user, routeKey) ? routeKey : (allowedChatModes[0]?.key || routeKey)

  const [chatKey, setChatKey] = useState(initialChatKey)
  const [isOpen, setIsOpen] = useState(false)
  const [dock, setDock] = useState('full')
  const [historyOpen, setHistoryOpen] = useState(false)
  const [history, setHistory] = useState(EMPTY_HISTORY)
  const [copiedMessageId, setCopiedMessageId] = useState(null)
  const [pendingDelete, setPendingDelete] = useState(null)
  const [deletingConv, setDeletingConv] = useState(false)
  // Latest server-reported stage of the in-flight unified turn, by thread.
  const [progressByKey, setProgressByKey] = useState({})

  // Keyed by chatKey so Social Media and News Media each keep their own
  // conversation, draft, and in-flight state in legacy mode.
  const [messagesByKey, setMessagesByKey] = useState({})
  const [inputByKey, setInputByKey] = useState({})
  const [typingByKey, setTypingByKey] = useState({})
  const [sessionId, setSessionId] = useState(() => (
    isModuleAllowed(user, initialChatKey) ? readSessionId(initialChatKey, userId) : null
  ))
  const [capabilityState, setCapabilityState] = useState(null)
  const unifiedCapabilities = capabilityState?.ownerId === userId
    && capabilityState.permissionSignature === permissionSignature
    ? capabilityState.value
    : null
  const unifiedChoices = getUnifiedModeChoices?.(unifiedCapabilities, user) || []
  const unifiedEnabled = unifiedCapabilities?.enabled === true && unifiedChoices.length > 0
  const unifiedModeSignature = unifiedChoices.map(mode => mode.key).join('|')
  const capabilityController = useRef(null)
  const historyController = useRef(null)
  const actionController = useRef(null)
  const permissionScope = useRef({ userId, permissionSignature })
  const sendControllers = useRef({})
  const sendModes = useRef({})
  // request_id of each in-flight unified POST, so every abort can also cancel it server-side.
  const unifiedRequestIds = useRef({})
  const requestGeneration = useRef(0)
  // Sends are tracked per mode, not by requestGeneration: switching modes must not
  // orphan a reply still running in the other one -- it lands in that mode's own
  // thread. sendEpoch invalidates every mode at once (identity/route reset);
  // sendGenByKey invalidates one mode (New chat, opening or deleting its session).
  const sendEpoch = useRef(0)
  const sendGenByKey = useRef({})
  const bumpSend = key => { sendGenByKey.current[key] = (sendGenByKey.current[key] || 0) + 1 }
  // Every abort of an in-flight send goes through here so a unified request is
  // also cancelled server-side (fire-and-forget) and its session freed at once.
  const abortSend = key => {
    sendControllers.current[key]?.abort()
    const requestId = unifiedRequestIds.current[key]
    if (requestId) {
      cancelUnifiedTurn?.(authFetch, requestId)
      delete unifiedRequestIds.current[key]
    }
  }
  const abortAllSends = () => {
    Object.keys(sendControllers.current).forEach(abortSend)
    unifiedRequestIds.current = {}
  }
  // Latest "open conversation" click; an older click's response must never win.
  const openRequest = useRef(0)
  const messagesEndRef = useRef(null)
  const isOpenRef = useRef(false)
  isOpenRef.current = isOpen
  const dockRef = useRef('full')
  dockRef.current = dock
  const userRef = useRef(user)
  userRef.current = user
  const factCheck = useFactCheckSwitch(user)
  const factCheckOn = useRef(false)   // read when a question is sent, so a toggle mid-answer cannot change that answer
  factCheckOn.current = factCheck.enabled
  const ownerScope = useRef(userId)
  const chatKeyRef = useRef(chatKey)
  chatKeyRef.current = chatKey
  const sessionIdRef = useRef(sessionId)
  sessionIdRef.current = sessionId
  const isUnifiedChat = unifiedEnabled && isUnifiedMode?.(chatKey)
  const visibleChatModes = unifiedEnabled
    ? unifiedChoices
    : allowedChatModes
  const canUseChatMode = isUnifiedChat
    ? !!isUnifiedModeAllowed?.(user, chatKey)
    : (!unifiedEnabled && isModuleAllowed(user, chatKey))
  const threadKey = isUnifiedChat ? UNIFIED_THREAD_KEY : chatKey

  const progress = formatUnifiedProgress?.(progressByKey[threadKey])
  const messages = messagesByKey[threadKey] || [greeting()]
  const input = inputByKey[threadKey] || ''
  const isTyping = !!typingByKey[threadKey]

  const setMessagesFor = (key, updater) => {
    setMessagesByKey(prev => ({
      ...prev,
      [key]: typeof updater === 'function' ? updater(prev[key] || [greeting()]) : updater,
    }))
  }
  const setInput = value => setInputByKey(prev => ({ ...prev, [threadKey]: value }))

  const endpoint = canUseChatMode
    ? (isUnifiedChat ? UNIFIED_TURNS_PATH : CHAT_ENDPOINTS[chatKey])
    : 'no approved source'
  const openChat = useCallback(() => { setDock('full'); setIsOpen(true) }, [])
  const bubble = useDraggableBubble(openChat)

  useEffect(() => {
    capabilityController.current?.abort()
    if (userId == null || !loadUnifiedCapabilities) {
      setCapabilityState(null)
      return undefined
    }
    const controller = makeAbortController()
    capabilityController.current = controller
    let active = true
    loadUnifiedCapabilities(authFetch, controller.signal).then(capabilities => {
      if (active && userId === (userRef.current?.id ?? userRef.current?.user_id ?? null)) {
        setCapabilityState({ ownerId: userId, permissionSignature, value: capabilities })
      }
    })
    return () => { active = false; controller.abort() }
  }, [userId, permissionSignature])

  useEffect(() => {
    const previous = permissionScope.current
    permissionScope.current = { userId, permissionSignature }
    if (previous.userId !== userId || previous.permissionSignature === permissionSignature) return
    requestGeneration.current += 1
    sendEpoch.current += 1
    openRequest.current += 1
    abortAllSends()
    sendControllers.current = {}
    sendModes.current = {}
    historyController.current?.abort()
    historyController.current = null
    actionController.current?.abort()
    actionController.current = null
    bumpSend(UNIFIED_THREAD_KEY)
    persistUnifiedSessionId?.(userId, null)
    setMessagesByKey(previousMessages => ({ ...previousMessages, [UNIFIED_THREAD_KEY]: [greeting()] }))
    setInputByKey(previousInput => ({ ...previousInput, [UNIFIED_THREAD_KEY]: '' }))
    setTypingByKey(previousTyping => ({ ...previousTyping, [UNIFIED_THREAD_KEY]: false }))
    if (isUnifiedMode?.(chatKeyRef.current)) setSessionId(null)
    setHistory(EMPTY_HISTORY)
    setHistoryOpen(false)
    setPendingDelete(null)
  }, [userId, permissionSignature])

  // The route is the default, not a lock: navigating re-points the switch, but
  // an explicit choice survives until then.
  useEffect(() => {
    const modeChoices = getUnifiedModeChoices?.(unifiedCapabilities, user) || []
    const unifiedNow = unifiedCapabilities?.enabled === true && modeChoices.length > 0
    const nextChatKey = unifiedNow
      ? (() => {
          const saved = readUnifiedMode?.(userId)
          if (modeChoices.some(mode => mode.key === saved)) return saved
          const routeMode = routeKey === 'news-media' ? 'news' : 'social'
          if (modeChoices.some(mode => mode.key === 'hybrid')) return 'hybrid'
          return modeChoices.some(mode => mode.key === routeMode) ? routeMode : modeChoices[0].key
        })()
      : (isModuleAllowed(user, routeKey) ? routeKey : (allowedChatModes[0]?.key || routeKey))
    const previousOwner = ownerScope.current
    const identityChanged = previousOwner !== userId
    ownerScope.current = userId
    requestGeneration.current += 1
    if (!unifiedNow || identityChanged) sendEpoch.current += 1
    if (!unifiedNow || identityChanged) {
      abortAllSends()
      sendControllers.current = {}
      sendModes.current = {}
    }
    setChatKey(nextChatKey)
    setSessionId(unifiedNow
      ? readUnifiedSessionId?.(userId) || null
      : (isModuleAllowed(user, nextChatKey) ? readSessionId(nextChatKey, userId) : null))
    if (identityChanged) {
      historyController.current?.abort()
      historyController.current = null
      actionController.current?.abort()
      actionController.current = null
      openRequest.current += 1
      setMessagesByKey({})
      setInputByKey({})
      setTypingByKey({})
    } else if (!unifiedNow) {
      setMessagesByKey({})
      setInputByKey({})
      setTypingByKey({})
    }
    setHistoryOpen(false)
    setHistory(EMPTY_HISTORY)
    setPendingDelete(null)
    setDeletingConv(false)
  // Depend on the effective allowlist, not its array/object identity.
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [routeKey, userId, allowedChatModeSignature, unifiedModeSignature, unifiedCapabilities])

  // Tells router.jsx's navigation-log heartbeat which chatbot this drawer is
  // actually showing right now, since the drawer opens on top of '/' without
  // ever changing the URL -- left to router.jsx alone, every ping while
  // chatting here would misreport as "Instability Analysis" (the module name
  // for '/'), drowning out genuine Social Media/News Media engagement time
  // between messages. Only reported while open and not minimized: minimized
  // means the conversation is tucked into a corner bubble, not actively being
  // read or typed into, so tracking should fall back to whatever the URL
  // actually says (null clears the override).
  useEffect(() => {
    if (!onActiveChange) return
    onActiveChange(
      isOpen && dock !== 'collapsed' && canUseChatMode
        ? { module: CHAT_MODE_LABEL[chatKey] || chatKey, path: `/${chatKey}` }
        : null
    )
  }, [isOpen, dock, chatKey, canUseChatMode, onActiveChange])

  // Unmount-only safety net, deliberately separate from the effect above:
  // this drawer only ever renders while pathname === '/' (router.jsx), so
  // unmounting means real navigation just happened. Clears the override so
  // the page being navigated to doesn't inherit a stale chatbot label.
  useEffect(() => {
    return () => onActiveChange?.(null)
  }, [onActiveChange])

  // Each backend keeps its own session store, so the id has to switch with the
  // mode or the new backend is handed an id it has never seen.
  // A send in progress for the other mode is NOT cancelled: it keeps its typing
  // flag and delivers into its own thread (see sendGenByKey). Identity changes
  // are reset by the route/identity effect above.
  useEffect(() => {
    requestGeneration.current += 1
    setSessionId(isUnifiedChat
      ? (readUnifiedSessionId?.(userId) || null)
      : (isModuleAllowed(userRef.current, chatKey) ? readSessionId(chatKey, userId) : null))
    setHistoryOpen(false)
    setPendingDelete(null)
    setDeletingConv(false)
  }, [chatKey, userId, allowedChatModeSignature, isUnifiedChat])

  useEffect(() => () => {
    abortAllSends()
    capabilityController.current?.abort()
    historyController.current?.abort()
    actionController.current?.abort()
  }, [])

  useEffect(() => {
    for (const key of Object.keys(sendControllers.current)) {
      const permitted = key === UNIFIED_THREAD_KEY
        ? isUnifiedModeAllowed?.(userRef.current, sendModes.current[key])
        : isModuleAllowed(userRef.current, key)
      if (!permitted) abortSend(key)
    }
  }, [allowedChatModeSignature, unifiedModeSignature])

  useEffect(() => {
    // Closed -> open full. Collapsed -> back to full. Full/half -> close.
    const handleToggle = () => {
      if (!isOpenRef.current) { setDock('full'); setIsOpen(true) }
      else if (dockRef.current === 'collapsed') setDock('full')
      else setIsOpen(false)
    }
    const handleOpen = () => { setDock('full'); setIsOpen(true) }

    window.addEventListener('toggle-intel-chat', handleToggle)
    window.addEventListener('open-intel-chat', handleOpen)
    return () => {
      window.removeEventListener('toggle-intel-chat', handleToggle)
      window.removeEventListener('open-intel-chat', handleOpen)
    }
  }, [])

  useEffect(() => {
    if (isOpen && dock !== 'collapsed' && !historyOpen) {
      messagesEndRef.current?.scrollIntoView({ behavior: 'smooth' })
    }
  }, [messages, isOpen, dock, historyOpen])

  // Escape closes the drawer. It covers half the screen, so it needs the same
  // dismissal any modal-sized surface does.
  useEffect(() => {
    if (!isOpen) return undefined
    const onKeyDown = (e) => {
      if (e.key !== 'Escape' || !e.target.closest?.('.floating-chat-drawer')) return
      if (historyOpen) setHistoryOpen(false)
      else setIsOpen(false)
    }
    window.addEventListener('keydown', onKeyDown)
    return () => window.removeEventListener('keydown', onKeyDown)
  }, [isOpen, historyOpen])

  const startNewChat = useCallback(() => {
    if (isUnifiedChat
      ? !isUnifiedModeAllowed?.(userRef.current, chatKey)
      : !isModuleAllowed(userRef.current, chatKey)) return
    requestGeneration.current += 1
    const key = isUnifiedChat ? UNIFIED_THREAD_KEY : chatKey
    bumpSend(key)
    abortSend(key)
    // Dropping the id is the whole reset: the backend allocates a new session
    // on the next request, and the old one ages out on its own.
    setSessionId(null)
    if (isUnifiedChat) persistUnifiedSessionId?.(userId, null)
    else persistSessionId(chatKey, userId, null)
    setMessagesFor(key, [greeting()])
    setTypingByKey(prev => ({ ...prev, [key]: false }))
    setHistoryOpen(false)
    setPendingDelete(null)
    setDeletingConv(false)
    setInputByKey(prev => ({ ...prev, [key]: '' }))
  }, [chatKey, userId, isUnifiedChat])

  const copyMessage = useCallback(async (msg) => {
    const sources = msg.unified && msg.citations?.length
      ? `\n\nSources:\n${msg.citations.map((citation, index) => `[${citation.id || index + 1}] ${citation.title || citation.source || ''} ${safeCitationUrl?.(citation.url) || ''}`.trim()).join('\n')}`
      : ''
    if (await copyText(`${msg.content || ''}${sources}`)) {
      setCopiedMessageId(msg.id)
      setTimeout(() => setCopiedMessageId(null), 1500)
    }
  }, [])

  // One guard for every history request. `extra` adds per-request conditions.
  // It is evaluated after every await and inside state updaters, so an account
  // switch, a mode switch or New chat mid-request can never land another
  // user's (or the other mode's) data.
  const makeGuard = (extra) => {
    const key = chatKey
    const owner = userId
    const generation = requestGeneration.current
    const sameScope = () => (
      owner === (userRef.current?.id ?? userRef.current?.user_id ?? null)
      && key === chatKeyRef.current
      && (isUnifiedMode?.(key)
        ? !!isUnifiedModeAllowed?.(userRef.current, key)
        : isModuleAllowed(userRef.current, key))
    )
    const isCurrent = () => generation === requestGeneration.current && sameScope() && (!extra || extra())
    return { key, owner, isCurrent, sameScope }
  }

  const loadSessions = async () => {
    if (isUnifiedChat
      ? !isUnifiedModeAllowed?.(userRef.current, chatKey)
      : !isModuleAllowed(userRef.current, chatKey)) return
    const { key, isCurrent } = makeGuard()
    historyController.current?.abort()
    const controller = makeAbortController()
    historyController.current = controller
    setHistory(prev => ({ ...prev, loading: true, error: null, actionError: null }))
    try {
      const data = await authFetch(isUnifiedChat ? UNIFIED_SESSIONS_PATH : SESSION_LIST_PATHS[key](50), { signal: controller.signal })
      if (!isCurrent()) return
      const sessions = (Array.isArray(data?.sessions) ? data.sessions : []).filter(session => {
        if (!isUnifiedChat) return true
        const modes = Array.isArray(session.modes) ? session.modes : null
        const mode = session.mode || session.last_mode
        if (modes) return modes.some(candidate => isUnifiedModeAllowed?.(userRef.current, candidate))
        return !mode || !!isUnifiedModeAllowed?.(userRef.current, mode)
      })
      setHistory(prev => isCurrent() ? { ...prev, loading: false, sessions, error: null } : prev)
    } catch (err) {
      if (!isCurrent()) return
      const error = err.message || String(err)
      setHistory(prev => isCurrent() ? { ...prev, loading: false, sessions: [], error } : prev)
    } finally {
      if (historyController.current === controller) historyController.current = null
    }
  }

  const toggleHistory = () => {
    if (historyOpen) { setHistoryOpen(false); return }
    if (isUnifiedChat
      ? !isUnifiedModeAllowed?.(userRef.current, chatKey)
      : !isModuleAllowed(userRef.current, chatKey)) return
    setHistoryOpen(true)
    return loadSessions()
  }

  // Opens a past conversation: fetch its turns first, and only if the scope is
  // still the one that asked, make it the active session for this mode.
  const openConversation = async (conversation) => {
    if ((isUnifiedChat
      ? !isUnifiedModeAllowed?.(userRef.current, chatKey)
      : !isModuleAllowed(userRef.current, chatKey)) || !conversation?.session_id) return
    const id = conversation.session_id
    const ticket = ++openRequest.current
    const { key, owner, isCurrent } = makeGuard(() => ticket === openRequest.current)
    historyController.current?.abort()
    const controller = makeAbortController()
    historyController.current = controller
    try {
      const data = await authFetch(isUnifiedChat ? UNIFIED_SESSION_PATHS.history(id) : HISTORY_PATHS[key](id), { signal: controller.signal })
      if (!isCurrent()) return
      const replay = []
      const turns = isUnifiedChat
        ? (normaliseUnifiedHistory?.(data) || []).filter(turn => turn.mode && isUnifiedModeAllowed?.(userRef.current, turn.mode))
        : normaliseHistory(data)
      for (const turn of turns) {
        const time = formatHistoryTime(turn.createdAt) || now()
        if (turn.question) replay.push({
          id: `${turn.id}-q`, role: 'user', content: turn.question, time,
          ...(isUnifiedChat ? { unified: true, mode: turn.mode } : {}),
        })
        if (turn.answer) replay.push({
          id: `${turn.id}-a`, role: 'assistant',
          content: isUnifiedChat ? (linkUnifiedCitations?.(turn.answer, turn.citations) || turn.answer) : turn.answer,
          time,
          ...(isUnifiedChat ? { unified: true, mode: turn.mode, coverage: turn.coverage, citations: turn.citations, timings: turn.timings } : {}),
        })
      }
      // Switching conversations orphans any reply still in flight for the old one.
      requestGeneration.current += 1
      const thread = isUnifiedChat ? UNIFIED_THREAD_KEY : key
      bumpSend(thread)
      abortSend(thread)
      if (isUnifiedChat) persistUnifiedSessionId?.(owner, id)
      else persistSessionId(key, owner, id)
      setSessionId(id)
      setMessagesFor(thread, replay.length ? replay : [greeting()])
      setTypingByKey(prev => ({ ...prev, [thread]: false }))
      setInputByKey(prev => ({ ...prev, [thread]: '' }))
      setHistoryOpen(false)
      // bring back the fact-checks that were saved for these answers (they fill in a moment after the conversation opens)
      if (factCheck.allowed && replay.length) {
        restoreFactChecks(replay, id, controller.signal).then(found => {
          // isCurrent() cannot be used here: opening a conversation bumps requestGeneration on purpose. A newer open is what invalidates this.
          if (!Object.keys(found).length || ticket !== openRequest.current) return
          setMessagesFor(thread, prev => prev.map(m => (found[m.id] ? { ...m, factCheck: true, factCheckSaved: found[m.id] } : m)))
        })
      }
    } catch (err) {
      if (!isCurrent()) return
      const actionError = `Could not open conversation: ${err.message || String(err)}`
      setHistory(prev => isCurrent() ? { ...prev, actionError } : prev)
    } finally {
      if (historyController.current === controller) historyController.current = null
    }
  }

  const confirmDeleteConversation = async () => {
    const target = pendingDelete
    if (!target || deletingConv || (isUnifiedChat
      ? !isUnifiedModeAllowed?.(userRef.current, chatKey)
      : !isModuleAllowed(userRef.current, chatKey))) return
    const { key, owner, isCurrent, sameScope } = makeGuard()
    setDeletingConv(true)
    let deleteController = null
    try {
      actionController.current?.abort()
      deleteController = makeAbortController()
      actionController.current = deleteController
      await authFetch(isUnifiedChat
        ? UNIFIED_SESSION_PATHS.delete(target.session_id)
        : SESSION_DELETE_PATHS[key](target.session_id), { method: 'DELETE', signal: deleteController.signal })
      if (!isCurrent()) return
      setHistory(prev => isCurrent()
        ? { ...prev, sessions: prev.sessions.filter(s => s.session_id !== target.session_id), actionError: null }
        : prev)
      if (target.session_id === sessionIdRef.current) {
        // Same reset as New chat: the next message starts a fresh session.
        requestGeneration.current += 1
        const thread = isUnifiedChat ? UNIFIED_THREAD_KEY : key
        bumpSend(thread)
        abortSend(thread)
        setSessionId(null)
        if (isUnifiedChat) persistUnifiedSessionId?.(owner, null)
        else persistSessionId(key, owner, null)
        setMessagesFor(thread, [greeting()])
        setTypingByKey(prev => ({ ...prev, [thread]: false }))
      }
      setPendingDelete(prev => (prev?.session_id === target.session_id ? null : prev))
    } catch (err) {
      if (!isCurrent()) return
      const actionError = `Failed to delete conversation: ${err.message || String(err)}`
      setHistory(prev => isCurrent() ? { ...prev, actionError } : prev)
      setPendingDelete(null)
    } finally {
      // Identity-only check: our own success path may have bumped the generation.
      if (sameScope()) setDeletingConv(false)
      if (actionController.current === deleteController) actionController.current = null
    }
  }

  const handleSend = async (textToSend) => {
    const applyFactCheck = factCheckOn.current
    // Captured once so a mode switch mid-request can't misfile the reply
    // into whichever conversation happens to be on screen when it lands.
    const key = chatKey
    const unified = isUnifiedChat
    const mode = unified ? key : null
    const thread = unified ? UNIFIED_THREAD_KEY : key
    const query = textToSend || input
    const allowed = () => (unified
      ? !!isUnifiedModeAllowed?.(userRef.current, mode)
      : isModuleAllowed(userRef.current, key))
    if (!allowed() || !query.trim() || isTyping) return
    const epoch = sendEpoch.current
    const generation = sendGenByKey.current[thread] || 0
    const owner = userId
    // Deliberately no `key === chatKeyRef.current`: the user may switch modes while
    // this runs, and the reply must still land in this mode's thread.
    const isCurrentRequest = () => (
      epoch === sendEpoch.current
      && generation === (sendGenByKey.current[thread] || 0)
      && owner === (userRef.current?.id ?? userRef.current?.user_id ?? null)
      && allowed()
    )
    const updateMessages = updater => setMessagesByKey(previous => {
      if (!isCurrentRequest()) return previous
      return { ...previous, [thread]: updater(previous[thread] || [greeting()]) }
    })

    const controller = makeAbortController()
    abortSend(thread)
    sendControllers.current[thread] = controller
    if (unified) sendModes.current[thread] = mode

    setHistoryOpen(false)
    updateMessages(prev => [...prev, {
      id: Date.now(), role: 'user', content: query, time: now(),
      ...(unified ? { unified: true, mode } : {}),
    }])
    if (!textToSend) setInputByKey(prev => isCurrentRequest() ? { ...prev, [thread]: '' } : prev)
    setTypingByKey(prev => isCurrentRequest() ? { ...prev, [thread]: true } : prev)

    // This drawer is global -- reachable from any page, not just /social-media
    // or /news-media -- so unlike ChatbotPanel.jsx (which lives ON those pages
    // and only needs the route-change ping router.jsx already fires), sending
    // a message here is the only signal that this session is actually talking
    // to a chatbot right now. Both pings are best-effort telemetry: recorded
    // before the real request so "live" and "current module" reflect this
    // question for exactly as long as the backend is working on it, never a
    // reason to block or fail the request that follows.
    const chatbotLabel = unified
      ? (UNIFIED_MODES.find(item => item.key === mode)?.label || mode)
      : (CHAT_MODE_LABEL[key] || key)
    authFetch('/api/auth/sessions/activity', {
      method: 'POST',
      body: JSON.stringify({ module: chatbotLabel, path: `/${key}` }),
      signal: controller.signal,
    }).catch(() => {})
    let activityId = null
    try {
      const recorded = await authFetch('/api/auth/sessions/chat-activity', {
        method: 'POST',
        body: JSON.stringify({ chatbot: chatbotLabel, question: query }),
        signal: controller.signal,
      })
      activityId = recorded?.id ?? null
    } catch {
      // no-op -- telemetry only
    }

    if (!isCurrentRequest()) {
      if (activityId && owner === (userRef.current?.id ?? userRef.current?.user_id ?? null)) {
        authFetch(`/api/auth/sessions/chat-activity/${activityId}/complete`, { method: 'POST' }).catch(() => {})
      }
      if (sendControllers.current[thread] === controller) delete sendControllers.current[thread]
      return
    }

    let requestId = null
    let stopProgress = null
    // The streamed draft of a unified answer lives under this id until the final answer replaces it.
    const answerId = Date.now() + 1
    const withoutDraft = prev => prev.filter(message => message.id !== answerId)
    const showDraft = text => updateMessages(prev => (text
      ? [...withoutDraft(prev), { id: answerId, role: 'assistant', content: text, time: now(), streaming: true, unified: true, mode }]
      : withoutDraft(prev)))
    try {
      // authFetch attaches the bearer token every other authenticated request
      // in the app relies on -- a raw fetch() here had none, so both chat
      // backends' require_user dependency rejected every message with a 401
      // that never reached this catch block's intended message (the social
      // app's {"detail": {"error":..., "detail":...}} error shape isn't a
      // string, so `new Error(data.detail)` printed literally "[object
      // Object]"). authFetch's extractMessage already flattens all three
      // error envelopes the backends use into one readable string.
      const requestSessionId = unified ? readUnifiedSessionId?.(owner) : readSessionId(key, owner)
      if (unified) {
        requestId = createRequestId?.() || `${Date.now()}-${Math.random()}`
        unifiedRequestIds.current[thread] = requestId
        stopProgress = startUnifiedProgress?.({
          authFetch,
          requestId,
          signal: controller.signal,
          onUpdate: payload => {
            if (isCurrentRequest()) setProgressByKey(prev => ({ ...prev, [thread]: payload }))
          },
        })
      }
      const body = unified
        ? { message: query, mode, request_id: requestId }
        : { query }
      if (requestSessionId) body.session_id = requestSessionId
      const data = unified && streamUnifiedTurn
        ? await streamUnifiedTurn(authStream, { payload: body, signal: controller.signal, onText: showDraft })
        : await authFetch(unified ? UNIFIED_TURNS_PATH : CHAT_ENDPOINTS[key], {
          method: 'POST',
          body: JSON.stringify(body),
          signal: controller.signal,
        })
      if (!isCurrentRequest()) return

      if (data.success === false) {
        const detail = data.detail
        throw new Error(
          (typeof detail === 'string' && detail)
          || (typeof detail?.detail === 'string' && detail.detail)
          || (typeof data.error === 'string' && data.error)
          || 'The chat service could not complete the request.'
        )
      }

      if (!isCurrentRequest()) return
      if (data.session_id) {
        if (unified) persistUnifiedSessionId?.(owner, data.session_id)
        else persistSessionId(key, owner, data.session_id)
        // Only steer the header/history controls if the user is still on this
        // mode -- a late reply for a mode they've since left shouldn't yank
        // the session id out from under whichever mode they're looking at.
        setSessionId(previous => (isCurrentRequest() && (unified || key === chatKeyRef.current)) ? data.session_id : previous)
      }

      // Fallbacks in case the backend returns the answer in different field names
      const citations = unified && Array.isArray(data.citations) ? data.citations : []
      const responseText = unified
        ? (linkUnifiedCitations?.(data.answer_markdown, citations) || data.answer_markdown)
        : [data.response, data.reply, data.answer, data.message, data.text]
          .find(value => typeof value === 'string' && value.trim())
          || (typeof data === 'string' ? data : null)
      if (!responseText) throw new Error('The chat service returned an empty or unsupported response.')

      updateMessages(prev => [...withoutDraft(prev), {
        id: answerId, role: 'assistant', content: responseText, time: now(),
        ...(applyFactCheck && !NOT_AN_ANSWER.includes(data.status) ? { factCheck: true, factCheckQuestion: query, factCheckSession: data.session_id || null } : {}),
        ...(unified ? {
          unified: true, mode: data.mode || mode, status: data.status,
          coverage: data.coverage, citations, nextAction: data.next_action, timings: data.timings_ms,
        } : {}),
      }])
    } catch (err) {
      if (!isCurrentRequest()) return
      console.error('Chat API Error:', err)
      updateMessages(prev => [...withoutDraft(prev), {
        id: Date.now() + 1,
        role: 'assistant',
        content: unified
          ? unifiedErrorText(err, `Chat request failed: ${err.message || 'Unexpected error. Please try again.'}`)
          : `Chat request failed: ${err.message || 'Unexpected error. Please try again.'}`,
        time: now(),
      }])
    } finally {
      stopProgress?.()
      if (requestId && unifiedRequestIds.current[thread] === requestId) delete unifiedRequestIds.current[thread]
      setProgressByKey(prev => (prev[thread] ? { ...prev, [thread]: null } : prev))
      if (isCurrentRequest()) {
        setTypingByKey(prev => isCurrentRequest() ? { ...prev, [thread]: false } : prev)
      }
      // Close the "live" marker on success or failure, but never issue an
      // old account's completion request with a newly signed-in token.
      if (activityId && owner === (userRef.current?.id ?? userRef.current?.user_id ?? null)) {
        authFetch(`/api/auth/sessions/chat-activity/${activityId}/complete`, { method: 'POST' }).catch(() => {})
      }
      if (sendControllers.current[thread] === controller) {
        delete sendControllers.current[thread]
        delete sendModes.current[thread]
      }
    }
  }

  const selectMode = modeKey => {
    if (unifiedEnabled) {
      if (isUnifiedModeAllowed?.(userRef.current, modeKey)) {
        setChatKey(modeKey)
        persistUnifiedMode?.(userId, modeKey)
      }
    } else if (isModuleAllowed(userRef.current, modeKey)) setChatKey(modeKey)
  }

  const cancelCurrentRequest = () => {
    const thread = isUnifiedChat ? UNIFIED_THREAD_KEY : chatKey
    bumpSend(thread)
    abortSend(thread)
    delete sendControllers.current[thread]
    delete sendModes.current[thread]
    setTypingByKey(previous => ({ ...previous, [thread]: false }))
    setMessagesFor(thread, previous => [...previous, {
      id: Date.now(), role: 'assistant', content: 'Request cancelled.', time: now(),
    }])
  }

  // Left edge of the content area = right edge of the nav rail, measured from
  // the DOM (the rail's CSS module class contains "sidebar"). New hooks live
  // after every pre-existing one on purpose (floatingChatRace.audit.test.mjs
  // reads hook slots by index).
  const [railWidth, setRailWidth] = useState(64)
  useEffect(() => {
    try { localStorage.removeItem(LEGACY_GEOMETRY_KEY) } catch { /* private mode */ }
  }, [])
  useEffect(() => {
    if (!isOpen || typeof document === 'undefined') return undefined
    const measure = () => {
      if (window.innerWidth < NARROW_PX) { setRailWidth(0); return }
      const rail = document.querySelector('aside[class*="sidebar"]')
      const right = rail ? Math.round(rail.getBoundingClientRect().right) : 64
      setRailWidth(right > 0 ? right : 64)
    }
    measure()
    window.addEventListener('resize', measure)
    return () => window.removeEventListener('resize', measure)
  }, [isOpen])

  // The launcher: a bubble, always present, never covered by the drawer, and
  // draggable anywhere on screen. The click that opens the chat comes from the
  // pointer gesture in useDraggableBubble, not onClick -- see the note there on
  // why a drag ending over the button must not fire it.
  if (!allowedChatModes.length && !unifiedChoices.length) return null

  if (!isOpen) {
    return (
      <button
        type="button"
        className={`fcb-launcher${bubble.dragging ? ' dragging' : ''}`}
        style={bubble.pos ? { left: bubble.pos.left, top: bubble.pos.top, right: 'auto', bottom: 'auto' } : undefined}
        onPointerDown={bubble.onPointerDown}
        onKeyDown={event => {
          if (event.key === 'Enter' || event.key === ' ') {
            event.preventDefault()
            openChat()
          }
        }}
        aria-label="Open INTEL-OPS AI chat (drag to move)"
        title="INTEL-OPS AI chat — drag to move"
      >
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
          <path d="M21 11.5a8.4 8.4 0 0 1-9 8.4 9 9 0 0 1-3.8-.8L3 21l1.9-5.2A8.4 8.4 0 0 1 4 11.5a8.4 8.4 0 0 1 8.5-8.4h.5a8.4 8.4 0 0 1 8 8.4z" />
        </svg>
        <span className="fcb-launcher-pulse" />
      </button>
    )
  }

  const dockIndex = DOCK_STEPS.indexOf(dock)
  const shrink = () => setDock(DOCK_STEPS[Math.max(0, dockIndex - 1)])
  const expand = () => setDock(DOCK_STEPS[Math.min(DOCK_STEPS.length - 1, dockIndex + 1)])
  const collapsed = dock === 'collapsed'

  return (
    <>
    <div
      className="floating-chat-drawer"
      data-dock={dock}
      style={{ '--fcb-rail': `${railWidth}px` }}
      role="dialog"
      aria-label="INTEL-OPS AI chat"
      aria-hidden={collapsed || undefined}
    >
      <div className="fcb-dock-controls">
        <button
          type="button"
          className="fcb-dock-btn"
          onClick={expand}
          disabled={dock === 'full'}
          aria-label="Expand chat"
          title="Expand chat"
        >
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.5" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d="M15 6l-6 6 6 6" /></svg>
        </button>
        <button
          type="button"
          className="fcb-dock-btn"
          onClick={shrink}
          disabled={collapsed}
          aria-label="Shrink chat"
          title="Shrink chat"
        >
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.5" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d="M9 6l6 6-6 6" /></svg>
        </button>
      </div>
      <div className="fcb-header">
        <div className="fcb-header-left">
          <span className="pulse-dot blue" />
          <div>
            <div className="fcb-header-title">INTEL-OPS CHAT</div>
            <div className="fcb-header-sub">
              MULTI-DOMAIN AI ANALYST · {endpoint}
            </div>
          </div>
        </div>
        <div className="fcb-header-actions">
          <button
            className="fcb-action-btn"
            onClick={() => setIsOpen(false)}
            title="Close chat"
          >
            ✕
          </button>
        </div>
      </div>

      <div className="fcb-toolbar">
        <div className="fcb-toolbar-actions">
          <button type="button" className="fcb-tool-btn" onClick={startNewChat} disabled={!canUseChatMode} title="Start a new chat">
            <span aria-hidden="true">＋</span> New chat
          </button>
          <button
            type="button"
            className={`fcb-tool-btn${historyOpen ? ' on' : ''}`}
            onClick={toggleHistory}
            aria-pressed={historyOpen}
            disabled={!canUseChatMode}
            title="Conversation history"
          >
            <ClockIcon /> History
          </button>
        </div>
      </div>

      {!canUseChatMode ? (
        <div className="fcb-messages-list" role="status">
          <p className="fcb-history-note">You do not have approved access to this chat source.</p>
        </div>
      ) : historyOpen ? (
        <div className="fcb-messages-list">
          <div className="fcb-history-domain">
            {(visibleChatModes.find(mode => mode.key === chatKey)?.label || CHAT_MODES.find(mode => mode.key === chatKey)?.label)} history
          </div>

          {history.loading && <p className="fcb-history-note" role="status">Loading conversations…</p>}
          {history.error && (
            <div className="fcb-history-note error" role="alert">
              {history.error}{' '}
              <button type="button" className="fcb-history-retry" onClick={loadSessions}>Retry</button>
            </div>
          )}
          {history.actionError && <p className="fcb-history-note error" role="alert">{history.actionError}</p>}
          {!history.loading && !history.error && !history.sessions.length && (
            <p className="fcb-history-note">No past conversations yet</p>
          )}

          {history.sessions.map(conv => {
            const isCurrentConv = !!sessionId && conv.session_id === sessionId
            const turnCount = Number(conv.turn_count) || 0
            const when = formatHistoryTime(conv.updated_at || conv.created_at)
            return (
              <div key={conv.session_id} className={`fcb-conv${isCurrentConv ? ' current' : ''}`}>
                <div
                  className="fcb-conv-main"
                  role="button"
                  tabIndex={0}
                  title="Open this conversation"
                  onClick={() => openConversation(conv)}
                  onKeyDown={(e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); openConversation(conv) } }}
                >
                  <div className="fcb-history-turn-head">
                    <div className="fcb-history-q">{conv.title || conv.last_question || 'Untitled conversation'}</div>
                    {isCurrentConv && <span className="fcb-conv-current">Current</span>}
                  </div>
                  <div className="fcb-conv-meta">
                    <span>{turnCount} {turnCount === 1 ? 'turn' : 'turns'}</span>
                    {when && <span className="fcb-history-time">{when}</span>}
                  </div>
                  {conv.last_question && <div className="fcb-conv-preview">{conv.last_question}</div>}
                </div>
                <button
                  type="button"
                  className="fcb-conv-delete"
                  aria-label="Delete conversation"
                  title="Delete conversation"
                  onClick={(e) => { e.stopPropagation(); setPendingDelete(conv) }}
                >
                  <TrashIcon />
                </button>
              </div>
            )
          })}
        </div>
      ) : (
        <div className="fcb-messages-list">
          {messages.map(msg => (
            <div key={msg.id} className={`fcb-msg ${msg.role === 'user' ? 'fcb-msg-user' : 'fcb-msg-assistant'}`}>
              {msg.role === 'assistant' && (
                <div className="fcb-avatar" style={{ color: 'var(--blue-electric)', borderColor: 'rgba(37, 99, 235, 0.4)' }}>
                  AI
                </div>
              )}
              {/* min-width: 0 overrides the flex item default of min-width: auto,
                  which would otherwise let a wide GFM table stretch this column to
                  the table's intrinsic width instead of letting MarkdownMessage's
                  overflow-x wrapper scroll inside the bubble. */}
              <div style={{ minWidth: 0 }}>
                <div className="fcb-bubble">
                  {/* This box also posts to /api/query, whose answers now carry
                      markdown citation links - rendering them as plain text would
                      show the raw link syntax. */}
                  {msg.unified
                    ? <div>
                      {msg.role === 'assistant' ? <MarkdownMessage>{msg.content}</MarkdownMessage> : msg.content}
                      <UnifiedSources message={msg} />
                    </div>
                    : (msg.role === 'assistant' ? <MarkdownMessage>{msg.content}</MarkdownMessage> : msg.content)}
                </div>
                {msg.role === 'assistant' && msg.factCheck && !msg.streaming && <FactCheckCard text={msg.content} question={msg.factCheckQuestion} citations={msg.citations} saved={msg.factCheckSaved} sessionId={msg.factCheckSession} />}
                <div className="fcb-msg-meta">
                  <button
                    type="button"
                    className="fcb-msg-copy-btn"
                    onClick={() => copyMessage(msg)}
                    title="Copy message"
                    aria-label="Copy message"
                  >
                    <CopyIcon /> {copiedMessageId === msg.id ? 'Copied!' : 'Copy'}
                  </button>
                  <UnifiedAnswerTiming message={msg} className="fcb-time" />
                  <span className="fcb-time">{msg.time}</span>
                </div>
              </div>
              {msg.role === 'user' && (
                <div className="fcb-avatar" style={{ background: 'var(--blue-electric)', color: '#fff' }}>
                  OP
                </div>
              )}
            </div>
          ))}

          {isTyping && !messages.some(message => message.streaming) && (
            <div className="fcb-msg fcb-msg-assistant">
              <div className="fcb-avatar" style={{ color: 'var(--blue-electric)', borderColor: 'rgba(37, 99, 235, 0.4)' }}>
                AI
              </div>
              <div className="fcb-bubble">
                <div className="cbp-typing-dots">
                  <span style={{ background: 'var(--blue-electric)' }} />
                  <span style={{ background: 'var(--blue-electric)' }} />
                  <span style={{ background: 'var(--blue-electric)' }} />
                  {progress && (
                    <span className="chat-progress">
                      <span role="status" aria-live="polite">{progress.label}</span>
                      {progress.elapsed && <span aria-hidden="true"> · {progress.elapsed}</span>}
                    </span>
                  )}
                </div>
              </div>
            </div>
          )}
          <div ref={messagesEndRef} />
        </div>
      )}

      <div className="fcb-input-bar">
        <div className="fcb-input-box">
          <input
            type="text"
            className="fcb-input"
            placeholder="Ask Intel-Ops AI Chat Assistant..."
            value={input}
            onChange={e => setInput(e.target.value)}
            onKeyDown={e => e.key === 'Enter' && !e.nativeEvent.isComposing && handleSend()}
            disabled={!canUseChatMode || isTyping}
          />
          <div className="fcb-input-foot">
            <ChatModePicker
              modes={visibleChatModes}
              value={chatKey}
              onChange={selectMode}
            />
            <FactCheckSwitch fc={factCheck} />
            <span className="fcb-input-spacer" />
            {isTyping && <button className="fcb-tool-btn" onClick={cancelCurrentRequest}>Cancel</button>}
            <button className="fcb-send-btn" onClick={() => handleSend()} disabled={!canUseChatMode || isTyping}>
              SEND ⏎
            </button>
          </div>
        </div>
      </div>

      <ConfirmAction
        open={!!pendingDelete}
        title="Delete conversation"
        confirmLabel="Delete"
        danger
        busy={deletingConv}
        onConfirm={confirmDeleteConversation}
        onCancel={() => setPendingDelete(null)}
      >
        Delete &ldquo;{pendingDelete?.title || pendingDelete?.last_question || 'this conversation'}&rdquo; and all its turns? This cannot be undone.
      </ConfirmAction>

    </div>
    {collapsed && (
      <div className="fcb-collapsed-tab">
        <svg className="fcb-collapsed-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
          <path d="M21 11.5a8.4 8.4 0 0 1-9 8.4 9 9 0 0 1-3.8-.8L3 21l1.9-5.2A8.4 8.4 0 0 1 4 11.5a8.4 8.4 0 0 1 8.5-8.4h.5a8.4 8.4 0 0 1 8 8.4z" />
        </svg>
        <button type="button" className="fcb-dock-btn" onClick={expand} aria-label="Expand chat" title="Expand chat">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.5" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d="M15 6l-6 6 6 6" /></svg>
        </button>
      </div>
    )}
    </>
  )
}
