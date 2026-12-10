import { useCallback, useRef, useState, useEffect, useMemo } from 'react';
import { useTheme } from '../context/ThemeContext';
import { useFlight } from '../context/FlightContext';
import { motion, AnimatePresence } from 'framer-motion';
import { api } from '../lib/api';
import { serverNow, serverNowMs, useServerClock } from '../lib/serverClock';
import { MIN_DB_DATE, getTodayUtcDateStr, getVisibleTimeWindow, mapZoneEventsToStrips } from '../lib/flightUtils';
import DateInput from '../../../../components/DateInput'
import { formatDate, formatDateTime, formatTime, getDisplayTz, tzOffsetMs } from '../../../../lib/dateFormat'

function pad(n) { return String(n).padStart(2, '0'); }
// Timeline labels in the module's chosen zone (dd/mm/yyyy, 24-hour). The timeline itself still runs
// on UTC days; only what is shown changes.
function formatShortDate(d) {
  if (!d || isNaN(d.getTime())) return '';
  return formatDate(d);
}
// '1h 59m' / '4m 12s' / '45s' for the clock-skew badge.
function fmtSkew(secs) {
  const h = Math.floor(secs / 3600), m = Math.floor((secs % 3600) / 60), x = secs % 60;
  return h ? `${h}h ${m}m` : m ? `${m}m ${x}s` : `${x}s`;
}
function todayMidnight() { const d = serverNow(); d.setUTCHours(0,0,0,0); return d; }

// SVG Icons
function PlayIcon() {
  return <svg width="14" height="14" viewBox="0 0 24 24" fill="currentColor"><polygon points="5 3 19 12 5 21 5 3"/></svg>;
}
function PauseIcon() {
  return <svg width="14" height="14" viewBox="0 0 24 24" fill="currentColor"><rect x="6" y="4" width="4" height="16"/><rect x="14" y="4" width="4" height="16"/></svg>;
}
function StepBackIcon() {
  return <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.5" strokeLinecap="round" strokeLinejoin="round"><polyline points="15 18 9 12 15 6"/></svg>;
}
function StepForwardIcon() {
  return <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.5" strokeLinecap="round" strokeLinejoin="round"><polyline points="9 18 15 12 9 6"/></svg>;
}
function CalendarIcon() {
  return <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><rect x="3" y="4" width="18" height="18" rx="2" ry="2"/><line x1="16" y1="2" x2="16" y2="6"/><line x1="8" y1="2" x2="8" y2="6"/><line x1="3" y1="10" x2="21" y2="10"/></svg>;
}
function InfoIcon() {
  return <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><circle cx="12" cy="12" r="10"/><line x1="12" y1="16" x2="12" y2="12"/><line x1="12" y1="8" x2="12.01" y2="8"/></svg>;
}

// Draggable Scrubber Track supporting Single Date & Multi-day Date Range
function ScrubberTrack({
  isLive,
  isDark,
  onChange,
  zoneEvents,
  zoomLevel,
  isRangeMode,
  startDate,
  endDate,
  currentTimestamp,
  nowMs,
}) {
  const trackRef = useRef(null);
  const [previewTimestamp, setPreviewTimestamp] = useState(null);
  const pendingTimestampRef = useRef(null);
  const dragging = useRef(false);

  // Determine time boundaries
  const rangeStartMs = useMemo(() => {
    if (!startDate) return Math.min(todayMidnight().getTime(), nowMs);
    const d = new Date(startDate);
    d.setUTCHours(0,0,0,0);
    return Math.min(d.getTime(), nowMs);
  }, [startDate, nowMs]);

  const rangeEndMs = useMemo(() => {
    const selectedEndMs = !isRangeMode || !endDate
      ? rangeStartMs + 86400000 - 1
      : Date.parse(`${endDate}T23:59:59.999Z`);
    return Math.max(rangeStartMs, Math.min(selectedEndMs, nowMs));
  }, [isRangeMode, endDate, rangeStartMs, nowMs]);

  const visibleRange = useMemo(
    () => getVisibleTimeWindow(rangeStartMs, rangeEndMs, zoomLevel, currentTimestamp?.getTime()),
    [rangeStartMs, rangeEndMs, zoomLevel, currentTimestamp],
  );
  const startMs = visibleRange.startMs;
  const endMs = visibleRange.endMs;
  const totalRangeMs = Math.max(1, endMs - startMs);
  const zoneStrips = useMemo(() => mapZoneEventsToStrips(zoneEvents, startMs, endMs), [zoneEvents, startMs, endMs]);

  // Compute Scrubber percentage
  const currentMs = Math.min(previewTimestamp?.getTime() ?? currentTimestamp?.getTime() ?? startMs, nowMs);
  const pct = Math.max(0, Math.min(100, ((currentMs - startMs) / totalRangeMs) * 100));

  // Generate Ticks based on Zoom level and Date Range
  const displayTz = getDisplayTz();
  const ticks = useMemo(() => {
    const tickList = [];
    const hourMs = 3_600_000;
    const dayMs = 86_400_000;
    // Ticks fall on the display zone's own hours and midnights (IST hours are UTC :30).
    const offset = tzOffsetMs(displayTz, new Date(startMs));
    const firstMidnight = Math.ceil((startMs + offset) / dayMs) * dayMs - offset;
    if (totalRangeMs > dayMs) {
      for (let t = firstMidnight; t <= endMs; t += dayMs) {
        tickList.push({ pct: ((t - startMs) / totalRangeMs) * 100, label: formatShortDate(new Date(t)), isDayHeader: true });
      }
    }
    const hourStep = zoomLevel >= 6 ? 1 : zoomLevel >= 3 ? 2 : 3;
    for (let t = Math.ceil((startMs + offset) / (hourStep * hourMs)) * hourStep * hourMs - offset; t <= endMs; t += hourStep * hourMs) {
      const date = new Date(t);
      const hour = new Date(t + offset).getUTCHours();
      const isMidnight = hour === 0;
      tickList.push({
        pct: ((t - startMs) / totalRangeMs) * 100,
        label: isMidnight ? formatShortDate(date) : `${pad(hour)}:00`,
        isDayHeader: isMidnight,
      });
    }
    if (tickList.length === 0 || tickList[0].pct > 1) {
      const start = new Date(startMs);
      // The window can start off the hour in the display zone (UTC midnight is 05:30 IST).
      tickList.unshift({ pct: 0, label: `${formatShortDate(start)} ${formatTime(start, displayTz, { label: false })}`, isDayHeader: true });
      // Its dd/mm/yyyy HH:mm label is wide: drop regular ticks it would overlap.
      for (let k = tickList.length - 1; k > 0; k--) if (tickList[k].pct < 9) tickList.splice(k, 1);
    }

    return tickList;
  }, [startMs, endMs, totalRangeMs, zoomLevel, displayTz]);

  const timestampFromEvent = useCallback((e) => {
    const rect = trackRef.current.getBoundingClientRect();
    const x = (e.clientX - rect.left) / rect.width;
    const clampedPct = Math.max(0, Math.min(1, x));
    return new Date(Math.min(startMs + clampedPct * totalRangeMs, serverNowMs()));
  }, [startMs, totalRangeMs]);

  const commit = useCallback((ts) => {
    pendingTimestampRef.current = ts;
    setPreviewTimestamp(ts);
  }, []);

  const onPointerDown = useCallback((e) => {
    e.preventDefault();
    dragging.current = true;
    trackRef.current.setPointerCapture(e.pointerId);
    commit(timestampFromEvent(e));
  }, [timestampFromEvent, commit]);

  const onPointerMove = useCallback((e) => {
    if (!dragging.current) return;
    commit(timestampFromEvent(e));
  }, [timestampFromEvent, commit]);

  const onPointerUp = useCallback(() => {
    if (!dragging.current) return;
    dragging.current = false;
    const timestamp = pendingTimestampRef.current;
    pendingTimestampRef.current = null;
    setPreviewTimestamp(null);
    if (timestamp) onChange(timestamp);
  }, [onChange]);

  const onPointerCancel = useCallback(() => {
    dragging.current = false;
    pendingTimestampRef.current = null;
    setPreviewTimestamp(null);
  }, []);

  const accent = isLive ? '#22c55e' : '#f59e0b';
  // These were hardcoded to a white-based rgba() regardless of theme, so the
  // track/ticks were nearly invisible once the panel background actually
  // turned light (see ThemeContext.jsx) -- branch on isDark like the rest of
  // the bar now does.
  const trackBg = isDark ? 'rgba(255,255,255,0.12)' : 'rgba(15,23,42,0.12)';
  const tickDim = isDark ? 'rgba(255,255,255,0.3)' : 'rgba(15,23,42,0.35)';

  return (
    <div className="flex-1 flex flex-col justify-center min-w-0 select-none px-2">
      <div
        ref={trackRef}
        className="relative w-full cursor-pointer h-7 flex items-center"
        onPointerDown={onPointerDown}
        onPointerMove={onPointerMove}
        onPointerUp={onPointerUp}
        onPointerCancel={onPointerCancel}
      >
        {/* Zone stripes */}
        {zoneStrips && zoneStrips.map((strip, idx) => (
          <div
            key={idx}
            className="absolute h-4"
            style={{
              top: '50%',
              transform: 'translateY(-50%)',
              left: `${strip.left}%`,
              width: `${strip.width}%`,
              backgroundColor: strip.zone === 'BREACH' ? 'rgba(239, 68, 68, 0.4)' : 'rgba(245, 158, 11, 0.3)',
              borderRadius: 2,
              pointerEvents: 'none',
              borderLeft: '1px solid #ef4444',
              borderRight: '1px solid #ef4444',
            }}
          />
        ))}

        {/* Base Track Line */}
        <div
          className="absolute left-0 right-0 h-1.5 rounded-full pointer-events-none"
          style={{ backgroundColor: trackBg }}
        />

        {/* Filled Portion */}
        <div
          className="absolute left-0 h-1.5 rounded-full pointer-events-none"
          style={{ width: `${pct}%`, backgroundColor: accent }}
        />

        {/* Ticks & Labels */}
        <div className="absolute inset-0 pointer-events-none z-0">
          {ticks.map((t, idx) => (
            <div key={idx} className="absolute pointer-events-none" style={{ left: `${t.pct}%`, top: '50%', transform: 'translateX(-50%)' }}>
              <div
                className={`w-[1.5px] -translate-y-1/2 pointer-events-none ${t.isDayHeader ? 'h-3.5 bg-amber-400/80 font-bold' : 'h-2.5'}`}
                style={{ backgroundColor: t.isDayHeader ? '#f59e0b' : tickDim }}
              />
              <span
                className={`absolute top-2.5 left-1/2 -translate-x-1/2 whitespace-nowrap font-mono pointer-events-none ${
                  t.isDayHeader
                    ? 'text-[10px] text-amber-500 font-bold tracking-wider'
                    : `text-[9px] font-medium ${isDark ? 'text-slate-400' : 'text-slate-500'}`
                }`}
              >
                {t.label}
              </span>
            </div>
          ))}
        </div>

        {/* Diamond Playhead Handle */}
        <div
          className="absolute top-1/2 -translate-y-1/2 -translate-x-1/2 pointer-events-none z-10"
          style={{ left: `${pct}%` }}
        >
          <div className={`w-4 h-4 rotate-45 rounded-[2px] shadow-lg border-2 ${isDark ? 'border-white' : 'border-white'}`} style={{ backgroundColor: accent }} />
          <div className="absolute top-5 left-1/2 -translate-x-1/2 w-0.5 h-6 bg-amber-400/80 pointer-events-none" />
        </div>
      </div>
    </div>
  );
}

export default function TimeBar({ open, onToggle }) {
  const { isDark } = useTheme();
  const {
    isLive, viewDate, viewMinutes, setViewTime, goLive, loading, selectedFlight,
    isPlaying, togglePlay, playbackSpeed, setPlaybackSpeed, timelineZoom, setTimelineZoom, stepTime,
    isRangeMode, setIsRangeMode, rangeStartDateStr, setRangeStartDateStr, rangeEndDateStr, setRangeEndDateStr
  } = useFlight();

  const [zoneEvents, setZoneEvents] = useState([]);
  const [clockNow, setClockNow] = useState(() => serverNow());
  const { browserSkewMs, latestPositionAt, dataAgeMs, serverDbSkewS, synced } = useServerClock();
  const dataStale = dataAgeMs != null && dataAgeMs > 180_000;
  const skewSecs = Math.round(Math.abs(browserSkewMs) / 1000);
  const showBrowserSkew = synced && Math.abs(browserSkewMs) > 60_000;
  const showDbSkew = serverDbSkewS != null && Math.abs(serverDbSkewS) > 30;

  useEffect(() => {
    const timer = setInterval(() => setClockNow(serverNow()), 1000);
    return () => clearInterval(timer);
  }, []);

  // Compute current timestamp from viewDate + viewMinutes
  const currentTimestamp = useMemo(() => {
    const d = new Date(viewDate);
    const hrs = Math.floor(viewMinutes / 60);
    const mins = Math.floor(viewMinutes % 60);
    const secs = Math.floor((viewMinutes * 60) % 60);
    d.setUTCHours(hrs, mins, secs, 0);
    return d;
  }, [viewDate, viewMinutes]);

  useEffect(() => {
    if (!selectedFlight?.hex) {
      setZoneEvents([]);
      return;
    }
    let active = true;
    api.borderZones.getEvents(null, selectedFlight.hex)
      .then(events => {
        if (active) setZoneEvents(Array.isArray(events) ? events : []);
      })
      .catch(() => { if (active) setZoneEvents([]); });
    return () => { active = false; };
  }, [selectedFlight?.hex]);

  const shiftDate = useCallback((delta) => {
    const next = new Date(viewDate);
    next.setUTCDate(next.getUTCDate() + delta);
    if (next > todayMidnight()) return;
    setViewTime(next, viewMinutes);
  }, [viewDate, viewMinutes, setViewTime]);

  const handleScrubberChange = useCallback((targetTimestamp) => {
    if (!targetTimestamp || isNaN(targetTimestamp.getTime())) return;
    const targetDate = new Date(Date.UTC(
      targetTimestamp.getUTCFullYear(),
      targetTimestamp.getUTCMonth(),
      targetTimestamp.getUTCDate(),
      0, 0, 0, 0
    ));
    const mins = targetTimestamp.getUTCHours() * 60 + targetTimestamp.getUTCMinutes() + targetTimestamp.getUTCSeconds() / 60;
    setViewTime(targetDate, mins);
  }, [setViewTime]);

  const speedOptions = [1, 5, 15, 60, 300];

  // Shared light/dark class fragments, following the same hardcoded-dark-hex
  // / Tailwind-slate-light convention the rest of the ADS-B app already uses
  // (see Navbar.jsx, SidebarNav.jsx) -- this bar previously destructured
  // isDark and never used it, so it stayed dark unconditionally.
  const panelBg = isDark ? 'bg-[#060B18]' : 'bg-white';
  const panelBorder = isDark ? 'border-[#182744]' : 'border-slate-200';
  const panelDivide = isDark ? 'divide-[#182744]' : 'divide-slate-200';
  const panelText = isDark ? 'text-slate-200' : 'text-slate-700';
  const cardBase = isDark
    ? 'bg-[#0B132B] hover:bg-[#152238] border-[#182744] text-slate-300'
    : 'bg-white hover:bg-slate-50 border-slate-200 text-slate-600';
  const cardBtn = isDark
    ? 'bg-[#0B132B] hover:bg-[#152238] text-slate-300 border border-[#182744]'
    : 'bg-white hover:bg-slate-50 text-slate-600 border border-slate-200';
  const labelMuted = isDark ? 'text-slate-400' : 'text-slate-500';
  const dateArrowBtn = isDark
    ? 'text-slate-400 hover:text-white hover:bg-[#0B132B]'
    : 'text-slate-400 hover:text-slate-900 hover:bg-slate-100';
  const dateInputText = isDark ? 'text-slate-100' : 'text-slate-900';
  const calendarIconClasses = isDark
    ? '[color-scheme:dark] [&::-webkit-calendar-picker-indicator]:filter [&::-webkit-calendar-picker-indicator]:invert [&::-webkit-calendar-picker-indicator]:brightness-200 [&::-webkit-calendar-picker-indicator]:cursor-pointer [&::-webkit-calendar-picker-indicator]:opacity-90 hover:[&::-webkit-calendar-picker-indicator]:opacity-100'
    : '[color-scheme:light] [&::-webkit-calendar-picker-indicator]:cursor-pointer [&::-webkit-calendar-picker-indicator]:opacity-70 hover:[&::-webkit-calendar-picker-indicator]:opacity-100';
  const sliderTrack = isDark ? 'bg-slate-800' : 'bg-slate-200';
  const sliderEndLabel = isDark ? 'text-slate-500' : 'text-slate-400';

  return (
    <div className="flex-shrink-0 relative select-none z-30">
      {/* Toggle Tab */}
      <button
        onClick={onToggle}
        className={`absolute -top-7 right-8 z-20 flex items-center gap-1.5 px-3 py-1 rounded-t-xl text-[10px] font-mono font-bold tracking-wider transition-all shadow-2xl ${
          isDark
            ? 'bg-[#0B132B] border border-[#182744] text-slate-300 hover:text-white hover:bg-[#152238]'
            : 'bg-white border border-slate-200 text-slate-600 hover:text-slate-900 hover:bg-slate-50'
        }`}
      >
        PLAYBACK CONTROLS {open ? '▼' : '▲'}
      </button>

      <AnimatePresence initial={false}>
        {open && (
          <motion.div
            initial={{ height: 0, opacity: 0 }}
            animate={{ height: 74, opacity: 1 }}
            exit={{ height: 0, opacity: 0 }}
            transition={{ duration: 0.2, ease: 'easeOut' }}
            className={`overflow-hidden border-t shadow-2xl ${panelBg} ${panelBorder} ${panelText}`}
          >
            <div className={`flex items-center justify-between px-3 h-full gap-3 divide-x ${panelDivide}`}>

              {/* 1. SELECT DATE / DATE RANGE BLOCK */}
              <div className="flex items-center gap-2 pr-3 flex-shrink-0">
                <button
                  onClick={() => setIsRangeMode(prev => !prev)}
                  className={`flex flex-col items-center justify-center px-2 py-1.5 rounded-xl border transition-all ${
                    isRangeMode
                      ? 'bg-amber-500/20 border-amber-500/50 text-amber-400'
                      : cardBase
                  }`}
                  title={isRangeMode ? "Switch to Single Date Mode" : "Switch to Date Range Mode"}
                >
                  <CalendarIcon />
                  <span className="text-[8px] font-bold uppercase tracking-wider mt-0.5">
                    {isRangeMode ? 'RANGE' : 'SINGLE'}
                  </span>
                </button>

                <div className="flex flex-col">
                  <div className="flex items-center justify-between gap-2">
                    <span className={`text-[9px] font-bold tracking-widest uppercase ${labelMuted}`}>
                      {isRangeMode ? 'DATE RANGE' : 'SELECT DATE'}
                    </span>
                    <button
                      onClick={() => setIsRangeMode(prev => !prev)}
                      className="text-[8px] font-mono text-amber-500 hover:underline cursor-pointer"
                    >
                      {isRangeMode ? 'Single Date' : '+ Range'}
                    </button>
                  </div>

                  {!isRangeMode ? (
                    <div className="flex items-center gap-1 mt-0.5">
                      <button
                        onClick={() => shiftDate(-1)}
                        className={`text-xs px-1 rounded ${dateArrowBtn}`}
                      >
                        ‹
                      </button>
                      <DateInput
                        type="date"
                        value={viewDate.toISOString().slice(0, 10)}
                        min={MIN_DB_DATE}
                        max={getTodayUtcDateStr()}
                        onChange={(e) => {
                          if (!e.target.value) return;
                          const [y, m, d] = e.target.value.split('-').map(Number);
                          setViewTime(new Date(Date.UTC(y, m - 1, d, 0, 0, 0, 0)), viewMinutes);
                        }}
                        className={`bg-transparent font-mono text-[11px] font-bold outline-none cursor-pointer border-b border-transparent hover:border-amber-400 ${dateInputText} ${calendarIconClasses}`}
                      />
                      <button
                        onClick={() => shiftDate(1)}
                        className={`text-xs px-1 rounded ${dateArrowBtn}`}
                      >
                        ›
                      </button>
                    </div>
                  ) : (
                    <div className="flex items-center gap-1 mt-0.5">
                      <DateInput
                        type="date"
                        value={rangeStartDateStr}
                        min={MIN_DB_DATE}
                        max={rangeEndDateStr < getTodayUtcDateStr() ? rangeEndDateStr : getTodayUtcDateStr()}
                        onChange={(e) => {
                          if (!e.target.value) return;
                          const selected = e.target.value > getTodayUtcDateStr() ? getTodayUtcDateStr() : e.target.value;
                          if (selected > rangeEndDateStr) setRangeEndDateStr(selected);
                          setRangeStartDateStr(selected);
                          const [y, m, d] = selected.split('-').map(Number);
                          setViewTime(new Date(Date.UTC(y, m - 1, d, 0, 0, 0, 0)), viewMinutes);
                        }}
                        className={`bg-transparent font-mono text-[10px] font-bold outline-none cursor-pointer border-b border-transparent hover:border-amber-400 w-24 ${dateInputText} ${calendarIconClasses}`}
                      />
                      <span className={`text-[10px] ${labelMuted}`}>→</span>
                      <DateInput
                        type="date"
                        value={rangeEndDateStr}
                        min={rangeStartDateStr}
                        max={getTodayUtcDateStr()}
                        onChange={(e) => {
                          if (!e.target.value) return;
                          const selected = e.target.value > getTodayUtcDateStr() ? getTodayUtcDateStr() : e.target.value;
                          setRangeEndDateStr(selected);
                          if (viewDate.toISOString().slice(0, 10) > selected) {
                            const [y, m, d] = selected.split('-').map(Number);
                            setViewTime(new Date(Date.UTC(y, m - 1, d)), viewMinutes);
                          }
                        }}
                        className={`bg-transparent font-mono text-[10px] font-bold outline-none cursor-pointer border-b border-transparent hover:border-amber-400 w-24 ${dateInputText} ${calendarIconClasses}`}
                      />
                    </div>
                  )}
                </div>
              </div>

              {/* 2. PLAY / PAUSE & SCRUBBER BLOCK */}
              <div className="flex items-center gap-3 px-3 flex-1 min-w-0">
                {/* Play / Pause Toggle Button */}
                <button
                  onClick={togglePlay}
                  className={`w-9 h-9 rounded-full flex items-center justify-center border transition-all flex-shrink-0 shadow-lg ${
                    isPlaying
                      ? 'bg-amber-500 border-amber-400 text-slate-950 shadow-amber-500/20 scale-105'
                      : cardBtn
                  }`}
                  title={isPlaying ? "Pause Playback" : "Start Playback"}
                >
                  {isPlaying ? <PauseIcon /> : <PlayIcon />}
                </button>

                {/* Step Controls */}
                <div className="flex items-center gap-1 flex-shrink-0">
                  <button
                    onClick={() => stepTime(-1)}
                    className={`p-1.5 rounded-lg ${cardBtn}`}
                    title="Step 1 minute backward"
                  >
                    <StepBackIcon />
                  </button>
                  <button
                    onClick={() => stepTime(1)}
                    className={`p-1.5 rounded-lg ${cardBtn}`}
                    title="Step 1 minute forward"
                  >
                    <StepForwardIcon />
                  </button>
                </div>

                {/* Main Scrubber Track & UTC Header */}
                <div className="flex-1 flex flex-col min-w-0">
                  <div className="flex items-center justify-between px-2 text-[10px] font-mono">
                    <span className={`font-bold tracking-wider uppercase whitespace-nowrap shrink-0 mr-2 ${labelMuted}`}>PLAYBACK TIMELINE</span>
                    <span className="flex items-center gap-1 min-w-0 justify-end">
                      {!synced && (
                        <span className={`px-1.5 py-0.5 rounded border truncate min-w-0 ${isDark ? 'border-slate-600 text-slate-400' : 'border-slate-300 text-slate-500'}`}
                          title="The server's clock could not be read, so times come from this computer's clock, which may be wrong.">
                          No server time
                        </span>
                      )}
                      {showBrowserSkew && (
                        <span className="px-1.5 py-0.5 rounded border border-amber-500/50 text-amber-500 truncate min-w-0"
                          title={`This computer's clock is off by ${fmtSkew(skewSecs)}. Live view and time travel use the server's time, so they are not affected.`}>
                          PC clock off {fmtSkew(skewSecs)}
                        </span>
                      )}
                      {showDbSkew && (
                        <span className="px-1.5 py-0.5 rounded border border-amber-500/50 text-amber-500 truncate min-w-0"
                          title={`The application server and the database clocks differ by ${Math.round(Math.abs(serverDbSkewS))} s; recent data may look older or newer than it is.`}>
                          DB clock off {Math.round(Math.abs(serverDbSkewS))}s
                        </span>
                      )}
                      <span
                        className={`font-bold px-2 py-0.5 rounded border whitespace-nowrap shrink-0 ${isLive && dataStale ? 'border-[#f59e0b]' : 'border-amber-500/30'} ${isDark ? 'bg-amber-950/40' : 'bg-amber-50'}`}
                        style={{ color: isLive && dataStale ? '#f59e0b' : undefined }}
                        title={isLive && dataStale ? `Newest position is ${Math.round(dataAgeMs / 60000)} min old — the feed may be delayed` : undefined}
                      >
                        <span className={isLive && dataStale ? '' : 'text-amber-500'}>
                          {currentTimestamp ? formatDateTime(currentTimestamp, undefined, { seconds: true }) : '—'}
                        </span>
                        {isLive && (latestPositionAt
                          ? ` · data ${formatTime(latestPositionAt, undefined, { seconds: true, label: false })}`
                          : <span className={labelMuted}> · data —</span>)}
                      </span>
                    </span>
                  </div>

                  <ScrubberTrack
                    isLive={isLive}
                    isDark={isDark}
                    onChange={handleScrubberChange}
                    zoneEvents={zoneEvents}
                    zoomLevel={timelineZoom}
                    isRangeMode={isRangeMode}
                    startDate={isRangeMode ? rangeStartDateStr : viewDate.toISOString().slice(0,10)}
                    endDate={isRangeMode ? rangeEndDateStr : viewDate.toISOString().slice(0,10)}
                    currentTimestamp={currentTimestamp}
                    nowMs={clockNow.getTime()}
                  />
                </div>
              </div>

              {/* 3. ZOOM TIMELINE BLOCK */}
              <div className="flex flex-col justify-center px-3 flex-shrink-0 min-[1440px]:w-36">
                <div className={`flex items-center justify-between text-[9px] font-bold tracking-wider uppercase mb-1 ${labelMuted}`}>
                  <span className="flex items-center gap-1">ZOOM TIMELINE <InfoIcon /></span>
                  <span className={`font-mono ${panelText}`}>{timelineZoom}x</span>
                </div>
                <div className="flex items-center gap-2">
                  <span className={`text-xs font-mono ${sliderEndLabel}`}>-</span>
                  <input
                    type="range"
                    min="1"
                    max="8"
                    step="1"
                    value={timelineZoom}
                    onChange={(e) => setTimelineZoom(Number(e.target.value))}
                    className={`w-full h-1.5 rounded-lg appearance-none cursor-pointer accent-amber-400 ${sliderTrack}`}
                  />
                  <span className={`text-xs font-mono ${sliderEndLabel}`}>+</span>
                </div>
              </div>

              {/* 4. SPEED CONTROL BLOCK */}
              <div className="flex flex-col justify-center px-3 flex-shrink-0 min-[1440px]:w-36">
                <div className={`flex items-center justify-between text-[9px] font-bold tracking-wider uppercase mb-1 ${labelMuted}`}>
                  <span className="flex items-center gap-1">SPEED <InfoIcon /></span>
                </div>
                <select
                  value={playbackSpeed}
                  onChange={(e) => setPlaybackSpeed(Number(e.target.value))}
                  aria-label="Playback speed"
                  className={`min-[1440px]:hidden text-[10px] font-mono font-bold px-1.5 py-0.5 rounded border outline-none cursor-pointer ${
                    isDark ? 'bg-[#0B132B] text-amber-400 border-[#182744]' : 'bg-white text-amber-600 border-slate-200'
                  }`}
                >
                  {speedOptions.map(spd => <option key={spd} value={spd}>{spd}x</option>)}
                </select>
                <div className="hidden min-[1440px]:flex items-center justify-between gap-1">
                  {speedOptions.map(spd => (
                    <button
                      key={spd}
                      onClick={() => setPlaybackSpeed(spd)}
                      className={`text-[9px] font-mono font-bold px-1.5 py-0.5 rounded transition-all ${
                        playbackSpeed === spd
                          ? 'bg-amber-400 text-slate-950 shadow-md font-extrabold'
                          : isDark
                            ? 'bg-[#0B132B] text-slate-400 hover:bg-[#152238] hover:text-white border border-[#182744]'
                            : 'bg-white text-slate-500 hover:bg-slate-50 hover:text-slate-900 border border-slate-200'
                      }`}
                    >
                      {spd}x
                    </button>
                  ))}
                </div>
              </div>

              {/* 5. LIVE BUTTON */}
              <div className="flex items-center pl-3 ml-1 flex-shrink-0">
                <button
                  onClick={goLive}
                  disabled={isLive}
                  className={`flex items-center gap-2 px-3 py-2 rounded-xl text-[10px] font-bold tracking-widest uppercase transition-all shadow-lg border flex-shrink-0 ${
                    isLive
                      ? `border-emerald-500 text-emerald-400 shadow-emerald-500/20 ${isDark ? 'bg-emerald-950/80' : 'bg-emerald-50'}`
                      : cardBtn
                  }`}
                >
                  <span className={`w-2 h-2 rounded-full ${isLive ? 'bg-emerald-400 animate-ping' : isDark ? 'bg-slate-500' : 'bg-slate-300'}`} />
                  LIVE
                </button>
              </div>

            </div>
          </motion.div>
        )}
      </AnimatePresence>
    </div>
  );
}
