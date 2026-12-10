import { useState, useRef, useEffect, useCallback } from 'react';
import { motion, AnimatePresence } from 'framer-motion';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import { useFlight } from '../context/FlightContext';
import { api, API_BASE } from '../lib/api';
import { adsbAuthHeaders } from '../apiBase';
import { useTheme } from '../context/ThemeContext';
import { ActivityPanel, CopyButton } from './ChatActivity';

function SendIcon() {
  return (
    <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.5" strokeLinecap="round" strokeLinejoin="round">
      <polyline points="9 10 4 15 9 20" /><path d="M20 4v7a4 4 0 0 1-4 4H4" />
    </svg>
  );
}

function StopIcon() {
  return (
    <svg width="14" height="14" viewBox="0 0 24 24" fill="currentColor">
      <rect x="4" y="4" width="16" height="16" rx="2" />
    </svg>
  );
}

// Full GFM markdown renderer matching reference screenshots
function AssistantMessage({ text, streaming }) {
  const { isDark } = useTheme();
  const headingText = isDark ? 'text-white' : 'text-slate-900';
  const bodyText = isDark ? 'text-[#d4d4d8]' : 'text-slate-700';
  const mutedText = isDark ? 'text-slate-400' : 'text-slate-500';
  const hairline = isDark ? 'border-white/10' : 'border-slate-200';
  const codeBg = isDark ? 'bg-[#141824] border-[#222e48] text-slate-200' : 'bg-slate-100 border-slate-200 text-slate-800';

  const components = {
    h1: ({ children }) => (
      <h1 className={`text-lg font-bold mt-4 mb-2 pb-1 border-b ${headingText} ${hairline}`}>
        {children}
      </h1>
    ),
    h2: ({ children }) => (
      <h2 className={`text-base font-bold mt-3 mb-1.5 ${headingText}`}>
        {children}
      </h2>
    ),
    h3: ({ children }) => (
      <h3 className={`text-sm font-bold mt-2.5 mb-1 ${isDark ? 'text-slate-200' : 'text-slate-800'}`}>
        {children}
      </h3>
    ),

    p: ({ children }) => (
      <p className={`my-2 text-[14px] sm:text-[14.5px] leading-relaxed ${bodyText}`}>
        {children}
      </p>
    ),

    ul: ({ children }) => (
      <ul className="my-2 pl-2 space-y-1">
        {children}
      </ul>
    ),
    ol: ({ children }) => (
      <ol className={`my-2 pl-5 space-y-1 list-decimal ${bodyText}`}>
        {children}
      </ol>
    ),
    li: ({ children }) => (
      <li className={`text-[14px] leading-relaxed flex items-start gap-2 ${bodyText}`}>
        <span className={`mt-1 flex-shrink-0 text-[11px] ${mutedText}`}>•</span>
        <span className="flex-1">{children}</span>
      </li>
    ),

    strong: ({ children }) => (
      <strong className={`font-bold ${headingText}`}>
        {children}
      </strong>
    ),
    em: ({ children }) => (
      <em className={`italic ${mutedText}`}>
        {children}
      </em>
    ),

    // react-markdown v10 no longer passes `inline`: a code element is a block only when it
    // carries a language class or spans lines; everything else is inline code in a sentence.
    code: ({ className, children }) => {
      const isBlock = /language-/.test(className || '') || String(children).includes('\n');
      return isBlock ? (
        <pre className={`my-3 p-4 rounded-xl overflow-x-auto text-[12px] font-mono leading-relaxed border ${codeBg}`}>
          <code>{children}</code>
        </pre>
      ) : (
        <code className={`px-1.5 py-0.5 rounded-md text-[12.5px] font-mono border ${codeBg}`}>
          {children}
        </code>
      );
    },

    blockquote: ({ children }) => (
      <blockquote className={`border-l-2 border-amber-400/80 pl-4 my-3 italic bg-amber-500/5 py-1 rounded-r ${isDark ? 'text-amber-200/90' : 'text-amber-700'}`}>
        {children}
      </blockquote>
    ),

    hr: () => <hr className={`my-3 ${hairline}`} />,

    table: ({ children }) => (
      <div className={`my-4 overflow-x-auto rounded-xl border ${hairline} ${isDark ? 'bg-[#0d121f]' : 'bg-slate-50'}`}>
        <table className="w-full text-[12px] border-collapse">{children}</table>
      </div>
    ),
    thead: ({ children }) => (
      <thead className={isDark ? 'bg-[#12192b]' : 'bg-slate-100'}>{children}</thead>
    ),
    th: ({ children }) => (
      <th className={`px-4 py-2.5 text-left font-bold text-[11px] tracking-wider uppercase border-b ${isDark ? 'text-slate-300' : 'text-slate-600'} ${hairline}`}>
        {children}
      </th>
    ),
    td: ({ children }) => (
      <td className={`px-4 py-2.5 border-b text-[12.5px] ${isDark ? 'text-slate-300 border-white/5' : 'text-slate-700 border-slate-100'}`}>
        {children}
      </td>
    ),
    tr: ({ children }) => (
      <tr className={`transition-colors ${isDark ? 'hover:bg-white/5' : 'hover:bg-slate-100'}`}>{children}</tr>
    ),
  };

  return (
    <div className={bodyText}>
      <ReactMarkdown remarkPlugins={[remarkGfm]} components={components}>
        {text}
      </ReactMarkdown>
      {streaming && (
        <span className="inline-block w-2 h-4 align-middle rounded-sm bg-[#3b82f6] animate-pulse ml-1" />
      )}
    </div>
  );
}

// Thinking indicator with ANALYSING + 3 bouncing blue dots
function Thinking() {
  const { isDark } = useTheme();
  return (
    <div className="flex items-center gap-2 pl-6 py-2">
      <div className={`text-[11px] font-mono tracking-widest uppercase ${isDark ? 'text-[#555]' : 'text-slate-400'}`}>
        ANALYSING
      </div>
      <div className="flex gap-1 items-center">
        {[0, 1, 2].map(i => (
          <div
            key={i}
            className="w-1 h-1 rounded-full animate-bounce bg-[#3b82f6]"
            style={{ animationDelay: `${i * 0.15}s` }}
          />
        ))}
      </div>
    </div>
  );
}

// Suggested quick queries
const SUGGESTIONS = [
  'How many military aircraft are currently tracked?',
  'Are there any UAVs or drones active right now?',
  'Are there any active anomalies or emergency squawks?',
];

const ACTIVE_CHAT_KEY = 'adsb_active_chat_msgs_v1';
const DRAFT_INPUT_KEY = 'adsb_active_chat_input_v1';

export default function Chatbot({ sessionId = null, initialMessages = null, onSessionSaved }) {
  const { isDark } = useTheme();
  const { flights, selectedFlight, selectFlight } = useFlight();
  const [attachedFlight, setAttachedFlight] = useState(selectedFlight);
  const contextClearedRef = useRef(false);

  useEffect(() => {
    if (!contextClearedRef.current) {
      setAttachedFlight(selectedFlight);
    }
  }, [selectedFlight]);

  const handleClearContext = useCallback((e) => {
    if (e) {
      e.preventDefault();
      e.stopPropagation();
    }
    contextClearedRef.current = true;
    setAttachedFlight(null);
    if (selectFlight) selectFlight(null);
    try {
      const url = new URL(window.location.href);
      if (url.searchParams.has('hex')) {
        url.searchParams.delete('hex');
        window.history.replaceState(window.history.state, '', url.pathname + (url.search ? url.search : '') + url.hash);
      }
    } catch {}
  }, [selectFlight]);

  const selectedLabel = attachedFlight ? (attachedFlight.callsign || attachedFlight.hex) : null;
  const suggestions = selectedLabel
    ? [...SUGGESTIONS.slice(0, 2), `Summarise ${selectedLabel}'s current status`, ...SUGGESTIONS.slice(2)]
    : SUGGESTIONS;

  const [messages, setMessages] = useState(() => {
    if (initialMessages && initialMessages.length > 0) return initialMessages;
    try {
      const saved = sessionStorage.getItem(ACTIVE_CHAT_KEY);
      return saved ? JSON.parse(saved) : [];
    } catch {
      return [];
    }
  });

  const [input, setInput] = useState(() => {
    try {
      return sessionStorage.getItem(DRAFT_INPUT_KEY) || '';
    } catch {
      return '';
    }
  });

  const [thinking, setThinking] = useState(false);
  const [streaming, setStreaming] = useState(false);
  const [savedLabel, setSavedLabel] = useState('');

  const bottomRef = useRef(null);
  const abortRef = useRef(null);
  const streamingIdx = useRef(null);
  const sessionIdRef = useRef(sessionId);
  const latestMessagesRef = useRef(messages);

  useEffect(() => {
    sessionIdRef.current = sessionId;
  }, [sessionId]);

  useEffect(() => {
    latestMessagesRef.current = messages;
    bottomRef.current?.scrollIntoView({ behavior: 'smooth' });
    try {
      if (!sessionId) {
        if (messages && messages.length > 0) {
          sessionStorage.setItem(ACTIVE_CHAT_KEY, JSON.stringify(messages));
        } else {
          sessionStorage.removeItem(ACTIVE_CHAT_KEY);
        }
      }
    } catch {}
  }, [messages, thinking, sessionId]);

  useEffect(() => {
    try {
      if (input) {
        sessionStorage.setItem(DRAFT_INPUT_KEY, input);
      } else {
        sessionStorage.removeItem(DRAFT_INPUT_KEY);
      }
    } catch {}
  }, [input]);

  const stop = useCallback(() => {
    abortRef.current?.abort();
    setThinking(false);
    setStreaming(false);
  }, []);

  // Auto-save conversation to DB after each exchange
  const autoSave = useCallback(async (msgs) => {
    const clean = (msgs || latestMessagesRef.current || []).filter(m => !m.error);
    if (clean.length < 2) return;
    const title = clean.find(m => m.role === 'user')?.text?.slice(0, 60) || 'Untitled';
    try {
      const saveFn = (api.chats.saveSession || api.chats.save).bind(api.chats);
      const data = await saveFn({
        title,
        messages: clean.map(m => ({ role: m.role, content: m.text })),
        session_id: sessionIdRef.current || undefined,
      });
      if (data && data.id) {
        sessionIdRef.current = data.id;
        onSessionSaved?.(data.id);
        setSavedLabel('Saved');
        setTimeout(() => setSavedLabel(''), 1800);
      }
    } catch (e) {
      console.error('Error auto-saving chat session:', e);
    }
  }, [onSessionSaved]);

  const send = useCallback(async (text) => {
    const userMsg = (text || input).trim();
    if (!userMsg || thinking || streaming) return;
    setInput('');
    try { sessionStorage.removeItem(DRAFT_INPUT_KEY); } catch {}

    const historySnapshot = messages.filter(m => !m.error).map(m => ({ role: m.role, content: m.text }));
    const updatedMessages = [...messages, { role: 'user', text: userMsg }];

    setMessages(updatedMessages);
    setThinking(true);

    const ctrl = new AbortController();
    abortRef.current = ctrl;

    let assistantAccumulated = '';
    let assistantErrored = false;

    // Check if user is asking about a specific flight (callsign/hex) that differs from the attached flight
    let hexToSend = contextClearedRef.current ? null : (attachedFlight?.hex ?? null);
    const words = userMsg.toUpperCase().split(/[^A-Z0-9]+/);
    if (hexToSend) {
      const curCallsign = String(attachedFlight?.callsign || '').toUpperCase();
      const curHex = String(attachedFlight?.hex || '').toUpperCase();
      const mentionsCurrent = (curCallsign && words.includes(curCallsign)) || (curHex && words.includes(curHex));
      const mentionsOther = words.some(w => w.length >= 4 && w.length <= 8 && /[A-Z]/.test(w) && /[0-9]/.test(w) && w !== curCallsign && w !== curHex);
      if (!mentionsCurrent && mentionsOther) {
        hexToSend = null;
      }
    }

    try {
      const res = await fetch(`${API_BASE}/chat`, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          ...adsbAuthHeaders(),
        },
        signal: ctrl.signal,
        body: JSON.stringify({
          message: userMsg,
          selected_hex: hexToSend,
          history: historySnapshot,
        }),
      });

      if (!res.ok) throw new Error(`HTTP ${res.status}`);

      setThinking(false);
      setStreaming(true);

      setMessages(prev => {
        streamingIdx.current = prev.length;
        return [...prev, { role: 'assistant', text: '', progress: [], startedAt: Date.now() }];
      });

      const reader = res.body.getReader();
      const decoder = new TextDecoder();
      let buffer = '';

      while (true) {
        const { done, value } = await reader.read();
        if (done) break;

        buffer += decoder.decode(value, { stream: true });
        const lines = buffer.split('\n');
        buffer = lines.pop() ?? '';

        for (const line of lines) {
          if (!line.startsWith('data: ')) continue;
          const raw = line.slice(6).trim();
          if (raw === '[DONE]') break;

          try {
            const parsed = JSON.parse(raw);
            if (parsed.progress) {
              // Live activity from the agent pipeline (names/timings only), shown above the answer.
              setMessages(prev => {
                const next = [...prev];
                const cur = next[streamingIdx.current];
                if (cur) next[streamingIdx.current] = { ...cur, progress: [...(cur.progress || []), parsed.progress] };
                return next;
              });
              continue;
            }
            if (parsed.error) {
              assistantErrored = true;
              assistantAccumulated = `Error reaching analysis engine: ${parsed.error}`;
              setMessages(prev => {
                const next = [...prev];
                next[streamingIdx.current] = {
                  ...next[streamingIdx.current],
                  role: 'assistant',
                  text: assistantAccumulated,
                  error: true,
                  finishedAt: Date.now(),
                };
                return next;
              });
              break;
            }
            const token = parsed.choices?.[0]?.delta?.content;
            if (token) {
              assistantAccumulated += token;
              setMessages(prev => {
                const next = [...prev];
                next[streamingIdx.current] = {
                  ...next[streamingIdx.current],
                  text: assistantAccumulated,
                  finishedAt: next[streamingIdx.current]?.finishedAt || Date.now(),
                };
                return next;
              });
            }
          } catch {
            // skip malformed chunk
          }
        }
      }
    } catch (err) {
      if (err.name !== 'AbortError') {
        assistantErrored = true;
        assistantAccumulated = `Connection error: ${err.message}`;
        setMessages(prev => [
          ...prev,
          { role: 'assistant', text: assistantAccumulated, error: true },
        ]);
      }
    } finally {
      setThinking(false);
      setStreaming(false);
      abortRef.current = null;
      if (assistantAccumulated && !assistantErrored && !ctrl.signal.aborted) {
        const finalConversation = [...updatedMessages, { role: 'assistant', text: assistantAccumulated, error: assistantErrored }];
        autoSave(finalConversation);
      }
    }
  }, [input, messages, selectedFlight, thinking, streaming, autoSave]);

  const handleKey = useCallback((e) => {
    if (e.isComposing || e.nativeEvent?.isComposing) return;
    if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); send(); }
  }, [send]);

  const hasMessages = messages.length > 0;
  const busy = thinking || streaming;

  return (
    <div className="flex flex-col h-full w-full max-w-4xl mx-auto">

      {/* ── Message list ── */}
      <div className={`flex-1 overflow-y-auto custom-scrollbar px-2 sm:px-4 pt-4 pb-6 space-y-6 ${hasMessages ? '' : 'hidden h-0'}`}>
        {messages.map((msg, i) => (
          <motion.div
            key={i}
            initial={{ opacity: 0, y: 16 }}
            animate={{ opacity: 1, y: 0 }}
            transition={{ duration: 0.25 }}
            className={`flex flex-col ${msg.role === 'user' ? 'items-end' : 'items-start'}`}
          >
            {msg.role === 'user' ? (
              <>
              <div
                className="px-6 py-3 rounded-2xl text-[14px] sm:text-[15px] font-medium shadow-xl border max-w-[80%]"
                style={isDark ? {
                  backgroundColor: '#16223A',
                  borderColor: '#2A3B5C',
                  color: '#ffffff',
                } : {
                  backgroundColor: '#eff6ff',
                  borderColor: '#bfdbfe',
                  color: '#1e3a8a',
                }}
              >
                {msg.text}
              </div>
              <CopyButton text={msg.text} label="Copy query" className="mt-1" />
              </>
            ) : (
              <div className="max-w-[90%] pl-6 pr-4 py-2 border-l-2 border-amber-500/40 my-2 w-full">
                <ActivityPanel
                  events={msg.progress}
                  running={streaming && i === streamingIdx.current && !msg.text}
                  startedAt={msg.startedAt}
                  finishedAt={msg.finishedAt}
                />
                {msg.error ? (
                  <div className="text-[13px] px-4 py-2.5 rounded-lg border text-red-400 border-red-500/30 bg-red-500/10">
                    {msg.text}
                  </div>
                ) : (
                  <>
                    {/* While the activity panel is live it is the progress indicator; no bare cursor. */}
                    {(msg.text || !(streaming && i === streamingIdx.current)) && (
                      <AssistantMessage
                        text={msg.text}
                        streaming={streaming && i === streamingIdx.current}
                      />
                    )}
                    {msg.text && !(streaming && i === streamingIdx.current) && (
                      <CopyButton text={msg.text} label="Copy answer" className="mt-2 -ml-2" />
                    )}
                  </>
                )}
              </div>
            )}
          </motion.div>
        ))}

        {thinking && (
          <motion.div initial={{ opacity: 0 }} animate={{ opacity: 1 }} className="flex items-start">
            <Thinking />
          </motion.div>
        )}

        <div ref={bottomRef} />
      </div>

      {/* ── Hero / Input area ── */}
      <div className={`flex flex-col items-center transition-all duration-500 ${hasMessages ? 'pb-4 pt-2' : 'flex-1 justify-center'}`}>

        {/* Title — only when empty */}
        <AnimatePresence>
          {!hasMessages && (
            <motion.div
              initial={{ opacity: 0, scale: 0.96 }}
              animate={{ opacity: 1, scale: 1 }}
              exit={{ opacity: 0, y: -20 }}
              transition={{ duration: 0.3 }}
              className="text-center mb-8"
            >
              <h1 className={`text-2xl sm:text-3xl md:text-4xl font-semibold tracking-tight flex items-center justify-center gap-2.5 font-sans ${isDark ? 'text-white' : 'text-slate-900'}`}>
                <span>Intelligence</span>
                <span className="w-2.5 h-2.5 rounded-full bg-[#22c55e] mt-1 shadow-[0_0_12px_#22c55e] inline-block" />
              </h1>
              <p className={`mt-2 text-[10.5px] sm:text-[11.5px] tracking-[0.2em] uppercase font-sans font-medium ${isDark ? 'text-slate-400' : 'text-slate-500'}`}>
                FLIGHT ANALYST · {flights.length} AIRCRAFT LIVE
              </p>
            </motion.div>
          )}
        </AnimatePresence>

        {/* Context badge — shows when an aircraft is attached */}
        <AnimatePresence>
          {attachedFlight && (
            <motion.div
              initial={{ opacity: 0, y: 6 }}
              animate={{ opacity: 1, y: 0 }}
              exit={{ opacity: 0, y: 6 }}
              className="mb-3 flex items-center gap-2 px-3.5 py-1.5 rounded-full border text-[11px] font-sans tracking-wider bg-blue-500/10 border-blue-500/30 text-blue-400"
            >
              <div className="w-1.5 h-1.5 rounded-full bg-blue-400 animate-pulse" />
              <span>CONTEXT: {attachedFlight.callsign || attachedFlight.hex} ({attachedFlight.aircraft || 'Military'})</span>
              <button
                type="button"
                onClick={handleClearContext}
                className="ml-1.5 px-2 py-0.5 rounded text-[10px] font-sans font-semibold bg-blue-500/20 hover:bg-red-500/30 hover:text-red-300 text-blue-300 transition-colors cursor-pointer"
                title="Detach aircraft context to ask an independent or general question"
              >
                ✕ Clear
              </button>
            </motion.div>
          )}
        </AnimatePresence>

        {/* Suggestions — only before first message */}
        {!hasMessages && (
          <div className="w-full max-w-3xl mb-8 grid grid-cols-1 sm:grid-cols-2 gap-3 px-2">
            {suggestions.map((s, i) => (
              <button
                key={i}
                onClick={() => send(s)}
                className={`text-left px-6 py-4 rounded-2xl border transition-all text-[13px] sm:text-[13.5px] leading-relaxed cursor-pointer shadow-sm ${
                  isDark
                    ? 'border-white/10 bg-[#0d121f]/70 hover:bg-[#12192b] hover:border-white/20 text-slate-300 hover:text-white'
                    : 'border-slate-200 bg-slate-50 hover:bg-white hover:border-slate-300 text-slate-600 hover:text-slate-900'
                }`}
              >
                {s}
              </button>
            ))}
          </div>
        )}

        {/* Saved toast */}
        {savedLabel && (
          <div className="mb-2 text-[10px] font-sans font-semibold tracking-widest text-emerald-400 animate-pulse">
            ✓ CONVERSATION SAVED
          </div>
        )}

        {/* Input bar */}
        <div className={`w-full transition-all duration-300 px-2 ${hasMessages ? 'max-w-3xl' : 'max-w-3xl'}`}>
          <div
            className={`flex items-center gap-3 px-6 py-3.5 rounded-full border shadow-2xl focus-within:ring-2 focus-within:ring-blue-500/20 transition-all ${
              isDark ? 'border-white/10 bg-[#0c101d] focus-within:border-white/25' : 'border-slate-200 bg-slate-50 focus-within:border-slate-300'
            }`}
          >
            <input
              value={input}
              onChange={e => setInput(e.target.value)}
              onKeyDown={handleKey}
              disabled={busy}
              placeholder={attachedFlight ? `Analyse ${attachedFlight.callsign || attachedFlight.hex}…` : 'Query intelligence…'}
              className={`flex-1 bg-transparent text-[15px] outline-none font-normal ${isDark ? 'text-white placeholder:text-slate-500' : 'text-slate-900 placeholder:text-slate-400'}`}
            />
            <button
              onClick={busy ? stop : () => send()}
              disabled={!busy && !input.trim()}
              className={`w-9 h-9 rounded-xl border flex items-center justify-center transition-all cursor-pointer ${
                busy
                  ? 'bg-red-500/20 text-red-400 border-red-500/40'
                  : (isDark
                      ? 'bg-white/[0.04] border-white/10 text-slate-400 hover:text-white hover:bg-white/10 disabled:opacity-30'
                      : 'bg-white border-slate-200 text-slate-400 hover:text-slate-900 hover:bg-slate-100 disabled:opacity-30')
              }`}
              title={busy ? 'Stop' : 'Send'}
            >
              {busy ? <StopIcon /> : <SendIcon />}
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}
