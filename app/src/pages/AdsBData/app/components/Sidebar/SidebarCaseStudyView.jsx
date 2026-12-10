import React, { useState } from 'react';
import { useFlight } from '../../context/FlightContext';
import { useTheme } from '../../context/ThemeContext';
import { CASE_STUDIES } from '../CaseStudies/CaseStudiesPanel';
import { formatDateTime } from '../../../../../lib/dateFormat';

export default function SidebarCaseStudyView() {
  const { isDark } = useTheme();
  const { selectedId } = useFlight();

  const [selectedCaseId, setSelectedCaseId] = useState(CASE_STUDIES[0].id);

  const activeCase = CASE_STUDIES.find(c => c.id === selectedCaseId) || CASE_STUDIES[0];
  const targetHex = (activeCase.targetHex || activeCase.hex.split('/')[0]).trim();
  const isCurrentlyDemoing = String(selectedId).toUpperCase() === targetHex.toUpperCase();
  const handleLaunchDemo = (study) => {
    setSelectedCaseId(study.id);
  };

  return (
    <div className="flex flex-col gap-3 px-1 py-1 font-display">
      {/* ── Scenario Selection Card ── */}
      <div className="adsb-card p-3 space-y-2.5">
        <div className="flex items-center justify-between">
          <label className="text-[10px] font-mono font-bold tracking-wider uppercase text-purple-300 flex items-center gap-1.5">
            <span>🎯</span>
            <span>INCIDENT SCENARIO ({CASE_STUDIES.length})</span>
          </label>
          <span className="text-[9px] font-mono font-bold px-1.5 py-0.5 rounded bg-purple-500/20 text-purple-300 border border-purple-500/30">
            DEMO · CASE STUDY
          </span>
        </div>

        <p className="text-[10px] leading-relaxed text-amber-300">Illustrative case-study material only. These records are not live aircraft and are never plotted on the operational map.</p>

        {/* Dropdown */}
        <div className="relative">
          <select
            value={selectedCaseId}
            onChange={(e) => {
              const newId = e.target.value;
              setSelectedCaseId(newId);
              const found = CASE_STUDIES.find(c => c.id === newId);
              if (found) handleLaunchDemo(found);
            }}
            className={`w-full h-9 px-3 pr-8 rounded-lg text-[11px] font-mono font-bold outline-none cursor-pointer appearance-none border focus:border-purple-500 transition-all ${
              isDark ? 'bg-[#060B18] border-[#182744] text-slate-100' : 'bg-white border-slate-300 text-slate-800'
            }`}
          >
            {CASE_STUDIES.map((c, idx) => (
              <option key={c.id} value={c.id} className={isDark ? 'bg-[#0A112B] text-white' : 'bg-white text-slate-800'}>
                Case {idx + 1}: {c.hex} ({c.callsign.split('/')[0]}) - {c.severity}
              </option>
            ))}
          </select>
          <div className={`absolute right-3 top-2.5 pointer-events-none ${isDark ? 'text-slate-400' : 'text-slate-500'}`}>
            <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.5">
              <polyline points="6 9 12 15 18 9" />
            </svg>
          </div>
        </div>

        {/* ── Segmented Tab Strip for Case 1..4 ── */}
        <div className={`grid grid-cols-4 gap-1.5 p-1 border rounded-xl ${
          isDark ? 'bg-[#060B18] border-[#16243E]' : 'bg-slate-100 border-slate-200'
        }`}>
          {CASE_STUDIES.map((c, idx) => {
            const isSel = c.id === selectedCaseId;
            return (
              <button
                key={c.id}
                onClick={() => {
                  setSelectedCaseId(c.id);
                  handleLaunchDemo(c);
                }}
                className={`py-1.5 text-[10px] font-mono font-bold rounded-lg transition-all cursor-pointer text-center ${
                  isSel
                    ? 'bg-purple-600 text-white shadow-md shadow-purple-900/40 border border-purple-400'
                    : isDark
                      ? 'text-slate-400 hover:text-white hover:bg-white/5 border border-transparent'
                      : 'text-slate-500 hover:text-slate-800 hover:bg-black/5 border border-transparent'
                }`}
              >
                Case {idx + 1}
              </button>
            );
          })}
        </div>
      </div>

      {/* ── Incident Detail Card ── */}
      <div className="adsb-card p-4 rounded-2xl relative overflow-hidden shadow-xl space-y-3.5 border border-purple-500/30">
        {/* Top Glow Accent Bar */}
        <div className="absolute top-0 left-0 right-0 h-1 bg-gradient-to-r from-blue-500 via-purple-500 to-pink-500 z-10" />

        {/* Card Header & Badges */}
        <div className="flex flex-col gap-1.5 pt-1">
          <div className="flex items-center justify-between gap-2">
            <span className={`px-2 py-0.5 rounded-md text-[9px] font-mono font-bold uppercase tracking-wider border ${activeCase.badgeColor}`}>
              {activeCase.severity}
            </span>
            <span className="adsb-chip text-[9px] font-mono font-bold text-slate-300">
              SQUAWK: {activeCase.squawk}
            </span>
          </div>

          <h3 className="text-xs font-bold leading-snug tracking-tight text-purple-200 mt-1">
            {activeCase.title}
          </h3>
        </div>

        {/* Flight Telemetry Details - Subcard */}
        <div className="adsb-subcard p-3 space-y-2 text-[11px] font-mono">
          <div className={`flex items-center justify-between border-b pb-1.5 ${isDark ? 'border-[#16243E]' : 'border-slate-200'}`}>
            <span className="text-[9px] font-bold text-slate-500 uppercase">Mode-S Hex</span>
            <span className="font-bold text-purple-400">{activeCase.hex}</span>
          </div>

          <div className={`flex items-center justify-between border-b pb-1.5 ${isDark ? 'border-[#16243E]' : 'border-slate-200'}`}>
            <span className="text-[9px] font-bold text-slate-500 uppercase">Callsign</span>
            <span className="font-bold text-blue-400">{activeCase.callsign}</span>
          </div>

          <div className={`flex items-center justify-between border-b pb-1.5 ${isDark ? 'border-[#16243E]' : 'border-slate-200'}`}>
            <span className="text-[9px] font-bold text-slate-500 uppercase">Registration</span>
            <span className={`font-semibold truncate max-w-[190px] ${isDark ? 'text-slate-200' : 'text-slate-700'}`}>{activeCase.registration}</span>
          </div>

          <div className={`flex items-center justify-between border-b pb-1.5 ${isDark ? 'border-[#16243E]' : 'border-slate-200'}`}>
            <span className="text-[9px] font-bold text-slate-500 uppercase">Category</span>
            <span className="font-bold text-amber-400 truncate max-w-[190px]">{activeCase.categorySubtype}</span>
          </div>

          <div className={`flex items-center justify-between border-b pb-1.5 ${isDark ? 'border-[#16243E]' : 'border-slate-200'}`}>
            <span className="text-[9px] font-bold text-slate-500 uppercase">Detected Date</span>
            <span className="font-bold text-emerald-400 truncate max-w-[190px]">{formatDateTime(activeCase.detectedAt, undefined, { seconds: true })}</span>
          </div>

          <div className="flex items-center justify-between">
            <span className="text-[9px] font-bold text-slate-500 uppercase">Location</span>
            <span className={`font-semibold truncate max-w-[190px] ${isDark ? 'text-slate-200' : 'text-slate-700'}`}>{activeCase.location}</span>
          </div>
        </div>

        {/* News Article Box */}
        <div className="adsb-subcard p-3 space-y-1.5">
          <div className="flex items-center gap-1.5 text-[9px] font-mono font-bold tracking-wider text-slate-400 uppercase">
            <span className="w-2 h-2 rounded-full bg-red-500 animate-pulse flex-shrink-0" />
            MAPPED NEWS SOURCE
          </div>
          <div className={`text-[11px] font-bold leading-relaxed ${isDark ? 'text-slate-100' : 'text-slate-800'}`}>
            {activeCase.newsTitle}
          </div>
          {activeCase.newsUrl && (
            <a
              href={activeCase.newsUrl}
              target="_blank"
              rel="noopener noreferrer"
              className="inline-flex items-center gap-1.5 text-[10.5px] font-bold text-blue-400 hover:text-blue-300 underline pt-0.5"
            >
              <span>Read Full News Article</span>
              <svg width="10" height="10" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.5">
                <path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6" />
                <polyline points="15 3 21 3 21 9" />
                <line x1="10" y1="14" x2="21" y2="3" />
              </svg>
            </a>
          )}
        </div>

        {/* Case Narrative Summary */}
        <div className={`p-3 rounded-lg border text-[11px] leading-relaxed font-mono ${
          isDark ? 'bg-[#060B18]/70 border-[#16243E] text-slate-300' : 'bg-slate-50 border-slate-200 text-slate-700'
        }`}>
          {activeCase.summary}
        </div>

        {/* Action Button */}
        <button
          onClick={() => handleLaunchDemo(activeCase)}
          className={`w-full py-2.5 px-4 rounded-xl text-xs font-mono font-bold tracking-wider uppercase transition-all duration-200 flex items-center justify-center gap-2 shadow-lg cursor-pointer ${
            isCurrentlyDemoing
              ? 'bg-emerald-600 hover:bg-emerald-500 text-white shadow-emerald-900/40 animate-pulse'
              : 'bg-gradient-to-r from-purple-600 to-blue-600 hover:from-purple-500 hover:to-blue-500 text-white shadow-purple-900/40 hover:shadow-purple-700/50'
          }`}
        >
          <svg width="12" height="12" viewBox="0 0 24 24" fill="currentColor">
            <polygon points="5 3 19 12 5 21 5 3" />
          </svg>
          {isCurrentlyDemoing ? '● CASE AIRCRAFT SELECTED ON MAP' : 'VIEW CASE STUDY'}
        </button>
      </div>
    </div>
  );
}
