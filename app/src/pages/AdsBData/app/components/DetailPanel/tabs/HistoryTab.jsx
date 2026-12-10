import { useEffect, useState, useCallback, useMemo, useRef } from 'react';
import { useTheme } from '../../../context/ThemeContext';
import { useFlight } from '../../../context/FlightContext';
import { api } from '../../../lib/api';
import { serverNow, serverNowMs } from '../../../lib/serverClock';
import { MIN_DB_DATE } from '../../../lib/flightUtils';

import CustomDateRangePicker from '../../CustomDateRangePicker';
import DateInput from '../../../../../../components/DateInput'
import { formatDate, formatDateTime, formatTime } from '../../../../../../lib/dateFormat'
import { downloadFlightDossierPdf } from '../../../lib/flightPdfReport';

// ─── Info-event styling ───────────────────────────────────────────────────────
// Per-row telemetry flags derived by the API from vertical rate / speed (main_v3.py), not rule-engine
// anomalies: those live in the Anomalies tab, so these labels must not say "anomaly".
const INFO_EVENT_META = {
  emergency: { label: 'Emergency', color: '#ef4444', bg: 'rgba(239,68,68,0.12)', icon: '⚠', dot: '#ef4444' },
  rapid_altitude_change: { label: 'Steep Climb/Descent', hint: 'Vertical rate above 2,000 ft/min', color: '#f97316', bg: 'rgba(249,115,22,0.12)', icon: '↕', dot: '#f97316' },
  minor_anomaly: { label: 'Climb/Descent', hint: 'Vertical rate above 800 ft/min', color: '#fbbf24', bg: 'rgba(245,158,11,0.12)', icon: '~', dot: '#f59e0b' },
  high_speed: { label: 'High Speed', hint: 'Ground speed above 500 kts', color: '#a78bfa', bg: 'rgba(139,92,246,0.12)', icon: '⚡', dot: '#8b5cf6' },
  normal_operation: { label: 'Normal Operation', color: '#34d399', bg: 'rgba(52,211,153,0.10)', icon: '·', dot: '#10b981' },
};

function toYMD(d) { return d.toISOString().slice(0, 10); }
// The API's `time` is UTC without a zone suffix ('2026-10-09T06:36:55'); read it as UTC.
const asUtc = (t) => (t && !/(Z|[+-]\d{2}:?\d{2})$/i.test(String(t)) ? `${t}Z` : t);
const toCsvCell = (value) => {
  if (value == null) return '""';
  let text = String(value);
  if (/^[=+@]/.test(text)) text = `'${text}`;
  return `"${text.replace(/"/g, '""')}"`;
};

// ─── Smart date picker (only active flight dates selectable) ─────────────────
function SmartDatePicker({
  activeDates,
  days = [],
  allSorties = [],
  selDate,
  onSelect,
  isCustom,
  setIsCustom,
  startDate,
  onStartDateChange,
  endDate,
  onEndDateChange,
  selectedDayFilter,
  onSelectDayFilter,
  accentColor,
  isDark
}) {
  const todayD = toYMD(serverNow());
  const yesterD = toYMD(new Date(serverNowMs() - 86400000));

  // If in custom mode, filter out any flight days not in [startDate, endDate]
  const displayedYmdList = useMemo(() => {
    if (isCustom) {
      if (!startDate && !endDate) return activeDates;
      return activeDates.filter(ymd => (!startDate || ymd >= startDate) && (!endDate || ymd <= endDate));
    }
    return activeDates.slice(0, 8);
  }, [activeDates, isCustom, startDate, endDate]);

  const hasToday = activeDates.includes(todayD);

  const border = isDark ? '#333' : '#e4e4e7';
  const textMuted = isDark ? '#555' : '#aaa';
  const textSec = isDark ? '#a1a1aa' : '#71717a';
  const surfaceBtn = isDark ? '#1e1e1e' : '#f1f1f1';
  const surfaceInp = isDark ? '#161616' : '#f9f9f9';
  const textPri = isDark ? '#fff' : '#18181b';

  // Format date chip items with sortie counts & day colors
  const formatChip = (ymd) => {
    const dayData = days.find(d => d.dayKey === ymd);
    const sortieCount = dayData?.sorties?.length;
    const isToday = ymd === todayD;
    const isYesterday = ymd === yesterD;
    const baseLabel = isToday ? 'Today' : isYesterday ? 'Yesterday' : formatDate(ymd);
    return {
      ymd,
      label: baseLabel,
      sortieCount,
      dayColor: dayData?.dayColor,
    };
  };

  const todayChip = hasToday && (!isCustom || displayedYmdList.includes(todayD)) ? formatChip(todayD) : null;
  const otherChips = displayedYmdList.filter(ymd => ymd !== todayD).map(formatChip);

  return (
    <div style={{ marginBottom: '14px' }}>
      <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', marginBottom: '8px' }}>
        <div style={{ fontSize: '8px', letterSpacing: '0.2em', fontWeight: 800, color: textMuted, textTransform: 'uppercase' }}>
          SELECT DATE — ACTIVITY LOG {isCustom ? (
            <span style={{ color: accentColor }}>({displayedYmdList.length} FLIGHT DAYS IN RANGE)</span>
          ) : (
            activeDates.length > 0 && <span style={{ color: accentColor }}>({activeDates.length} flight days)</span>
          )}
        </div>
        {isCustom && (
          <span style={{ fontSize: '8px', fontWeight: 700, color: accentColor }}>
            📅 Custom Range Active
          </span>
        )}
      </div>

      {/* Quick date chips: ALL -> Today -> Custom -> In-Range Date Chips */}
      <div style={{ display: 'flex', flexWrap: 'wrap', gap: '5px', marginBottom: '8px' }}>
        {/* 1. ALL button */}
        <button
          onClick={() => {
            onSelect('ALL');
            setIsCustom(false);
            if (onSelectDayFilter) onSelectDayFilter(null);
          }}
          style={{
            fontSize: '9px', fontWeight: 700, padding: '3px 8px',
            borderRadius: '6px', border: `1px solid ${(selDate === 'ALL' && !isCustom) ? accentColor : border}`,
            background: (selDate === 'ALL' && !isCustom) ? accentColor : surfaceBtn,
            color: (selDate === 'ALL' && !isCustom) ? '#fff' : textSec, cursor: 'pointer',
            transition: 'all 0.15s ease',
          }}
        >
          ALL {!isCustom && allSorties.length > 0 ? `(${allSorties.length} sorties)` : ''}
        </button>

        {/* 2. Today button (if today exists and is in range) */}
        {todayChip && (
          <button
            onClick={() => {
              if (isCustom) {
                if (onSelectDayFilter) onSelectDayFilter(selectedDayFilter === todayChip.ymd ? null : todayChip.ymd);
              } else {
                onSelect(todayChip.ymd);
                setIsCustom(false);
              }
            }}
            style={{
              fontSize: '9px', fontWeight: 700, padding: '3px 8px',
              borderRadius: '6px',
              border: `1px solid ${
                (isCustom && selectedDayFilter === todayChip.ymd)
                  ? (todayChip.dayColor || accentColor)
                  : (!isCustom && selDate === todayChip.ymd)
                    ? accentColor
                    : border
              }`,
              background: (isCustom && selectedDayFilter === todayChip.ymd)
                ? (todayChip.dayColor || accentColor)
                : (!isCustom && selDate === todayChip.ymd)
                  ? accentColor
                  : surfaceBtn,
              color: ((isCustom && selectedDayFilter === todayChip.ymd) || (!isCustom && selDate === todayChip.ymd)) ? '#fff' : textSec,
              cursor: 'pointer', transition: 'all 0.15s ease',
              display: 'inline-flex', alignItems: 'center', gap: '4px',
            }}
          >
            {todayChip.dayColor && (
              <span style={{ width: '6px', height: '6px', borderRadius: '50%', background: ((isCustom && selectedDayFilter === todayChip.ymd) || (!isCustom && selDate === todayChip.ymd)) ? '#fff' : todayChip.dayColor }} />
            )}
            <span>Today</span>
            {todayChip.sortieCount != null && (
              <span style={{ opacity: 0.85, fontSize: '7.5px' }}>({todayChip.sortieCount} {todayChip.sortieCount === 1 ? 'sortie' : 'sorties'})</span>
            )}
          </button>
        )}

        {/* 3. Custom button directly beside ALL/Today */}
        <button
          onClick={() => {
            setIsCustom(val => {
              const next = !val;
              if (next && onSelectDayFilter) onSelectDayFilter(null);
              return next;
            });
          }}
          style={{
            fontSize: '9px', fontWeight: 700, padding: '3px 8px',
            borderRadius: '6px', border: `1px solid ${isCustom ? accentColor : border}`,
            background: isCustom ? accentColor : surfaceBtn,
            color: isCustom ? '#fff' : textSec, cursor: 'pointer',
            transition: 'all 0.15s ease',
          }}
        >
          Custom {isCustom && allSorties.length > 0 ? `(${allSorties.length} in range)` : ''}
        </button>

        {/* 4. Other Date chips (in custom mode: only those within range!) */}
        {otherChips.map(d => {
          const isSelected = isCustom
            ? selectedDayFilter === d.ymd
            : (selDate === d.ymd && !isCustom);
          const chipBorder = isSelected ? (d.dayColor || accentColor) : border;
          const chipBg = isSelected ? (d.dayColor || accentColor) : surfaceBtn;
          const chipColor = isSelected ? '#fff' : textSec;

          return (
            <button
              key={d.ymd}
              onClick={() => {
                if (isCustom) {
                  if (onSelectDayFilter) onSelectDayFilter(selectedDayFilter === d.ymd ? null : d.ymd);
                } else {
                  onSelect(d.ymd);
                  setIsCustom(false);
                }
              }}
              style={{
                fontSize: '9px', fontWeight: 700, padding: '3px 8px',
                borderRadius: '6px', border: `1px solid ${chipBorder}`,
                background: chipBg, color: chipColor,
                cursor: 'pointer', transition: 'all 0.15s ease',
                display: 'inline-flex', alignItems: 'center', gap: '4px',
              }}
            >
              {d.dayColor && (
                <span style={{ width: '6px', height: '6px', borderRadius: '50%', background: isSelected ? '#fff' : d.dayColor }} />
              )}
              <span>{d.label}</span>
              {d.sortieCount != null && (
                <span style={{ opacity: 0.85, fontSize: '7.5px' }}>({d.sortieCount} {d.sortieCount === 1 ? 'sortie' : 'sorties'})</span>
              )}
            </button>
          );
        })}
      </div>

      {isCustom && (
        <div style={{
          display: 'flex', flexWrap: 'wrap', gap: '8px', alignItems: 'center', marginTop: '6px',
          padding: '8px 10px', borderRadius: '8px',
          background: isDark ? 'rgba(59,130,246,0.06)' : 'rgba(37,99,235,0.04)',
          border: `1px solid ${border}`,
        }}>
          <div style={{ display: 'flex', flexDirection: 'column', gap: '2px', flex: 1, minWidth: '110px' }}>
            <span style={{ fontSize: '7.5px', textTransform: 'uppercase', color: textMuted, fontWeight: 700 }}>Start Date</span>
            <DateInput
              type="date"
              min={MIN_DB_DATE}
              value={startDate || ''}
              max={todayD}
              onChange={e => { onStartDateChange(e.target.value || null); if (onSelectDayFilter) onSelectDayFilter(null); }}
              style={{
                fontSize: '10px', padding: '5px 8px', borderRadius: '6px',
                border: `1px solid ${startDate ? accentColor : border}`,
                background: surfaceInp, color: textPri,
                outline: 'none', colorScheme: isDark ? 'dark' : 'light',
              }}
            />
          </div>
          <div style={{ display: 'flex', flexDirection: 'column', gap: '2px', flex: 1, minWidth: '110px' }}>
            <span style={{ fontSize: '7.5px', textTransform: 'uppercase', color: textMuted, fontWeight: 700 }}>End Date</span>
            <DateInput
              type="date"
              min={MIN_DB_DATE}
              value={endDate || ''}
              max={todayD}
              onChange={e => { onEndDateChange(e.target.value || null); if (onSelectDayFilter) onSelectDayFilter(null); }}
              style={{
                fontSize: '10px', padding: '5px 8px', borderRadius: '6px',
                border: `1px solid ${endDate ? accentColor : border}`,
                background: surfaceInp, color: textPri,
                outline: 'none', colorScheme: isDark ? 'dark' : 'light',
              }}
            />
          </div>
          {(startDate || endDate) && (
            <button
              onClick={() => {
                onStartDateChange(null);
                onEndDateChange(null);
                if (onSelectDayFilter) onSelectDayFilter(null);
              }}
              style={{
                fontSize: '9px', padding: '4px 8px', borderRadius: '6px', marginTop: '12px',
                border: `1px solid ${border}`, color: textMuted, background: surfaceBtn, cursor: 'pointer',
              }}
            >
              ✕ Clear
            </button>
          )}
        </div>
      )}
    </div>
  );
}

// ─── Skeleton loader ──────────────────────────────────────────────────────────
function Skeleton({ isDark }) {
  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: '6px', marginTop: '8px' }}>
      {Array.from({ length: 6 }).map((_, i) => (
        <div key={i} style={{
          height: '36px', borderRadius: '8px',
          background: isDark ? 'rgba(255,255,255,0.04)' : 'rgba(0,0,0,0.04)',
          animation: 'pulse 1.5s ease-in-out infinite',
          animationDelay: `${i * 0.08}s`,
        }} />
      ))}
    </div>
  );
}

// ─── Day and Sortie Color Palettes & Helpers ─────────────────────────────────
const DAY_COLORS = [
  '#3b82f6', // Day 1: Blue
  '#10b981', // Day 2: Emerald
  '#f59e0b', // Day 3: Amber
  '#8b5cf6', // Day 4: Purple
  '#ec4899', // Day 5: Pink
  '#06b6d4', // Day 6: Cyan
  '#84cc16', // Day 7: Lime
  '#f97316', // Day 8: Orange
];

const LEG_META = {
  outbound: {
    dark: '#38bdf8',  // Sky 400
    light: '#0284c7', // Sky 600
    bgDark: 'rgba(56, 189, 248, 0.16)',
    bgLight: 'rgba(2, 132, 199, 0.12)',
    border: '#0284c7',
    label: 'OUTBOUND (A ➔ B)',
    icon: '🛫',
  },
  return: {
    dark: '#fb923c',  // Orange 400
    light: '#ea580c', // Orange 600
    bgDark: 'rgba(251, 146, 60, 0.16)',
    bgLight: 'rgba(234, 88, 12, 0.12)',
    border: '#ea580c',
    label: 'RETURN (B ➔ A)',
    icon: '🛬',
  },
  transit: {
    dark: '#34d399',  // Emerald 400
    light: '#059669', // Emerald 600
    bgDark: 'rgba(52, 211, 153, 0.16)',
    bgLight: 'rgba(5, 150, 105, 0.12)',
    border: '#059669',
    label: 'TRANSIT (B ➔ C)',
    icon: '✈️',
  },
  circuit: {
    dark: '#c084fc',  // Purple 400
    light: '#7c3aed', // Purple 600
    bgDark: 'rgba(192, 132, 252, 0.16)',
    bgLight: 'rgba(124, 58, 237, 0.12)',
    border: '#7c3aed',
    label: 'CIRCUIT (A ➔ A)',
    icon: '🔄',
  },
};

function geoDistanceKm(lat1, lon1, lat2, lon2) {
  if (lat1 == null || lon1 == null || lat2 == null || lon2 == null) return 9999;
  const dLat = (Number(lat2) - Number(lat1)) * Math.PI / 180;
  const dLon = (Number(lon2) - Number(lon1)) * Math.PI / 180;
  const a = Math.sin(dLat / 2) * Math.sin(dLat / 2) +
            Math.cos(Number(lat1) * Math.PI / 180) * Math.cos(Number(lat2) * Math.PI / 180) *
            Math.sin(dLon / 2) * Math.sin(dLon / 2);
  const c = 2 * Math.atan2(Math.sqrt(a), Math.sqrt(1 - a));
  return 6371 * c;
}

function formatDateOnly(ts) {
  if (!ts) return '';
  const d = new Date(asUtc(ts));
  if (isNaN(d.getTime())) return '';
  const months = ['Jan','Feb','Mar','Apr','May','Jun','Jul','Aug','Sep','Oct','Nov','Dec'];
  const day = String(d.getUTCDate()).padStart(2, '0');
  const mon = months[d.getUTCMonth()];
  const yr = d.getUTCFullYear();
  return `${day} ${mon} ${yr}`;
}

function getUtcDayKey(ts) {
  if (!ts) return 'unknown';
  const d = new Date(asUtc(ts));
  if (isNaN(d.getTime())) return 'unknown';
  return d.toISOString().slice(0, 10);
}

function formatAirportLabel(ap, fallbackLat, fallbackLon) {
  if (ap) {
    if (ap.name) {
      const code = ap.iata && String(ap.iata).toUpperCase() !== 'NAN' && String(ap.iata).trim() !== ''
        ? `${ap.iata}/${ap.icao}`
        : ap.icao;
      return `${ap.name} (${code})`;
    }
    return ap.icao || 'Airport';
  }
  if (fallbackLat != null && fallbackLon != null) {
    return `${Number(fallbackLat).toFixed(2)}°, ${Number(fallbackLon).toFixed(2)}°`;
  }
  return '—';
}

function segmentTelemetryIntoDaysAndSorties(telemetryRows, resolvedAirportsMap = {}, isDark = true) {
  if (!telemetryRows || telemetryRows.length === 0) {
    return { days: [], allSorties: [], processedRows: [] };
  }

  // Sort chronological (oldest to newest) to detect true sortie order
  const sorted = [...telemetryRows].sort((a, b) => {
    const ta = new Date(asUtc(a.timestamp || a.time)).getTime();
    const tb = new Date(asUtc(b.timestamp || b.time)).getTime();
    return ta - tb;
  });

  const GAP_MS = 25 * 60 * 1000;
  const allSorties = [];
  const processedRows = [];

  let currentSortie = null;
  let sortieIdxInDay = 0;
  let currentDayKey = null;

  for (let i = 0; i < sorted.length; i++) {
    const row = sorted[i];
    const ts = new Date(asUtc(row.timestamp || row.time)).getTime();
    const dayKey = getUtcDayKey(row.timestamp || row.time);

    let startNewSortie = false;
    if (!currentSortie) {
      startNewSortie = true;
    } else if (currentDayKey !== dayKey) {
      startNewSortie = true;
    } else {
      const prevRow = currentSortie.points[currentSortie.points.length - 1];
      const prevTs = new Date(asUtc(prevRow.timestamp || prevRow.time)).getTime();
      const timeDiff = ts - prevTs;

      if (timeDiff >= GAP_MS) {
        startNewSortie = true;
      } else {
        const prevAlt = prevRow.alt_geom != null ? prevRow.alt_geom : (parseInt(prevRow.alt_baro, 10) || 0);
        const currAlt = row.alt_geom != null ? row.alt_geom : (parseInt(row.alt_baro, 10) || 0);
        const prevSpd = prevRow.ground_speed || 0;
        const currSpd = row.ground_speed || 0;

        if (prevAlt <= 100 && prevSpd < 15 && timeDiff >= 10 * 60 * 1000 && (currAlt > 200 || currSpd > 35)) {
          startNewSortie = true;
        }
      }
    }

    if (startNewSortie) {
      if (currentDayKey !== dayKey) {
        currentDayKey = dayKey;
        sortieIdxInDay = 0;
      }
      sortieIdxInDay++;
      const sortieId = `${dayKey}_s${sortieIdxInDay}`;
      currentSortie = {
        id: sortieId,
        dayKey,
        sortieNumber: sortieIdxInDay,
        points: [],
        startTime: row.timestamp || row.time,
        endTime: row.timestamp || row.time,
      };
      allSorties.push(currentSortie);
    }

    currentSortie.points.push(row);
    currentSortie.endTime = row.timestamp || row.time;
  }

  const knownBases = [];

  allSorties.forEach((sortie, idx) => {
    const pts = sortie.points;
    const startPt = pts[0];
    const endPt = pts[pts.length - 1];
    sortie.startPoint = startPt;
    sortie.endPoint = endPt;

    const tStart = new Date(asUtc(startPt.timestamp || startPt.time)).getTime();
    const tEnd = new Date(asUtc(endPt.timestamp || endPt.time)).getTime();
    sortie.durationMinutes = Math.max(1, Math.round((tEnd - tStart) / 60000));

    let maxA = 0;
    let maxS = 0;
    pts.forEach(p => {
      const a = p.alt_geom != null ? p.alt_geom : (parseInt(p.alt_baro, 10) || 0);
      const s = p.ground_speed || 0;
      if (a > maxA) maxA = a;
      if (s > maxS) maxS = s;
    });
    sortie.maxAlt = maxA;
    sortie.maxSpeed = Math.round(maxS);

    const startKey = `${Number(startPt.lat).toFixed(3)},${Number(startPt.lon).toFixed(3)}`;
    const endKey = `${Number(endPt.lat).toFixed(3)},${Number(endPt.lon).toFixed(3)}`;
    sortie.departureAirport = resolvedAirportsMap[startKey] || (startPt.origin_airport_icao ? { icao: startPt.origin_airport_icao, name: startPt.origin_airport_icao } : null);
    sortie.arrivalAirport = resolvedAirportsMap[endKey] || (endPt.destination_airport_icao ? { icao: endPt.destination_airport_icao, name: endPt.destination_airport_icao } : null);

    const distStartEnd = geoDistanceKm(startPt.lat, startPt.lon, endPt.lat, endPt.lon);

    if (distStartEnd < 15) {
      sortie.legType = 'circuit';
    } else if (idx === 0) {
      sortie.legType = 'outbound';
      knownBases.push({ lat: startPt.lat, lon: startPt.lon });
    } else {
      const prevSortie = allSorties[idx - 1];
      const distToPrevStart = geoDistanceKm(endPt.lat, endPt.lon, prevSortie.startPoint.lat, prevSortie.startPoint.lon);
      const baseHub = knownBases[0];
      const distToBase = baseHub ? geoDistanceKm(endPt.lat, endPt.lon, baseHub.lat, baseHub.lon) : 999;

      if (distToPrevStart < 30 || distToBase < 30) {
        sortie.legType = 'return';
      } else if (prevSortie.legType === 'outbound') {
        sortie.legType = 'transit';
      } else {
        sortie.legType = (idx % 2 === 0) ? 'outbound' : 'return';
      }
    }

    const legCfg = LEG_META[sortie.legType] || LEG_META.outbound;
    sortie.badgeLabel = legCfg.label;
    sortie.icon = legCfg.icon;
    sortie.sortieColor = isDark ? legCfg.dark : legCfg.light;
    sortie.bg = isDark ? legCfg.bgDark : legCfg.bgLight;
    sortie.border = legCfg.border;

    pts.forEach(p => {
      p.sortie_id = sortie.id;
      p.sortie_number = sortie.sortieNumber;
      p.day_key = sortie.dayKey;
      p.leg_type = sortie.legType;
      p.sortie_color = sortie.sortieColor;
      p.color = sortie.sortieColor;
      p.dep_airport = sortie.departureAirport;
      p.arr_airport = sortie.arrivalAirport;
      processedRows.push(p);
    });
  });

  const dayKeys = Array.from(new Set(allSorties.map(s => s.dayKey))).sort().reverse();
  const days = dayKeys.map((k, dayIdx) => {
    const daySorties = allSorties.filter(s => s.dayKey === k);
    const dayPts = daySorties.flatMap(s => s.points);
    const dayColor = DAY_COLORS[dayIdx % DAY_COLORS.length];

    return {
      dayKey: k,
      dateLabel: formatDate(k),
      dayColor,
      sorties: daySorties,
      totalPoints: dayPts.length,
      totalDurationMinutes: daySorties.reduce((acc, s) => acc + s.durationMinutes, 0),
    };
  });

  // Display rows reverse-chronologically for table view
  processedRows.sort((a, b) => {
    const ta = new Date(asUtc(a.timestamp || a.time)).getTime();
    const tb = new Date(asUtc(b.timestamp || b.time)).getTime();
    return tb - ta;
  });

  return { days, allSorties, processedRows };
}

// ─── Day and Sorties Navigation Deck ──────────────────────────────────────────
function DaySortieDeck({
  days,
  allSorties,
  selectedDayFilter,
  onSelectDay,
  selectedSortieFilter,
  onSelectSortie,
  onTrackSortie,
  onClearFilters,
  isDark,
}) {
  if (!allSorties || allSorties.length === 0) return null;

  const textPri = isDark ? '#e2e8f0' : '#1e293b';
  const textSec = isDark ? '#94a3b8' : '#64748b';
  const textMuted = isDark ? '#64748b' : '#94a3b8';
  const cardBg = isDark ? '#11131f' : '#f8fafc';
  const borderCol = isDark ? '#1f2438' : '#e2e8f0';

  const visibleSorties = selectedDayFilter
    ? allSorties.filter(s => s.dayKey === selectedDayFilter)
    : allSorties;

  return (
    <div style={{ marginBottom: '12px', display: 'flex', flexDirection: 'column', gap: '8px' }}>
      {/* Active Sortie or Day Filter Banner */}
      {(selectedDayFilter || selectedSortieFilter) && (
        <div style={{
          display: 'flex', alignItems: 'center', justifyContent: 'space-between',
          padding: '4px 8px', borderRadius: '6px',
          background: isDark ? 'rgba(59,130,246,0.12)' : 'rgba(37,99,235,0.08)',
          border: '1px solid rgba(59,130,246,0.3)',
          fontSize: '8.5px', fontWeight: 800, color: textPri,
        }}>
          <span>
            {selectedSortieFilter
              ? `Filtered to Sortie ${selectedSortieFilter.sortieNumber}: ${selectedSortieFilter.badgeLabel}`
              : `Filtered to ${formatDate(selectedDayFilter)} (${visibleSorties.length} ${visibleSorties.length === 1 ? 'sortie' : 'sorties'})`}
          </span>
          <button
            type="button"
            onClick={onClearFilters}
            style={{
              background: 'transparent', border: 'none', color: '#60a5fa',
              fontSize: '8px', fontWeight: 800, cursor: 'pointer', textDecoration: 'underline',
              padding: '2px 4px',
            }}
          >
            ✕ Show All {allSorties.length} Sorties
          </button>
        </div>
      )}

      {/* ── Sorties Cards Grid ── */}
      <div style={{
        display: 'grid',
        gridTemplateColumns: visibleSorties.length === 1 ? '1fr' : 'repeat(auto-fit, minmax(230px, 1fr))',
        gap: '8px',
        maxHeight: '230px',
        overflowY: 'auto',
      }} className="custom-scrollbar">
        {visibleSorties.map(s => {
          const isCurrentSortie = selectedSortieFilter && selectedSortieFilter.id === s.id;
          const depText = formatAirportLabel(s.departureAirport, s.startPoint?.lat, s.startPoint?.lon);
          const arrText = formatAirportLabel(s.arrivalAirport, s.endPoint?.lat, s.endPoint?.lon);

          return (
            <div
              key={s.id}
              style={{
                padding: '8px 10px',
                borderRadius: '8px',
                background: isCurrentSortie
                  ? (isDark ? 'rgba(59,130,246,0.18)' : 'rgba(37,99,235,0.08)')
                  : cardBg,
                border: `1px solid ${isCurrentSortie ? s.sortieColor : borderCol}`,
                borderLeft: `4px solid ${s.sortieColor}`,
                boxShadow: isCurrentSortie ? `0 0 12px ${s.sortieColor}30` : 'none',
                display: 'flex', flexDirection: 'column', gap: '6px',
                transition: 'all 0.15s ease',
              }}
            >
              {/* Card Header */}
              <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: '4px' }}>
                <div style={{ display: 'flex', alignItems: 'center', gap: '5px' }}>
                  <span style={{
                    fontSize: '8px', fontWeight: 900, padding: '2px 6px', borderRadius: '4px',
                    background: s.bg, color: s.sortieColor, border: `1px solid ${s.sortieColor}40`,
                    letterSpacing: '0.08em', textTransform: 'uppercase',
                  }}>
                    {s.icon} SORTIE {s.sortieNumber}
                  </span>
                  <span style={{
                    fontSize: '7.5px', fontWeight: 800, padding: '2px 5px', borderRadius: '4px',
                    background: isDark ? 'rgba(255,255,255,0.06)' : 'rgba(0,0,0,0.05)',
                    color: s.sortieColor, letterSpacing: '0.04em',
                  }}>
                    {s.badgeLabel}
                  </span>
                </div>
                <span style={{ fontSize: '7.5px', fontWeight: 700, color: textMuted }}>
                  {formatDateOnly(s.startTime)}
                </span>
              </div>

              {/* Airport Route */}
              <div style={{ fontSize: '9.5px', fontWeight: 700, color: textPri, lineHeight: 1.3 }}>
                <div style={{ display: 'flex', alignItems: 'center', gap: '4px' }}>
                  <span style={{ color: textMuted, fontSize: '8px' }}>DEP:</span>
                  <span title={depText} style={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                    {depText}
                  </span>
                </div>
                <div style={{ display: 'flex', alignItems: 'center', gap: '4px', marginTop: '2px' }}>
                  <span style={{ color: textMuted, fontSize: '8px' }}>ARR:</span>
                  <span title={arrText} style={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                    {arrText}
                  </span>
                </div>
              </div>

              {/* Time and Stats */}
              <div style={{ display: 'flex', flexWrap: 'wrap', alignItems: 'center', justifyContent: 'space-between', gap: '4px', fontSize: '8px', color: textSec, borderTop: `1px solid ${isDark ? 'rgba(255,255,255,0.04)' : 'rgba(0,0,0,0.04)'}`, paddingTop: '4px' }}>
                <div style={{ display: 'flex', alignItems: 'center', gap: '6px' }}>
                  <span style={{ color: '#10b981', fontWeight: 800 }}>
                    🛫 Start: <span style={{ color: textPri }}>{formatTime(asUtc(s.startTime))} UTC</span>
                  </span>
                  <span style={{ color: textMuted }}>•</span>
                  <span style={{ color: '#ef4444', fontWeight: 800 }}>
                    🛬 Finish: <span style={{ color: textPri }}>{formatTime(asUtc(s.endTime))} UTC</span>
                  </span>
                  <span style={{ fontWeight: 800, color: s.sortieColor, background: s.bg, padding: '1px 4px', borderRadius: '3px' }}>
                    ({s.durationMinutes}m)
                  </span>
                </div>
                <div>
                  📍 {s.points.length} pts · {s.maxAlt > 0 ? `${s.maxAlt.toLocaleString()} ft` : 'GND'} · {s.maxSpeed} kts
                </div>
              </div>

              {/* Action Buttons */}
              <div style={{ display: 'flex', gap: '6px', marginTop: '2px' }}>
                <button
                  type="button"
                  onClick={() => onSelectSortie(isCurrentSortie ? null : s)}
                  style={{
                    flex: 1, padding: '4px 6px', borderRadius: '5px', fontSize: '8px', fontWeight: 800,
                    border: `1px solid ${isCurrentSortie ? '#3b82f6' : borderCol}`,
                    background: isCurrentSortie ? '#3b82f6' : (isDark ? '#1a1d2e' : '#f1f5f9'),
                    color: isCurrentSortie ? '#fff' : textPri,
                    cursor: 'pointer', transition: 'all 0.15s',
                  }}
                >
                  {isCurrentSortie ? '✓ Showing This Sortie' : '🔍 Filter Telemetry'}
                </button>
                <button
                  type="button"
                  onClick={() => onTrackSortie(s)}
                  style={{
                    padding: '4px 8px', borderRadius: '5px', fontSize: '8px', fontWeight: 800,
                    border: `1px solid ${s.sortieColor}60`,
                    background: s.bg,
                    color: s.sortieColor,
                    cursor: 'pointer', transition: 'all 0.15s',
                  }}
                  title="Track and isolate this sortie on map"
                >
                  🗺️ Track Leg
                </button>
              </div>
            </div>
          );
        })}
      </div>

      {/* Active Filter Pill */}
      {selectedSortieFilter && (
        <div style={{
          display: 'flex', alignItems: 'center', justifyContent: 'space-between',
          padding: '5px 10px', borderRadius: '6px',
          background: selectedSortieFilter.bg,
          border: `1px solid ${selectedSortieFilter.border}`,
          color: selectedSortieFilter.sortieColor,
          fontSize: '8.5px', fontWeight: 700,
        }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: '6px' }}>
            <span>{selectedSortieFilter.icon}</span>
            <span>Filtering Telemetry to <b>Sortie {selectedSortieFilter.sortieNumber}</b> ({selectedSortieFilter.badgeLabel}) — {selectedSortieFilter.points.length} waypoints</span>
          </div>
          <button
            type="button"
            onClick={() => onSelectSortie(null)}
            style={{
              background: 'transparent', border: 'none', color: selectedSortieFilter.sortieColor,
              fontWeight: 800, fontSize: '8.5px', cursor: 'pointer', textDecoration: 'underline'
            }}
          >
            ✕ View All Sorties
          </button>
        </div>
      )}
    </div>
  );
}

// ─── Telemetry table row ──────────────────────────────────────────────────────
function TelemetryRow({ row, isDark, isEven, isSelected, onClick, rowRef }) {
  const meta = INFO_EVENT_META[row.info_event] || INFO_EVENT_META.normal_operation;
  const alt = row.alt_geom != null ? row.alt_geom : (parseInt(row.alt_baro, 10) || 0);
  const speed = row.ground_speed != null ? Math.round(row.ground_speed) : '—';
  const lat = row.lat != null ? Number(row.lat).toFixed(4) : '—';
  const lon = row.lon != null ? Number(row.lon).toFixed(4) : '—';

  const defaultBg = isDark
    ? (isEven ? 'rgba(255,255,255,0.02)' : 'transparent')
    : (isEven ? 'rgba(0,0,0,0.02)' : '#fff');
  const bg = isSelected
    ? (isDark ? 'rgba(59,130,246,0.22)' : 'rgba(37,99,235,0.12)')
    : defaultBg;
  const borderCol = isSelected
    ? (isDark ? 'rgba(59,130,246,0.6)' : 'rgba(37,99,235,0.4)')
    : (isDark ? '#1e1e1e' : '#f0f0f0');

  const textPri = isDark ? '#e2e8f0' : '#1e293b';
  const textMono = isDark ? '#94a3b8' : '#475569';
  const textMut = isDark ? '#475569' : '#94a3b8';

  const rowColor = row.sortie_color || meta.dot;

  return (
    <div
      ref={isSelected ? rowRef : undefined}
      data-ts={row.timestamp}
      onClick={onClick}
      title={row.sortie_number ? `Sortie ${row.sortie_number}: ${row.leg_type || 'Sortie'}` : undefined}
      style={{
        display: 'grid',
        gridTemplateColumns: '22px 1fr 68px 52px 56px 70px',
        alignItems: 'center',
        gap: '0',
        padding: '5px 8px',
        background: bg,
        borderRadius: '6px',
        borderBottom: `1px solid ${borderCol}`,
        borderLeft: isSelected
          ? '3.5px solid #3b82f6'
          : (row.sortie_color ? `3.5px solid ${row.sortie_color}` : '3.5px solid transparent'),
        fontSize: '10px',
        minHeight: '34px',
        cursor: row.lat != null ? 'pointer' : 'default',
        transition: 'all 0.15s ease',
        boxShadow: isSelected ? '0 0 10px rgba(59,130,246,0.2)' : 'none',
      }}
      className="hover:opacity-90"
    >
      {/* Status dot or target pin */}
      <div style={{ display: 'flex', justifyContent: 'center' }}>
        {isSelected ? (
          <span style={{ fontSize: '10px', color: '#60a5fa' }}>🎯</span>
        ) : (
          <div style={{
            width: '6px', height: '6px', borderRadius: '50%',
            background: rowColor,
            boxShadow: row.info_event !== 'normal_operation' ? `0 0 5px ${meta.dot}` : `0 0 4px ${rowColor}80`,
          }} />
        )}
      </div>

      {/* Time and Date */}
      <div style={{
        fontFamily: 'monospace', fontSize: '9px',
        color: isSelected ? (isDark ? '#93c5fd' : '#1d4ed8') : textMono,
        paddingRight: '4px', overflow: 'hidden', fontWeight: isSelected ? 700 : 400,
        lineHeight: 1.25,
      }}>
        <div style={{ whiteSpace: 'nowrap' }}>
          {row.timestamp || row.time ? formatTime(row.timestamp || asUtc(row.time), undefined, { seconds: true }) : '—'}
        </div>
        <div style={{
          fontSize: '7.5px',
          color: isSelected ? (isDark ? '#bfdbfe' : '#2563eb') : (isDark ? '#64748b' : '#94a3b8'),
          fontWeight: 600,
          whiteSpace: 'nowrap',
          marginTop: '1px'
        }}>
          {row.timestamp || row.time ? formatDateOnly(row.timestamp || row.time) : ''}
        </div>
      </div>

      {/* Lat, Lon */}
      <div style={{ fontFamily: 'monospace', fontSize: '9px', color: isSelected ? (isDark ? '#60a5fa' : '#2563eb') : textMut, fontWeight: isSelected ? 700 : 400 }}>
        {lat}<br />{lon}
      </div>

      {/* Alt */}
      <div style={{ fontFamily: 'monospace', fontSize: '9px', color: textPri, textAlign: 'right', paddingRight: '6px' }}>
        {alt > 0 ? alt.toLocaleString() : 'GND'}
        <span style={{ fontSize: '7px', opacity: 0.5, marginLeft: '2px' }}>ft</span>
      </div>

      {/* Speed */}
      <div style={{ fontFamily: 'monospace', fontSize: '9px', color: textPri, textAlign: 'right', paddingRight: '6px' }}>
        {speed}
        <span style={{ fontSize: '7px', opacity: 0.5, marginLeft: '2px' }}>kts</span>
      </div>

      {/* Event badge */}
      <div>
        {row.info_event !== 'normal_operation' && (
          <span style={{
            fontSize: '7px', fontWeight: 800, padding: '2px 5px', borderRadius: '4px',
            background: meta.bg, color: meta.color, textTransform: 'uppercase', letterSpacing: '0.06em',
            whiteSpace: 'nowrap',
          }}>
            {meta.icon} {meta.label}
          </span>
        )}
      </div>
    </div>
  );
}

// ─── Event summary strip ──────────────────────────────────────────────────────
function EventSummary({ rows, isDark }) {
  const counts = useMemo(() => {
    const c = {};
    for (const r of rows) {
      c[r.info_event] = (c[r.info_event] || 0) + 1;
    }
    return c;
  }, [rows]);

  const interesting = Object.entries(counts).filter(([k]) => k !== 'normal_operation');
  if (interesting.length === 0) return null;

  return (
    <div style={{
      display: 'flex', flexWrap: 'wrap', gap: '5px', marginBottom: '10px',
      padding: '8px', borderRadius: '8px',
      background: isDark ? 'rgba(255,255,255,0.03)' : 'rgba(0,0,0,0.03)',
      border: `1px solid ${isDark ? '#2a2a2a' : '#ebebeb'}`,
    }}>
      {interesting.map(([k, cnt]) => {
        const m = INFO_EVENT_META[k];
        return (
          <span key={k} title={m.hint ? `${m.hint}. Telemetry flag, not a rule alert (see Anomalies tab).` : undefined} style={{
            fontSize: '8px', fontWeight: 800, padding: '2px 7px', borderRadius: '5px',
            background: m.bg, color: m.color, letterSpacing: '0.06em', textTransform: 'uppercase',
          }}>
            {m.icon} {m.label} ×{cnt}
          </span>
        );
      })}
    </div>
  );
}

// ─── Main component ───────────────────────────────────────────────────────────
export default function HistoryTab({ flight: propFlight }) {
  const { isDark } = useTheme();
  const { selectedFlight: contextFlight, historyOverridePoint, setHistoryOverridePoint, selectedPathDate, setSelectedPathDate, setSelectedPath, setMapFocusTarget, focusOnMap, pathPick } = useFlight();
  const flight = propFlight || contextFlight;

  const flightId = flight?.hex || flight?.callsign || flight?.registration || flight?.id;

  const [activeDates, setActiveDates] = useState([]);
  const [telemetry, setTelemetry] = useState([]);
  const [events, setEvents] = useState([]);
  const [selDate, setSelDate] = useState(selectedPathDate || 'ALL');

  // Keep local selDate in sync with context selectedPathDate
  useEffect(() => {
    if (selectedPathDate) {
      setSelDate(selectedPathDate);
    }
  }, [selectedPathDate]);

  const handleSelectDate = useCallback((d) => {
    if (d === 'CUSTOM') return;
    setSelDate(d);
    setSelectedPathDate(d);
  }, [setSelectedPathDate]);
  const [isCustom, setIsCustom] = useState(false);
  const [startDate, setStartDate] = useState(null);
  const [endDate, setEndDate] = useState(null);
  const [loadingDates, setLoadingDates] = useState(false);
  const [loadingData, setLoadingData] = useState(false);
  const [error, setError] = useState(null);
  const [view, setView] = useState('telemetry');
  const [displayLimit, setDisplayLimit] = useState(20);
  const [downloadingCsv, setDownloadingCsv] = useState(false);
  const [downloadingPdf, setDownloadingPdf] = useState(false);

  // Day & Sortie filtering and airport resolution states
  const [resolvedAirports, setResolvedAirports] = useState({});
  const [selectedDayFilter, setSelectedDayFilter] = useState(null);
  const [selectedSortieFilter, setSelectedSortieFilter] = useState(null);

  // Segment telemetry into days and sorties
  const { days, allSorties, processedRows } = useMemo(() => {
    return segmentTelemetryIntoDaysAndSorties(telemetry, resolvedAirports, isDark);
  }, [telemetry, resolvedAirports, isDark]);

  // Reset pagination and filters on flight or date range changes
  useEffect(() => {
    setDisplayLimit(20);
    setSelectedDayFilter(null);
    setSelectedSortieFilter(null);
  }, [flightId, selDate, isCustom, startDate, endDate]);

  // Batch resolve nearest airports for start & end coordinates of sorties
  useEffect(() => {
    if (!allSorties || allSorties.length === 0) return;
    const toResolve = [];
    const seen = new Set();
    allSorties.forEach(s => {
      [s.startPoint, s.endPoint].forEach(pt => {
        if (!pt || pt.lat == null || pt.lon == null) return;
        const k = `${Number(pt.lat).toFixed(3)},${Number(pt.lon).toFixed(3)}`;
        if (!seen.has(k) && !resolvedAirports[k]) {
          seen.add(k);
          toResolve.push({ id: k, lat: Number(pt.lat), lon: Number(pt.lon) });
        }
      });
    });

    if (toResolve.length > 0) {
      api.airports.batchNearest(toResolve)
        .then(res => {
          if (Array.isArray(res)) {
            setResolvedAirports(prev => {
              const next = { ...prev };
              let changed = false;
              res.forEach(item => {
                if (item?.id && item?.airport) {
                  next[item.id] = item.airport;
                  changed = true;
                }
              });
              return changed ? next : prev;
            });
          }
        })
        .catch(err => console.warn('Could not batch resolve airports:', err));
    }
  }, [allSorties, resolvedAirports]);

  const handleTrackSortie = useCallback((sortie) => {
    if (!sortie || !sortie.points || !sortie.points.length) return;
    setSelectedSortieFilter(sortie);
    if (setSelectedPath) {
      setSelectedPath(sortie.points);
    }
    const firstPoint = sortie.points.find(r => r.lat != null && r.lon != null);
    if (firstPoint && setMapFocusTarget) {
      setMapFocusTarget({
        lat: Number(firstPoint.lat),
        lon: Number(firstPoint.lon),
        zoom: 9.0,
        token: Date.now(),
      });
    }
  }, [setSelectedPath, setMapFocusTarget]);

  const handleClearSortieFilter = useCallback(() => {
    setSelectedSortieFilter(null);
    if (selectedDayFilter) {
      const daySorties = days.find(d => d.dayKey === selectedDayFilter)?.sorties || [];
      const dayPts = daySorties.flatMap(s => s.points);
      if (setSelectedPath && dayPts.length > 0) {
        setSelectedPath(dayPts);
      }
    } else {
      if (setSelectedPath && processedRows.length > 0) {
        setSelectedPath(processedRows);
      }
    }
  }, [selectedDayFilter, days, processedRows, setSelectedPath]);

  const handleSelectDay = useCallback((dayKey) => {
    setSelectedDayFilter(dayKey);
    setSelectedSortieFilter(null);
    if (dayKey) {
      const daySorties = days.find(d => d.dayKey === dayKey)?.sorties || [];
      const dayPts = daySorties.flatMap(s => s.points);
      if (setSelectedPath && dayPts.length > 0) {
        setSelectedPath(dayPts);
      }
      const firstPt = dayPts.find(r => r.lat != null && r.lon != null);
      if (firstPt && setMapFocusTarget) {
        setMapFocusTarget({
          lat: Number(firstPt.lat),
          lon: Number(firstPt.lon),
          zoom: 8.5,
          token: Date.now(),
        });
      }
    } else {
      if (setSelectedPath && processedRows.length > 0) {
        setSelectedPath(processedRows);
      }
    }
  }, [days, processedRows, setSelectedPath, setMapFocusTarget]);

  const filteredRows = useMemo(() => {
    if (selectedSortieFilter) {
      return processedRows.filter(r => r.sortie_id === selectedSortieFilter.id);
    }
    if (selectedDayFilter) {
      return processedRows.filter(r => r.day_key === selectedDayFilter);
    }
    return processedRows;
  }, [processedRows, selectedSortieFilter, selectedDayFilter]);

  const visibleTelemetry = useMemo(() => {
    return filteredRows.slice(0, displayLimit);
  }, [filteredRows, displayLimit]);

  const handleSelectRow = useCallback((row) => {
    if (!row || row.lat == null || row.lon == null) return;
    const isSame = historyOverridePoint &&
      historyOverridePoint.lat === row.lat &&
      historyOverridePoint.lon === row.lon &&
      (historyOverridePoint.time === row.time || historyOverridePoint.timestamp === row.timestamp);
    if (isSame) {
      setHistoryOverridePoint(null);
    } else {
      const alt = row.alt_geom != null ? row.alt_geom : (parseInt(row.alt_baro, 10) || 0);
      const speed = row.ground_speed != null ? Math.round(row.ground_speed) : 0;
      const pointLat = Number(row.lat);
      const pointLon = Number(row.lon);

      setHistoryOverridePoint({
        hex: flight?.hex || flightId,
        id: flight?.id || flightId,
        lat: pointLat,
        lon: pointLon,
        alt: alt,
        altitude: alt,
        speed: speed,
        ground_speed: speed,
        heading: row.heading || 0,
        time: row.time,
        timestamp: row.timestamp,
        info_event: row.info_event,
      });
      focusOnMap?.({ lat: pointLat, lon: pointLon });
    }
  }, [historyOverridePoint, flight?.hex, flight?.id, flightId, setHistoryOverridePoint, focusOnMap]);

  // Map path click -> the telemetry row closest to the clicked point: load enough rows to show it, select it
  // (moving the aircraft there, as a row click does) and scroll it into view. The map is not re-centred: the
  // person is already looking at that spot. Applied once per click, after the telemetry has loaded.
  const pickedRowRef = useRef(null);
  const handledPickRef = useRef(null);
  const scrollPendingRef = useRef(null);   // timestamp of the picked row still to be scrolled to
  const pathPickRef = useRef(pathPick);
  pathPickRef.current = pathPick;
  useEffect(() => {
    if (!pathPick || handledPickRef.current === pathPick.token || !telemetry.length) return;
    handledPickRef.current = pathPick.token;
    const kx = Math.cos((pathPick.lat * Math.PI) / 180);
    let bestIdx = -1, bestD = Infinity;
    telemetry.forEach((r, i) => {
      if (r.lat == null || r.lon == null) return;
      const d = (Number(r.lat) - pathPick.lat) ** 2 + ((Number(r.lon) - pathPick.lon) * kx) ** 2;
      if (d < bestD) { bestD = d; bestIdx = i; }
    });
    if (bestIdx < 0) return;
    const row = telemetry[bestIdx];
    setView('telemetry');
    setDisplayLimit((n) => Math.max(n, bestIdx + 1));
    const alt = row.alt_geom != null ? row.alt_geom : (parseInt(row.alt_baro, 10) || 0);
    const speed = row.ground_speed != null ? Math.round(row.ground_speed) : 0;
    setHistoryOverridePoint({
      hex: flight?.hex || flightId, id: flight?.id || flightId,
      lat: Number(row.lat), lon: Number(row.lon), alt, altitude: alt, speed, ground_speed: speed,
      heading: row.heading || 0, time: row.time, timestamp: row.timestamp, info_event: row.info_event,
    });
    scrollPendingRef.current = String(row.timestamp);
  }, [pathPick, telemetry]); // eslint-disable-line react-hooks/exhaustive-deps

  // Scroll the picked row into view once it is actually on the page: on the first click this tab is still showing
  // its loading state when the pick is applied, so a scroll in the same frame found no row and did nothing. The
  // row is matched by timestamp: until the new selection renders, the ref still holds the previously picked row.
  useEffect(() => {
    const row = pickedRowRef.current;
    if (!scrollPendingRef.current || loadingData || view !== 'telemetry' || row?.dataset.ts !== scrollPendingRef.current) return;
    scrollPendingRef.current = null;
    row.scrollIntoView({ block: 'center', behavior: 'smooth' });
  });

  // Event Log rows: same behaviour when the event carries a position.
  const handleSelectEvent = useCallback((item) => {
    const lat = item?.lat ?? item?.latitude;
    const lon = item?.lon ?? item?.longitude;
    if (lat == null || lon == null) return;
    handleSelectRow({
      ...item,
      lat: Number(lat),
      lon: Number(lon),
      time: item.time,
      timestamp: item.detected_at || item.timestamp,
      info_event: item.info_event || item.event,
    });
  }, [handleSelectRow]);

  const handleDownloadExcel = useCallback((e) => {
    e?.stopPropagation?.();
    e?.preventDefault?.();
    const rowsToExport = filteredRows && filteredRows.length > 0 ? filteredRows : processedRows;
    if (!rowsToExport || !rowsToExport.length || downloadingCsv) return;
    setDownloadingCsv(true);

    try {
      const header = ["Timestamp (UTC)", "Date (UTC)", "Sortie #", "Sortie Leg", "Dep Airport", "Arr Airport", "Latitude", "Longitude", "Altitude (ft)", "Ground Speed (kts)", "Heading (deg)", "Squawk", "Event / Anomaly Type", "Callsign", "Hex Code"];
      const csvRows = [header.map(toCsvCell).join(',')];

      for (const r of rowsToExport) {
        const alt = r.alt_geom != null ? r.alt_geom : (parseInt(r.alt_baro, 10) || 0);
        const speed = r.ground_speed != null && !isNaN(Number(r.ground_speed)) ? Math.round(Number(r.ground_speed)) : "";
        const lat = r.lat != null && !isNaN(Number(r.lat)) ? Number(r.lat).toFixed(6) : (r.lat ?? "");
        const lon = r.lon != null && !isNaN(Number(r.lon)) ? Number(r.lon).toFixed(6) : (r.lon ?? "");
        const heading = r.heading != null ? r.heading : "";
        const squawk = r.squawk || "";
        const eventMeta = INFO_EVENT_META[r.info_event]?.label || r.info_event || "Normal Operation";
        const callsign = flight?.callsign || r.callsign || "";
        const hex = flight?.hex || r.hex || flightId || "";
        const dtOnly = formatDateOnly(r.timestamp || r.time);
        const sortieNum = r.sortie_number || "";
        const sortieLeg = r.leg_type || "";
        const depAp = formatAirportLabel(r.dep_airport, r.lat, r.lon);
        const arrAp = formatAirportLabel(r.arr_airport, r.lat, r.lon);

        csvRows.push([r.timestamp || r.time, dtOnly, sortieNum, sortieLeg, depAp, arrAp, lat, lon, alt, speed, heading, squawk, eventMeta, callsign, hex].map(toCsvCell).join(','));
      }

      const csvContent = "\uFEFF" + csvRows.join("\n");
      const blob = new Blob([csvContent], { type: "text/csv;charset=utf-8;" });
      const url = URL.createObjectURL(blob);
      const link = document.createElement("a");
      const rawDateTag = selectedSortieFilter
        ? `Sortie_${selectedSortieFilter.sortieNumber}_${selectedSortieFilter.dayKey}`
        : (selectedDayFilter ? selectedDayFilter : (selDate ? selDate : (startDate && endDate ? `${startDate}_to_${endDate}` : "all_dates")));
      const safeDateTag = String(rawDateTag).replace(/[/\\?%*:|"<>]/g, '_');
      const safeFlightId = String(flight?.callsign || flight?.hex || flightId || "aircraft").replace(/[/\\?%*:|"<>]/g, '_');
      link.href = url;
      link.setAttribute("download", `Telemetry_${safeFlightId}_${safeDateTag}.csv`);
      link.style.display = "none";
      document.body.appendChild(link);
      link.click();
      setTimeout(() => {
        try {
          document.body.removeChild(link);
          URL.revokeObjectURL(url);
        } catch {
          // ignore cleanup issues
        }
      }, 100);
    } catch (err) {
      console.error('Error generating telemetry CSV:', err);
    } finally {
      setDownloadingCsv(false);
    }
  }, [filteredRows, processedRows, selectedSortieFilter, selectedDayFilter, flight, flightId, selDate, startDate, endDate, downloadingCsv]);

  const handleDownloadPdf = useCallback(async (e) => {
    e?.stopPropagation?.();
    e?.preventDefault?.();
    if (!telemetry || !telemetry.length || downloadingPdf) return;
    setDownloadingPdf(true);

    try {
      let anoms = [];
      try {
        const dateParam = (isCustom || selDate === 'ALL' || selDate === 'CUSTOM') ? null : selDate;
        const res = await api.anomalies.getForHex(flight?.hex || flightId, dateParam, isCustom ? startDate : null, isCustom ? endDate : null);
        anoms = Array.isArray(res) ? res : [];
      } catch (err) {
        console.warn('Could not fetch anomalies for PDF report:', err);
      }

      // Defer PDF rendering slightly so React can update the button to show the loading indicator
      setTimeout(() => {
        try {
          downloadFlightDossierPdf(flight, telemetry, anoms);
        } catch (pdfErr) {
          console.error('Failed to generate flight dossier PDF:', pdfErr);
        } finally {
          setDownloadingPdf(false);
        }
      }, 60);
    } catch (err) {
      console.error('Error in PDF download handler:', err);
      setDownloadingPdf(false);
    }
  }, [flight, flightId, telemetry, isCustom, selDate, startDate, endDate, downloadingPdf]);

  // ── Fetch active dates whenever flight changes ─────────────────────────────
  useEffect(() => {
    if (!flightId) {
      setActiveDates([]);
      setSelDate('ALL');
      setIsCustom(false);
      setStartDate(null);
      setEndDate(null);
      setHistoryOverridePoint(null);
      return;
    }
    setLoadingDates(true);
    let active = true;
    api.flights.getActiveDates(flightId)
      .then(res => {
        if (!active) return;
        const dates = Array.isArray(res?.dates) ? res.dates : [];
        setActiveDates(dates);
        if (dates.length > 0) {
          const latestDate = dates[0];
          setSelDate(latestDate);
          setSelectedPathDate(latestDate);
        } else {
          setSelDate('ALL');
          setSelectedPathDate('ALL');
        }
      })
      .catch(() => {
        if (!active) return;
        setActiveDates([]);
        setSelDate('ALL');
        setSelectedPathDate('ALL');
      })
      .finally(() => { if (active) setLoadingDates(false); });
    return () => { active = false; };
  }, [flightId]); // eslint-disable-line react-hooks/exhaustive-deps

  // ── Fetch telemetry + events when date or range or flight changes ──────────────────
  useEffect(() => {
    if (!flightId) { setTelemetry([]); setEvents([]); return; }

    // Clear position override when switching date/filter
    setHistoryOverridePoint(null);

    // Clear data if custom mode is selected but dates are not yet complete
    if (isCustom && (!startDate || !endDate)) {
      setTelemetry([]);
      setEvents([]);
      return;
    }

    setLoadingData(true);
    setError(null);
    let active = true;
    const dateParam = (isCustom || selDate === 'ALL' || selDate === 'CUSTOM') ? null : selDate;
    Promise.all([
      api.flights.getTelemetry(flightId, dateParam, 2000, isCustom ? startDate : null, isCustom ? endDate : null),
      api.flights.getEvents(flightId, dateParam, isCustom ? startDate : null, isCustom ? endDate : null),
    ])
      .then(([tel, evts]) => {
        if (!active) return;
        const telRows = Array.isArray(tel) ? tel : [];
        setTelemetry(telRows);
        setEvents(Array.isArray(evts) ? evts : []);
        setError(null);

        // A map path click opens this tab and is waiting for these rows: the person is already looking at the
        // spot they clicked, so the map is not moved to the newest row.
        const pickPending = pathPickRef.current && handledPickRef.current !== pathPickRef.current.token;
        if (telRows && telRows.length > 0 && setMapFocusTarget && !pickPending) {
          const firstPoint = telRows.find(r => r.lat != null && r.lon != null && Number(r.lat) !== 0);
          if (firstPoint) {
            setMapFocusTarget({
              lat: Number(firstPoint.lat),
              lon: Number(firstPoint.lon),
              zoom: 8.5,
              token: Date.now()
            });
          }
        }

        if (isCustom && startDate && endDate && telRows.length > 0 && setSelectedPath) {
          setSelectedPath(telRows);
        }
      })
      .catch(err => {
        if (!active) return;
        let msg = 'Failed to load telemetry history';
        if (typeof err === 'string') {
          msg = err;
        } else if (err && typeof err === 'object') {
          if (typeof err.message === 'string' && err.message !== '[object Object]') {
            msg = err.message;
          } else if (typeof err.detail === 'string') {
            msg = err.detail;
          } else {
            try { msg = JSON.stringify(err); } catch (e) { msg = String(err); }
          }
        }
        setError(msg);
        setTelemetry([]);
        setEvents([]);
      })
      .finally(() => { if (active) setLoadingData(false); });
    return () => { active = false; };
  }, [flightId, selDate, isCustom, startDate, endDate, setSelectedPath]);

  const border = isDark ? '#2a2a2a' : '#e4e4e7';
  const textPri = isDark ? '#f8fafc' : '#0f172a';
  const textMuted = isDark ? '#555' : '#aaa';
  const textSec = isDark ? '#a1a1aa' : '#71717a';
  const surface = isDark ? '#1a1a1a' : '#fff';
  const surfaceBtn = isDark ? '#1e1e1e' : '#f1f1f1';
  const ACCENT = '#3b82f6';

  return (
    <div style={{ padding: '4px 0' }}>
      {/* Active Position Override Banner */}
      {historyOverridePoint && (
        <div style={{
          display: 'flex', alignItems: 'center', justifyContent: 'space-between',
          padding: '6px 10px', borderRadius: '8px', marginBottom: '10px',
          background: isDark ? 'rgba(59,130,246,0.15)' : 'rgba(37,99,235,0.08)',
          border: '1px solid rgba(59,130,246,0.4)', color: isDark ? '#60a5fa' : '#2563eb',
          fontSize: '9.5px', fontWeight: 700,
        }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: '6px' }}>
            <span style={{ fontSize: '12px' }}>🎯</span>
            <span>Position set to {historyOverridePoint.timestamp || historyOverridePoint.time ? formatDateTime(historyOverridePoint.timestamp || asUtc(historyOverridePoint.time), undefined, { seconds: true }) : 'selected timestamp'} ({historyOverridePoint.lat?.toFixed(4)}, {historyOverridePoint.lon?.toFixed(4)})</span>
          </div>
          <button
            onClick={() => setHistoryOverridePoint(null)}
            style={{
              background: 'transparent', border: 'none', color: isDark ? '#93c5fd' : '#1d4ed8',
              fontSize: '9px', fontWeight: 800, cursor: 'pointer', textDecoration: 'underline',
            }}
          >
            Reset
          </button>
        </div>
      )}
      {/* Date picker */}
      <SmartDatePicker
        activeDates={activeDates}
        days={days}
        allSorties={allSorties}
        selDate={selDate}
        onSelect={handleSelectDate}
        isCustom={isCustom}
        setIsCustom={setIsCustom}
        startDate={startDate}
        onStartDateChange={setStartDate}
        endDate={endDate}
        onEndDateChange={setEndDate}
        selectedDayFilter={selectedDayFilter}
        onSelectDayFilter={handleSelectDay}
        accentColor={ACCENT}
        isDark={isDark}
      />

      {/* View toggle & Download Excel button */}
      <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: '6px', marginBottom: '10px' }}>
        <div style={{
          display: 'flex', gap: '4px', padding: '3px', borderRadius: '10px',
          background: isDark ? '#060814' : 'rgba(148,163,184,0.12)', flex: 1,
        }}>
          {[{ id: 'telemetry', label: '📡 Telemetry Track' }, { id: 'events', label: '📋 Event Log' }].map(v => (
            <button key={v.id} onClick={() => setView(v.id)} style={{
              flex: 1, padding: '5px 8px', fontSize: '9px', fontWeight: 700,
              borderRadius: '7px', border: 'none', cursor: 'pointer',
              background: view === v.id ? (isDark ? '#222' : '#fff') : 'transparent',
              color: view === v.id ? (isDark ? '#60a5fa' : '#2563eb') : textMuted,
              boxShadow: view === v.id ? (isDark ? '0 2px 8px rgba(0,0,0,0.4)' : '0 1px 4px rgba(0,0,0,0.08)') : 'none',
              transition: 'all 0.15s',
            }}>{v.label}</button>
          ))}
        </div>

        {telemetry.length > 0 && (
          <div className="flex items-center gap-1.5 flex-shrink-0">
            <button
              type="button"
              onClick={handleDownloadExcel}
              disabled={downloadingCsv}
              className={`flex items-center gap-1 px-2.5 py-1.5 rounded-lg border text-[9px] font-bold uppercase transition-all shadow-sm ${
                downloadingCsv
                  ? 'bg-blue-600/30 text-blue-300 border-blue-500/30 cursor-wait'
                  : 'bg-[#3B82F6]/15 border-[#3B82F6]/40 hover:bg-[#3B82F6] text-[#3B82F6] hover:text-black cursor-pointer'
              }`}
              title="Download telemetry as a CSV file"
            >
              {downloadingCsv ? (
                <span>⏳ CSV...</span>
              ) : (
                <>
                  <svg width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.5" strokeLinecap="round" strokeLinejoin="round">
                    <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4" />
                    <polyline points="7 10 12 15 17 10" />
                    <line x1="12" y1="15" x2="12" y2="3" />
                  </svg>
                  <span>CSV</span>
                </>
              )}
            </button>
            <button
              type="button"
              onClick={handleDownloadPdf}
              disabled={downloadingPdf}
              className={`flex items-center gap-1 px-2.5 py-1.5 rounded-lg border text-[9px] font-bold uppercase transition-all shadow-sm ${
                downloadingPdf
                  ? 'bg-emerald-600/30 text-emerald-300 border-emerald-500/30 cursor-wait'
                  : 'bg-emerald-500/15 border border-emerald-500/40 hover:bg-emerald-500 text-emerald-400 hover:text-black cursor-pointer'
              }`}
              title="Download flight tracking report as a PDF"
            >
              {downloadingPdf ? <span>⏳ PDF...</span> : <span>📄 PDF</span>}
            </button>
          </div>
        )}
      </div>

      {error && String(error) !== '{}' && String(error).trim() !== '' && String(error) !== '[object Object]' && (
        <div style={{
          fontSize: '10px', padding: '8px 10px', borderRadius: '8px', marginBottom: '10px',
          background: 'rgba(239,68,68,0.08)', border: '1px solid rgba(239,68,68,0.3)', color: '#f87171',
        }}>
          ⚠ {typeof error === 'string' ? error : JSON.stringify(error)}
        </div>
      )}

      {/* ── Telemetry view ── */}
      {view === 'telemetry' && (
        <div>
          {/* Day & Sortie Navigation Deck */}
          {!loadingData && telemetry.length > 0 && (
            <DaySortieDeck
              days={days}
              allSorties={allSorties}
              selectedDayFilter={selectedDayFilter}
              onSelectDay={handleSelectDay}
              selectedSortieFilter={selectedSortieFilter}
              onSelectSortie={(s) => {
                if (s) handleTrackSortie(s);
                else handleClearSortieFilter();
              }}
              onTrackSortie={handleTrackSortie}
              onClearFilters={() => {
                setSelectedDayFilter(null);
                setSelectedSortieFilter(null);
                if (setSelectedPath && processedRows.length > 0) setSelectedPath(processedRows);
              }}
              isDark={isDark}
            />
          )}

          {/* Column headers */}
          {!loadingData && telemetry.length > 0 && (
            <>
              <EventSummary rows={filteredRows} isDark={isDark} />
              <div style={{
                display: 'grid',
                gridTemplateColumns: '22px 1fr 68px 52px 56px 70px',
                gap: '0', padding: '4px 8px',
                fontSize: '8px', fontWeight: 800, letterSpacing: '0.1em', textTransform: 'uppercase',
                color: textMuted, borderBottom: `1px solid ${border}`, marginBottom: '4px',
              }}>
                <div />
                <div>TIME &amp; DATE</div>
                <div>LAT / LON</div>
                <div style={{ textAlign: 'right', paddingRight: '6px' }}>ALT</div>
                <div style={{ textAlign: 'right', paddingRight: '6px' }}>SPD</div>
                <div>EVENT</div>
              </div>
            </>
          )}

          {loadingData ? (
            <Skeleton isDark={isDark} />
          ) : telemetry.length === 0 ? (
            <div style={{ textAlign: 'center', padding: '24px 12px', display: 'flex', flexDirection: 'column', alignItems: 'center', gap: '10px' }}>
              <div style={{ fontSize: '10px', fontWeight: 700, color: textMuted, letterSpacing: '0.15em', textTransform: 'uppercase' }}>
                {selDate ? `No telemetry found for ${formatDate(selDate)}` : 'No telemetry data found for this flight'}
              </div>
              {selDate && (
                <button
                  onClick={() => { setSelDate(null); setIsCustom(false); }}
                  style={{
                    padding: '6px 14px', borderRadius: '8px', fontSize: '10px', fontWeight: 800,
                    background: ACCENT, color: '#fff', border: 'none', cursor: 'pointer',
                    boxShadow: '0 2px 8px rgba(59,130,246,0.3)'
                  }}
                >
                  🌐 View All Flight Telemetry Tracks
                </button>
              )}
            </div>
          ) : (
            <div
              onScroll={(e) => {
                const { scrollTop, scrollHeight, clientHeight } = e.currentTarget;
                if (scrollHeight - scrollTop - clientHeight < 40) {
                  setDisplayLimit(prev => Math.min(prev + 20, filteredRows.length));
                }
              }}
              style={{
                borderRadius: '8px',
                overflowY: 'auto',
                maxHeight: '52vh',
                border: `1px solid ${border}`,
              }}
              className="custom-scrollbar"
            >
              {visibleTelemetry.map((row, i) => {
                const isSelected = !!(historyOverridePoint &&
                  historyOverridePoint.lat === row.lat &&
                  historyOverridePoint.lon === row.lon &&
                  (historyOverridePoint.time === row.time || historyOverridePoint.timestamp === row.timestamp));

                const prevRow = i > 0 ? visibleTelemetry[i - 1] : null;
                const showDayHeader = !selectedSortieFilter && (!prevRow || prevRow.day_key !== row.day_key);
                const showSortieHeader = !selectedSortieFilter && (!prevRow || prevRow.sortie_id !== row.sortie_id);

                const dayInfo = showDayHeader ? days.find(d => d.dayKey === row.day_key) : null;
                const sortieInfo = showSortieHeader ? allSorties.find(s => s.id === row.sortie_id) : null;

                return (
                  <div key={row.timestamp || i}>
                    {/* Day Separator Banner */}
                    {showDayHeader && days.length > 1 && (
                      <div style={{
                        display: 'flex', alignItems: 'center', justifyContent: 'space-between',
                        padding: '6px 10px', margin: i === 0 ? '0 0 4px' : '10px 0 4px',
                        borderRadius: '6px',
                        background: isDark ? 'rgba(255,255,255,0.05)' : 'rgba(0,0,0,0.04)',
                        borderLeft: `4px solid ${dayInfo?.dayColor || '#3b82f6'}`,
                        fontSize: '9px', fontWeight: 800, color: textPri,
                      }}>
                        <div style={{ display: 'flex', alignItems: 'center', gap: '6px' }}>
                          <span>📅</span>
                          <span>{dayInfo?.dateLabel || row.day_key} (UTC DAY)</span>
                          <span style={{ fontSize: '7.5px', fontWeight: 700, color: textMuted }}>
                            • {dayInfo?.sorties?.length || 1} Sorties • {dayInfo?.totalPoints || ''} Points
                          </span>
                        </div>
                        <span style={{
                          fontSize: '7.5px', fontWeight: 800, padding: '1px 6px', borderRadius: '4px',
                          background: `${dayInfo?.dayColor || '#3b82f6'}20`, color: dayInfo?.dayColor || '#60a5fa',
                        }}>
                          DAY {days.findIndex(d => d.dayKey === row.day_key) + 1}
                        </span>
                      </div>
                    )}

                    {/* Sortie Subheader Banner */}
                    {showSortieHeader && allSorties.length > 1 && (
                      <div style={{
                        display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: '6px',
                        padding: '5px 8px', margin: '4px 0 3px',
                        borderRadius: '6px',
                        background: sortieInfo?.bg || 'rgba(59,130,246,0.08)',
                        borderLeft: `3.5px solid ${row.sortie_color || '#3b82f6'}`,
                        fontSize: '8.5px', color: textPri,
                      }}>
                        <div style={{ display: 'flex', alignItems: 'center', gap: '6px', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                          <span style={{ fontWeight: 900, color: row.sortie_color || '#3b82f6' }}>
                            {sortieInfo?.icon || '🛫'} SORTIE {row.sortie_number || 1}: {sortieInfo?.badgeLabel || 'SORTIE'}
                          </span>
                          {sortieInfo && (
                            <span style={{ fontSize: '7.5px', fontWeight: 800, color: textPri, background: isDark ? 'rgba(0,0,0,0.35)' : 'rgba(255,255,255,0.7)', padding: '1px 5px', borderRadius: '3px', border: `1px solid ${isDark ? 'rgba(255,255,255,0.1)' : 'rgba(0,0,0,0.1)'}` }}>
                              ⏱ {formatTime(asUtc(sortieInfo.startTime))} – {formatTime(asUtc(sortieInfo.endTime))} UTC ({sortieInfo.durationMinutes}m)
                            </span>
                          )}
                          <span style={{ fontSize: '7.5px', color: textMuted, overflow: 'hidden', textOverflow: 'ellipsis' }}>
                            ({formatAirportLabel(row.dep_airport, sortieInfo?.startPoint?.lat, sortieInfo?.startPoint?.lon)} ➔ {formatAirportLabel(row.arr_airport, sortieInfo?.endPoint?.lat, sortieInfo?.endPoint?.lon)})
                          </span>
                        </div>
                        {sortieInfo && (
                          <button
                            type="button"
                            onClick={(e) => { e.stopPropagation(); handleTrackSortie(sortieInfo); }}
                            style={{
                              background: 'transparent', border: `1px solid ${row.sortie_color || '#3b82f6'}60`,
                              borderRadius: '4px', color: row.sortie_color || '#60a5fa', fontSize: '7.5px', fontWeight: 800,
                              padding: '1px 6px', cursor: 'pointer', whiteSpace: 'nowrap',
                            }}
                          >
                            🗺️ Track Leg
                          </button>
                        )}
                      </div>
                    )}

                    <TelemetryRow
                      row={row}
                      isDark={isDark}
                      isEven={i % 2 === 0}
                      isSelected={isSelected}
                      rowRef={pickedRowRef}
                      onClick={() => handleSelectRow(row)}
                    />
                  </div>
                );
              })}
            </div>
          )}

          {!loadingData && filteredRows.length > displayLimit && (
            <div style={{ display: 'flex', gap: '8px', marginTop: '10px', justifyContent: 'center' }}>
              <button
                onClick={() => setDisplayLimit(prev => Math.min(prev + 20, filteredRows.length))}
                style={{
                  padding: '6px 12px', borderRadius: '8px', fontSize: '10px', fontWeight: 800,
                  background: isDark ? '#1e1e2d' : '#f1f5f9', border: '1px solid #3b82f6',
                  color: '#60a5fa', cursor: 'pointer'
                }}
              >
                ⚡ Scroll or Click to Load More (+20) — {displayLimit} of {filteredRows.length}
              </button>
              <button
                onClick={() => setDisplayLimit(filteredRows.length)}
                style={{
                  padding: '6px 12px', borderRadius: '8px', fontSize: '10px', fontWeight: 800,
                  background: isDark ? 'rgba(59,130,246,0.2)' : '#e0e7ff', border: '1px solid #3b82f6',
                  color: '#93c5fd', cursor: 'pointer'
                }}
              >
                Show All ({filteredRows.length})
              </button>
            </div>
          )}

          {!loadingData && filteredRows.length > 0 && (
            <div style={{ marginTop: '8px', fontSize: '8px', fontWeight: 700, color: textMuted, textAlign: 'right', letterSpacing: '0.1em' }}>
              SHOWING {Math.min(displayLimit, filteredRows.length)} OF {filteredRows.length} ROWS · {selectedSortieFilter ? `SORTIE ${selectedSortieFilter.sortieNumber} (${selectedSortieFilter.badgeLabel})` : selectedDayFilter ? `${formatDate(selectedDayFilter)} (UTC DAY)` : isCustom ? `${formatDate(startDate)} TO ${formatDate(endDate)} (UTC DAYS)` : selDate === 'ALL' ? 'ALL AVAILABLE DATES' : `${formatDate(selDate)} (UTC DAY)`}
            </div>
          )}
        </div>
      )}

      {/* ── Event log view ── */}
      {view === 'events' && (
        <div>
          {loadingData ? (
            <Skeleton isDark={isDark} />
          ) : events.length === 0 ? (
            <div style={{ textAlign: 'center', padding: '32px 0', fontSize: '10px', fontWeight: 700, color: textMuted, letterSpacing: '0.15em', textTransform: 'uppercase' }}>
              {selDate ? `No activity found for ${formatDate(selDate)}` : 'No history found for this aircraft'}
            </div>
          ) : (
            <div style={{ position: 'relative' }}>
              {/* Timeline line */}
              <div style={{
                position: 'absolute', left: '11px', top: '8px', bottom: '8px',
                width: '1px', background: border,
              }} />
              {events.map((item, i) => {
                const e = (item.event || '').toLowerCase();
                const isAnomaly = e.includes('rapid') || e.includes('emergency');
                const isMinor = e.includes('altitude') || e.includes('gap');
                const dotColor = isAnomaly ? '#f97316' : isMinor ? '#fbbf24' : '#34d399';
                const evLat = item.lat ?? item.latitude;
                const evLon = item.lon ?? item.longitude;
                const hasPos = evLat != null && evLon != null;
                const evSelected = !!(hasPos && historyOverridePoint &&
                  historyOverridePoint.lat === Number(evLat) && historyOverridePoint.lon === Number(evLon) &&
                  (historyOverridePoint.time === item.time || historyOverridePoint.timestamp === (item.detected_at || item.timestamp)));
                return (
                  <div
                    key={i}
                    onClick={hasPos ? () => handleSelectEvent(item) : undefined}
                    title={hasPos ? 'Show on map' : undefined}
                    style={{
                      display: 'flex', gap: '12px', marginBottom: '14px', position: 'relative',
                      cursor: hasPos ? 'pointer' : 'default',
                      borderRadius: '6px',
                      background: evSelected ? (isDark ? 'rgba(59,130,246,0.12)' : 'rgba(59,130,246,0.08)') : 'transparent',
                    }}
                  >
                    <div style={{
                      width: '22px', height: '22px', borderRadius: '50%', flexShrink: 0, zIndex: 1,
                      display: 'flex', alignItems: 'center', justifyContent: 'center',
                      fontSize: '9px', fontWeight: 800,
                      background: isDark ? '#1a1a1a' : '#fff',
                      border: `1.5px solid ${dotColor}`,
                      color: dotColor,
                    }}>
                      {isAnomaly ? '↕' : isMinor ? '~' : '·'}
                    </div>
                    <div style={{ flex: 1, paddingTop: '2px', minWidth: 0 }}>
                      <div style={{ display: 'flex', alignItems: 'center', gap: '6px', flexWrap: 'wrap' }}>
                        <span style={{ fontSize: '11px', fontWeight: 600, color: isDark ? '#e2e8f0' : '#1e293b' }}>
                          {item.event || 'Unknown Event'}
                        </span>
                        {item.severity && (
                          <span style={{
                            fontSize: '7px', fontWeight: 800, padding: '1px 5px', borderRadius: '4px',
                            textTransform: 'uppercase', letterSpacing: '0.08em',
                            background: isAnomaly ? 'rgba(249,115,22,0.12)' : 'rgba(245,158,11,0.12)',
                            color: isAnomaly ? '#f97316' : '#fbbf24',
                          }}>{item.severity}</span>
                        )}
                      </div>
                      {item.location && (
                        <div style={{ fontSize: '10px', marginTop: '2px', color: textSec }}>{item.location}</div>
                      )}
                      {item.time && (
                        <div style={{ fontSize: '9px', marginTop: '2px', fontWeight: 700, color: textMuted, letterSpacing: '0.05em' }}>{formatDateTime(item.detected_at || asUtc(item.time))}</div>
                      )}
                    </div>
                  </div>
                );
              })}
            </div>
          )}
        </div>
      )}
    </div>
  );
}
