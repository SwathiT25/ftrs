import { useState, useRef, useCallback, useEffect } from 'react';
import { highInterestReason } from '../../lib/highInterest';
import { motion, AnimatePresence } from 'framer-motion';
import PlaneIcon from '../ui/PlaneIcon';
import OverviewTab from './tabs/OverviewTab';
import HistoryTab from './tabs/HistoryTab';
import PredictionTab from './tabs/PredictionTab';
import AnomaliesTab from './tabs/AnomaliesTab';
import PolTab from './tabs/PolTab';
import { useFlight } from '../../context/FlightContext';
import { useTheme } from '../../context/ThemeContext';
import { isPlaceholder, prettyValue, normalizeKey } from '../../lib/displayFormat';

const TABS = [
  { id: 'overview', label: 'Overview' },
  { id: 'history', label: 'History' },
  { id: 'prediction', label: 'Prediction' },
  { id: 'anomalies', label: 'Anomalies' },
  { id: 'pol', label: 'POL' },
];

const TYPE_COLORS = {
  military: { text: '#fb923c', border: 'rgba(249,115,22,0.2)', bg: 'rgba(249,115,22,0.06)' },
  private: { text: '#60a5fa', border: 'rgba(59,130,246,0.2)', bg: 'rgba(59,130,246,0.06)' },
  uav: { text: '#c084fc', border: 'rgba(168,85,247,0.2)', bg: 'rgba(168,85,247,0.06)' },
  other: { text: '#9ca3af', border: 'rgba(156,163,175,0.2)', bg: 'rgba(156,163,175,0.06)' },
};

const STATUS_LABELS = {
  normal: { text: '#4ade80', bg: 'rgba(34,197,94,0.1)', border: 'rgba(34,197,94,0.2)' },
  watch: { text: '#fbbf24', bg: 'rgba(245,158,11,0.1)', border: 'rgba(245,158,11,0.2)' },
  anomaly: { text: '#f87171', bg: 'rgba(239,68,68,0.1)', border: 'rgba(239,68,68,0.2)' },
};

const MIN_W = 320;
const MAX_W = 700;
const DEFAULT_W = 420;
const COLLAPSED_W = 48;

function TabContent({ flight, activeTab }) {
  switch (activeTab) {
    case 'overview': return <OverviewTab flight={flight} />;
    case 'history': return <HistoryTab flight={flight} />;
    case 'prediction': return <PredictionTab flight={flight} />;
    case 'anomalies': return <AnomaliesTab flight={flight} />;
    case 'pol': return <PolTab flight={flight} />;
    default: return null;
  }
}

// ─── Drag resize handle ──────────────────────────────────────────────────────
function ResizeHandle({ onMouseDown, isDark }) {
  const [hovered, setHovered] = useState(false);
  return (
    <div
      onMouseDown={onMouseDown}
      onMouseEnter={() => setHovered(true)}
      onMouseLeave={() => setHovered(false)}
      style={{
        position: 'absolute',
        left: 0, top: 0, bottom: 0,
        width: hovered ? '6px' : '4px',
        cursor: 'col-resize',
        zIndex: 20,
        background: hovered
          ? 'linear-gradient(180deg,#3b82f6,#6366f1)'
          : (isDark ? 'rgba(255,255,255,0.04)' : 'rgba(0,0,0,0.06)'),
        borderRadius: '0 3px 3px 0',
        boxShadow: hovered ? '0 0 14px rgba(99,102,241,0.55)' : 'none',
        transition: 'width 0.15s, background 0.15s, box-shadow 0.15s',
        display: 'flex',
        alignItems: 'center',
        justifyContent: 'center',
      }}
    >
      {hovered && (
        <div style={{ display: 'flex', flexDirection: 'column', gap: '4px', pointerEvents: 'none' }}>
          {[0, 1, 2, 3, 4].map(i => (
            <div key={i} style={{ width: '2px', height: '2px', borderRadius: '50%', background: '#fff', opacity: 0.9 }} />
          ))}
        </div>
      )}
    </div>
  );
}

// ─── Collapsed sidebar strip ─────────────────────────────────────────────────
function CollapsedStrip({ flight, onExpand, isDark }) {
  const tc = TYPE_COLORS[flight.type] ?? TYPE_COLORS.other;
  const sl = STATUS_LABELS[flight.status] ?? STATUS_LABELS.normal;
  return (
    <div
      onClick={onExpand}
      onKeyDown={(e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); onExpand(); } }}
      role="button"
      tabIndex={0}
      aria-label="Show flight details"
      title="Show flight details"
      style={{
        width: `${COLLAPSED_W}px`, height: '100%',
        display: 'flex', flexDirection: 'column', alignItems: 'center',
        justifyContent: 'space-between', paddingTop: '16px', paddingBottom: '16px',
        background: isDark ? '#060814' : '#f8fafc',
        borderLeft: `1px solid ${isDark ? '#16223A' : '#e4e4e7'}`,
        boxShadow: isDark ? '-8px 0 40px rgba(0,0,0,0.5)' : '-4px 0 20px rgba(0,0,0,0.08)',
        cursor: 'pointer', userSelect: 'none',
      }}
    >
      {/* Expand chevron + label */}
      <div style={{ display: 'flex', flexDirection: 'column', alignItems: 'center', flexShrink: 0 }}>
      <div style={{
        width: '28px', height: '28px', borderRadius: '8px',
        display: 'flex', alignItems: 'center', justifyContent: 'center',
        background: isDark ? 'rgba(59,130,246,0.12)' : 'rgba(59,130,246,0.08)',
        border: '1px solid #3b82f6',
        boxShadow: '0 0 10px rgba(59,130,246,0.45)',
        color: '#3b82f6', flexShrink: 0,
      }}>
        <svg width="12" height="12" viewBox="0 0 24 24" fill="none"
          stroke="currentColor" strokeWidth="2.5" strokeLinecap="round" strokeLinejoin="round">
          <polyline points="15 18 9 12 15 6" />
        </svg>
      </div>
      <div style={{
        writingMode: 'vertical-rl', transform: 'rotate(180deg)', marginTop: '6px',
        fontFamily: 'monospace', fontSize: '9px', fontWeight: 700, letterSpacing: '0.2em',
        color: isDark ? '#60a5fa' : '#3b82f6', opacity: 0.85, flexShrink: 0,
      }}>
        DETAILS
      </div>
      </div>

      {/* Middle content */}
      <div style={{ flex: 1, display: 'flex', flexDirection: 'column', alignItems: 'center', justifyContent: 'center', gap: '12px' }}>
        <div style={{
          width: '32px', height: '32px', borderRadius: '10px', background: '#000',
          border: '1px solid #16223A', display: 'flex', alignItems: 'center', justifyContent: 'center',
        }}>
          <PlaneIcon size={16} color={flight.color} heading={flight.heading} />
        </div>

        <div style={{
          writingMode: 'vertical-rl', textOrientation: 'mixed', transform: 'rotate(180deg)',
          fontFamily: 'monospace', fontWeight: 900, fontSize: '11px', letterSpacing: '0.1em',
          color: flight.color, textTransform: 'uppercase',
          maxHeight: '130px', overflow: 'hidden', whiteSpace: 'nowrap',
        }}>
          {flight.callsign}
        </div>

        {/* Status glow dot */}
        <div style={{
          width: '8px', height: '8px', borderRadius: '50%',
          background: sl.text, boxShadow: `0 0 8px ${sl.text}`,
        }} />
      </div>

      {/* Type badge */}
      <div style={{
        writingMode: 'vertical-rl', transform: 'rotate(180deg)',
        fontSize: '8px', fontWeight: 800, letterSpacing: '0.12em', textTransform: 'uppercase',
        padding: '6px 4px', borderRadius: '6px',
        background: tc.bg, color: tc.text, border: `1px solid ${tc.border}`,
      }}>
        {flight.type}
      </div>
    </div>
  );
}

// ─── Main component ──────────────────────────────────────────────────────────
export default function DetailPanel() {
  const { panelsExpandToken, selectedFlight, selectFlight, setHistoryOverridePoint, isWatchlisted, toggleWatchlist, pathPick } = useFlight();
  const { isDark } = useTheme();
  const [activeTab, setActiveTab] = useState('overview');
  const [width, setWidth] = useState(DEFAULT_W);
  const [collapsed, setCollapsed] = useState(false);

  useEffect(() => {
    const root = document.querySelector('.adsb-root');
    if (!root) return undefined;
    root.style.setProperty('--adsb-detail-panel-offset', `${selectedFlight ? (collapsed ? COLLAPSED_W : width) : 0}px`);
    return () => root.style.removeProperty('--adsb-detail-panel-offset');
  }, [selectedFlight, collapsed, width]);

  const starred = isWatchlisted(selectedFlight?.hex, selectedFlight?.callsign);

  // Refs for drag-resize
  const widthRef = useRef(DEFAULT_W);
  const startXRef = useRef(null);
  const startWRef = useRef(null);

  // Reset on new selection or tab change away from history
  useEffect(() => {
    if (selectedFlight) {
      setActiveTab('overview');
      setCollapsed(false);
      setHistoryOverridePoint?.(null);
    }
  }, [selectedFlight?.id]); // eslint-disable-line react-hooks/exhaustive-deps

  // A click on the map path opens History; HistoryTab then selects the closest row.
  useEffect(() => {
    if (!pathPick) return;
    setActiveTab('history');
    setCollapsed(false);
  }, [pathPick?.token]); // eslint-disable-line react-hooks/exhaustive-deps

  // Re-clicking the selected aircraft on the map reopens the panel (active tab untouched).
  const seenExpandToken = useRef(panelsExpandToken);
  useEffect(() => {
    if (seenExpandToken.current === panelsExpandToken) return;
    seenExpandToken.current = panelsExpandToken;
    setCollapsed(false);
  }, [panelsExpandToken]);

  useEffect(() => {
    if (activeTab !== 'history') {
      setHistoryOverridePoint?.(null);
    }
  }, [activeTab, setHistoryOverridePoint]);

  const handleResizeMouseDown = useCallback((e) => {
    e.preventDefault();
    startXRef.current = e.clientX;
    startWRef.current = widthRef.current;

    const onMove = (mv) => {
      const delta = startXRef.current - mv.clientX;  // moving left = larger panel
      const newW = Math.min(MAX_W, Math.max(MIN_W, startWRef.current + delta));
      widthRef.current = newW;
      setWidth(newW);
    };
    const onUp = () => {
      window.removeEventListener('mousemove', onMove);
      window.removeEventListener('mouseup', onUp);
      document.body.style.cursor = '';
      document.body.style.userSelect = '';
    };
    document.body.style.cursor = 'col-resize';
    document.body.style.userSelect = 'none';
    window.addEventListener('mousemove', onMove);
    window.addEventListener('mouseup', onUp);
  }, []);

  const tc = TYPE_COLORS[selectedFlight?.type] ?? TYPE_COLORS.other;
  const sl = STATUS_LABELS[selectedFlight?.status] ?? STATUS_LABELS.normal;

  return (
    <AnimatePresence>
      {selectedFlight && (
        <motion.div
          initial={{ x: '100%', opacity: 0 }}
          animate={{ x: 0, opacity: 1 }}
          exit={{ x: '100%', opacity: 0 }}
          transition={{ duration: 0.28, ease: [0.23, 1, 0.32, 1] }}
          style={{ display: 'flex', height: '100%', pointerEvents: 'auto', position: 'relative' }}
        >
          {/* Collapsed: show the strip but keep the full panel mounted (hidden) so the
              History tab keeps its date, rows and picked point when it is reopened. */}
          {collapsed && (
            <CollapsedStrip
              flight={selectedFlight}
              onExpand={() => setCollapsed(false)}
              isDark={isDark}
            />
          )}
          {(
            <div style={{
              width: `${width}px`, height: '100%',
              display: collapsed ? 'none' : 'flex', flexDirection: 'column', position: 'relative',
              background: isDark ? '#060814' : '#f8fafc',
              borderLeft: `1px solid ${isDark ? '#16223A' : '#e4e4e7'}`,
              boxShadow: isDark ? '-10px 0 50px rgba(0,0,0,0.5)' : '-6px 0 30px rgba(0,0,0,0.08)',
            }}>
              {/* ── Drag handle ── */}
              <ResizeHandle onMouseDown={handleResizeMouseDown} isDark={isDark} />

              {/* ── Header ── */}
              <div style={{ padding: '22px 26px 14px 26px', flexShrink: 0 }}>
                {(() => {
                  const criticalSquawk = ['7500', '7600', '7700'].includes(String(selectedFlight.squawk || selectedFlight.raw?.squawk || '').trim());
                  const isAlertTriggered = (
                    selectedFlight.raw?.has_anomaly ||
                    selectedFlight.raw?.is_anomaly ||
                    selectedFlight.raw?.anomaly_type ||
                    ['critical', 'anomaly'].includes(String(selectedFlight.status || '').toLowerCase()) ||
                    criticalSquawk
                  );
                  const standing = highInterestReason(selectedFlight);
                  if (!isAlertTriggered && !standing) return null;
                  // A red aircraft always gets the red banner; the Anomalies tab lists the rule(s) behind it.
                  const reason = criticalSquawk ? `Emergency squawk ${selectedFlight.squawk || selectedFlight.raw?.squawk}`
                    : (isAlertTriggered ? (selectedFlight.raw?.anomaly_description || selectedFlight.raw?.description || '') : standing);
                  return (
                    <div className="mb-3.5 p-3 rounded-xl border font-bold font-mono text-xs bg-red-950/80 border-red-500/80 shadow-[0_0_25px_rgba(239,68,68,0.35)] text-red-300">
                      <div className="flex items-center justify-between gap-2">
                        <span className="flex items-center gap-2">
                          <span className="w-2.5 h-2.5 rounded-full bg-red-500" />
                          {isAlertTriggered ? '🚨 ALERT RAISED BY THE RULE ENGINE' : '🚨 HIGH-INTEREST AIRCRAFT'}
                        </span>
                        <span className="px-2 py-0.5 rounded text-[10px] font-black uppercase tracking-wider text-white bg-red-500">
                          {criticalSquawk ? `SQUAWK ${selectedFlight.squawk}` : (isAlertTriggered ? String(selectedFlight.raw?.anomaly_type || selectedFlight.status || 'ALERT').replace(/_/g, ' ') : 'ALWAYS RED')}
                        </span>
                      </div>
                      {reason && <div className="mt-1.5 text-[11px] font-normal leading-snug text-red-200">{reason} <span className="opacity-70">(the Anomalies tab lists the details)</span></div>}
                    </div>
                  );
                })()}
                <div style={{ display: 'flex', alignItems: 'flex-start', justifyContent: 'space-between' }}>

                  {/* Left: plane icon + callsign */}
                  <div style={{ display: 'flex', flexDirection: 'column', gap: '5px', minWidth: 0, flex: 1 }}>
                    <div style={{ display: 'flex', alignItems: 'center', gap: '10px' }}>
                      <div style={{
                        padding: '8px', borderRadius: '12px', background: '#000',
                        border: '1px solid #16223A', flexShrink: 0,
                      }}>
                        <PlaneIcon size={18} color={selectedFlight.color} heading={selectedFlight.heading} />
                      </div>
                      <span style={{
                        fontFamily: 'monospace', fontWeight: 900, fontSize: '20px',
                        letterSpacing: '-0.02em', textTransform: 'uppercase',
                        color: selectedFlight.color, overflow: 'hidden',
                        textOverflow: 'ellipsis', whiteSpace: 'nowrap',
                      }}>
                        {selectedFlight.callsign}
                      </span>
                    </div>
                    <div style={{ fontSize: '12px', fontWeight: 600, marginLeft: '4px', color: isDark ? '#8492D3' : '#64748b', display: 'flex', alignItems: 'center', gap: '6px' }}>
                      <span>{isPlaceholder(selectedFlight.aircraft) ? null : prettyValue(selectedFlight.aircraft)}</span>
                      {(() => {
                        const regC = selectedFlight.reg_country || selectedFlight.country || selectedFlight.raw?.reg_country || selectedFlight.raw?.country;
                        const flag = selectedFlight.country_flag || selectedFlight.flag || selectedFlight.raw?.country_flag;
                        if (!regC || ['n/a', 'none', 'unknown', '----', '—'].includes(String(regC).toLowerCase().trim())) return null;
                        return (
                          <>
                            <span style={{ opacity: 0.4 }}>•</span>
                            <span style={{ color: isDark ? '#93C5FD' : '#2563EB', fontWeight: 700 }} className="inline-flex items-center gap-1">
                              {flag && <span>{flag}</span>}
                              <span>{regC}</span>
                            </span>
                          </>
                        );
                      })()}
                    </div>
                  </div>

                  {/* Right: buttons + badges */}
                  <div style={{ display: 'flex', flexDirection: 'column', alignItems: 'flex-end', gap: '7px', paddingTop: '2px', flexShrink: 0, marginLeft: '12px' }}>

                    {/* Action buttons */}
                    <div style={{ display: 'flex', gap: '5px' }}>
                      {/* Watchlist toggle */}
                      <button
                        onClick={() => toggleWatchlist(selectedFlight)}
                        title={starred ? "Remove from Flights of Interest" : "Add to Flights of Interest"}
                        style={{
                          width: '28px', height: '28px', borderRadius: '8px', cursor: 'pointer',
                          border: `1px solid ${starred ? 'rgba(245,158,11,0.5)' : (isDark ? '#2a2a2a' : '#e2e8f0')}`,
                          background: starred ? 'rgba(245,158,11,0.15)' : (isDark ? '#1a1a1a' : '#f1f5f9'),
                          color: starred ? '#fbbf24' : (isDark ? '#64748b' : '#94a3b8'),
                          display: 'flex', alignItems: 'center', justifyContent: 'center',
                          transition: 'all 0.15s ease'
                        }}
                        onMouseEnter={e => {
                          if (!starred) {
                            e.currentTarget.style.background = 'rgba(245,158,11,0.1)';
                            e.currentTarget.style.color = '#fbbf24';
                            e.currentTarget.style.borderColor = 'rgba(245,158,11,0.3)';
                          }
                        }}
                        onMouseLeave={e => {
                          if (!starred) {
                            e.currentTarget.style.background = isDark ? '#1a1a1a' : '#f1f5f9';
                            e.currentTarget.style.color = isDark ? '#64748b' : '#94a3b8';
                            e.currentTarget.style.borderColor = isDark ? '#2a2a2a' : '#e2e8f0';
                          }
                        }}
                      >
                        <svg width="12" height="12" viewBox="0 0 24 24" fill={starred ? "#fbbf24" : "none"}
                          stroke={starred ? "#fbbf24" : "currentColor"} strokeWidth="2.5" strokeLinecap="round" strokeLinejoin="round">
                          <polygon points="12 2 15.09 8.26 22 9.27 17 14.14 18.18 21.02 12 17.77 5.82 21.02 7 14.14 2 9.27 8.91 8.26 12 2" />
                        </svg>
                      </button>

                      {/* Minimize */}
                      <button
                        onClick={() => setCollapsed(true)}
                        title="Minimize to sidebar"
                        style={{
                          width: '28px', height: '28px', borderRadius: '8px', cursor: 'pointer',
                          border: `1px solid ${isDark ? '#2a2a2a' : '#e2e8f0'}`,
                          background: isDark ? '#1a1a1a' : '#f1f5f9',
                          color: isDark ? '#64748b' : '#94a3b8',
                          display: 'flex', alignItems: 'center', justifyContent: 'center',
                        }}
                        onMouseEnter={e => { e.currentTarget.style.background = isDark ? '#252525' : '#e8edf4'; e.currentTarget.style.color = isDark ? '#cbd5e1' : '#475569'; }}
                        onMouseLeave={e => { e.currentTarget.style.background = isDark ? '#1a1a1a' : '#f1f5f9'; e.currentTarget.style.color = isDark ? '#64748b' : '#94a3b8'; }}
                      >
                        <svg width="10" height="10" viewBox="0 0 24 24" fill="none"
                          stroke="currentColor" strokeWidth="2.5" strokeLinecap="round">
                          <polyline points="9 18 15 12 9 6" />
                        </svg>
                      </button>

                      {/* Close */}
                      <button
                        onClick={() => selectFlight(null)}
                        title="Close panel"
                        style={{
                          width: '28px', height: '28px', borderRadius: '8px', cursor: 'pointer',
                          border: `1px solid ${isDark ? '#2a2a2a' : '#e2e8f0'}`,
                          background: isDark ? '#1a1a1a' : '#f1f5f9',
                          color: isDark ? '#64748b' : '#94a3b8',
                          display: 'flex', alignItems: 'center', justifyContent: 'center',
                        }}
                        onMouseEnter={e => { e.currentTarget.style.background = 'rgba(239,68,68,0.12)'; e.currentTarget.style.color = '#f87171'; e.currentTarget.style.borderColor = 'rgba(239,68,68,0.3)'; }}
                        onMouseLeave={e => { e.currentTarget.style.background = isDark ? '#1a1a1a' : '#f1f5f9'; e.currentTarget.style.color = isDark ? '#64748b' : '#94a3b8'; e.currentTarget.style.borderColor = isDark ? '#2a2a2a' : '#e2e8f0'; }}
                      >
                        <svg width="10" height="10" viewBox="0 0 24 24" fill="none"
                          stroke="currentColor" strokeWidth="2.5" strokeLinecap="round" strokeLinejoin="round">
                          <line x1="18" y1="6" x2="6" y2="18" /><line x1="6" y1="6" x2="18" y2="18" />
                        </svg>
                      </button>
                    </div>

                    {/* Status */}
                    <span style={{
                      fontSize: '9px', fontWeight: 800, padding: '3px 8px', borderRadius: '6px',
                      border: `1px solid ${sl.border}`, background: sl.bg, color: sl.text,
                      textTransform: 'uppercase', letterSpacing: '0.1em',
                    }}>
                      {selectedFlight.status}
                    </span>

                    {/* Type (hidden when the subtitle already says it) */}
                    {!isPlaceholder(selectedFlight.type) &&
                      !normalizeKey(selectedFlight.aircraft).includes(normalizeKey(selectedFlight.type)) && (
                    <span style={{
                      fontSize: '9px', fontWeight: 800, padding: '3px 8px', borderRadius: '6px',
                      border: `1px solid ${tc.border}`, background: tc.bg, color: tc.text,
                      textTransform: 'uppercase', letterSpacing: '0.1em',
                    }}>
                      {selectedFlight.type}
                    </span>
                    )}

                    {/* REG COUNTRY: the subtitle already shows it; keep the badge only to flag a prediction */}
                    {(() => {
                      const rc = selectedFlight.reg_country || selectedFlight.raw?.reg_country;
                      if (!rc || ['—', '----', 'unknown', 'n/a', 'none', ''].includes(String(rc).toLowerCase().trim())) return null;
                      const isPred = selectedFlight.is_country_predicted || selectedFlight.raw?.is_country_predicted || String(rc).toLowerCase().includes('(predicted)');
                      const rcDisplay = String(rc).replace(/ \(predicted\)/i, '').trim();
                      if (!isPred) return null;
                      return (
                        <span style={{
                          fontSize: '9px', fontWeight: 700, padding: '3px 8px', borderRadius: '6px',
                          border: isDark ? '1px solid #2a2a35' : '1px solid #e2e8f0',
                          background: isDark ? '#1a1a24' : '#f8fafc',
                          color: isDark ? '#cbd5e1' : '#475569',
                          textTransform: 'uppercase', letterSpacing: '0.08em',
                        }}>
                          {rcDisplay}{isPred ? ' (predicted)' : ''}
                        </span>
                      );
                    })()}
                  </div>
                </div>

                {/* Quick stats */}
                <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: '10px', marginTop: '16px' }}>
                  {[
                    { label: 'ALTITUDE', value: (selectedFlight.altitude ?? 0).toLocaleString(), unit: 'ft' },
                    { label: 'GND SPEED', value: selectedFlight.speed ?? 0, unit: 'kts' },
                  ].map(s => (
                    <div key={s.label} style={{
                      padding: '11px 14px', borderRadius: '14px',
                      border: `1px solid ${isDark ? '#16223A' : '#e4e4e7'}`,
                      background: isDark ? 'rgba(0,0,0,0.4)' : '#fff',
                      boxShadow: isDark ? 'none' : '0 1px 4px rgba(0,0,0,0.05)',
                    }}>
                      <div style={{ fontSize: '9px', fontWeight: 800, letterSpacing: '0.12em', marginBottom: '5px', color: isDark ? '#475569' : '#94a3b8', textTransform: 'uppercase' }}>
                        {s.label}
                      </div>
                      <div style={{ fontSize: '16px', fontFamily: 'monospace', fontWeight: 700, color: isDark ? '#e2e8f0' : '#1e293b' }}>
                        {s.value}
                        <span style={{ fontSize: '9px', fontWeight: 700, opacity: 0.4, marginLeft: '4px', textTransform: 'uppercase' }}>{s.unit}</span>
                      </div>
                    </div>
                  ))}
                </div>
              </div>

              {/* ── Tabs ── */}
              <div style={{ padding: '0 18px 8px 18px', flexShrink: 0 }}>
                <div style={{
                  display: 'flex', padding: '3px', borderRadius: '14px', gap: '2px', overflowX: 'auto',
                  background: isDark ? '#000' : 'rgba(148,163,184,0.12)',
                }}>
                  {TABS.map(tab => {
                    const active = activeTab === tab.id;
                    return (
                      <button key={tab.id} onClick={() => setActiveTab(tab.id)} style={{
                        flex: '1 1 0', minWidth: 0, padding: '7px 4px',
                        fontSize: '10px', fontWeight: 700, letterSpacing: '0.02em',
                        borderRadius: '11px', border: 'none', cursor: 'pointer',
                        background: active ? (isDark ? '#0A112B' : '#fff') : 'transparent',
                        color: active ? (isDark ? '#60a5fa' : '#2563eb') : (isDark ? '#475569' : '#94a3b8'),
                        boxShadow: active ? (isDark ? '0 2px 12px rgba(0,0,0,0.4)' : '0 1px 4px rgba(0,0,0,0.1)') : 'none',
                        whiteSpace: 'nowrap', transition: 'background 0.2s, color 0.2s, box-shadow 0.2s',
                      }}>
                        {tab.label}
                      </button>
                    );
                  })}
                </div>
              </div>

              {/* ── Tab content ── */}
              <div className="custom-scrollbar" style={{ flex: 1, overflowY: 'auto', padding: '8px 22px 22px 22px' }}>
                <AnimatePresence mode="wait">
                  <motion.div
                    key={`${selectedFlight.id}-${activeTab}`}
                    initial={{ opacity: 0, y: 4 }} animate={{ opacity: 1, y: 0 }}
                    exit={{ opacity: 0, y: -4 }} transition={{ duration: 0.14 }}
                  >
                    <div style={{ color: isDark ? '#cbd5e1' : '#334155' }}>
                      <TabContent flight={selectedFlight} activeTab={activeTab} />
                    </div>
                  </motion.div>
                </AnimatePresence>
              </div>

              {/* ── Footer ── */}
              <div style={{
                padding: '11px 22px', flexShrink: 0,
                borderTop: `1px solid ${isDark ? '#16223A' : '#e4e4e7'}`,
                background: isDark ? 'rgba(0,0,0,0.3)' : 'rgba(248,250,252,0.8)',
                display: 'flex', justifyContent: 'space-between', alignItems: 'center',
              }}>
                <div style={{ fontSize: '9px', fontWeight: 800, letterSpacing: '0.1em', textTransform: 'uppercase', color: isDark ? '#9ca3af' : '#71717a' }}>
                  SQUAWK: <span style={{ color: '#3b82f6', fontFamily: 'monospace' }}>{selectedFlight.squawk}</span>
                </div>
                <div style={{ fontSize: '9px', fontWeight: 800, letterSpacing: '0.1em', textTransform: 'uppercase', color: isDark ? '#9ca3af' : '#71717a' }}>
                  LAST SEEN (UTC): {selectedFlight.lastSeen}
                </div>
              </div>
            </div>
          )}
        </motion.div>
      )}
    </AnimatePresence>
  );
}
