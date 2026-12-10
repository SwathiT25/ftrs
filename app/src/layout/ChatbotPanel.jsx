import { useState, useRef, useEffect } from 'react'
import { useAuth } from '../auth/AuthContext'
import { isModuleAllowed } from '../auth/modulePermissions'
import MarkdownMessage from '../components/ui/MarkdownMessage'
import ChatModePicker from './ChatModePicker'
import FactCheckSwitch from './factcheck/FactCheckSwitch'
import FactCheckCard from './factcheck/FactCheckCard'
import useFactCheckSwitch, { NOT_AN_ANSWER } from './factcheck/useFactCheckSwitch'
import UnifiedSources, { UnifiedAnswerTiming } from './UnifiedSources'
import { authFetch, authStream } from '../auth/api'
// Shared with the global chat bubble (FloatingChatBox) so the two can never
// disagree about which backend answers a module's chat.
import {
  CHAT_ENDPOINTS, persistSessionId, readSessionId,
  UNIFIED_TURNS_PATH, loadUnifiedCapabilities, getUnifiedModeChoices,
  isUnifiedModeAllowed, createRequestId, readUnifiedSessionId,
  persistUnifiedSessionId, readUnifiedMode, persistUnifiedMode,
  linkUnifiedCitations, streamUnifiedTurn,
  startUnifiedProgress, cancelUnifiedTurn, formatUnifiedProgress, unifiedErrorText,
} from '../data/chatEndpoints'
import { formatTime } from '../lib/dateFormat'

function responseErrorText(value, depth = 0) {
  if (typeof value === 'string') return value.trim()
  if (!value || typeof value !== 'object' || depth >= 4) return ''
  if (Array.isArray(value)) {
    return value.map(item => responseErrorText(item, depth + 1)).filter(Boolean).join('; ')
  }
  for (const key of ['detail', 'msg', 'message', 'error']) {
    const text = responseErrorText(value[key], depth + 1)
    if (text) return text
  }
  return ''
}

export default function ChatbotPanel({ module, children }) {
  const { user } = useAuth()
  const ownerId = user?.id ?? user?.user_id ?? null
  const factCheck = useFactCheckSwitch(user)
  const factCheckOn = useRef(false)   // read when a question is sent, so a toggle mid-answer cannot change that answer
  factCheckOn.current = factCheck.enabled
  const moduleKey = module?.key
  const permissionSignature = `${isModuleAllowed(user, 'news-media')}:${isModuleAllowed(user, 'social-media')}`
  const [messages, setMessages] = useState([{
    id: 1, role: 'assistant',
    content: `INTEL-OPS AI ready. Module context: ${module?.name || 'System'}. How can I assist your analysis?`,
    time: formatTime(new Date(), undefined, { seconds: true }),
  }])
  const [input, setInput] = useState('')
  const [typing, setTyping] = useState(false)
  const [progress, setProgress] = useState(null)
  const [capabilityState, setCapabilityState] = useState(null)
  const unifiedCapabilities = capabilityState?.ownerId === ownerId
    && capabilityState.permissionSignature === permissionSignature
    ? capabilityState.value
    : null
  const [unifiedMode, setUnifiedMode] = useState(() => (
    readUnifiedMode?.(user?.id ?? user?.user_id)
    || (module?.key === 'news-media' ? 'news' : 'social')
  ))

  const [isChatOpen, setIsChatOpen] = useState(false)
  const [isMinimized, setIsMinimized] = useState(false)
  const [position, setPosition] = useState(null)
  const [isDragging, setIsDragging] = useState(false)

  const chatEndRef = useRef(null)
  const requestGeneration = useRef(0)
  const liveScope = useRef(null)
  const userRef = useRef(user)
  userRef.current = user
  const messagesRef = useRef(messages)
  messagesRef.current = messages
  const permissionScope = useRef({ ownerId, permissionSignature })
  const mounted = useRef(false)
  const submitting = useRef(false)
  const resetGeneration = useRef(-1)
  const sendController = useRef(null)
  const unifiedRequestId = useRef(null)
  // Abort the in-flight send and, for a unified turn, cancel it server-side too.
  const abortSend = () => {
    sendController.current?.abort()
    if (unifiedRequestId.current) {
      cancelUnifiedTurn?.(authFetch, unifiedRequestId.current)
      unifiedRequestId.current = null
    }
  }
  const moduleName = module?.name || 'System'
  if (!liveScope.current || liveScope.current.ownerId !== ownerId || liveScope.current.moduleKey !== moduleKey) {
    requestGeneration.current += 1
    submitting.current = false
  }
  liveScope.current = { ownerId, moduleKey }
  const containerRef = useRef(null)
  const dragStartRef = useRef(null)

  const moduleColor = module?.color || 'var(--blue-electric)'

  useEffect(() => {
    mounted.current = true
    return () => {
      mounted.current = false
      requestGeneration.current += 1
      submitting.current = false
      abortSend()
    }
  }, [])

  useEffect(() => () => abortSend(), [ownerId, moduleKey])

  useEffect(() => {
    if (ownerId == null || !loadUnifiedCapabilities) {
      setCapabilityState(null)
      return undefined
    }
    const controller = new AbortController()
    let active = true
    loadUnifiedCapabilities(authFetch, controller.signal).then(capabilities => {
      if (!active || ownerId !== (userRef.current?.id ?? userRef.current?.user_id ?? null)) return
      setCapabilityState({ ownerId, permissionSignature, value: capabilities })
    })
    return () => { active = false; controller.abort() }
  }, [ownerId, permissionSignature])

  const unifiedChoices = getUnifiedModeChoices?.(unifiedCapabilities, user) || []
  const unifiedModeSignature = unifiedChoices.map(choice => choice.key).join('|')
  useEffect(() => {
    const previous = permissionScope.current
    permissionScope.current = { ownerId, permissionSignature }
    if (previous.ownerId !== ownerId || previous.permissionSignature === permissionSignature) return
    abortSend()
    requestGeneration.current += 1
    resetGeneration.current = requestGeneration.current
    submitting.current = false
    setTyping(false)
    persistUnifiedSessionId?.(ownerId, null)
    if (messagesRef.current.some(message => message.unified) || !isModuleAllowed(userRef.current, moduleKey)) {
      setMessages([{
        id: Date.now(), role: 'assistant',
        content: `INTEL-OPS AI ready. Module context: ${moduleName}. How can I assist your analysis?`,
        time: formatTime(new Date(), undefined, { seconds: true }),
      }])
    }
  }, [ownerId, permissionSignature, moduleKey, moduleName])
  useEffect(() => {
    const choices = getUnifiedModeChoices?.(unifiedCapabilities, userRef.current) || []
    if (!choices.length) return
    const preferred = readUnifiedMode?.(ownerId)
    const routeMode = moduleKey === 'news-media' ? 'news' : 'social'
    const next = choices.some(choice => choice.key === preferred)
      ? preferred
      : (choices.some(choice => choice.key === 'hybrid')
        ? 'hybrid'
        : (choices.some(choice => choice.key === routeMode) ? routeMode : choices[0].key))
    setUnifiedMode(next)
    if (preferred !== next) persistUnifiedMode?.(ownerId, next)
  }, [ownerId, moduleKey, unifiedModeSignature, unifiedCapabilities])

  // Reset chat state when active module changes
  useEffect(() => {
    resetGeneration.current = requestGeneration.current
    setMessages([{
      id: 1, role: 'assistant',
      content: `INTEL-OPS AI ready. Module context: ${moduleName}. How can I assist your analysis?`,
      time: formatTime(new Date(), undefined, { seconds: true }),
    }])
    setInput('')
    setTyping(false)
    setIsChatOpen(false)
    setIsMinimized(false)
    setPosition(null)
  }, [moduleKey, moduleName, ownerId])

  // Scroll to bottom when messages change or chat is toggled/expanded
  useEffect(() => {
    if (isChatOpen && !isMinimized) {
      chatEndRef.current?.scrollIntoView({ behavior: 'smooth' })
    }
  }, [messages, isChatOpen, isMinimized])

  const sendMessage = async () => {
    const applyFactCheck = factCheckOn.current
    const query = input.trim()
    const endpoint = CHAT_ENDPOINTS[module?.key]
    const useUnified = unifiedCapabilities?.enabled === true
      && (getUnifiedModeChoices?.(unifiedCapabilities, user) || []).some(choice => choice.key === unifiedMode)
      && isUnifiedModeAllowed?.(user, unifiedMode)
    if (!query || (!endpoint && !useUnified) || (!useUnified && !isModuleAllowed(user, moduleKey))
      || ownerId === null || !mounted.current || submitting.current || typing
      || ownerId !== liveScope.current.ownerId || moduleKey !== liveScope.current.moduleKey
      || resetGeneration.current !== requestGeneration.current) return
    const generation = requestGeneration.current
    const isCurrent = () => mounted.current && generation === requestGeneration.current
      && ownerId === liveScope.current.ownerId && moduleKey === liveScope.current.moduleKey
      && (useUnified
        ? !!isUnifiedModeAllowed?.(userRef.current, unifiedMode)
        : isModuleAllowed(userRef.current, moduleKey))
    submitting.current = true
    const controller = new AbortController()
    abortSend()
    sendController.current = controller
    setProgress(null)

    const userMsg = {
      id: Date.now(), role: 'user', content: query,
      time: formatTime(new Date(), undefined, { seconds: true }),
      ...(useUnified ? { unified: true, mode: unifiedMode } : {}),
    }
    setMessages(prev => isCurrent() ? [...prev, userMsg] : prev)
    setInput(prev => isCurrent() ? '' : prev)
    setTyping(prev => isCurrent() ? true : prev)

    // Recorded BEFORE the actual chat call (not after) so this question
    // counts as "live" on the tracking dashboard for exactly as long as the
    // RAG pipeline is genuinely working on it -- not just at the instant it
    // finishes. Best-effort: a failure here must never block the real chat
    // request that follows.
    let activityId = null
    try {
      if (!isCurrent()) return
      const recorded = await authFetch('/api/auth/sessions/chat-activity', {
        method: 'POST',
        body: JSON.stringify({ chatbot: module?.name || 'Unknown', question: query }),
        signal: controller.signal,
      })
      activityId = recorded?.id ?? null
    } catch {
      // no-op -- telemetry only
    }

    if (!isCurrent()) {
      if (activityId && ownerId === (userRef.current?.id ?? userRef.current?.user_id ?? null)) {
        authFetch(`/api/auth/sessions/chat-activity/${activityId}/complete`, { method: 'POST' }).catch(() => {})
      }
      if (sendController.current === controller) sendController.current = null
      return
    }

    let requestId = null
    let stopProgress = null
    // The streamed draft of a unified answer lives under this id until the final answer replaces it.
    const answerId = Date.now() + 1
    const withoutDraft = prev => prev.filter(message => message.id !== answerId)
    const showDraft = text => setMessages(prev => {
      if (!isCurrent()) return prev
      return text
        ? [...withoutDraft(prev), {
          id: answerId, role: 'assistant', content: text, streaming: true, unified: true, mode: unifiedMode,
          time: formatTime(new Date(), undefined, { seconds: true }),
        }]
        : withoutDraft(prev)
    })
    try {
      const requestSessionId = useUnified ? readUnifiedSessionId?.(ownerId) : readSessionId(moduleKey, ownerId)
      if (useUnified) {
        requestId = createRequestId?.() || `${Date.now()}-${Math.random()}`
        unifiedRequestId.current = requestId
        stopProgress = startUnifiedProgress?.({
          authFetch,
          requestId,
          signal: controller.signal,
          onUpdate: update => { if (isCurrent()) setProgress(update) },
        })
      }
      const payload = useUnified
        ? { message: query, mode: unifiedMode, request_id: requestId }
        : { query }
      if (requestSessionId) payload.session_id = requestSessionId

      // authFetch, not a raw fetch() -- both /api/chat and /api/query sit
      // behind require_user, so a request with no bearer token got 401'd
      // every single time (see FloatingChatBox.jsx's identical fix for the
      // same bug). authFetch also flattens the three different error-body
      // shapes the two backends use into one readable message.
      if (!isCurrent()) return
      const data = useUnified && streamUnifiedTurn
        ? await streamUnifiedTurn(authStream, { payload, signal: controller.signal, onText: showDraft })
        : await authFetch(useUnified ? UNIFIED_TURNS_PATH : endpoint, {
          method: 'POST',
          body: JSON.stringify(payload),
          signal: controller.signal,
        })
      if (!isCurrent()) return

      if (data?.success === false) {
        throw new Error(responseErrorText(data) || 'Query failed')
      }

      if (data?.session_id) {
        if (useUnified) persistUnifiedSessionId?.(ownerId, data.session_id)
        else persistSessionId(moduleKey, ownerId, data.session_id)
      }

      const citations = useUnified && Array.isArray(data?.citations) ? data.citations : []
      const answer = useUnified
        ? (linkUnifiedCitations?.(data?.answer_markdown, citations) || data?.answer_markdown)
        : [data?.answer, data?.response, data?.reply, data?.message].find(value => typeof value === 'string' && value.trim())
      if (!answer) throw new Error('Backend returned no answer')

      setMessages(prev => isCurrent() ? [...withoutDraft(prev), {
        id: answerId, role: 'assistant',
        content: answer,
        ...(applyFactCheck && !NOT_AN_ANSWER.includes(data?.status) ? { factCheck: true, factCheckQuestion: query, factCheckSession: data?.session_id || null } : {}),
        time: formatTime(new Date(), undefined, { seconds: true }),
        ...(useUnified ? {
          unified: true, mode: data?.mode || unifiedMode, status: data?.status,
          coverage: data?.coverage, citations, nextAction: data?.next_action, timings: data?.timings_ms,
        } : {}),
      }] : prev)
    } catch (error) {
      if (!isCurrent()) return
      setMessages(prev => isCurrent() ? [...withoutDraft(prev), {
        id: Date.now() + 1,
        role: 'assistant',
        content: useUnified && unifiedErrorText?.(error, null)
          ? unifiedErrorText(error, null)
          : `Backend error: ${responseErrorText(error) || 'Request failed'}`,
        time: formatTime(new Date(), undefined, { seconds: true }),
      }] : prev)
    } finally {
      stopProgress?.()
      if (requestId && unifiedRequestId.current === requestId) unifiedRequestId.current = null
      setProgress(null)
      if (sendController.current === controller) sendController.current = null
      if (isCurrent()) {
        submitting.current = false
        setTyping(prev => isCurrent() ? false : prev)
      }
      // Closes out the "live" marker above regardless of how the request
      // ended -- "still processing" is what "live" means, not "got a good
      // answer", so an error clears it exactly the same way success does.
      if (activityId && isCurrent()) {
        authFetch(`/api/auth/sessions/chat-activity/${activityId}/complete`, { method: 'POST' }).catch(() => {})
      }
    }
  }

  const cancelMessage = () => {
    requestGeneration.current += 1
    resetGeneration.current = requestGeneration.current
    abortSend()
    sendController.current = null
    submitting.current = false
    setTyping(false)
    setProgress(null)
  }

  const endpoint = CHAT_ENDPOINTS[module?.key]
  const useUnified = unifiedCapabilities?.enabled === true && unifiedChoices.length > 0
  const selectedUnifiedAllowed = unifiedChoices.some(choice => choice.key === unifiedMode)
  const legacyAllowed = isModuleAllowed(user, moduleKey)
  const activeEndpoint = useUnified
    ? (selectedUnifiedAllowed ? UNIFIED_TURNS_PATH : null)
    : (legacyAllowed ? endpoint : null)

  // Draggable boundaries checking
  const handlePointerDown = (e) => {
    if (e.target.closest('button')) return

    const container = containerRef.current
    const parent = container?.parentElement
    if (!container || !parent) return

    const rect = container.getBoundingClientRect()
    e.preventDefault()
    const parentRect = parent.getBoundingClientRect()
    setIsDragging(true)

    dragStartRef.current = { parentRect, width: rect.width, height: isMinimized ? 48 : rect.height, offsetX: e.clientX - rect.left, offsetY: e.clientY - rect.top }
  }

  useEffect(() => {
    if (!isDragging) return undefined
    const move = event => {
      const drag = dragStartRef.current
      if (!drag) return
      const parentRect = containerRef.current?.parentElement?.getBoundingClientRect() || drag.parentRect
      const maxX = Math.max(10, parentRect.width - drag.width - 10)
      const maxY = Math.max(10, parentRect.height - drag.height - 10)
      setPosition({
        x: Math.max(10, Math.min(maxX, event.clientX - parentRect.left - drag.offsetX)),
        y: Math.max(10, Math.min(maxY, event.clientY - parentRect.top - drag.offsetY)),
      })
    }
    const end = () => { dragStartRef.current = null; setIsDragging(false) }
    window.addEventListener('pointermove', move)
    window.addEventListener('pointerup', end)
    window.addEventListener('pointercancel', end)
    return () => {
      window.removeEventListener('pointermove', move)
      window.removeEventListener('pointerup', end)
      window.removeEventListener('pointercancel', end)
    }
  }, [isDragging])

  useEffect(() => {
    const clampPosition = () => {
      const parent = containerRef.current?.parentElement
      const container = containerRef.current
      if (!parent || !container) return
      const parentRect = parent.getBoundingClientRect()
      const panelRect = container.getBoundingClientRect()
      setPosition(prev => prev && ({
        x: Math.max(10, Math.min(parentRect.width - panelRect.width - 10, prev.x)),
        y: Math.max(10, Math.min(parentRect.height - (isMinimized ? 48 : panelRect.height) - 10, prev.y)),
      }))
    }
    window.addEventListener('resize', clampPosition)
    return () => window.removeEventListener('resize', clampPosition)
  }, [isMinimized])

  const containerStyle = position
    ? {
        left: `${position.x}px`,
        top: `${position.y}px`,
        bottom: 'auto',
        right: 'auto',
        borderColor: moduleColor + '40',
        boxShadow: isDragging
          ? `0 15px 35px rgba(0, 0, 0, 0.3), 0 0 30px ${moduleColor}33`
          : `0 10px 25px rgba(0, 0, 0, 0.2), 0 0 20px ${moduleColor}22`
      }
    : {
        bottom: '20px',
        right: '20px',
        borderColor: moduleColor + '40',
        boxShadow: `0 10px 25px rgba(0, 0, 0, 0.2), 0 0 20px ${moduleColor}22`
      }

  return (
    <div className="cbp-panel">
      <div className="cbp-tab-bar">
        <button className="cbp-tab active" style={{ cursor: 'default' }}>
          <span className="cbp-tab-icon">▣</span> Dashboard
        </button>
        <button className={`cbp-tab${isChatOpen ? ' active' : ''}`}
          onClick={() => setIsChatOpen(!isChatOpen)}
          style={isChatOpen ? { borderBottomColor: moduleColor } : {}}>
          <span className="cbp-tab-icon">◎</span> AI Chatbot {isChatOpen ? '(ON)' : '(OFF)'}
        </button>
        <div className="cbp-tab-spacer" />
        <div className="cbp-tab-status" onClick={() => setIsChatOpen(true)} style={{ cursor: 'pointer' }} title="Click to open chatbot">
          <span aria-hidden="true">◎</span>
          <span className="cbp-tab-status-text">AI CHAT</span>
        </div>
      </div>

      <div className="cbp-content" style={{ position: 'relative' }}>
        <div className="cbp-dashboard-area">{children}</div>

        {isChatOpen && (
          <div
            ref={containerRef}
            style={containerStyle}
            className={`cbp-floating-chat${isMinimized ? ' minimized' : ''}${isDragging ? ' dragging' : ''}`}
          >
            {/* Draggable Header */}
            <div className="cbp-chat-header" onPointerDown={handlePointerDown}>
              <div className="cbp-chat-header-left">
                <span className="cbp-drag-handle" title="Drag handle">⋮⋮</span>
                <span className="pulse-dot" style={{ backgroundColor: moduleColor, boxShadow: `0 0 8px ${moduleColor}` }} />
                <div>
                  <div className="cbp-chat-title" style={{ lineHeight: 1.1 }}>{module?.name || 'System'} Assistant</div>
                  <div style={{ fontFamily: 'var(--font-mono)', fontSize: '8px', color: 'var(--text-muted)', fontWeight: 600, marginTop: '2px', letterSpacing: '0.05em' }}>
                    {endpoint ? `${moduleName} corpus` : `${moduleName} chat is not configured`}
                  </div>
                </div>
              </div>
              <div className="cbp-chat-header-actions">
                <button
                  onClick={() => setIsMinimized(!isMinimized)}
                  title={isMinimized ? "Expand Chat" : "Minimize Chat"}
                >
                  {isMinimized ? '▢' : '—'}
                </button>
                <button
                  onClick={() => setIsChatOpen(false)}
                  title="Close Chat"
                >
                  ✕
                </button>
              </div>
            </div>

            {!isMinimized && (
              <>
                {/* Keep the module chat honest: only configured backend routes are actionable. */}
                <div style={{
                  background: activeEndpoint ? 'color-mix(in srgb, var(--cyan) 8%, var(--bg-surface))' : 'color-mix(in srgb, var(--amber) 8%, var(--bg-surface))',
                  borderBottom: `1px solid ${activeEndpoint ? 'rgba(6, 182, 212, 0.2)' : 'rgba(217, 119, 6, 0.2)'}`,
                  color: activeEndpoint ? 'var(--cyan)' : 'var(--amber)',
                  fontFamily: 'var(--font-mono)',
                  fontSize: '9px',
                  fontWeight: 700,
                  padding: '6px 12px',
                  display: 'flex',
                  alignItems: 'center',
                  gap: '6px',
                  letterSpacing: '0.04em'
                }}>
                  <span aria-hidden="true" style={{ fontSize: '10px' }}>{activeEndpoint ? '◎' : '⚠'}</span>
                  <span>{activeEndpoint ? `SOURCE: ${useUnified ? `${unifiedMode.toUpperCase()} unified` : `${moduleName} corpus`} · availability not verified` : 'CHAT IS NOT CONFIGURED FOR THIS MODULE'}</span>
                </div>

                <div className="cbp-messages">
                  {messages.map(msg => (
                    <div key={msg.id} className={`cbp-msg-row ${msg.role === 'user' ? 'cbp-msg-user' : 'cbp-msg-assistant'}`}>
                      {msg.role === 'assistant' && (
                        <div className="cbp-avatar" style={{ borderColor: moduleColor + '60', color: moduleColor }}>AI</div>
                      )}
                      <div className="cbp-bubble">
                        <div className="cbp-bubble-content">
                          {/* Assistant answers are markdown carrying linkified `[n]`
                              citation markers; the user's own text is shown verbatim. */}
                          {msg.role === 'assistant'
                            ? <MarkdownMessage>{msg.content}</MarkdownMessage>
                            : msg.content}
                          {msg.unified && <UnifiedSources message={msg} />}
                        </div>
                        {msg.role === 'assistant' && msg.factCheck && !msg.streaming && <FactCheckCard text={msg.content} question={msg.factCheckQuestion} citations={msg.citations} saved={msg.factCheckSaved} sessionId={msg.factCheckSession} />}
                        <div className="cbp-bubble-time">
                          {msg.unified && <UnifiedAnswerTiming message={msg} />}
                          {msg.time}
                        </div>
                      </div>
                      {msg.role === 'user' && (
                        <div className="cbp-avatar cbp-avatar-user">OP</div>
                      )}
                    </div>
                  ))}
                  {typing && !messages.some(message => message.streaming) && (
                    <div className="cbp-msg-row cbp-msg-assistant">
                      <div className="cbp-avatar" style={{ borderColor: moduleColor + '60', color: moduleColor }}>AI</div>
                      <div className="cbp-bubble">
                        <div className="cbp-bubble-content">
                          <div className="cbp-typing-dots">
                            <span style={{ background: moduleColor }} />
                            <span style={{ background: moduleColor }} />
                            <span style={{ background: moduleColor }} />
                            {formatUnifiedProgress?.(progress) && (
                              <span className="chat-progress">
                                <span role="status" aria-live="polite">{progress.label}</span>
                                {formatUnifiedProgress(progress).elapsed && <span aria-hidden="true"> · {formatUnifiedProgress(progress).elapsed}</span>}
                              </span>
                            )}
                          </div>
                        </div>
                      </div>
                    </div>
                  )}
                  <div ref={chatEndRef} />
                </div>

                <div className="cbp-input-area">
                  <div className="cbp-input-wrapper">
                    <div className="cbp-input-row">
                      <span className="cbp-input-prompt" style={{ color: moduleColor }}>{'>'}</span>
                      <input
                        className="cbp-chat-input"
                        value={input}
                        onChange={e => setInput(e.target.value)}
                        onKeyDown={e => e.key === 'Enter' && !e.nativeEvent.isComposing && sendMessage()}
                        disabled={!activeEndpoint || typing}
                        placeholder={activeEndpoint ? `Query ${module?.name || 'intelligence'} data...` : 'Backend chat unavailable for this module'}
                      />
                    </div>
                    <div className="cbp-input-foot">
                      {useUnified && (
                        <ChatModePicker
                          modes={unifiedChoices}
                          value={unifiedMode}
                          onChange={key => {
                            if (!unifiedChoices.some(choice => choice.key === key)) return
                            setUnifiedMode(key)
                            persistUnifiedMode?.(ownerId, key)
                          }}
                        />
                      )}
                      <FactCheckSwitch fc={factCheck} />
                      <span className="fcb-input-spacer" />
                      {typing && <button className="cbp-send-btn" onClick={cancelMessage}>CANCEL</button>}
                      <button className="cbp-send-btn" onClick={sendMessage} disabled={!activeEndpoint || typing} style={{ borderColor: moduleColor + '50', color: moduleColor }}>
                        ⏎ SEND
                      </button>
                    </div>
                  </div>
                </div>
              </>
            )}
          </div>
        )}
      </div>
    </div>
  )
}
