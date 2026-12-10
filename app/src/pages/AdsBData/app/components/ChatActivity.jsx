// Live activity for an ADS-B chat answer: which agents and evidence tools are working, built
// from the `progress` events the Yukta path streams (names and timings only). Paths that send
// no events (the certified harness, NL2SQL, legacy LLM) get the animated header and an elapsed
// timer without invented steps. Once the answer arrives the panel folds into a one-line summary.
import { useEffect, useMemo, useState } from 'react';
import { motion, AnimatePresence } from 'framer-motion';
import { useTheme } from '../context/ThemeContext';
import { copyText } from '../../../../copyText';

const ROLE_LABELS = {
  orchestrator: 'Planning the analysis',
  aircraft: 'Aircraft specialist',
  analytics: 'Analytics specialist',
  investigation: 'Investigation specialist',
  geographic: 'Geographic specialist',
  synthesis: 'Drafting the answer',
  answer_review: 'Checking the answer against the evidence',
};

function roleLabel(role) {
  return ROLE_LABELS[role] || String(role || 'Agent').replace(/_/g, ' ');
}

function toolLabel(tool) {
  return String(tool || 'tool').replace(/^(get|query|fetch|find|search)_/, '').replace(/_/g, ' ');
}

/** progress events -> ordered rows: agents (with depth) and the tools each one called. */
function buildSteps(events) {
  const rows = [];
  const running = []; // stack of open agent rows
  for (const ev of events || []) {
    if (ev.kind === 'agent_start') {
      const row = { type: 'agent', role: ev.role, depth: ev.nested ? 1 : 0, status: 'running', start: ev.t, tools: [] };
      rows.push(row);
      running.push(row);
    } else if (ev.kind === 'agent_done') {
      for (let i = running.length - 1; i >= 0; i--) {
        if (running[i].role === ev.role) {
          Object.assign(running[i], { status: ev.ok ? 'done' : 'failed', seconds: ev.seconds });
          running.splice(i, 1);
          break;
        }
      }
    } else if (ev.kind === 'note') {
      const owner = running[running.length - 1];
      rows.push({ type: 'note', text: ev.text, depth: owner ? (owner.depth + 1) : 0, status: 'note' });
    } else if (ev.kind === 'tool_start') {
      if (String(ev.tool).startsWith('delegate_')) continue; // the nested agent row shows it
      const owner = running[running.length - 1];
      const tool = { tool: ev.tool, status: 'running' };
      if (owner) owner.tools.push(tool); else rows.push({ type: 'tool', depth: 0, ...tool });
    } else if (ev.kind === 'tool_done') {
      if (String(ev.tool).startsWith('delegate_')) continue;
      const all = rows.flatMap(r => (r.type === 'agent' ? r.tools : [r]));
      const open = all.reverse().find(t => t.tool === ev.tool && t.status === 'running');
      if (open) {
        const status = !ev.ok ? 'failed'
          : ev.status === 'empty' ? 'empty'
          : ['unsupported', 'unresolved'].includes(ev.status) ? 'partial' : 'done';
        Object.assign(open, { status, seconds: ev.seconds, rows: ev.rows });
      }
    }
  }
  return rows;
}

function StatusIcon({ status }) {
  if (status === 'running') {
    return <span className="inline-block w-3 h-3 rounded-full border-2 border-blue-400/30 border-t-blue-400 animate-spin" />;
  }
  if (status === 'failed') return <span className="text-red-400 text-[11px] leading-none" title="Lookup failed">✕</span>;
  if (status === 'empty') return <span className="text-slate-500 text-[11px] leading-none" title="No matching data">∅</span>;
  if (status === 'partial') return <span className="text-amber-400 text-[11px] leading-none" title="Not supported or not resolved">!</span>;
  return <span className="text-emerald-400 text-[11px] leading-none">✓</span>;
}

function Radar() {
  return (
    <div className="relative w-8 h-8 flex-shrink-0">
      <div className="absolute inset-0 rounded-full border border-blue-400/30" />
      <div className="absolute inset-[7px] rounded-full border border-blue-400/20" />
      <div
        className="absolute inset-0 rounded-full animate-spin"
        style={{ animationDuration: '2.4s', background: 'conic-gradient(from 0deg, rgba(59,130,246,0.55), rgba(59,130,246,0) 70deg, transparent 360deg)' }}
      />
      <div className="absolute left-1/2 top-1/2 w-1.5 h-1.5 -ml-[3px] -mt-[3px] rounded-full bg-blue-400 shadow-[0_0_10px_#60a5fa]" />
      <div className="absolute inset-0 rounded-full border border-blue-400/40 animate-ping" style={{ animationDuration: '2.4s' }} />
    </div>
  );
}

function useElapsed(startedAt, running, finishedAt) {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (!running) return undefined;
    const id = setInterval(() => setNow(Date.now()), 100);
    return () => clearInterval(id);
  }, [running]);
  if (!startedAt) return 0;
  return ((finishedAt || (running ? now : startedAt)) - startedAt) / 1000;
}

export function ActivityPanel({ events, running, startedAt, finishedAt }) {
  const { isDark } = useTheme();
  const [open, setOpen] = useState(false);
  const steps = useMemo(() => buildSteps(events), [events]);
  const elapsed = useElapsed(startedAt, running, finishedAt);
  const toolCount = steps.reduce((n, s) => n + (s.type === 'agent' ? s.tools.length : s.type === 'tool' ? 1 : 0), 0);
  const agentCount = steps.filter(s => s.type === 'agent').length;
  const current = [...steps].reverse().find(s => s.status === 'running');
  const lastNote = steps.length && steps[steps.length - 1].type === 'note' ? steps[steps.length - 1] : null;
  const currentTool = current?.tools?.slice().reverse().find(t => t.status === 'running');
  const muted = isDark ? 'text-slate-400' : 'text-slate-500';
  const card = isDark ? 'border-white/10 bg-[#0b1120]/80' : 'border-slate-200 bg-slate-50';

  if (!running && !steps.length) return null;

  if (!running) {
    return (
      <div className="mb-2">
        <button
          type="button"
          onClick={() => setOpen(v => !v)}
          className={`text-[11px] font-mono tracking-wide flex items-center gap-1.5 ${muted} hover:text-blue-400 transition-colors`}
        >
          <span className={`inline-block transition-transform ${open ? 'rotate-90' : ''}`}>▸</span>
          {agentCount} agent{agentCount === 1 ? '' : 's'} · {toolCount} data lookup{toolCount === 1 ? '' : 's'} · {elapsed.toFixed(1)}s
        </button>
        <AnimatePresence initial={false}>
          {open && (
            <motion.div initial={{ height: 0, opacity: 0 }} animate={{ height: 'auto', opacity: 1 }} exit={{ height: 0, opacity: 0 }}
                        className="overflow-hidden">
              <StepList steps={steps} isDark={isDark} className={`mt-2 rounded-xl border px-4 py-3 ${card}`} />
            </motion.div>
          )}
        </AnimatePresence>
      </div>
    );
  }

  return (
    <motion.div initial={{ opacity: 0, y: 6 }} animate={{ opacity: 1, y: 0 }} className={`mb-3 rounded-xl border px-4 py-3 ${card}`}>
      <div className="flex items-center gap-3">
        <Radar />
        <div className="flex-1 min-w-0">
          <div className={`text-[13px] font-semibold ${isDark ? 'text-slate-100' : 'text-slate-800'}`}>
            Analysing ADS-B evidence
          </div>
          <div className={`text-[11.5px] truncate ${muted}`}>
            <AnimatePresence mode="wait">
              <motion.span key={`${current?.role}-${currentTool?.tool}`} initial={{ opacity: 0, y: 4 }} animate={{ opacity: 1, y: 0 }} exit={{ opacity: 0, y: -4 }} className="inline-block">
                {lastNote ? lastNote.text : current
                  ? `${roleLabel(current.role)}${currentTool ? ` · reading ${toolLabel(currentTool.tool)}` : ''}`
                  : steps.length ? 'Finishing up' : 'Working on your question'}
              </motion.span>
            </AnimatePresence>
          </div>
        </div>
        <div className="text-[12px] font-mono tabular-nums text-blue-400">{elapsed.toFixed(1)}s</div>
      </div>
      {steps.length > 0 ? (
        <StepList steps={steps} isDark={isDark} className="mt-3 pt-3 border-t border-white/5" />
      ) : (
        <div className="mt-3 space-y-2">
          {[78, 92, 64].map((w, i) => (
            <div key={i} className={`h-2 rounded-full overflow-hidden ${isDark ? 'bg-white/5' : 'bg-slate-200'}`} style={{ width: `${w}%` }}>
              <div className="h-full w-1/3 bg-gradient-to-r from-transparent via-blue-400/30 to-transparent animate-[adsbShimmer_1.6s_ease-in-out_infinite]"
                   style={{ animationDelay: `${i * 0.2}s` }} />
            </div>
          ))}
        </div>
      )}
    </motion.div>
  );
}

function StepList({ steps, isDark, className }) {
  const text = isDark ? 'text-slate-200' : 'text-slate-700';
  const muted = isDark ? 'text-slate-500' : 'text-slate-400';
  const chip = isDark ? 'bg-white/5 border-white/10 text-slate-300' : 'bg-white border-slate-200 text-slate-600';
  return (
    <ul className={`space-y-1.5 ${className}`}>
      <AnimatePresence initial={false}>
        {steps.map((step, i) => (
          <motion.li key={i} initial={{ opacity: 0, x: -6 }} animate={{ opacity: 1, x: 0 }} transition={{ duration: 0.2 }}
                     style={{ paddingLeft: step.depth * 18 }}>
            {step.type === 'note' ? (
              <div className="flex items-center gap-2 text-[11.5px] italic text-amber-400/90">
                <span className="inline-block w-1.5 h-1.5 rounded-full bg-amber-400 animate-pulse" />
                {step.text}
              </div>
            ) : (
            <div className="flex items-center gap-2 text-[12.5px]">
              <StatusIcon status={step.status} />
              <span className={`flex-1 truncate ${text}`}>{step.type === 'agent' ? roleLabel(step.role) : toolLabel(step.tool)}</span>
              {step.seconds != null && <span className={`font-mono text-[11px] ${muted}`}>{step.seconds}s</span>}
            </div>
            )}
            {step.type === 'agent' && step.tools.length > 0 && (
              <div className="flex flex-wrap gap-1.5 mt-1 pl-5">
                {step.tools.map((t, j) => (
                  <motion.span key={j} initial={{ opacity: 0, scale: 0.9 }} animate={{ opacity: 1, scale: 1 }}
                               className={`inline-flex items-center gap-1.5 px-2 py-0.5 rounded-md border text-[11px] font-mono ${chip}`}>
                    <StatusIcon status={t.status} />
                    {toolLabel(t.tool)}
                  </motion.span>
                ))}
              </div>
            )}
          </motion.li>
        ))}
      </AnimatePresence>
    </ul>
  );
}

export function CopyButton({ text, label = 'Copy', className = '' }) {
  const { isDark } = useTheme();
  const [state, setState] = useState('idle');
  useEffect(() => {
    if (state === 'idle') return undefined;
    const id = setTimeout(() => setState('idle'), 1600);
    return () => clearTimeout(id);
  }, [state]);
  const copy = async () => setState((await copyText(text)) ? 'copied' : 'failed');
  return (
    <button
      type="button"
      onClick={copy}
      title={label}
      className={`inline-flex items-center gap-1.5 px-2 py-1 rounded-md text-[11px] font-mono tracking-wide transition-colors ${
        state === 'copied' ? 'text-emerald-400' : state === 'failed' ? 'text-red-400'
          : isDark ? 'text-slate-500 hover:text-slate-200 hover:bg-white/5' : 'text-slate-400 hover:text-slate-800 hover:bg-slate-100'
      } ${className}`}
    >
      {state === 'copied' ? (
        <span>✓ Copied</span>
      ) : (
        <>
          <svg viewBox="0 0 24 24" className="w-3.5 h-3.5" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
            <rect x="9" y="9" width="11" height="11" rx="2" /><path d="M5 15V6a2 2 0 0 1 2-2h9" />
          </svg>
          <span>{state === 'failed' ? 'Copy failed' : label}</span>
        </>
      )}
    </button>
  );
}
