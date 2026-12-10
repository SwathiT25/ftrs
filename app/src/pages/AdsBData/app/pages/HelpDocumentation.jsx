import React, { useState, useMemo, useEffect, useRef } from 'react';
import { useTheme } from '../context/ThemeContext';
import { HELP_INDEX, HELP_SECTIONS } from './helpData';
import { ADSB_API_BASE, adsbAuthHeaders } from '../apiBase';

export default function HelpDocumentation() {
  const { isDark } = useTheme();
  const [searchQuery, setSearchQuery] = useState('');
  const [activeSectionId, setActiveSectionId] = useState(HELP_INDEX[0]?.id || 'intro');
  const [isDownloading, setIsDownloading] = useState(false);
  const [selectedModalImage, setSelectedModalImage] = useState(null);
  const contentRef = useRef(null);

  // Scroll to section on click from Table of Contents
  const handleScrollTo = (sectionId, subId = null) => {
    const targetId = subId ? `sub-${subId}` : `sec-${sectionId}`;
    const el = document.getElementById(targetId);
    if (el) {
      el.scrollIntoView({ behavior: 'smooth', block: 'start' });
      setActiveSectionId(sectionId);
    }
  };

  // Handle download of user manual docx
  const handleDownload = async () => {
    setIsDownloading(true);
    try {
      // Primary download URL from backend endpoint
      const primaryUrl = `${ADSB_API_BASE}/docs/download-manual`;
      const fallbackUrl = '/Fortress_ADSB_User_Manual_03_11_2026.docx';

      // Check if primary responds
      let response = await fetch(primaryUrl, { headers: adsbAuthHeaders() });
      let blob;
      if (response.ok) {
        blob = await response.blob();
      } else {
        response = await fetch(fallbackUrl);
        if (response.ok) {
          blob = await response.blob();
        } else {
          throw new Error('Document download currently unavailable.');
        }
      }

      const blobUrl = window.URL.createObjectURL(blob);
      const link = document.createElement('a');
      link.href = blobUrl;
      link.download = 'Fortress_ADSB_User_Manual_03_11_2026.docx';
      document.body.appendChild(link);
      link.click();
      link.remove();
      window.URL.revokeObjectURL(blobUrl);
    } catch (err) {
      console.error('Download error:', err);
      // Direct window open fallback
      window.open('/Fortress_ADSB_User_Manual_03_11_2026.docx', '_blank');
    } finally {
      setIsDownloading(false);
    }
  };

  // Filter sections when searching
  const filteredSections = useMemo(() => {
    const q = searchQuery.trim().toLowerCase();
    if (!q) return HELP_SECTIONS;

    return HELP_SECTIONS.map((sec) => {
      const matchSec = sec.title.toLowerCase().includes(q);
      const filteredSubs = sec.subsections.filter((sub) => {
        const matchTitle = sub.title.toLowerCase().includes(q);
        const matchContent = sub.content?.some((p) => {
          if (typeof p === 'string') return p.toLowerCase().includes(q);
          if (p && typeof p === 'object') {
            return (p.caption && p.caption.toLowerCase().includes(q)) || (p.alt && p.alt.toLowerCase().includes(q));
          }
          return false;
        });
        const matchTable = sub.table?.some(
          (r) =>
            r.ruleName.toLowerCase().includes(q) ||
            r.detects.toLowerCase().includes(q) ||
            r.parameters.toLowerCase().includes(q) ||
            r.severity.toLowerCase().includes(q)
        );
        return matchTitle || matchContent || matchTable;
      });

      if (matchSec || filteredSubs.length > 0) {
        return {
          ...sec,
          subsections: matchSec ? sec.subsections : filteredSubs,
        };
      }
      return null;
    }).filter(Boolean);
  }, [searchQuery]);

  // Observer to track which section is currently on screen
  useEffect(() => {
    const handleScroll = () => {
      if (!contentRef.current) return;
      const headers = contentRef.current.querySelectorAll('[data-section-id]');
      let currentId = HELP_INDEX[0]?.id;
      const scrollPos = contentRef.current.scrollTop + 140;

      headers.forEach((header) => {
        const top = header.offsetTop;
        if (scrollPos >= top) {
          currentId = header.getAttribute('data-section-id');
        }
      });
      if (currentId) {
        setActiveSectionId(currentId);
      }
    };

    const container = contentRef.current;
    if (container) {
      container.addEventListener('scroll', handleScroll, { passive: true });
      return () => container.removeEventListener('scroll', handleScroll);
    }
  }, []);

  // Text highlight helper
  const renderHighlightedText = (text) => {
    if (!searchQuery.trim() || typeof text !== 'string') return text;
    const parts = text.split(new RegExp(`(${searchQuery.replace(/[-/\\^$*+?.()|[\]{}]/g, '\\$&')})`, 'gi'));
    return parts.map((part, i) =>
      part.toLowerCase() === searchQuery.trim().toLowerCase() ? (
        <mark key={i} className="bg-yellow-400/30 text-yellow-200 px-0.5 rounded font-semibold">
          {part}
        </mark>
      ) : (
        part
      )
    );
  };

  return (
    <div className={`h-full w-full flex flex-col overflow-hidden font-sans ${isDark ? 'bg-[#060814] text-[#EEEEF5]' : 'bg-slate-50 text-slate-900'}`}>
      {/* ── TOP HEADER BAR ── */}
      <header
        className={`flex-none px-6 py-4 border-b flex flex-wrap items-center justify-between gap-4 z-20 ${
          isDark ? 'bg-[#0A1328]/95 border-[#1A2C4D]' : 'bg-white/95 border-slate-200'
        } backdrop-blur-md`}
      >
        <div className="flex items-center gap-3">
          <div className="w-10 h-10 rounded-xl bg-gradient-to-br from-blue-600 to-indigo-600 flex items-center justify-center text-white shadow-lg shadow-blue-500/20">
            <svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
              <path d="M4 19.5v-15A2.5 2.5 0 0 1 6.5 2H20v20H6.5a2.5 2.5 0 0 1-2.5-2.5Z" />
              <path d="M6 6h10" />
              <path d="M6 10h10" />
              <path d="M6 14h6" />
            </svg>
          </div>
          <div>
            <h1 className="text-lg font-bold font-mono tracking-wide">
              FORTRESS ADS-B Documentation
            </h1>
          </div>
        </div>

        {/* Right Search & Action Controls */}
        <div className="flex items-center gap-3">
          {/* Quick Search Input */}
          <div className="relative">
            <input
              type="text"
              placeholder="Search guide (e.g. Geofence, Rule, Squawk)..."
              value={searchQuery}
              onChange={(e) => setSearchQuery(e.target.value)}
              className={`w-64 sm:w-80 px-3.5 py-2 pl-9 text-xs rounded-lg border outline-none transition-all ${
                isDark
                  ? 'bg-[#060B18] border-[#1A2C4D] text-white placeholder-slate-500 focus:border-blue-500 focus:ring-1 focus:ring-blue-500'
                  : 'bg-slate-100 border-slate-300 text-slate-900 placeholder-slate-400 focus:border-blue-600 focus:bg-white'
              }`}
            />
            <svg
              className={`absolute left-3 top-2.5 w-4 h-4 ${isDark ? 'text-slate-500' : 'text-slate-400'}`}
              fill="none"
              viewBox="0 0 24 24"
              stroke="currentColor"
              strokeWidth="2"
            >
              <circle cx="11" cy="11" r="8" />
              <line x1="21" y1="21" x2="16.65" y2="16.65" />
            </svg>
            {searchQuery && (
              <button
                onClick={() => setSearchQuery('')}
                className="absolute right-2.5 top-2.5 text-xs text-slate-400 hover:text-white"
              >
                ✕
              </button>
            )}
          </div>

          {/* Download Original DOCX Button */}
          <button
            onClick={handleDownload}
            disabled={isDownloading}
            className={`px-4 py-2 rounded-lg text-xs font-mono font-bold flex items-center gap-2 transition-all shadow-md active:scale-95 ${
              isDownloading
                ? 'opacity-70 cursor-wait bg-blue-700 text-white'
                : 'bg-gradient-to-r from-blue-600 to-indigo-600 hover:from-blue-500 hover:to-indigo-500 text-white shadow-blue-500/25 border border-blue-400/30'
            }`}
            title="Download complete original Word Manual (.docx)"
          >
            {isDownloading ? (
              <>
                <svg className="animate-spin h-4 w-4" fill="none" viewBox="0 0 24 24">
                  <circle className="opacity-25" cx="12" cy="12" r="10" stroke="currentColor" strokeWidth="4" />
                  <path className="opacity-75" fill="currentColor" d="M4 12a8 8 0 018-8V0C5.373 0 0 5.373 0 12h4zm2 5.291A7.962 7.962 0 014 12H0c0 3.042 1.135 5.824 3 7.938l3-2.647z" />
                </svg>
                <span>DOWNLOADING...</span>
              </>
            ) : (
              <>
                <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
                  <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4" />
                  <polyline points="7 10 12 15 17 10" />
                  <line x1="12" y1="15" x2="12" y2="3" />
                </svg>
                <span>DOWNLOAD DOCX</span>
                <span className="text-[10px] font-sans opacity-70 bg-black/20 px-1 py-0.5 rounded">
                  11.6 MB
                </span>
              </>
            )}
          </button>
        </div>
      </header>

      {/* ── MAIN TWO-COLUMN WORKSPACE ── */}
      <div className="flex-1 flex overflow-hidden min-h-0 relative">
        {/* ── LEFT COLUMN: TABLE OF CONTENTS (EXACT DOCUMENT INDEX) ── */}
        <aside
          className={`w-72 sm:w-80 flex-none border-r overflow-y-auto p-4 space-y-4 select-none ${
            isDark ? 'bg-[#070D1E] border-[#1A2C4D]' : 'bg-slate-100/70 border-slate-200'
          }`}
        >
          <div className="flex items-center justify-between px-2 pb-2 border-b border-[#1A2C4D]/60">
            <span className="text-[11px] font-mono font-bold tracking-widest text-[#3B82F6] uppercase">
              TABLE OF CONTENTS
            </span>
            <span className={`text-[10px] font-mono ${isDark ? 'text-[#8492D3]' : 'text-slate-500'}`}>
              {HELP_INDEX.length} SECTIONS
            </span>
          </div>

          <nav className="space-y-1">
            {HELP_INDEX.map((sec) => {
              const isActive = activeSectionId === sec.id;
              return (
                <div key={sec.id} className="space-y-0.5">
                  <button
                    onClick={() => handleScrollTo(sec.id)}
                    className={`w-full text-left px-3 py-2 rounded-lg text-xs font-semibold flex items-center gap-2.5 transition-all ${
                      isActive
                        ? isDark
                          ? 'bg-blue-600/20 text-blue-400 font-bold border-l-2 border-blue-500'
                          : 'bg-blue-100 text-blue-700 font-bold border-l-2 border-blue-600'
                        : isDark
                        ? 'text-slate-300 hover:bg-[#0E1A38] hover:text-white'
                        : 'text-slate-700 hover:bg-slate-200 hover:text-slate-900'
                    }`}
                  >
                    <span className="font-mono text-[11px] opacity-70 min-w-[18px]">
                      {sec.num}.
                    </span>
                    <span className="truncate">{sec.title}</span>
                  </button>

                  {/* Subsections under active section */}
                  {sec.subsections.length > 0 && (
                    <div className="pl-7 pr-2 py-0.5 space-y-0.5">
                      {sec.subsections.map((sub) => (
                        <button
                          key={sub.id}
                          onClick={() => handleScrollTo(sec.id, sub.id)}
                          className={`w-full text-left px-2 py-1 rounded text-[11.5px] transition-colors truncate block ${
                            isDark
                              ? 'text-slate-400 hover:text-blue-300 hover:bg-blue-950/30'
                              : 'text-slate-600 hover:text-blue-700 hover:bg-blue-50'
                          }`}
                          title={`${sub.num} ${sub.title}`}
                        >
                          <span className="font-mono text-[10px] opacity-60 mr-1.5">
                            {sub.num}
                          </span>
                          {sub.title}
                        </button>
                      ))}
                    </div>
                  )}
                </div>
              );
            })}
          </nav>
        </aside>

        {/* ── RIGHT COLUMN: DOCUMENTATION VIEWER ── */}
        <div
          ref={contentRef}
          className="flex-1 overflow-y-auto px-6 sm:px-12 py-8 space-y-12 scroll-smooth"
        >
          {filteredSections.length === 0 ? (
            <div className="text-center py-24 space-y-3">
              <div className="w-12 h-12 mx-auto rounded-full bg-slate-800 flex items-center justify-center text-slate-400">
                🔍
              </div>
              <h3 className="text-base font-semibold">No matching sections found</h3>
              <p className="text-xs text-slate-500 max-w-sm mx-auto">
                No results matched "{searchQuery}". Try searching for keywords like "geofence", "rules", "ADIZ", "squawk", or clear the search.
              </p>
              <button
                onClick={() => setSearchQuery('')}
                className="text-xs text-blue-400 hover:underline pt-2 font-mono"
              >
                Clear Search Query
              </button>
            </div>
          ) : (
            filteredSections.map((sec) => (
              <section
                key={sec.id}
                id={`sec-${sec.id}`}
                data-section-id={sec.id}
                className={`p-6 sm:p-8 rounded-2xl border transition-all ${
                  isDark
                    ? 'bg-[#0A1328]/50 border-[#1A2C4D] hover:border-blue-900/50'
                    : 'bg-white border-slate-200 shadow-sm'
                }`}
              >
                {/* Section Header */}
                <div className="flex items-start justify-between border-b pb-4 mb-6 border-[#1A2C4D]/60">
                  <div>
                    <span className="text-[11px] font-mono font-bold tracking-widest text-blue-500 uppercase">
                      SECTION {sec.num.padStart(2, '0')}
                    </span>
                    <h2 className="text-xl sm:text-2xl font-bold mt-1 tracking-tight">
                      {renderHighlightedText(`${sec.num}. ${sec.title}`)}
                    </h2>
                  </div>
                  <button
                    onClick={() => handleScrollTo(sec.id)}
                    className={`text-xs font-mono px-2 py-1 rounded transition-colors ${
                      isDark ? 'text-slate-500 hover:text-slate-300' : 'text-slate-400 hover:text-slate-600'
                    }`}
                    title="Anchor link"
                  >
                    #
                  </button>
                </div>

                {/* Subsections */}
                <div className="space-y-8">
                  {sec.subsections.map((sub) => (
                    <div
                      key={sub.id}
                      id={`sub-${sub.id}`}
                      className="space-y-3"
                    >
                      <h3 className="text-base sm:text-lg font-bold font-mono text-blue-400 flex items-center gap-2">
                        <span className="text-xs px-2 py-0.5 rounded bg-blue-500/10 border border-blue-500/20 text-blue-400">
                          {sub.num}
                        </span>
                        <span>{renderHighlightedText(sub.title)}</span>
                      </h3>

                      {/* Content Elements (Text & Embedded Document Images) */}
                      <div className="space-y-3 pl-1 sm:pl-3">
                        {sub.content &&
                          sub.content.map((item, pIdx) => {
                            // If item is an embedded screenshot image from docx
                            if (item && typeof item === 'object' && item.image) {
                              return (
                                <div key={pIdx} className="my-5">
                                  <div
                                    onClick={() => setSelectedModalImage(item)}
                                    className={`group relative overflow-hidden rounded-xl border p-2 transition-all shadow-xl cursor-pointer hover:border-blue-500/60 ${
                                      isDark ? 'bg-[#060B18] border-[#1A2C4D]' : 'bg-slate-100 border-slate-300'
                                    }`}
                                    title="Click to view full size image"
                                  >
                                    <img
                                      src={item.image}
                                      alt={item.alt || sub.title}
                                      className="w-full h-auto max-h-[500px] object-contain rounded-lg mx-auto transition-transform duration-200 group-hover:scale-[1.01]"
                                      loading="lazy"
                                    />
                                    <div className="absolute top-3 right-3 opacity-0 group-hover:opacity-100 transition-opacity bg-black/75 text-white text-[10px] font-mono px-2.5 py-1 rounded flex items-center gap-1.5 backdrop-blur-sm shadow-md">
                                      <span>🔍 Click to expand</span>
                                    </div>
                                    {item.caption && (
                                      <div className={`text-[11px] font-mono mt-2 text-center flex items-center justify-center gap-1.5 ${
                                        isDark ? 'text-slate-400' : 'text-slate-600'
                                      }`}>
                                        <span className="text-blue-500 font-bold">▲</span>
                                        <span>{item.caption}</span>
                                      </div>
                                    )}
                                  </div>
                                </div>
                              );
                            }

                            // If item is a text paragraph
                            if (typeof item !== 'string') return null;
                            const p = item;

                            // Omit redundant title repeat (e.g. "History Tab:" right under "4.2 History Tab")
                            const cleanP = p.replace(/:$/, '').trim().toLowerCase();
                            if (cleanP === sub.title.toLowerCase()) {
                              return null;
                            }

                            // Check if line is a sub-sub-header (ends with colon and short)
                            const isHeader = p.endsWith(':') && p.length < 80;

                            // Check if line has a bold label prefix e.g. "Historical Flight Log: description"
                            const colonIdx = p.indexOf(': ');
                            const hasColonPrefix = colonIdx > 0 && colonIdx < 45 && !p.endsWith(':');

                            const isBullet =
                              p.startsWith('•') ||
                              p.startsWith('-') ||
                              /^\d+\.\s/.test(p) ||
                              p.startsWith('Method A') ||
                              p.startsWith('Method B') ||
                              p.startsWith('Touchpoint A') ||
                              p.startsWith('Touchpoint B');

                            if (isHeader) {
                              return (
                                <h4
                                  key={pIdx}
                                  className={`text-sm font-bold font-mono pt-3 pb-1 ${
                                    isDark ? 'text-slate-200' : 'text-slate-800'
                                  }`}
                                >
                                  {renderHighlightedText(p)}
                                </h4>
                              );
                            }

                            if (hasColonPrefix) {
                              const label = p.substring(0, colonIdx);
                              const text = p.substring(colonIdx + 2);
                              return (
                                <div key={pIdx} className="flex items-start gap-2.5 text-xs sm:text-[13px] leading-relaxed py-0.5">
                                  <span className="text-blue-500 mt-1 flex-none text-base leading-none">•</span>
                                  <div className={isDark ? 'text-slate-300' : 'text-slate-700'}>
                                    <strong className={`font-semibold mr-1.5 ${isDark ? 'text-blue-300' : 'text-blue-900'}`}>
                                      {renderHighlightedText(label)}:
                                    </strong>
                                    <span>{renderHighlightedText(text)}</span>
                                  </div>
                                </div>
                              );
                            }

                            if (isBullet) {
                              return (
                                <div key={pIdx} className="flex items-start gap-2 text-xs sm:text-[13px] leading-relaxed">
                                  <span className="text-blue-500 mt-1 flex-none">•</span>
                                  <span className={isDark ? 'text-slate-300' : 'text-slate-700'}>
                                    {renderHighlightedText(p)}
                                  </span>
                                </div>
                              );
                            }

                            return (
                              <p
                                key={pIdx}
                                className={`text-xs sm:text-[13px] leading-relaxed ${
                                  isDark ? 'text-slate-300' : 'text-slate-700'
                                }`}
                              >
                                {renderHighlightedText(p)}
                              </p>
                            );
                          })}
                      </div>

                      {/* Rules Reference Table (Section 10) */}
                      {sub.table && (
                        <div className="mt-4 overflow-x-auto rounded-xl border border-[#1A2C4D]">
                          <table className="w-full text-left text-xs font-mono">
                            <thead
                              className={`${
                                isDark ? 'bg-[#0E1A38] text-slate-300 border-b border-[#1A2C4D]' : 'bg-slate-100 text-slate-700 border-b border-slate-300'
                              }`}
                            >
                              <tr>
                                <th className="p-3 w-1/4">RULE NAME</th>
                                <th className="p-3 w-28">SEVERITY</th>
                                <th className="p-3 w-1/3">WHAT IT DETECTS</th>
                                <th className="p-3">ADJUSTABLE PARAMETERS</th>
                              </tr>
                            </thead>
                            <tbody className="divide-y divide-[#1A2C4D]/60">
                              {sub.table.map((row, rIdx) => {
                                const isCritical = row.severity.includes('CRITICAL');
                                const isHigh = row.severity.includes('HIGH');
                                const isMedium = row.severity.includes('MEDIUM');

                                const sevClass = isCritical
                                  ? 'bg-rose-500/10 text-rose-400 border-rose-500/30'
                                  : isHigh
                                  ? 'bg-amber-500/10 text-amber-400 border-amber-500/30'
                                  : isMedium
                                  ? 'bg-yellow-500/10 text-yellow-300 border-yellow-500/30'
                                  : 'bg-blue-500/10 text-blue-300 border-blue-500/30';

                                return (
                                  <tr
                                    key={rIdx}
                                    className={`transition-colors ${
                                      isDark
                                        ? 'hover:bg-[#0E1A38]/50'
                                        : 'hover:bg-slate-50'
                                    }`}
                                  >
                                    <td className="p-3 font-bold text-blue-400">
                                      {renderHighlightedText(row.ruleName)}
                                    </td>
                                    <td className="p-3">
                                      <span
                                        className={`inline-block px-2 py-0.5 rounded text-[10.5px] font-bold border ${sevClass}`}
                                      >
                                        {row.severity}
                                      </span>
                                    </td>
                                    <td className={`p-3 font-sans text-xs ${isDark ? 'text-slate-300' : 'text-slate-700'}`}>
                                      {renderHighlightedText(row.detects)}
                                    </td>
                                    <td className={`p-3 text-[11px] ${isDark ? 'text-slate-400' : 'text-slate-600'}`}>
                                      {renderHighlightedText(row.parameters)}
                                    </td>
                                  </tr>
                                );
                              })}
                            </tbody>
                          </table>
                        </div>
                      )}
                    </div>
                  ))}
                </div>
              </section>
            ))
          )}

          {/* Quick Back to Top Bar */}
          <div className="flex items-center justify-between pt-6 border-t border-[#1A2C4D]/60 text-xs text-slate-500 font-mono">
            <span>FORTRESS ADS-B DOCUMENTATION</span>
            <button
              onClick={() => {
                if (contentRef.current) {
                  contentRef.current.scrollTo({ top: 0, behavior: 'smooth' });
                }
              }}
              className="text-blue-400 hover:underline flex items-center gap-1"
            >
              ↑ Back to top
            </button>
          </div>
        </div>
      </div>

      {/* ── IMAGE ZOOM LIGHTBOX MODAL ── */}
      {selectedModalImage && (
        <div
          className="fixed inset-0 z-[5000] bg-black/90 backdrop-blur-md flex flex-col items-center justify-center p-4 sm:p-8 animate-fadeIn"
          onClick={() => setSelectedModalImage(null)}
        >
          <div
            className="relative max-w-6xl max-h-[92vh] flex flex-col items-center"
            onClick={(e) => e.stopPropagation()}
          >
            <button
              onClick={() => setSelectedModalImage(null)}
              className="absolute -top-10 right-0 text-white hover:text-blue-400 font-mono text-xs flex items-center gap-1.5 bg-white/10 hover:bg-white/20 px-3.5 py-1.5 rounded-full transition-all"
            >
              ✕ Close (ESC)
            </button>
            <img
              src={selectedModalImage.image}
              alt={selectedModalImage.alt || 'Full size manual screenshot'}
              className="max-w-full max-h-[82vh] object-contain rounded-xl border border-white/20 shadow-2xl"
            />
            {selectedModalImage.caption && (
              <div className="mt-3 text-center text-xs font-mono text-slate-200 bg-black/70 px-4 py-1.5 rounded-full border border-white/15">
                {selectedModalImage.caption}
              </div>
            )}
          </div>
        </div>
      )}
    </div>
  );
}
