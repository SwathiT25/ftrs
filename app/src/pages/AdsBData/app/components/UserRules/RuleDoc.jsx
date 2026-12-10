import { useState } from 'react';
import { getRuleDoc } from '../../lib/ruleDocs';

/** The "Rule Trigger & Technical Logic / Severity / Real-World Example" explanation of a rule (the same for admins and users). */
export function RuleDocPanel({ rule, isDark }) {
  const doc = getRuleDoc(rule.rule_code, rule.name, rule.category, rule.description);
  return (
    <div className={`mt-3.5 p-4 rounded-xl border border-[#3B82F6]/40 space-y-3.5 animate-fadeIn ${isDark ? 'bg-[#060814]' : 'bg-slate-50'}`}>
      <div>
        <div className="text-[10px] font-mono font-bold uppercase tracking-wider text-[#3B82F6] flex items-center gap-1.5 mb-1"><span>📘 Rule Trigger & Technical Logic</span></div>
        <p className={`text-xs font-mono leading-relaxed p-2.5 rounded-lg border ${isDark ? 'text-[#E2E8F0] bg-[#0A112B] border-[#16223A]' : 'text-slate-700 bg-white border-slate-200'}`}>{doc.logic}</p>
      </div>
      <div>
        <div className="text-[10px] font-mono font-bold uppercase tracking-wider text-amber-400 flex items-center gap-1.5 mb-1"><span>⚡ Severity Scoring Framework</span></div>
        <p className="text-xs font-mono text-amber-200/90 leading-relaxed bg-amber-950/20 p-2.5 rounded-lg border border-amber-500/30">{doc.severity_rationale}</p>
      </div>
      <div>
        <div className="text-[10px] font-mono font-bold uppercase tracking-wider text-emerald-400 flex items-center gap-1.5 mb-1.5"><span>🎯 Real-World Tactical Example Scenario</span></div>
        <div className={`p-3 rounded-xl border border-emerald-500/40 text-xs font-mono space-y-2 ${isDark ? 'bg-[#0A112B]' : 'bg-white'}`}>
          <div className={`flex flex-wrap items-center gap-3 text-[11px] font-bold border-b pb-2 ${isDark ? 'text-white border-[#16223A]' : 'text-slate-900 border-slate-200'}`}>
            <span className="px-2 py-0.5 rounded bg-emerald-500/20 text-emerald-400 border border-emerald-500/40">Flight: {doc.example.callsign} ({doc.example.hex})</span>
            <span className={isDark ? 'text-[#A6B0D0]' : 'text-slate-500'}>Type: <span className={isDark ? 'text-white' : 'text-slate-900'}>{doc.example.type}</span></span>
            <span className={isDark ? 'text-[#A6B0D0]' : 'text-slate-500'}>Origin: <span className={isDark ? 'text-white' : 'text-slate-900'}>{doc.example.country}</span></span>
          </div>
          <div className={isDark ? 'text-[#A6B0D0]' : 'text-slate-500'}><span className="text-[#3B82F6] font-bold">Location / State: </span><span>{doc.example.location}</span></div>
          <div className={`leading-relaxed pt-1 ${isDark ? 'text-slate-200' : 'text-slate-700'}`}><span className="text-emerald-400 font-bold">Scenario Outcome: </span><span>{doc.example.scenario}</span></div>
        </div>
      </div>
    </div>
  );
}

/** Description line with the "Read Rule Logic & Example" link, and the explanation underneath when opened. */
export default function RuleDescription({ rule, isDark }) {
  const [open, setOpen] = useState(false);
  return (
    <>
      <p onClick={() => setOpen(!open)}
        className={`text-xs font-mono mt-0.5 cursor-pointer transition-colors flex items-center gap-1.5 ${isDark ? 'text-[#A6B0D0] hover:text-white' : 'text-slate-500 hover:text-slate-900'}`}>
        <span>{rule.description}</span>
        <span className="text-[10px] text-[#3B82F6] font-bold underline shrink-0">{open ? '▲ Hide Explanation' : '📖 Read Rule Logic & Example'}</span>
      </p>
      {open && <RuleDocPanel rule={rule} isDark={isDark} />}
    </>
  );
}
