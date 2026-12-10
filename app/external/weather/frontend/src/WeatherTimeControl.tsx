import React, { useEffect, useMemo, useRef, useState, useCallback } from 'react';
import {
  Play,
  Pause,
  SkipBack,
  SkipForward,
  Clock,
  Calendar,
  History,
  Sparkles,
  ChevronDown,
  ChevronUp,
  Gauge
} from 'lucide-react';

interface WeatherTimeControlProps {
  timeline: string[];
  selectedTime: string;
  currentTime?: string;
  model?: string;
  onSelectTime: (time: string) => void;
}

interface HourEntry {
  iso: string;
  hourStr: string;
  isSelected: boolean;
  isLive: boolean;
}

interface DayGroup {
  dateKey: string;
  dayName: string;
  dateNum: string;
  monthName: string;
  isPast: boolean;
  isToday: boolean;
  isFuture: boolean;
  hasSelected: boolean;
  hours: HourEntry[];
}

const PLAYBACK_SPEEDS = [0.5, 1, 2, 4, 8];

const parseUtcDate = (isoString: string): Date => {
  if (!isoString) return new Date();
  const normalized = isoString.endsWith('Z') || isoString.includes('+') ? isoString : `${isoString}Z`;
  return new Date(normalized);
};

export const WeatherTimeControl: React.FC<WeatherTimeControlProps> = ({
  timeline,
  selectedTime,
  currentTime,
  model: _model = 'gfs',
  onSelectTime,
}) => {
  const [isPlaying, setIsPlaying] = useState<boolean>(false);
  const [playbackSpeed, setPlaybackSpeed] = useState<number>(1);
  const [isMinimized, setIsMinimized] = useState<boolean>(false);
  const [hoverPreview, setHoverPreview] = useState<{ x: number; timeStr: string; dateStr: string } | null>(null);

  const containerRef = useRef<HTMLDivElement>(null);
  const sliderTrackRef = useRef<HTMLDivElement>(null);
  const selectedTimeRef = useRef<string>(selectedTime);

  useEffect(() => {
    selectedTimeRef.current = selectedTime;
  }, [selectedTime]);

  // Auto-play forecast playback animation with dynamic speed (ref-based so timer isn't reset every frame)
  useEffect(() => {
    if (!isPlaying || timeline.length === 0) return;
    const intervalMs = Math.max(150, Math.round(1400 / playbackSpeed));
    const timer = setInterval(() => {
      const currentIndex = timeline.indexOf(selectedTimeRef.current);
      const nextIndex = (currentIndex + 1) % timeline.length;
      onSelectTime(timeline[nextIndex]);
    }, intervalMs);
    return () => clearInterval(timer);
  }, [isPlaying, timeline, playbackSpeed, onSelectTime]);

  const currentIndex = Math.max(0, timeline.indexOf(selectedTime));

  // Determine current active hour closest to real-world clock
  const resolvedCurrentTime = currentTime || timeline.reduce((closest, curr) => {
    const diffCurr = Math.abs(parseUtcDate(curr).getTime() - Date.now());
    const diffClosest = Math.abs(parseUtcDate(closest).getTime() - Date.now());
    return diffCurr < diffClosest ? curr : closest;
  }, timeline[0] || '');

  // Group timeline by IST Days (10-Day Horizon: Past 5 Days + Today + Future 5 Days)
  const dayGroups = useMemo<DayGroup[]>(() => {
    const groupsMap = new Map<string, HourEntry[]>();
    const todayStr = new Date().toLocaleDateString('en-CA', { timeZone: 'Asia/Kolkata' });

    for (const t of timeline) {
      const d = parseUtcDate(t);
      const datePart = d.toLocaleDateString('en-CA', { timeZone: 'Asia/Kolkata' });
      const hourPart = d.toLocaleTimeString('en-GB', {
        hour: '2-digit',
        minute: '2-digit',
        hour12: false,
        timeZone: 'Asia/Kolkata',
      });

      if (!groupsMap.has(datePart)) {
        groupsMap.set(datePart, []);
      }

      groupsMap.get(datePart)!.push({
        iso: t,
        hourStr: hourPart,
        isSelected: t === selectedTime,
        isLive: t === resolvedCurrentTime,
      });
    }

    const groups: DayGroup[] = [];
    for (const [dateKey, hours] of groupsMap.entries()) {
      let dayName = '';
      let dateNum = '';
      let monthName = '';
      try {
        const d = new Date(dateKey + 'T00:00:00+05:30');
        dayName = d.toLocaleDateString([], { weekday: 'short', timeZone: 'Asia/Kolkata' });
        dateNum = d.toLocaleDateString([], { day: 'numeric', timeZone: 'Asia/Kolkata' });
        monthName = d.toLocaleDateString([], { month: 'short', timeZone: 'Asia/Kolkata' });
      } catch {
        dayName = dateKey.slice(5);
        dateNum = dateKey.slice(8);
      }

      const isToday = dateKey === todayStr;
      const isPast = dateKey < todayStr;
      const isFuture = dateKey > todayStr;
      const hasSelected = hours.some((h) => h.isSelected);

      groups.push({
        dateKey,
        dayName,
        dateNum,
        monthName,
        isPast,
        isToday,
        isFuture,
        hasSelected,
        hours,
      });
    }

    return groups;
  }, [timeline, selectedTime, resolvedCurrentTime]);

  // Auto-scroll selected hour into view smoothly
  useEffect(() => {
    if (containerRef.current && !isMinimized) {
      const activeBtn = containerRef.current.querySelector<HTMLElement>('[data-active-hour="true"]');
      if (activeBtn) {
        activeBtn.scrollIntoView({ behavior: 'smooth', block: 'nearest', inline: 'center' });
      }
    }
  }, [selectedTime, isMinimized]);

  const formatDisplayTime = (isoString: string) => {
    if (!isoString) return '--:--';
    try {
      const d = parseUtcDate(isoString);
      const istOffsetMs = 5.5 * 3600000;
      const rounded = new Date(Math.floor((d.getTime() + istOffsetMs) / 3600000) * 3600000 - istOffsetMs);
      return rounded.toLocaleTimeString('en-US', {
        hour: 'numeric',
        minute: '2-digit',
        hour12: true,
        timeZone: 'Asia/Kolkata',
      });
    } catch {
      return isoString;
    }
  };

  const formatDisplayDate = (isoString: string) => {
    if (!isoString) return '';
    try {
      const d = parseUtcDate(isoString);
      return d.toLocaleDateString([], {
        weekday: 'short',
        day: 'numeric',
        month: 'short',
        timeZone: 'Asia/Kolkata',
      });
    } catch {
      return '';
    }
  };

  const handlePrev = useCallback(() => {
    const prev = Math.max(0, currentIndex - 1);
    onSelectTime(timeline[prev]);
  }, [currentIndex, onSelectTime, timeline]);

  const handleNext = useCallback(() => {
    const next = Math.min(timeline.length - 1, currentIndex + 1);
    onSelectTime(timeline[next]);
  }, [currentIndex, onSelectTime, timeline]);

  const handleJumpToNow = () => {
    if (resolvedCurrentTime) {
      onSelectTime(resolvedCurrentTime);
    }
  };

  // Keyboard navigation (ArrowLeft: Step back, ArrowRight: Step forward, Space: Play/Pause)
  useEffect(() => {
    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.target instanceof HTMLInputElement || e.target instanceof HTMLTextAreaElement) {
        return; // Ignore if user is typing in search bar
      }
      if (e.key === 'ArrowLeft') {
        e.preventDefault();
        handlePrev();
      } else if (e.key === 'ArrowRight') {
        e.preventDefault();
        handleNext();
      } else if (e.key === ' ' || e.code === 'Space') {
        e.preventDefault();
        setIsPlaying((prev) => !prev);
      }
    };

    window.addEventListener('keydown', handleKeyDown);
    return () => window.removeEventListener('keydown', handleKeyDown);
  }, [handlePrev, handleNext]);

  // Slider hover preview calculation
  const handleSliderMouseMove = (e: React.MouseEvent<HTMLDivElement>) => {
    if (!sliderTrackRef.current || timeline.length === 0) return;
    const rect = sliderTrackRef.current.getBoundingClientRect();
    const offsetX = Math.max(0, Math.min(rect.width, e.clientX - rect.left));
    const percent = offsetX / rect.width;
    const targetIdx = Math.min(timeline.length - 1, Math.max(0, Math.round(percent * (timeline.length - 1))));
    const targetIso = timeline[targetIdx];

    setHoverPreview({
      x: offsetX,
      timeStr: `${formatDisplayTime(targetIso)} IST`,
      dateStr: formatDisplayDate(targetIso),
    });
  };

  const handleSliderMouseLeave = () => {
    setHoverPreview(null);
  };

  if (timeline.length === 0) {
    return null;
  }

  const isCurrentSelected = selectedTime === resolvedCurrentTime;
  const progressPercent = timeline.length > 1 ? (currentIndex / (timeline.length - 1)) * 100 : 0;

  // Determine current timeline phase in IST
  const selectedDateStr = selectedTime
    ? parseUtcDate(selectedTime).toLocaleDateString('en-CA', { timeZone: 'Asia/Kolkata' })
    : '';
  const todayStr = new Date().toLocaleDateString('en-CA', { timeZone: 'Asia/Kolkata' });
  const isSelectedPast = selectedDateStr < todayStr;
  const isSelectedToday = selectedDateStr === todayStr;

  return (
    <div
      className="glass-panel"
      style={{
        padding: isMinimized ? '6px 12px' : '8px 14px',
        width: '100%',
        maxWidth: '1240px',
        borderRadius: '14px',
        background: 'rgba(11, 18, 33, 0.94)',
        backdropFilter: 'blur(26px) saturate(190%)',
        WebkitBackdropFilter: 'blur(26px) saturate(190%)',
        boxShadow: '0 20px 48px -4px rgba(0, 0, 0, 0.85), 0 0 0 1px rgba(255, 255, 255, 0.1)',
        userSelect: 'none',
        transition: 'all 0.2s ease',
      }}
    >
      {/* SECTION 1: Playback Toolbar */}
      <div
        style={{
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'space-between',
          marginBottom: isMinimized ? '6px' : '8px',
          gap: '10px',
          flexWrap: 'wrap',
        }}
      >
        {/* Left: Playback Controls & Timestamp Capsule */}
        <div style={{ display: 'flex', alignItems: 'center', gap: '8px', flexWrap: 'wrap' }}>
          {/* Step Back */}
          <button
            onClick={handlePrev}
            disabled={currentIndex === 0}
            style={{
              width: '28px',
              height: '28px',
              borderRadius: '7px',
              display: 'flex',
              alignItems: 'center',
              justifyContent: 'center',
              background: 'rgba(255, 255, 255, 0.05)',
              border: '1px solid rgba(255, 255, 255, 0.1)',
              color: currentIndex === 0 ? 'var(--text-dim)' : 'var(--text-secondary)',
              cursor: currentIndex === 0 ? 'not-allowed' : 'pointer',
              transition: 'all 0.15s ease',
            }}
            title="Step Back 3 Hours (← Left Arrow)"
          >
            <SkipBack style={{ width: '13px', height: '13px' }} />
          </button>

          {/* Primary Play / Pause Button */}
          <button
            onClick={() => setIsPlaying(!isPlaying)}
            style={{
              display: 'inline-flex',
              alignItems: 'center',
              gap: '6px',
              padding: '5px 14px',
              borderRadius: '9999px',
              background: isPlaying
                ? 'linear-gradient(135deg, #ef4444 0%, #dc2626 100%)'
                : 'linear-gradient(135deg, #f97316 0%, #ea580c 100%)',
              border: '1px solid rgba(255, 255, 255, 0.25)',
              color: '#ffffff',
              fontSize: '11px',
              fontWeight: 800,
              cursor: 'pointer',
              boxShadow: isPlaying
                ? '0 2px 14px rgba(239, 68, 68, 0.55)'
                : '0 2px 14px rgba(249, 115, 22, 0.5)',
              transition: 'all 0.15s ease',
            }}
            title={isPlaying ? 'Pause Forecast Animation (Space)' : 'Play Forecast Animation (Space)'}
          >
            {isPlaying ? (
              <>
                <Pause style={{ width: '12px', height: '12px' }} />
                <span>PAUSE</span>
              </>
            ) : (
              <>
                <Play style={{ width: '12px', height: '12px', fill: '#ffffff' }} />
                <span>PLAY</span>
              </>
            )}
          </button>

          {/* Step Forward */}
          <button
            onClick={handleNext}
            disabled={currentIndex === timeline.length - 1}
            style={{
              width: '28px',
              height: '28px',
              borderRadius: '7px',
              display: 'flex',
              alignItems: 'center',
              justifyContent: 'center',
              background: 'rgba(255, 255, 255, 0.05)',
              border: '1px solid rgba(255, 255, 255, 0.1)',
              color: currentIndex === timeline.length - 1 ? 'var(--text-dim)' : 'var(--text-secondary)',
              cursor: currentIndex === timeline.length - 1 ? 'not-allowed' : 'pointer',
              transition: 'all 0.15s ease',
            }}
            title="Step Forward 3 Hours (→ Right Arrow)"
          >
            <SkipForward style={{ width: '13px', height: '13px' }} />
          </button>

          {/* Playback Speed Selector (0.5x, 1x, 2x, 4x, 8x) */}
          <div
            style={{
              display: 'flex',
              alignItems: 'center',
              background: 'rgba(0, 0, 0, 0.45)',
              padding: '2px',
              borderRadius: '7px',
              border: '1px solid rgba(255, 255, 255, 0.08)',
              gap: '2px',
            }}
            title="Playback Speed Multiplier"
          >
            <Gauge style={{ width: '11px', height: '11px', color: '#94a3b8', marginLeft: '4px' }} />
            {PLAYBACK_SPEEDS.map((spd) => (
              <button
                key={spd}
                onClick={() => setPlaybackSpeed(spd)}
                style={{
                  background: playbackSpeed === spd ? 'rgba(56, 189, 248, 0.25)' : 'transparent',
                  border: playbackSpeed === spd ? '1px solid rgba(56, 189, 248, 0.4)' : 'none',
                  color: playbackSpeed === spd ? '#38bdf8' : '#94a3b8',
                  borderRadius: '5px',
                  padding: '2px 5px',
                  fontSize: '10px',
                  fontWeight: playbackSpeed === spd ? 700 : 500,
                  cursor: 'pointer',
                  lineHeight: 1,
                  fontFamily: 'var(--font-mono)',
                  transition: 'all 0.12s ease',
                }}
              >
                {spd}x
              </button>
            ))}
          </div>

          {/* Date & Time Capsule with Phase Indicator */}
          <div
            style={{
              display: 'flex',
              alignItems: 'center',
              gap: '6px',
              background: 'rgba(0, 0, 0, 0.5)',
              padding: '4px 10px',
              borderRadius: '8px',
              border: isSelectedToday
                ? '1px solid rgba(34, 197, 94, 0.35)'
                : isSelectedPast
                ? '1px solid rgba(148, 163, 184, 0.25)'
                : '1px solid rgba(56, 189, 248, 0.35)',
            }}
          >
            {/* Phase Tag */}
            <span
              style={{
                fontSize: '9px',
                fontWeight: 800,
                letterSpacing: '0.06em',
                padding: '2px 5px',
                borderRadius: '4px',
                background: isSelectedToday
                  ? 'rgba(34, 197, 94, 0.22)'
                  : isSelectedPast
                  ? 'rgba(148, 163, 184, 0.18)'
                  : 'rgba(56, 189, 248, 0.18)',
                color: isSelectedToday ? '#4ade80' : isSelectedPast ? '#94a3b8' : '#38bdf8',
                display: 'inline-flex',
                alignItems: 'center',
                gap: '3px',
              }}
            >
              {isSelectedPast ? (
                <>
                  <History style={{ width: '9px', height: '9px' }} />
                  <span>PAST</span>
                </>
              ) : isSelectedToday ? (
                <>
                  <span
                    style={{
                      width: '5px',
                      height: '5px',
                      borderRadius: '50%',
                      backgroundColor: '#22c55e',
                      boxShadow: '0 0 6px #22c55e',
                      animation: 'pulse-dot 1.5s infinite',
                    }}
                  />
                  <span>LIVE</span>
                </>
              ) : (
                <>
                  <Sparkles style={{ width: '9px', height: '9px' }} />
                  <span>FORECAST</span>
                </>
              )}
            </span>

            <Calendar style={{ width: '11px', height: '11px', color: '#94a3b8' }} />
            <span style={{ fontSize: '11px', color: '#f1f5f9', fontWeight: 600 }}>
              {formatDisplayDate(selectedTime)}
            </span>
            <span style={{ color: 'rgba(255,255,255,0.2)' }}>•</span>
            <Clock style={{ width: '11px', height: '11px', color: '#38bdf8' }} />
            <span
              style={{
                fontSize: '12px',
                fontWeight: 700,
                fontFamily: 'var(--font-mono)',
                color: isSelectedToday ? '#4ade80' : '#38bdf8',
              }}
            >
              {formatDisplayTime(selectedTime)} IST
            </span>
          </div>

          {/* Quick Jump to LIVE Button */}
          <button
            onClick={handleJumpToNow}
            title="Snap timeline to Current Forecast Hour"
            style={{
              display: 'inline-flex',
              alignItems: 'center',
              gap: '4px',
              padding: '3px 8px',
              fontSize: '10px',
              fontWeight: 700,
              borderRadius: '7px',
              border: isCurrentSelected
                ? '1px solid rgba(34, 197, 94, 0.5)'
                : '1px solid rgba(255, 255, 255, 0.1)',
              background: isCurrentSelected
                ? 'rgba(34, 197, 94, 0.2)'
                : 'rgba(255, 255, 255, 0.05)',
              color: isCurrentSelected ? '#4ade80' : 'var(--text-secondary)',
              cursor: 'pointer',
              transition: 'all 0.15s ease',
            }}
          >
            <span
              style={{
                width: '5px',
                height: '5px',
                borderRadius: '50%',
                backgroundColor: '#22c55e',
                boxShadow: '0 0 6px #22c55e',
                animation: isCurrentSelected ? 'pulse-dot 2s infinite' : 'none',
              }}
            />
            <span>TODAY</span>
          </button>
        </div>

        {/* Right: Minimize Toggle */}
        <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
          {/* Minimize / Expand Toggle */}
          <button
            onClick={() => setIsMinimized(!isMinimized)}
            style={{
              background: 'rgba(255, 255, 255, 0.06)',
              border: '1px solid rgba(255, 255, 255, 0.1)',
              borderRadius: '7px',
              padding: '4px 6px',
              color: '#cbd5e1',
              cursor: 'pointer',
              display: 'inline-flex',
              alignItems: 'center',
              gap: '4px',
              fontSize: '10px',
              fontWeight: 600,
              transition: 'all 0.15s ease',
            }}
            title={isMinimized ? 'Expand full 10-day hourly blocks' : 'Minimize timeline to compact view'}
          >
            {isMinimized ? (
              <>
                <ChevronUp style={{ width: '13px', height: '13px' }} />
                <span>EXPAND</span>
              </>
            ) : (
              <>
                <ChevronDown style={{ width: '13px', height: '13px' }} />
                <span>MINIMIZE</span>
              </>
            )}
          </button>
        </div>
      </div>

      {/* SECTION 2: 10-Day Segmented Day & Hourly Grid (Collapsible) */}
      {!isMinimized && (
        <div
          ref={containerRef}
          style={{
            display: 'flex',
            border: '1px solid rgba(255, 255, 255, 0.08)',
            borderRadius: '9px',
            overflowX: 'auto',
            background: 'rgba(0, 0, 0, 0.4)',
            scrollbarWidth: 'none',
            marginBottom: '8px',
          }}
        >
          {dayGroups.map((group, groupIdx) => {
            return (
              <div
                key={group.dateKey}
                style={{
                  flex: 1,
                  minWidth: '96px',
                  borderRight:
                    groupIdx < dayGroups.length - 1
                      ? '1px solid rgba(255, 255, 255, 0.07)'
                      : 'none',
                  display: 'flex',
                  flexDirection: 'column',
                  background: group.isToday
                    ? 'rgba(34, 197, 94, 0.06)'
                    : group.isPast
                    ? 'rgba(15, 23, 42, 0.3)'
                    : 'transparent',
                }}
              >
                {/* Day Header with Past / Today / Forecast Badge */}
                <div
                  onClick={() => {
                    if (group.hours.length > 0) {
                      onSelectTime(group.hours[0].iso);
                    }
                  }}
                  style={{
                    display: 'flex',
                    alignItems: 'center',
                    justifyContent: 'space-between',
                    padding: '3px 6px',
                    background: group.hasSelected
                      ? 'rgba(14, 165, 233, 0.2)'
                      : group.isToday
                      ? 'rgba(34, 197, 94, 0.12)'
                      : 'rgba(255, 255, 255, 0.025)',
                    borderBottom: '1px solid rgba(255, 255, 255, 0.06)',
                    cursor: 'pointer',
                    userSelect: 'none',
                    transition: 'background 0.15s ease',
                  }}
                  title={`Jump to ${group.dayName} ${group.dateNum}`}
                >
                  <div style={{ display: 'flex', alignItems: 'center', gap: '3px' }}>
                    <span
                      style={{
                        fontSize: '10px',
                        fontWeight: 700,
                        color: group.hasSelected
                          ? '#38bdf8'
                          : group.isToday
                          ? '#4ade80'
                          : group.isPast
                          ? '#94a3b8'
                          : '#e2e8f0',
                        letterSpacing: '0.3px',
                        textTransform: 'uppercase',
                      }}
                    >
                      {group.dayName} {group.dateNum}
                    </span>
                  </div>

                  {group.isToday && (
                    <span
                      style={{
                        fontSize: '8px',
                        fontWeight: 800,
                        padding: '1px 4px',
                        borderRadius: '3px',
                        background: 'rgba(34, 197, 94, 0.28)',
                        color: '#4ade80',
                        border: '1px solid rgba(34, 197, 94, 0.45)',
                      }}
                    >
                      TODAY
                    </span>
                  )}
                </div>

                {/* Hourly Timesteps for this Day (4 evenly spaced 6-hour slots) */}
                <div
                  style={{
                    display: 'flex',
                    alignItems: 'center',
                    justifyContent: 'space-between',
                    padding: '3px 4px',
                    gap: '3px',
                  }}
                >
                  {(() => {
                    const n = group.hours.length;
                    let displayHours: typeof group.hours = [];
                    if (n <= 4) {
                      displayHours = group.hours;
                    } else {
                      const indices = [0, Math.round(n * 0.25), Math.round(n * 0.5), Math.round(n * 0.75)];
                      displayHours = indices.map((i) => group.hours[Math.min(i, n - 1)]);
                    }

                    const selD = selectedTime ? parseUtcDate(selectedTime) : null;
                    const selDateIst = selD ? selD.toLocaleDateString('en-CA', { timeZone: 'Asia/Kolkata' }) : '';
                    const selHourIst = selD
                      ? parseInt(
                          selD.toLocaleTimeString('en-GB', {
                            hour: '2-digit',
                            hour12: false,
                            timeZone: 'Asia/Kolkata',
                          }),
                          10
                        )
                      : -1;

                    return displayHours.map((h) => {
                      const hourNum = parseInt(h.hourStr.slice(0, 2), 10);
                      const hour12 = hourNum % 12 === 0 ? 12 : hourNum % 12;
                      const ampm = hourNum >= 12 ? 'p' : 'a';
                      const isClosestSelected =
                        h.isSelected ||
                        (selDateIst === group.dateKey && selHourIst >= 0 && Math.abs(hourNum - selHourIst) <= 2);

                      return (
                        <button
                          key={h.iso}
                          data-active-hour={isClosestSelected ? 'true' : 'false'}
                          onClick={() => onSelectTime(h.iso)}
                          style={{
                            flex: 1,
                            padding: '2px 0',
                            minWidth: '20px',
                            height: '21px',
                            display: 'flex',
                            alignItems: 'center',
                            justifyContent: 'center',
                            fontSize: '10px',
                            fontFamily: 'var(--font-mono)',
                            borderRadius: '4px',
                            border: isClosestSelected
                              ? '1px solid #38bdf8'
                              : h.isLive
                              ? '1px solid rgba(34, 197, 94, 0.45)'
                              : '1px solid transparent',
                            background: isClosestSelected
                              ? 'linear-gradient(135deg, #0284c7 0%, #0ea5e9 100%)'
                              : h.isLive
                              ? 'rgba(34, 197, 94, 0.16)'
                              : 'transparent',
                            color: isClosestSelected
                              ? '#ffffff'
                              : h.isLive
                              ? '#4ade80'
                              : 'rgba(203, 213, 225, 0.65)',
                            fontWeight: isClosestSelected ? 800 : h.isLive ? 700 : 500,
                            cursor: 'pointer',
                            textAlign: 'center',
                            transition: 'all 0.12s ease',
                            boxShadow: isClosestSelected
                              ? '0 0 8px rgba(14, 165, 233, 0.5)'
                              : 'none',
                          }}
                          title={`${formatDisplayDate(h.iso)} ${formatDisplayTime(h.iso)} IST`}
                        >
                          <span>{hour12}{ampm}</span>
                        </button>
                      );
                    });
                  })()}
                </div>
              </div>
            );
          })}
        </div>
      )}

      {/* SECTION 3: Timeline Progress Slider with Hover Preview */}
      <div
        ref={sliderTrackRef}
        onMouseMove={handleSliderMouseMove}
        onMouseLeave={handleSliderMouseLeave}
        style={{ position: 'relative', width: '100%', padding: '2px 0' }}
      >
        {/* Hover preview tooltip */}
        {hoverPreview && (
          <div
            style={{
              position: 'absolute',
              bottom: '18px',
              left: `${hoverPreview.x}px`,
              transform: 'translateX(-50%)',
              background: 'rgba(11, 18, 33, 0.95)',
              border: '1px solid rgba(56, 189, 248, 0.4)',
              borderRadius: '6px',
              padding: '3px 8px',
              fontSize: '10px',
              fontWeight: 600,
              color: '#f8fafc',
              whiteSpace: 'nowrap',
              boxShadow: '0 4px 14px rgba(0, 0, 0, 0.6)',
              pointerEvents: 'none',
              zIndex: 30,
              fontFamily: 'var(--font-mono)',
            }}
          >
            <span>{hoverPreview.dateStr}</span>
            <span style={{ color: 'rgba(255,255,255,0.3)', margin: '0 4px' }}>•</span>
            <span style={{ color: '#38bdf8' }}>{hoverPreview.timeStr}</span>
          </div>
        )}

        <input
          type="range"
          min={0}
          max={timeline.length - 1}
          value={currentIndex}
          onChange={(e) => onSelectTime(timeline[parseInt(e.target.value, 10)])}
          style={{
            height: '6px',
            width: '100%',
            cursor: 'pointer',
            borderRadius: '3px',
            background: `linear-gradient(to right, #f97316 0%, #38bdf8 ${progressPercent}%, rgba(255, 255, 255, 0.14) ${progressPercent}%, rgba(255, 255, 255, 0.14) 100%)`,
            outline: 'none',
          }}
          title={`Timeline Position: ${progressPercent.toFixed(0)}% (Step ${currentIndex + 1} of ${timeline.length})`}
        />
      </div>
    </div>
  );
};
