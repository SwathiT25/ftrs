import { useState, useEffect, useCallback } from 'react';
import Chatbot from '../components/Chatbot';
import StatusBar from '../components/StatusBar';
import { api } from '../lib/api';
import { useTheme } from '../context/ThemeContext';

function PlusIcon() {
  return (
    <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.5" strokeLinecap="round">
      <line x1="12" y1="5" x2="12" y2="19" /><line x1="5" y1="12" x2="19" y2="12" />
    </svg>
  );
}

function TrashIcon() {
  return (
    <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.5" strokeLinecap="round">
      <polyline points="3 6 5 6 21 6" /><path d="M19 6l-1 14H6L5 6" /><path d="M10 11v6m4-6v6" />
    </svg>
  );
}

function ChatIcon() {
  return (
    <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round">
      <path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z" />
    </svg>
  );
}

function timeAgo(dateStr) {
  const diff = (Date.now() - new Date(dateStr).getTime()) / 1000;
  if (diff < 60)   return 'just now';
  if (diff < 3600) return `${Math.floor(diff / 60)}m ago`;
  if (diff < 86400) return `${Math.floor(diff / 3600)}h ago`;
  return `${Math.floor(diff / 86400)}d ago`;
}

export default function ChatPage() {
  const { isDark } = useTheme();
  const [sessions, setSessions] = useState([]);
  const [activeId, setActiveId]   = useState(null);   // current session DB id
  const [chatKey, setChatKey]     = useState(0);       // force remount on new chat
  const [initialMessages, setInitialMessages] = useState(null);
  const [sidebarOpen] = useState(true);
  const [deleteError, setDeleteError] = useState(null);

  const loadSessions = useCallback(async () => {
    try {
      const data = await api.chats.getAll();
      if (Array.isArray(data)) setSessions(data);
    } catch {}
  }, []);

  useEffect(() => { loadSessions(); }, [loadSessions]);

  const handleNewChat = () => {
    try {
      sessionStorage.removeItem('adsb_active_chat_msgs_v1');
      sessionStorage.removeItem('adsb_active_chat_input_v1');
    } catch {}
    setActiveId(null);
    setInitialMessages(null);
    setChatKey(k => k + 1);
  };

  const handleLoadSession = async (id) => {
    try {
      const session = await api.chats.getById(id);
      if (!session) return;
      const msgs = (session.messages || []).map(m => ({ role: m.role, text: m.content }));
      setActiveId(id);
      setInitialMessages(msgs);
      setChatKey(k => k + 1);
    } catch {}
  };

  const handleDelete = async (e, id) => {
    e.stopPropagation();
    setDeleteError(null);
    try { await api.chats.delete(id); } catch (err) {
      setDeleteError(err.message || 'Could not delete the conversation.');
      return;
    }
    if (activeId === id) handleNewChat();
    setSessions(s => s.filter(x => x.id !== id));
  };

  const handleSessionSaved = (id) => {
    setActiveId(id);
    loadSessions();
  };

  return (
    <div className={`flex-1 flex flex-col overflow-hidden min-h-0 ${isDark ? 'bg-[#060814] text-slate-100' : 'bg-white text-slate-900'}`}>
      {deleteError && <div role="alert" className="px-4 py-2 text-xs text-red-300 bg-red-950/40">{deleteError}</div>}
      <div className="flex-1 flex overflow-hidden min-h-0 relative">
        {/* ── Conversations Sidebar ── */}
        {sidebarOpen && (
          <aside className={`w-64 flex-shrink-0 flex flex-col border-r overflow-hidden select-none z-10 ${
            isDark ? 'bg-[#060814] border-[#16223A]' : 'bg-white border-slate-200'
          }`}>
            {/* Header */}
            <div className={`flex items-center justify-between px-4 py-4 border-b ${isDark ? 'border-[#16223A]' : 'border-slate-200'}`}>
              <span className={`text-[11px] font-sans font-semibold tracking-[0.15em] uppercase ${isDark ? 'text-slate-400' : 'text-slate-500'}`}>
                CONVERSATIONS
              </span>
              <button
                onClick={handleNewChat}
                className="flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg text-[10px] font-sans font-semibold transition-all bg-blue-500/10 text-blue-600 hover:bg-blue-500/20 border border-blue-500/20 cursor-pointer"
                title="Start New Conversation"
              >
                <PlusIcon /> NEW
              </button>
            </div>

            {/* Session list */}
            <div className="flex-1 overflow-y-auto py-2 custom-scrollbar">
              {sessions.length === 0 ? (
                <div className={`text-center py-12 text-[11px] font-sans tracking-widest ${isDark ? 'text-slate-600' : 'text-slate-400'}`}>
                  NO SAVED CHATS
                </div>
              ) : (
                sessions.map(s => {
                  const active = s.id === activeId;
                  return (
                    <div
                      key={s.id}
                      role="button"
                      tabIndex={0}
                      onClick={() => handleLoadSession(s.id)}
                      onKeyDown={(e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); handleLoadSession(s.id); } }}
                      className={`w-full text-left px-4 py-3 flex items-start gap-2.5 group transition-all border-b cursor-pointer ${
                        active
                          ? 'bg-blue-500/10 border-blue-500/20'
                          : (isDark ? 'border-white/5 hover:bg-white/[0.03]' : 'border-slate-100 hover:bg-slate-50')
                      }`}
                    >
                      <span className={`mt-0.5 flex-shrink-0 ${active ? 'text-blue-500' : (isDark ? 'text-slate-500' : 'text-slate-400')}`}>
                        <ChatIcon />
                      </span>
                      <div className="flex-1 min-w-0">
                        <div className={`text-[12px] font-medium truncate ${
                          active ? (isDark ? 'text-blue-300' : 'text-blue-600') : (isDark ? 'text-slate-300' : 'text-slate-700')
                        }`}>
                          {s.title || 'Untitled Session'}
                        </div>
                        <div className={`text-[10.5px] mt-0.5 font-sans ${isDark ? 'text-slate-500' : 'text-slate-400'}`}>
                          {s.message_count || 0} msgs · {timeAgo(s.updated_at)}
                        </div>
                      </div>
                      <button
                        onClick={(e) => handleDelete(e, s.id)}
                        title="Delete Conversation"
                        className={`flex-shrink-0 mt-0.5 opacity-70 hover:opacity-100 transition-opacity p-1.5 rounded-md hover:text-red-400 hover:bg-red-500/10 cursor-pointer ${isDark ? 'text-slate-400' : 'text-slate-400'}`}
                      >
                        <TrashIcon />
                      </button>
                    </div>
                  );
                })
              )}
            </div>
          </aside>
        )}

        {/* ── Main Chat Area ── */}
        <main className={`flex-1 flex flex-col overflow-hidden relative ${isDark ? 'bg-[#060814]' : 'bg-white'}`}>
          {/* Decorative corners */}
          <div className={`absolute top-8 left-8 w-4 h-4 border-t-2 border-l-2 pointer-events-none ${isDark ? 'border-white/5' : 'border-black/5'}`} />
          <div className={`absolute top-8 right-8 w-4 h-4 border-t-2 border-r-2 pointer-events-none ${isDark ? 'border-white/5' : 'border-black/5'}`} />
          <div className={`absolute bottom-8 left-8 w-4 h-4 border-b-2 border-l-2 pointer-events-none ${isDark ? 'border-white/5' : 'border-black/5'}`} />
          <div className={`absolute bottom-8 right-8 w-4 h-4 border-b-2 border-r-2 pointer-events-none ${isDark ? 'border-white/5' : 'border-black/5'}`} />

          {/* Background grid */}
          <div
            className="absolute inset-0 z-0 opacity-10 pointer-events-none"
            style={{
              backgroundImage: `radial-gradient(circle at 1px 1px, ${isDark ? 'white' : 'black'} 1px, transparent 0)`,
              backgroundSize: '40px 40px',
            }}
          />

          <div className="w-full max-w-4xl mx-auto h-full flex flex-col relative z-10 px-6 py-6 min-h-0">
            <Chatbot
              key={chatKey}
              sessionId={activeId}
              initialMessages={initialMessages}
              onSessionSaved={handleSessionSaved}
            />
          </div>
        </main>
      </div>

      {/* Bottom Status Bar */}
      <StatusBar />
    </div>
  );
}
