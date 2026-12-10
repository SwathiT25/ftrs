/**
 * FlightContext.jsx — Fixed version
 *
 * Changes vs original:
 * - getLive() now returns full column set; mapRowToFlight receives all needed fields
 * - getHistoryRange() returns { min, max } (was { minDate, maxDate }) — adjusted here
 * - getHistorical() uses window_start/window_end query params
 * - getPath() returns newest-first rows; reversed in context before use
 * - Removed dedup on historical (backend already does DISTINCT ON hex)
 * - Predictions fetch filters horizon_minutes ≤ 60 (not ≤ 5 which was too tight)
 */

import {
  createContext, useContext, useState, useEffect,
  useRef, useMemo, useCallback,
} from 'react';
import { api } from '../lib/api';
import { borderDistanceKm } from '../lib/displayFormat';
import { serverNow, serverNowMs, startServerClock } from '../lib/serverClock';
import { mapRowToFlight, computeBounds, DEFAULT_BOUNDS, getTodayUtcDateStr, clampUtcDateAndMinutes, getPlaybackRollover, getHistoricalQueryWindow, isCurrentRequest } from '../lib/flightUtils';
import { ADSB_API_BASE, adsbAuthHeaders } from '../apiBase';
import { startVisiblePolling } from '../../../../lib/visiblePollingLoop';
import { useAuth } from '../../../../auth/AuthContext';
import { setAlertPinOwner, getPin } from '../lib/alertPins';

const FlightContext = createContext(null);

const POLL_INTERVAL_MS     = 5_000;
const HISTORY_WINDOW_MINS  = 15;

function dedupeByHex(rows) {
  const map = new Map();
  for (const row of rows) {
    if (!map.has(row.hex)) map.set(row.hex, row);
  }
  return [...map.values()];
}

function todayMidnight() {
  const d = serverNow();
  d.setUTCHours(0, 0, 0, 0);
  return d;
}

function nowMinutes() {
  const n = serverNow();
  return n.getUTCHours() * 60 + n.getUTCMinutes() + n.getUTCSeconds() / 60;
}

export function FlightProvider({ children }) {
  // The server's clock is the reference for every "now" below; idempotent.
  useEffect(() => { startServerClock(); }, []);
  const [flights,              setFlights]              = useState([]);
  const flightsRef = useRef(flights);
  flightsRef.current = flights;
  const [selectedId,           setSelectedId]           = useState(null);
  const [loading,              setLoading]              = useState(true);
  const [error,                setError]                = useState(null);
  const [predictions,          setPredictions]          = useState(null);
  const [loadingPredictions,   setLoadingPredictions]   = useState(false);
  const [selectedPath,         setSelectedPath]         = useState([]);
  const [loadingPath,          setLoadingPath]          = useState(false);
  const [polCorridor,          setPolCorridor]          = useState(null);
  const [polCorridorVisible,   setPolCorridorVisible]   = useState(true);
  const [polCorridorFocusToken, setPolCorridorFocusToken] = useState(0);
  const focusPolCorridor = useCallback(() => setPolCorridorFocusToken(t => t + 1), []);
  const [classificationFilter, setClassificationFilter] = useState('all');
  
  // Border warning toast notifications state (NEW)
  const [toasts,               setToasts]               = useState([]);
  const lastZonesRef = useRef(new Map());
  const removeToast = useCallback((id) => {
    setToasts(prev => prev.filter(t => t.id !== id));
  }, []);

  // Expire queued alerts independently of polling or subsequent notifications.
  useEffect(() => {
    const timer = setInterval(() => {
      setToasts(prev => {
        const active = prev.filter(toast => toast.expiresAt > Date.now());
        return active.length === prev.length ? prev : active;
      });
    }, 1000);
    return () => clearInterval(timer);
  }, []);

  // ── Time travel ───────────────────────────────────────────────────────────
  const [isLive,            setIsLive]            = useState(true);
  const [viewDate,          setViewDate]          = useState(todayMidnight);
  const [viewMinutes,       setViewMinutes]       = useState(nowMinutes);
  const [isRangeMode,       setIsRangeMode]       = useState(false);
  const [rangeStartDateStr, setRangeStartDateStr] = useState(() => getTodayUtcDateStr());
  const [rangeEndDateStr,   setRangeEndDateStr]   = useState(() => getTodayUtcDateStr());

  const [sidebarModeRaw, setSidebarModeRaw] = useState('live'); // 'live' | 'history' | 'incidents'
  const setSidebarMode = useCallback((mode) => {
    setSidebarModeRaw(mode);
    if (mode === 'history') {
      setIsLive(false);
    } else if (mode === 'live') {
      setIsLive(true);
    }
  }, []);
  const sidebarMode = sidebarModeRaw;

  useEffect(() => {
    if (!isLive) return;
    const updateLiveClock = () => {
      const now = serverNow();
      setViewDate(prev => prev.toISOString().slice(0, 10) === now.toISOString().slice(0, 10) ? prev : todayMidnight());
      setViewMinutes(nowMinutes());
    };
    updateLiveClock();
    const timer = setInterval(updateLiveClock, 1000);
    return () => clearInterval(timer);
  }, [isLive]);

  // ── History data range ────────────────────────────────────────────────────
  // Backend returns { min: ISO|null, max: ISO|null }
  // We convert to { minDate, maxDate } Dates for TimeBar
  const [historyRange, setHistoryRange] = useState(null);

  useEffect(() => {
    api.flights.getHistoryRange()
      .then(({ min, max }) => {
        if (!min || !max) return;
        setHistoryRange({
          minDate: new Date(min),
          maxDate: new Date(max),
        });
      })
      .catch(() => {});
  }, []);

  // ── Bounds ────────────────────────────────────────────────────────────────
  const boundsRef = useRef(DEFAULT_BOUNDS);
  const selectedIdRef = useRef(selectedId);
  const isLiveRef = useRef(isLive);
  const liveRequestRef = useRef(0);
  const historicalRequestRef = useRef(0);
  const historicalBusyRef = useRef(null);
  const selectedPositionGenerationRef = useRef(0);
  const selectedPositionRequestRef = useRef(0);
  selectedIdRef.current = selectedId;
  isLiveRef.current = isLive;
  const [bounds, setBoundsState] = useState(DEFAULT_BOUNDS);
  const setBounds = useCallback((b) => {
    boundsRef.current = b;
    setBoundsState(b);
  }, []);

  // ── Live path history ─────────────────────────────────────────────────────
  const pathHistoryRef = useRef(new Map());
  const pushPath = useCallback((hex, lat, lon) => {
    if (!pathHistoryRef.current.has(hex)) pathHistoryRef.current.set(hex, []);
    const path = pathHistoryRef.current.get(hex);
    const last = path[path.length - 1];
    if (!last || Math.abs(last[0] - lat) > 0.005 || Math.abs(last[1] - lon) > 0.005) {
      path.push([lat, lon]);
      if (path.length > 40) path.shift();
    }
  }, []);

  // ── Live fetch ────────────────────────────────────────────────────────────
  const fetchLive = useCallback(async () => {
    const requestId = ++liveRequestRef.current;
    const requestIsCurrent = () => requestId === liveRequestRef.current && isLiveRef.current;
    try {
      const data = await api.flights.getLive();
      if (!requestIsCurrent()) return;
      if (!data?.length) {
        if (!requestIsCurrent()) return;
        setFlights([]);
        if (!requestIsCurrent()) return;
        setBounds(DEFAULT_BOUNDS);
        if (!requestIsCurrent()) return;
        setError(null);
        if (!requestIsCurrent()) return;
        setLoading(false);
        return;
      }

      for (const row of data) {
        if (row.lat != null && row.lon != null) {
          pushPath(row.hex, row.lat, row.lon);
        }
      }

      const valid = dedupeByHex(data).filter(r => r.lat != null && r.lon != null);
      if (!valid.length) {
        if (!requestIsCurrent()) return;
        setFlights([]);
        if (!requestIsCurrent()) return;
        setBounds(DEFAULT_BOUNDS);
        if (!requestIsCurrent()) return;
        setError(null);
        if (!requestIsCurrent()) return;
        setLoading(false);
        return;
      }
      const zoneWeight = { BREACH: 3, INNER: 2, MIDDLE: 1, OUTER: 0, NONE: 0 };
      const newToasts = [];
      for (const row of valid) {
        const curZone = String(row.border_zone || 'NONE').toUpperCase();
        const prevZone = lastZonesRef.current.get(row.hex) || 'NONE';
        if ((zoneWeight[curZone] || 0) > (zoneWeight[prevZone] || 0) && (zoneWeight[curZone] || 0) >= 2) {
          newToasts.push({
            id: `${row.hex}_${curZone}_${Date.now()}`,
            hex: row.hex,
            callsign: String(row.callsign || row.hex || 'UNKNOWN').trim(),
            zone: curZone,
            dist: borderDistanceKm(row.border_proximity_km),
            isMil: row.is_foreign_military === true,
            timestamp: new Date(),
            expiresAt: Date.now() + 6000,
          });
        }
        lastZonesRef.current.set(row.hex, curZone);
      }
      if (lastZonesRef.current.size > 500) {
        lastZonesRef.current = new Map([...lastZonesRef.current.entries()].slice(-500));
      }
      if (newToasts.length) {
        setToasts(prev => {
          const combined = [...prev, ...newToasts];
          const unique = combined.filter((toast, index, all) => all.findIndex(item => item.hex === toast.hex && item.zone === toast.zone) === index);
          return unique.slice(-5);
        });
      }
      const newBounds = computeBounds(valid);
      if (!requestIsCurrent()) return;
      setBounds(newBounds);

      setFlights(prevFlights => {
        if (requestId !== liveRequestRef.current || !isLiveRef.current) return prevFlights;
        // Map previous zones for transition check & map existing valid callsigns (NEW)
        const prevCallsigns = new Map();

        prevFlights.forEach(f => {
          if (f.hex) {
            if (f.callsign && f.callsign.toUpperCase() !== f.hex.toUpperCase() && f.callsign !== 'N/A') {
              prevCallsigns.set(f.hex.toUpperCase(), f.callsign);
            }
          }
        });

        const selected = selectedIdRef.current;
        if (selected && isLiveRef.current) {
          // selectedId is usually a row id ("<hex>_<timestamp>"), so match the poll's rows by hex;
          // comparing r.hex to the id never matched and appended the selected aircraft twice.
          const prevSelected = prevFlights.find(f => f.id === selected);
          const selHex = String(prevSelected?.hex || selected).toLowerCase();
          const hasSelected = valid.some(r => String(r.hex || '').toLowerCase() === selHex || r.id === selected);
          if (!hasSelected) {
            if (prevSelected) {
              valid.push(prevSelected.raw || {
                hex: prevSelected.hex || prevSelected.id,
                lat: prevSelected.latLon?.[0],
                lon: prevSelected.latLon?.[1],
                heading: prevSelected.heading,
                ground_speed: prevSelected.speed,
                alt_baro: prevSelected.altitude,
                callsign: prevSelected.callsign,
                status: prevSelected.status,
                type: prevSelected.type,
              });
            }
          }
        }

        return valid.map(row => {
          const existingCall = prevCallsigns.get((row.hex || '').toUpperCase());
          const rowWithCall = existingCall ? { ...row, _existing_callsign: existingCall } : row;
          return mapRowToFlight(
            rowWithCall,
            newBounds,
            pathHistoryRef.current.get(row.hex) || [[row.lat, row.lon]],
          );
        });
      });
      if (requestIsCurrent()) setError(null);
    } catch (err) {
      if (!requestIsCurrent()) return;
      console.error('[FlightContext] live fetch error:', err);
      if (err.message && err.message.includes('Not Found')) {
        setFlights([]);
        setError(null);
      } else {
        setError(err.message);
      }
    } finally {
      if (requestIsCurrent()) setLoading(false);
    }
  }, [pushPath, setBounds]);

  // ── Historical fetch ──────────────────────────────────────────────────────
  const fetchHistorical = useCallback(async (date, minutes) => {
    const requestId = ++historicalRequestRef.current;
    const requestMode = 'history';
    const requestIsCurrent = () => isCurrentRequest(requestId, historicalRequestRef.current, requestMode, isLiveRef.current ? 'live' : 'history');
    if (!requestIsCurrent()) return;
    historicalBusyRef.current = requestId;
    setLoading(true);
    try {
      const { windowStart, windowEnd } = getHistoricalQueryWindow(date, minutes, HISTORY_WINDOW_MINS);

      const data = await api.flights.getHistorical(windowStart, windowEnd);
      if (!requestIsCurrent()) return;
      if (!data?.length) {
        if (requestIsCurrent()) setFlights(prev => requestIsCurrent() ? [] : prev);
        setError(null);
        return;
      }

      const valid = data.filter(r => r.lat != null && r.lon != null);
      const newBounds = computeBounds(valid);
      if (!requestIsCurrent()) return;
      setBounds(newBounds);

      setFlights(prev => {
        if (!isCurrentRequest(requestId, historicalRequestRef.current, requestMode, isLiveRef.current ? 'live' : 'history')) return prev;
        return valid.map(row =>
        mapRowToFlight(row, newBounds, [[row.lat, row.lon]])
        );
      });
      if (requestIsCurrent()) setError(null);
    } catch (err) {
      if (!requestIsCurrent()) return;
      console.error('[FlightContext] historical fetch error:', err);
      if (err.message && err.message.includes('Not Found')) {
        setFlights([]);
        setError(null);
      } else {
        setError(err.message);
      }
    } finally {
      if (historicalBusyRef.current === requestId) historicalBusyRef.current = null;
      if (isCurrentRequest(requestId, historicalRequestRef.current, requestMode, isLiveRef.current ? 'live' : 'history')) setLoading(false);
    }
  }, [setBounds]);

  // ── Live polling ──────────────────────────────────────────────────────────
  useEffect(() => {
    liveRequestRef.current += 1;
    historicalRequestRef.current += 1;
    historicalBusyRef.current = null;
    selectedPositionGenerationRef.current += 1;
  }, [isLive]);

  useEffect(() => () => {
    liveRequestRef.current += 1;
    historicalRequestRef.current += 1;
    selectedPositionGenerationRef.current += 1;
    selectedPositionRequestRef.current += 1;
  }, []);

  useEffect(() => {
    if (!isLive) return;
    const stopPolling = startVisiblePolling(fetchLive, { intervalMs: POLL_INTERVAL_MS });
    return () => {
      stopPolling();
      liveRequestRef.current += 1;
    };
  }, [isLive, fetchLive]);

  // ── Selected flight high-frequency polling ───────────────────────────────
  useEffect(() => {
    if (!isLive || !selectedId) return;
    const generation = ++selectedPositionGenerationRef.current;
    let inFlight = false;

    const fetchSelectedPosition = async () => {
      if (inFlight || generation !== selectedPositionGenerationRef.current) return;
      inFlight = true;
      const requestId = ++selectedPositionRequestRef.current;
      try {
        const row = await api.flights.getPosition(selectedId);
        const current = generation === selectedPositionGenerationRef.current &&
          requestId === selectedPositionRequestRef.current && isLiveRef.current && selectedIdRef.current === selectedId;
        if (current && row && row.lat != null && row.lon != null) {
          pushPath(row.hex, row.lat, row.lon);
          const currentPath = pathHistoryRef.current.get(row.hex) || [[row.lat, row.lon]];

          setFlights(prevFlights => {
            if (generation !== selectedPositionGenerationRef.current || requestId !== selectedPositionRequestRef.current || !isLiveRef.current || selectedIdRef.current !== selectedId) return prevFlights;
            return prevFlights.map(f => {
              if (f.id === selectedId) {
                const existingCall = (f.callsign && f.callsign.toUpperCase() !== f.hex.toUpperCase() && f.callsign !== 'N/A') ? f.callsign : null;
                const rowWithCall = existingCall ? { ...row, _existing_callsign: existingCall } : row;
                const updatedFlight = mapRowToFlight(rowWithCall, boundsRef.current, currentPath);
                const preservedCall = existingCall || updatedFlight.callsign;
                return {
                  ...f,
                  ...updatedFlight,
                  callsign: preservedCall,
                  registration: f.registration || updatedFlight.registration,
                  aircraft: f.aircraft || updatedFlight.aircraft,
                  raw: { ...f.raw, ...row, callsign: preservedCall },
                };
              }
              return f;
            });
          });
        }
      } catch (err) {
        if (generation === selectedPositionGenerationRef.current) console.error('[FlightContext] Single flight position poll error:', err);
      } finally {
        if (generation === selectedPositionGenerationRef.current) inFlight = false;
      }
    };

    const stopPolling = startVisiblePolling(fetchSelectedPosition, { intervalMs: 2500 });
    return () => {
      stopPolling();
      if (generation === selectedPositionGenerationRef.current) selectedPositionGenerationRef.current += 1;
      selectedPositionRequestRef.current += 1;
    };
  }, [isLive, selectedId, pushPath]);


  // ── Historical mode: fetch on time change ─────────────────────────────────
  useEffect(() => {
    if (isLive) return;
    fetchHistorical(viewDate, viewMinutes);
  }, [isLive, viewDate, viewMinutes, fetchHistorical]);

  // ── Time travel & Playback controls ───────────────────────────────────────
  const [isPlaying,     setIsPlaying]     = useState(false);
  const [playbackSpeed, setPlaybackSpeed] = useState(1); // 1, 5, 15, 60, 300
  const [timelineZoom,  setTimelineZoom]  = useState(1); // 1 to 8

  const togglePlay = useCallback(() => {
    setIsPlaying(prev => {
      const next = !prev;
      if (next) {
        const clamped = clampUtcDateAndMinutes(viewDate, viewMinutes, serverNow());
        const currentMs = Date.UTC(viewDate.getUTCFullYear(), viewDate.getUTCMonth(), viewDate.getUTCDate()) + viewMinutes * 60_000;
        if (currentMs >= serverNowMs()) return false;
        setViewDate(clamped.date);
        setViewMinutes(clamped.minutes);
      }
      if (next && isLive) {
        setIsLive(false);
      }
      if (next && viewMinutes >= 1439) {
        const rollover = getPlaybackRollover(viewDate, { isRangeMode, rangeStartDateStr, rangeEndDateStr });
        if (rollover) {
          setViewDate(rollover.date);
          setViewMinutes(rollover.minutes);
        }
      }
      return next;
    });
  }, [isLive, viewMinutes, isRangeMode, rangeEndDateStr, rangeStartDateStr, viewDate]);

  const stepTime = useCallback((deltaMins) => {
    setIsLive(false);
    const shifted = new Date(Date.UTC(viewDate.getUTCFullYear(), viewDate.getUTCMonth(), viewDate.getUTCDate()) + (viewMinutes + deltaMins) * 60_000);
    const clamped = clampUtcDateAndMinutes(shifted, shifted.getUTCHours() * 60 + shifted.getUTCMinutes() + shifted.getUTCSeconds() / 60, serverNow());
    setViewDate(clamped.date);
    setViewMinutes(clamped.minutes);
  }, [viewDate, viewMinutes]);

  // Playback Loop Timer
  useEffect(() => {
    if (!isPlaying || isLive) return;
    const intervalMs = playbackSpeed >= 60 ? 300 : 600;
    const step = Math.max(1, Math.round(playbackSpeed / 4));
    const timer = setInterval(() => {
      if (document.visibilityState !== 'visible' || historicalBusyRef.current !== null) return;
      setViewMinutes(prev => {
        const currentDayMs = Date.UTC(viewDate.getUTCFullYear(), viewDate.getUTCMonth(), viewDate.getUTCDate());
        const targetMs = currentDayMs + (prev + step) * 60_000;
        const now = serverNow();
        const nowMs = now.getTime();
        if (targetMs >= nowMs) {
          const clamped = clampUtcDateAndMinutes(now, now.getUTCHours() * 60 + now.getUTCMinutes() + now.getUTCSeconds() / 60, now);
          setViewDate(clamped.date);
          setIsPlaying(false);
          return clamped.minutes;
        }

        const targetDate = new Date(targetMs);
        const targetDateStr = targetDate.toISOString().slice(0, 10);
        const maxDateStr = isRangeMode && rangeEndDateStr ? rangeEndDateStr : getTodayUtcDateStr(now);
        const startDateStr = isRangeMode && rangeStartDateStr ? rangeStartDateStr : viewDate.toISOString().slice(0, 10);
        const currentDateStr = viewDate.toISOString().slice(0, 10);

        if (targetDateStr > currentDateStr) {
          if (targetDateStr <= maxDateStr && targetMs < nowMs) {
            setViewDate(new Date(`${targetDateStr}T00:00:00.000Z`));
            return 0;
          }
          if (currentDateStr === getTodayUtcDateStr(now)) {
            const clamped = clampUtcDateAndMinutes(now, now.getUTCHours() * 60 + now.getUTCMinutes() + now.getUTCSeconds() / 60, now);
            setViewDate(clamped.date);
            setIsPlaying(false);
            return clamped.minutes;
          }
          const [y, m, d] = startDateStr.split('-').map(Number);
          setViewDate(new Date(Date.UTC(y, m - 1, d, 0, 0, 0, 0)));
          return 0;
        }
        return targetDate.getUTCHours() * 60 + targetDate.getUTCMinutes() + targetDate.getUTCSeconds() / 60;
      });
    }, intervalMs);
    return () => clearInterval(timer);
  }, [isPlaying, isLive, playbackSpeed, isRangeMode, viewDate, rangeStartDateStr, rangeEndDateStr]);

  const setViewTime = useCallback((date, minutes) => {
    const clamped = clampUtcDateAndMinutes(date, minutes, serverNow());
    setIsLive(false);
    setSidebarModeRaw('history');
    setViewDate(clamped.date);
    setViewMinutes(clamped.minutes);
    setSelectedId(null);
  }, []);

  const goLive = useCallback(() => {
    setIsLive(true);
    setSidebarModeRaw('live');
    setIsPlaying(false);
    setIsRangeMode(false);
    const todayStr = getTodayUtcDateStr();
    setRangeStartDateStr(todayStr);
    setRangeEndDateStr(todayStr);
    setViewDate(todayMidnight());
    setViewMinutes(nowMinutes());
    setSelectedId(null);
    pathHistoryRef.current.clear();
  }, []);

  // ── History position override state ──────────────────────────────────────
  const [historyOverridePoint, setHistoryOverridePoint] = useState(null);
  // A click on the selected aircraft's drawn path: { lat, lon, token }. The detail panel opens History and
  // HistoryTab selects the telemetry row closest to it (the reverse of a History row click zooming the map).
  const [pathPick, setPathPick] = useState(null);

  // ── Category Checkbox Selection (Military, UAV, Other, Unknown) ───────────────
  // Default view: Military and UAV only (Keshav, 10/10/2026). The map chip offers "Show all".
  const [selectedCategories, setSelectedCategories] = useState({
    military: true,
    uav: true,
    other: false,
    unknown: false,
  });

  const toggleCategory = useCallback((key) => {
    setSelectedCategories(prev => ({ ...prev, [key]: !prev[key] }));
  }, []);

  const selectAllCategories = useCallback(() => {
    setSelectedCategories({ military: true, uav: true, other: true, unknown: true });
  }, []);

  const categoryCounts = useMemo(() => {
    const counts = { military: 0, uav: 0, other: 0, unknown: 0 };
    for (const f of flights) {
      const type = (f.type || '').toLowerCase();
      const acCat = (f.raw?.aircraft_category || '').toLowerCase();

      let key = 'unknown';
      if (type === 'military' || acCat === 'military' || f.raw?.is_foreign_military) key = 'military';
      else if (type === 'uav' || acCat === 'uav') key = 'uav';
      else if (type === 'other' || acCat === 'other' || type === 'private' || acCat === 'private') key = 'other';
      else key = 'unknown';

      counts[key] = (counts[key] || 0) + 1;
    }
    return counts;
  }, [flights]);

  // ── Selection with persistent caching ────────────────────────────────────
  const [selectedHistoricalFlight, setSelectedHistoricalFlight] = useState(null);
  const [cachedSelectedFlight, setCachedSelectedFlight] = useState(null);

  // ── Sidebar search filtering on map ─────────────────────────────────────
  const [searchQuery, setSearchQuery] = useState('');
  const [historySearchResults, setHistorySearchResults] = useState([]);

  // ── Area search (country / region) filtering on map ──────────────────────
  const [areaSearchResults, setAreaSearchResults] = useState(null);

  // ── Classification-filtered flights for the map ──────────────────────────
  const visibleFlights = useMemo(() => {
    // ── 1. If an Area Search (country / region) is active, show ONLY aircraft pertaining to the searched country/region
    if (areaSearchResults && Array.isArray(areaSearchResults)) {
      const areaHexMap = new Map();
      for (const a of areaSearchResults) {
        if (!a) continue;
        const hx = String(a.hex || a.id || '').toLowerCase();
        if (hx) areaHexMap.set(hx, a);
      }

      let base = [];
      const matchedHexes = new Set();

      // Check current live/historical buffer for matching aircraft (preserves real-time telemetry)
      for (const f of flights) {
        if (!f) continue;
        const hx = String(f.hex || f.id || '').toLowerCase();
        if (areaHexMap.has(hx)) {
          base.push(f);
          matchedHexes.add(hx);
        }
      }

      // Add remaining aircraft from the area search results that aren't in `flights`
      for (const a of areaSearchResults) {
        if (!a) continue;
        const hx = String(a.hex || a.id || '').toLowerCase();
        if (hx && !matchedHexes.has(hx)) {
          const hasPos = Number.isFinite(a.lat) && Number.isFinite(a.lon);
          const isMil = (a.category || '').toLowerCase().includes('military') || (a.aircraft_type || '').toLowerCase().includes('fighter');
          base.push({
            id: a.hex,
            hex: a.hex,
            callsign: a.callsign || a.hex.toUpperCase(),
            registration: a.registration,
            reg_country: a.reg_country,
            aircraft: a.aircraft_type || a.category || 'Aircraft',
            aircraft_type: a.aircraft_type,
            aircraft_category: a.category,
            aircraft_subcategory: a.aircraft_subcategory,
            type: isMil ? 'military' : 'other',
            category: a.category,
            lat: hasPos ? a.lat : null,
            lon: hasPos ? a.lon : null,
            latLon: hasPos ? [a.lat, a.lon] : null,
            altitude: a.alt || 0,
            speed: a.speed || 0,
            heading: a.heading || 0,
            last_seen: a.last_seen_in_area,
            raw: {
              hex: a.hex,
              callsign: a.callsign,
              registration: a.registration,
              reg_country: a.reg_country,
              aircraft_category: a.category,
              aircraft_type: a.aircraft_type,
            },
          });
          matchedHexes.add(hx);
        }
      }

      // Filter by selected flight categories (Military, UAV, Other, Unknown)
      if (selectedCategories) {
        base = base.filter(f => {
          if (!f) return false;
          const type = String(f.type || '').toLowerCase();
          const acCat = String(f.raw?.aircraft_category || f.aircraft_category || f.category || '').toLowerCase();
          const isMil = type === 'military' || acCat.includes('military') || f.raw?.is_foreign_military;
          const isUav = type === 'uav' || acCat.includes('uav') || acCat.includes('drone');
          const isOther = type === 'other' || acCat.includes('other') || acCat.includes('utility') || type === 'private' || acCat.includes('private');

          let key = 'unknown';
          if (isMil) key = 'military';
          else if (isUav) key = 'uav';
          else if (isOther) key = 'other';
          else key = 'unknown';

          return !!selectedCategories[key];
        });
      }

      // If a flight is currently selected, make sure it stays in base
      if (selectedHistoricalFlight && !base.some(f => f.id === selectedHistoricalFlight.id || (f.hex && f.hex === selectedHistoricalFlight.hex))) {
        base.unshift(selectedHistoricalFlight);
      }

      if (selectedId && historyOverridePoint) {
        return base.map(f => {
          if (f.id === selectedId || (f.hex && selectedId && String(f.hex).toLowerCase() === String(selectedId).toLowerCase())) {
            const lat = historyOverridePoint.lat != null ? historyOverridePoint.lat : f.lat;
            const lon = historyOverridePoint.lon != null ? historyOverridePoint.lon : f.lon;
            const alt = historyOverridePoint.alt != null ? historyOverridePoint.alt : (historyOverridePoint.altitude != null ? historyOverridePoint.altitude : f.altitude);
            const spd = historyOverridePoint.speed != null ? historyOverridePoint.speed : (historyOverridePoint.ground_speed != null ? historyOverridePoint.ground_speed : f.speed);
            const hdg = historyOverridePoint.heading != null ? historyOverridePoint.heading : f.heading;
            return {
              ...f,
              lat, lon,
              latLon: [lat, lon],
              altitude: alt,
              speed: spd,
              heading: hdg,
              isHistoryOverride: true,
            };
          }
          return f;
        });
      }

      return base;
    }

    const q = (searchQuery || '').trim().toLowerCase();
    let base = [];

    if (q) {
      // Search query active: search ALL flights across all categories
      base = flights.filter(f => {
        if (!f) return false;
        const country  = String(f.reg_country || f.raw?.reg_country || f.raw?.origin_country_code || f.country || '').toLowerCase();
        const reg      = String(f.registration || f.raw?.registration || '').toLowerCase();
        const hex      = String(f.hex || f.id || '').toLowerCase();
        const acType   = String(f.raw?.aircraft_type || f.type || '').toLowerCase();
        const icaoType = String(f.raw?.icao_type_code || '').toLowerCase();
        const call     = String(f.callsign || f.raw?.callsign || '').toLowerCase();
        const ac       = String(f.aircraft || f.raw?.aircraft || '').toLowerCase();
        const model    = String(f.aircraft_model || f.raw?.aircraft_model || '').toLowerCase();
        const mfr      = String(f.manufacturer || f.raw?.manufacturer || '').toLowerCase();
        const squawk   = String(f.squawk || f.raw?.squawk || '').toLowerCase();
        return (
          call.includes(q) ||
          ac.includes(q) ||
          hex.includes(q) ||
          reg.includes(q) ||
          country.includes(q) ||
          acType.includes(q) ||
          icaoType.includes(q) ||
          model.includes(q) ||
          mfr.includes(q) ||
          squawk.includes(q)
        );
      });

      // In History mode, include ALL matching search results so they render on the map
      if ((!isLive || sidebarMode === 'history') && historySearchResults.length > 0) {
        const addedIds = new Set(base.map(b => b.id));
        for (const hf of historySearchResults) {
          if (hf && hf.latLon && hf.latLon[0] != null && !addedIds.has(hf.id)) {
            base.push(hf);
            addedIds.add(hf.id);
          }
        }
      }
    } else {
      // No search query: filter by active category checkboxes
      base = flights.filter(f => {
        if (!f) return false;
        const type = String(f.type || '').toLowerCase();
        const acCat = String(f.raw?.aircraft_category || '').toLowerCase();

        let key = 'unknown';
        if (type === 'military' || acCat === 'military' || f.raw?.is_foreign_military) key = 'military';
        else if (type === 'uav' || acCat === 'uav') key = 'uav';
        else if (type === 'other' || acCat === 'other' || type === 'private' || acCat === 'private') key = 'other';
        else key = 'unknown';

        return !!selectedCategories[key];
      });
    }

    if (classificationFilter && classificationFilter !== 'all') {
      base = base.filter(f => String(f?.type || '').toLowerCase() === classificationFilter);
    }

    // Ensure selected historical flight is included in visibleFlights so map markers render
    if (selectedHistoricalFlight && !base.some(f => f.id === selectedHistoricalFlight.id)) {
      base = [selectedHistoricalFlight, ...base];
    }

    if (selectedId && historyOverridePoint) {
      return base.map(f => {
        if (f.id === selectedId || (f.hex && selectedId && String(f.hex).toLowerCase() === String(selectedId).toLowerCase())) {
          const lat = historyOverridePoint.lat != null ? historyOverridePoint.lat : f.lat;
          const lon = historyOverridePoint.lon != null ? historyOverridePoint.lon : f.lon;
          const alt = historyOverridePoint.alt != null ? historyOverridePoint.alt : (historyOverridePoint.altitude != null ? historyOverridePoint.altitude : f.altitude);
          const spd = historyOverridePoint.speed != null ? historyOverridePoint.speed : (historyOverridePoint.ground_speed != null ? historyOverridePoint.ground_speed : f.speed);
          const hdg = historyOverridePoint.heading != null ? historyOverridePoint.heading : f.heading;
          return {
            ...f,
            lat, lon,
            latLon: [lat, lon],
            altitude: alt,
            speed: spd,
            heading: hdg,
            isHistoryOverride: true,
          };
        }
        return f;
      });
    }
    return base;
  }, [flights, classificationFilter, selectedId, historyOverridePoint, selectedHistoricalFlight, selectedCategories, searchQuery, historySearchResults, isLive, areaSearchResults]);

  const selectedFlight = useMemo(() => {
    if (!selectedId) return null;
    let base = flights.find(f => f.id === selectedId);
    if (!base && selectedHistoricalFlight && selectedHistoricalFlight.id === selectedId) {
      base = selectedHistoricalFlight;
    }
    if (!base) base = cachedSelectedFlight;
    else if (cachedSelectedFlight && (cachedSelectedFlight.id === selectedId || String(cachedSelectedFlight.hex).toUpperCase() === String(selectedId).toUpperCase())) {
      const mergedType = (base.type && base.type !== 'other' && base.type !== 'unknown') 
        ? base.type 
        : (cachedSelectedFlight?.type && cachedSelectedFlight.type !== 'other' && cachedSelectedFlight.type !== 'unknown' 
            ? cachedSelectedFlight.type 
            : base.type);
      base = {
        ...cachedSelectedFlight,
        ...base,
        callsign: (base.callsign && base.callsign !== 'N/A' && base.callsign !== '----' && base.callsign.toUpperCase() !== String(base.hex || '').toUpperCase()) 
          ? base.callsign 
          : (cachedSelectedFlight && cachedSelectedFlight.callsign && cachedSelectedFlight.callsign.toUpperCase() !== String(cachedSelectedFlight.hex || '').toUpperCase() 
              ? cachedSelectedFlight.callsign 
              : base.callsign),
        registration: (base.registration && base.registration !== 'N/A') ? base.registration : cachedSelectedFlight.registration,
        type: mergedType,
        status: (base.status && base.status !== 'normal') ? base.status : cachedSelectedFlight.status,
        color: (mergedType === 'military' || cachedSelectedFlight.color === '#f59e0b') ? (base.color && base.color !== '#10b981' ? base.color : '#f59e0b') : base.color,
        aircraft_category: base.aircraft_category || cachedSelectedFlight.aircraft_category,
        aircraft_subcategory: base.aircraft_subcategory || cachedSelectedFlight.aircraft_subcategory,
        reg_country: (base.reg_country && base.reg_country !== 'Unknown') ? base.reg_country : cachedSelectedFlight.reg_country,
        registered_owner: base.registered_owner || cachedSelectedFlight.registered_owner,
        aircraft_model: base.aircraft_model || cachedSelectedFlight.aircraft_model,
        manufacturer: base.manufacturer || cachedSelectedFlight.manufacturer,
        source_callsigns: (base.source_callsigns && Object.keys(base.source_callsigns).length > 0) ? base.source_callsigns : cachedSelectedFlight.source_callsigns,
        alternate_callsigns: (base.alternate_callsigns && base.alternate_callsigns.length > 0) ? base.alternate_callsigns : cachedSelectedFlight.alternate_callsigns,
      };

    }
    if (!base) return null;

    if (historyOverridePoint) {
      const lat = historyOverridePoint.lat != null ? historyOverridePoint.lat : base.lat;
      const lon = historyOverridePoint.lon != null ? historyOverridePoint.lon : base.lon;
      const alt = historyOverridePoint.alt != null ? historyOverridePoint.alt : (historyOverridePoint.altitude != null ? historyOverridePoint.altitude : base.altitude);
      const spd = historyOverridePoint.speed != null ? historyOverridePoint.speed : (historyOverridePoint.ground_speed != null ? historyOverridePoint.ground_speed : base.speed);
      const hdg = historyOverridePoint.heading != null ? historyOverridePoint.heading : base.heading;
      return {
        ...base,
        lat, lon,
        latLon: [lat, lon],
        altitude: alt,
        speed: spd,
        heading: hdg,
        last_seen: historyOverridePoint.time || historyOverridePoint.timestamp || base.last_seen,
        isHistoryOverride: true,
        historyPoint: historyOverridePoint,
      };
    }
    return base;
  }, [flights, selectedId, selectedHistoricalFlight, cachedSelectedFlight, historyOverridePoint]);

  // Keep the cached selected flight updated whenever selection is valid
  useEffect(() => {
    if (selectedId) {
      const found = flights.find(f => f.id === selectedId) ||
                    (selectedHistoricalFlight && selectedHistoricalFlight.id === selectedId ? selectedHistoricalFlight : null);
      if (found) {
        setCachedSelectedFlight(prev => {
          if (!prev || (prev.id !== selectedId && String(prev.hex).toUpperCase() !== String(selectedId).toUpperCase())) return found;
          return {
            ...prev,
            ...found,
            callsign: (found.callsign && found.callsign !== 'N/A' && found.callsign !== '----' && found.callsign.toUpperCase() !== String(found.hex || '').toUpperCase()) 
              ? found.callsign 
              : (prev && prev.callsign && prev.callsign.toUpperCase() !== String(prev.hex || '').toUpperCase() 
                  ? prev.callsign 
                  : found.callsign),
            registration: (found.registration && found.registration !== 'N/A') ? found.registration : (prev.registration || found.registration),
            type: (found.type && found.type !== 'other' && found.type !== 'unknown') ? found.type : (prev.type || found.type),
            status: (found.status && found.status !== 'normal') ? found.status : (prev.status || found.status),
            color: (found.color && found.color !== '#10b981' && found.color !== '#6b7280') ? found.color : (prev.color || found.color),
            aircraft_category: found.aircraft_category || prev.aircraft_category,
            aircraft_subcategory: found.aircraft_subcategory || prev.aircraft_subcategory,
            reg_country: (found.reg_country && found.reg_country !== 'Unknown') ? found.reg_country : (prev.reg_country || found.reg_country),
            registered_owner: found.registered_owner || prev.registered_owner,
            aircraft_model: found.aircraft_model || prev.aircraft_model,
            manufacturer: found.manufacturer || prev.manufacturer,
            source_callsigns: (found.source_callsigns && Object.keys(found.source_callsigns).length > 0) ? found.source_callsigns : prev.source_callsigns,
            alternate_callsigns: (found.alternate_callsigns && found.alternate_callsigns.length > 0) ? found.alternate_callsigns : prev.alternate_callsigns,
          };
        });
      }
    } else {
      setCachedSelectedFlight(null);
    }
  }, [flights, selectedId, selectedHistoricalFlight]);

  const [mapFocusTarget, setMapFocusTarget] = useState(null);
  const [panelsCollapseToken, setPanelsCollapseToken] = useState(0);
  const [panelsExpandToken, setPanelsExpandToken] = useState(0);
  // selectFlight is a [] -deps callback, so it reads the current selection through refs.
  const selectedFlightRef = useRef(null);
  const historyOverridePointRef = useRef(null);
  selectedFlightRef.current = selectedFlight;
  historyOverridePointRef.current = historyOverridePoint;

  // Fly the map to a point; optionally fold the side panels away so the point is visible.
  const focusOnMap = useCallback(({ lat, lon, zoom, collapsePanels = true } = {}) => {
    const la = Number(lat), lo = Number(lon);
    if (lat == null || lon == null || !Number.isFinite(la) || !Number.isFinite(lo) || (la === 0 && lo === 0)) return;
    setMapFocusTarget({ lat: la, lon: lo, zoom: zoom ?? 11, token: Date.now() + Math.random() });
    if (collapsePanels) setPanelsCollapseToken(t => t + 1);
  }, []);

  const selectFlight = useCallback((id, flightObj = null) => {
    // Re-clicking the aircraft that is already selected: keep path, date, history point and tab;
    // just reopen the detail panel and re-centre without zooming out.
    if (id) {
      const key = String(id).toLowerCase();
      const cur = selectedFlightRef.current;
      const curIds = [selectedIdRef.current, cur?.id, cur?.hex, cur?.callsign]
        .filter(v => v != null && v !== '').map(v => String(v).toLowerCase());
      if (curIds.includes(key)) {
        setPanelsExpandToken(t => t + 1);
        const hp = historyOverridePointRef.current;
        const lat = Number(hp?.lat != null ? hp.lat : (cur?.lat ?? cur?.latLon?.[0]));
        const lon = Number(hp?.lon != null ? hp.lon : (cur?.lon ?? cur?.latLon?.[1]));
        if (Number.isFinite(lat) && Number.isFinite(lon) && !(lat === 0 && lon === 0)) {
          // zoom 0 + Math.max(map.getZoom(), zoom) in MapController = keep the current zoom
          setMapFocusTarget({ lat, lon, zoom: 0, token: Date.now() + Math.random() });
        }
        return;
      }
    }
    setHistoryOverridePoint(null);
    setPolCorridorVisible(true);
    setSelectedPath([]); // Immediately clear previous flight path for fresh rendering
    if (!id) {
      setSelectedId(null);
      setSelectedHistoricalFlight(null);
      setSelectedPathDate(null);
      setActiveFlightDates([]);
      setPredictions(null);
      setPolCorridor(null);
      setMapFocusTarget(null);
      return;
    }

    const strId = String(id).toLowerCase();
    const liveMatch = flightsRef.current.find(f =>
      String(f.id).toLowerCase() === strId ||
      (f.hex && String(f.hex).toLowerCase() === strId) ||
      (f.callsign && String(f.callsign).toLowerCase() === strId)
    );

    let targetLat = null;
    let targetLon = null;

    if (liveMatch) {
      setSelectedId(liveMatch.id);
      setSelectedHistoricalFlight(null);
      targetLat = liveMatch.lat ?? liveMatch.latLon?.[0];
      targetLon = liveMatch.lon ?? liveMatch.latLon?.[1];
    } else if (flightObj) {
      const matchId = flightObj.id || flightObj.hex || id;
      setSelectedId(matchId);
      setSelectedHistoricalFlight({ ...flightObj, id: matchId });
      targetLat = flightObj.lat ?? flightObj.latLon?.[0] ?? flightObj.detected_lat;
      targetLon = flightObj.lon ?? flightObj.latLon?.[1] ?? flightObj.detected_lon;
    } else {
      const basicFlt = {
        id,
        hex: id,
        callsign: id,
        status: 'normal',
        color: '#60a5fa',
        aircraft: 'Aircraft',
        type: 'other',
      };
      setSelectedId(id);
      setSelectedHistoricalFlight(basicFlt);
    }
    setSelectedPathDate(null);
    setActiveFlightDates([]);
    // New aircraft: fold the flight list and nav rail away (the detail panel stays).
    setPanelsCollapseToken(t => t + 1);
    if (targetLat != null && targetLon != null && targetLat !== 0) {
      setMapFocusTarget({ lat: Number(targetLat), lon: Number(targetLon), token: Date.now() });
    }

    setPredictions(null);
    setPolCorridor(null);
  }, []);

  const updateFlight = useCallback((hex, changes) => {
    const key = String(hex || '').toLowerCase();
    if (!key || !changes || typeof changes !== 'object') return;
    setFlights(prev => prev.map(f => {
      if (String(f.hex || f.id).toLowerCase() !== key) return f;
      return { ...f, ...changes, raw: { ...f.raw, ...(changes.raw || {}) } };
    }));
  }, []);

  const [selectedPathDate,     setSelectedPathDate]     = useState(null);
  const [activeFlightDates,    setActiveFlightDates]    = useState([]);
  const activeDatesRef = useRef([]); // newest-first dates of the selected flight, for the path-load effect

  // ── Fetch DB path & active dates when a flight or date is selected ──────────
  useEffect(() => {
    if (!selectedId) {
      setSelectedPath([]);
      setActiveFlightDates([]);
      activeDatesRef.current = [];
      setSelectedPathDate(null);
      setLoadingPath(false);
      return;
    }
    let cancelled = false;
    const found = flightsRef.current.find(f => String(f.id).toLowerCase() === String(selectedId).toLowerCase() || String(f.hex).toLowerCase() === String(selectedId).toLowerCase()) || selectedHistoricalFlight;
    const hex = found?.hex || selectedId;
    if (!hex) return;

    setLoadingPath(true);

    const loadPathForDate = (targetDate) => {
      const dateQueryParam = (targetDate === 'ALL' || !targetDate) ? null : targetDate;
      api.flights.getPath(hex, dateQueryParam)
        .then(data => {
          if (cancelled) return;
          if (!data?.length) {
            setSelectedPath([]);
            setLoadingPath(false);
            return;
          }
          setSelectedPath(data);

          if (data && data.length > 0) {
            const sample = data.find(r => r.callsign || r.registration || r.origin_icao || r.origin_country) || data[0];
            setSelectedHistoricalFlight(prev => ({
              ...prev,
              lat: prev?.lat ?? sample?.lat,
              lon: prev?.lon ?? sample?.lon,
              callsign: (sample.callsign && sample.callsign !== '----' && sample.callsign !== 'N/A') ? sample.callsign : (prev?.callsign || hex),
              registration: sample.registration || prev?.registration,
              aircraft_type: sample.aircraft_type || prev?.aircraft_type || 'other',
              type: sample.aircraft_type || prev?.type || 'other',
              origin_country: sample.origin_country || prev?.origin_country,
              destination_country: sample.destination_country || prev?.destination_country,
              origin_airport: sample.origin_icao || prev?.origin_airport,
              destination_airport: sample.destination_icao || prev?.destination_airport,
            }));
          }

          const pathLatLon = (data || [])
            .map(r => (r.lat != null && r.lon != null) ? [r.lat, r.lon] : null)
            .filter(Boolean);
          // The path is oldest-first, so the aircraft is at the END. selectFlight already flew to the
          // live position; only move the map when there is none or the user picked another date.
          const liveNow = flightsRef.current.find(f => String(f.id).toLowerCase() === String(selectedId).toLowerCase() || String(f.hex).toLowerCase() === String(selectedId).toLowerCase()) || selectedHistoricalFlight;
          const hasLivePos = liveNow && liveNow.lat != null && liveNow.lon != null;
          const latestDate = activeDatesRef.current[0];
          const isDefaultDate = targetDate === 'ALL' || !targetDate || !latestDate || targetDate === latestDate;
          if (pathLatLon.length > 0 && !(hasLivePos && isDefaultDate)) {
            const last = pathLatLon[pathLatLon.length - 1];
            setMapFocusTarget({
              lat: Number(last[0]),
              lon: Number(last[1]),
              zoom: 8.5,
              token: Date.now()
            });
          }

          if (pathLatLon.length < 2) {
            setLoadingPath(false);
            return;
          }
          setFlights(prev => prev.map(f =>
            (String(f.id).toLowerCase() === String(selectedId).toLowerCase() || String(f.hex).toLowerCase() === String(selectedId).toLowerCase())
              ? { ...f, pathLatLon } : f
          ));
        })
        .catch((err) => {
          if (cancelled) return;
          console.error('[FlightContext] error fetching path:', err);
          setSelectedPath([]);
        })
        .finally(() => {
          if (!cancelled) setLoadingPath(false);
        });
    };

    if (selectedPathDate) {
      loadPathForDate(selectedPathDate);
    } else {
      // First selection of flight: fetch active dates FIRST, then load latest date's path ONLY (no flash of ALL)
      api.flights.getActiveDates(hex)
        .then(res => {
          if (cancelled) return;
          const dates = Array.isArray(res?.dates) ? res.dates : [];
          activeDatesRef.current = dates;
          setActiveFlightDates(dates);
          const defaultDate = dates.length > 0 ? dates[0] : null;
          if (defaultDate) {
            // Setting the date re-runs this effect, which loads that date's
            // path once (a direct load here would be cancelled and repeated).
            setSelectedPathDate(defaultDate);
          } else {
            loadPathForDate('ALL');
          }
        })
        .catch(() => {
          if (!cancelled) loadPathForDate('ALL');
        });
    }

    return () => { cancelled = true; };
  }, [selectedId, selectedPathDate, selectedHistoricalFlight]);

  // ── Predictions fetch ─────────────────────────────────────────────────────
  useEffect(() => {
    if (!selectedId) {
      setPredictions(null);
      setLoadingPredictions(false);
      return;
    }
    let cancelled = false;
    const requestIsCurrent = () => !cancelled && selectedIdRef.current === selectedId;

    const found = selectedHistoricalFlight;
    const hex = found?.hex || selectedId;

    (async () => {
      setLoadingPredictions(true);
      try {
        const data = await api.predictions.getForHex(hex);
        if (!requestIsCurrent()) return;
        if (data) {
          if (Array.isArray(data)) {
            setPredictions(prev => requestIsCurrent() ? { latest: data, historical: [], raw: data } : prev);
          } else {
            setPredictions(prev => requestIsCurrent() ? data : prev);
          }
        } else {
          setPredictions(prev => requestIsCurrent() ? { latest: [], historical: [], raw: [] } : prev);
        }
      } catch (err) {
        if (!requestIsCurrent()) return;
        console.error('[FlightContext] predictions fetch error:', err);
        setPredictions(prev => requestIsCurrent() ? { latest: [], historical: [], raw: [] } : prev);
      } finally {
        setLoadingPredictions(prev => requestIsCurrent() ? false : prev);
      }
    })();

    return () => { cancelled = true; };
  }, [selectedId, selectedHistoricalFlight]);


  // ── Watchlist / Flights of Interest ───────────────────────────────────────
  const { user: authUser } = useAuth();
  const myIdentity = String(authUser?.email || authUser?.username || '').trim().toLowerCase();
  setAlertPinOwner(authUser?.id);     // the red "opened from an alert" marks are kept per user
  const [watchlistItems, setWatchlistItems] = useState([]);
  const [watchlistLoading, setWatchlistLoading] = useState(false);
  const watchlistRequestRef = useRef(0);
  const watchlistAliveRef = useRef(true);

  const fetchWatchlist = useCallback(async () => {
    if (!watchlistAliveRef.current) return;
    const requestId = ++watchlistRequestRef.current;
    const current = () => watchlistAliveRef.current && requestId === watchlistRequestRef.current;
    setWatchlistLoading(true);
    try {
      const res = await fetch(`${ADSB_API_BASE}/watchlist`, {
        headers: adsbAuthHeaders()
      });
      if (res.ok) {
        const data = await res.json();
        if (current()) setWatchlistItems(data.watchlist || []);
      }
    } catch (err) {
      if (current()) console.error('[FlightContext] Failed to fetch watchlist:', err);
    } finally {
      if (current()) setWatchlistLoading(false);
    }
  }, []);

  useEffect(() => {
    watchlistAliveRef.current = true;
    const stopPolling = startVisiblePolling(fetchWatchlist, { intervalMs: 15000 });
    return () => {
      watchlistAliveRef.current = false;
      watchlistRequestRef.current += 1;
      stopPolling();
    };
  }, [fetchWatchlist]);

  // The star reflects entries that are the viewer's own or shared (admin-added, system import). An admin also receives other users' private
  // entries for the list in User Preferences; those must not light the star or be deleted from it.
  const starItems = useMemo(
    () => watchlistItems.filter(item => (item.visibility || 'shared') !== 'private' || String(item.owner_email || '').trim().toLowerCase() === myIdentity),
    [watchlistItems, myIdentity],
  );

  const getWatchlistItem = useCallback((hex) => {
    const cleanHex = hex ? String(hex).trim().toUpperCase() : '';
    if (!cleanHex) return null;
    const matches = starItems.filter(item => {
      const itemHex = String(item.icao_hex || '').trim().toUpperCase();
      return itemHex && cleanHex === itemHex;
    });
    // prefer the viewer's own entry when the same aircraft is also on a shared list
    return matches.find(item => String(item.owner_email || '').trim().toLowerCase() === myIdentity) || matches[0] || null;
  }, [starItems, myIdentity]);

  const isWatchlisted = useCallback((hex) => Boolean(getWatchlistItem(hex)), [getWatchlistItem]);

  // An alert was opened from the bell or the log: turn that aircraft red in what is already on screen (new rows get it from mapRowToFlight).
  useEffect(() => {
    const onPins = () => setFlights(prev => {
      let changed = false;
      const next = prev.map(f => {
        const pin = f && f.status !== 'anomaly' ? getPin(f.hex) : null;
        if (!pin) return f;
        changed = true;
        return { ...f, status: 'anomaly', color: '#ef4444', raw: { ...f.raw, is_anomaly: true, anomaly_severity: f.raw?.anomaly_severity || pin.severity, anomaly_type: f.raw?.anomaly_type || pin.type || 'alert' } };
      });
      return changed ? next : prev;
    });
    window.addEventListener('alertPinsChanged', onPins);
    return () => window.removeEventListener('alertPinsChanged', onPins);
  }, []);

  // User Preferences changes the list too: refresh when it says so (and tell it when the star changes something).
  useEffect(() => {
    const onChanged = (e) => { if (e?.detail?.source !== 'star') fetchWatchlist(); };
    window.addEventListener('watchlistUpdated', onChanged);
    return () => window.removeEventListener('watchlistUpdated', onChanged);
  }, [fetchWatchlist]);
  const announceWatchlistChange = () => window.dispatchEvent(new CustomEvent('watchlistUpdated', { detail: { source: 'star' } }));

  const toggleWatchlist = useCallback(async (flight) => {
    if (!flight) return;
    const hex = flight.hex || flight.icao_hex || '';
    if (!hex) return { success: false, error: 'ICAO hex is required to watchlist an aircraft.' };
    const callsign = flight.callsign || flight.flight_number || '';
    const existing = getWatchlistItem(hex);

    if (existing) {
      try {
        const res = await fetch(`${ADSB_API_BASE}/watchlist/${existing.id}`, {
          method: 'DELETE',
          headers: adsbAuthHeaders()
        });
        if (res.ok) {
          setWatchlistItems(prev => prev.filter(item => item.id !== existing.id));
          fetchWatchlist();
          announceWatchlistChange();
          return { success: true, action: 'removed' };
        }
        const data = await res.json().catch(() => ({}));
        const text = res.status === 403
          ? 'This flight was added by an administrator or imported by the system. Only an administrator can remove it.'
          : (data.detail || 'Could not remove this flight from Flights of Interest.');
        window.alert(text);
        return { success: false, error: text };
      } catch (err) {
        console.error('[FlightContext] Delete watchlist error:', err);
      }
    } else {
      try {
        const cat = flight.classification || flight.category || 'Commercial';
        const subCat = flight.sub_category || 'Passenger';
        const typeStr = flight.type || flight.aircraft_type || flight.t || '';
        const routeStr = flight.route || (flight.fromCountry && flight.toCountry ? `${flight.fromCountry} -> ${flight.toCountry}` : '');
        const notesStr = flight.notes || (routeStr ? `Route: ${routeStr}` : 'Added from Dashboard');

        const res = await fetch(`${ADSB_API_BASE}/watchlist`, {
          method: 'POST',
          headers: {
            'Content-Type': 'application/json',
            ...adsbAuthHeaders()
          },
          body: JSON.stringify({
            icao_hex: hex ? String(hex).trim().toUpperCase() : '',
            callsign: callsign ? String(callsign).trim().toUpperCase() : '',
            category: cat,
            sub_category: subCat,
            aircraft_type: typeStr,
            notes: notesStr
          })
        });

        if (res.ok) {
          fetchWatchlist();
          announceWatchlistChange();
          return { success: true, action: 'added' };
        }
        const data = await res.json().catch(() => ({}));
        window.alert(data.detail || 'Could not add this flight to Flights of Interest.');
        return { success: false, error: data.detail };
      } catch (err) {
        console.error('[FlightContext] Add watchlist error:', err);
      }
    }
    return { success: false };
  }, [getWatchlistItem, fetchWatchlist]);

  const contextValue = useMemo(() => ({
      flights, visibleFlights, selectedId, selectedFlight, selectFlight, updateFlight,
      mapFocusTarget, setMapFocusTarget, focusOnMap, panelsCollapseToken, panelsExpandToken,
      loading, error, bounds,
      isLive, viewDate, viewMinutes, setViewTime, goLive,
      isRangeMode, setIsRangeMode, rangeStartDateStr, setRangeStartDateStr, rangeEndDateStr, setRangeEndDateStr,
      isPlaying, togglePlay, playbackSpeed, setPlaybackSpeed, timelineZoom, setTimelineZoom, stepTime,
      predictions, loadingPredictions,
      historyRange,
      selectedPath, loadingPath,
      selectedPathDate, setSelectedPathDate, activeFlightDates,
      polCorridor, setPolCorridor,
      polCorridorVisible, setPolCorridorVisible, polCorridorFocusToken, focusPolCorridor,
      classificationFilter, setClassificationFilter,
      toasts, removeToast,
      historyOverridePoint, setHistoryOverridePoint, pathPick, setPathPick,
      selectedCategories, toggleCategory, selectAllCategories, categoryCounts,
      sidebarMode, setSidebarMode,
      searchQuery, setSearchQuery, setHistorySearchResults,
      areaSearchResults, setAreaSearchResults,
      watchlistItems, watchlistLoading, fetchWatchlist, isWatchlisted, getWatchlistItem, toggleWatchlist,
    }), [
      flights, visibleFlights, selectedId, selectedFlight, selectFlight, updateFlight,
      mapFocusTarget, focusOnMap, panelsCollapseToken, panelsExpandToken,
      loading, error, bounds, isLive, viewDate, viewMinutes, setViewTime, goLive,
      isRangeMode, setIsRangeMode, rangeStartDateStr, setRangeStartDateStr, rangeEndDateStr,
      setRangeEndDateStr, isPlaying, togglePlay, playbackSpeed, setPlaybackSpeed,
      timelineZoom, setTimelineZoom, stepTime, predictions, loadingPredictions, historyRange,
      selectedPath, loadingPath, selectedPathDate, setSelectedPathDate, activeFlightDates,
      polCorridor, setPolCorridor, polCorridorVisible, polCorridorFocusToken, focusPolCorridor,
      classificationFilter, setClassificationFilter,
      toasts, removeToast, historyOverridePoint, setHistoryOverridePoint, pathPick, selectedCategories, toggleCategory,
      selectAllCategories, categoryCounts, sidebarMode, setSidebarMode, searchQuery,
      setSearchQuery, setHistorySearchResults, areaSearchResults, setAreaSearchResults, watchlistItems, watchlistLoading,
      fetchWatchlist, isWatchlisted, getWatchlistItem, toggleWatchlist,
    ]);

  return (
    <FlightContext.Provider value={contextValue}>
      {children}
    </FlightContext.Provider>
  );
}

export function useFlight() {
  const ctx = useContext(FlightContext);
  return ctx || {};
}
