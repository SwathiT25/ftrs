import { formatTime } from '../../../../lib/dateFormat.js'
import { serverNow, serverNowMs } from './serverClock.js'
import { applyAlertPin } from './alertPins.js'
/**
 * flightUtils.js — Fixed version
 *
 * Changes vs original:
 * - mapRowToFlight: robust field mapping — handles both live (full column set)
 *   and history rows (partial columns) without crashing
 * - getFlightType: db_flags is always an integer from DB (no coercion needed)
 * - parseAltitude: handles alt_baro returned as numeric string or 'ground'
 * - detectEvents / detectAnomalies: unchanged (were already correct)
 */

// ─── Coordinate conversion ────────────────────────────────────────────────────

export const DEFAULT_BOUNDS = { latMin: 6, latMax: 38, lonMin: 67, lonMax: 98 };

/** Global database date boundaries for date pickers across ADS-B application */
export const MIN_DB_DATE = '2026-06-27';
export const isCurrentRequest = (requestId, activeRequestId, requestMode, activeMode) =>
  requestId === activeRequestId && requestMode === activeMode;
export const getTodayUtcDateStr = (now = serverNow()) => now.toISOString().slice(0, 10);

export function clampUtcDateAndMinutes(date, minutes, now = serverNow()) {
  const dayStart = Date.UTC(date.getUTCFullYear(), date.getUTCMonth(), date.getUTCDate());
  const safeMinutes = Math.max(0, Math.min(1439, Number(minutes) || 0));
  const requestedMs = dayStart + safeMinutes * 60_000;
  const nowMs = now.getTime();
  const clampedMs = Math.min(requestedMs, nowMs);
  const clampedDate = new Date(clampedMs);
  const utcDate = new Date(Date.UTC(clampedDate.getUTCFullYear(), clampedDate.getUTCMonth(), clampedDate.getUTCDate()));
  const utcMinutes = clampedDate.getUTCHours() * 60 + clampedDate.getUTCMinutes() + clampedDate.getUTCSeconds() / 60;
  return { date: utcDate, minutes: utcMinutes };
}

export function getPlaybackRollover(viewDate, { isRangeMode, rangeStartDateStr, rangeEndDateStr }, now = serverNow()) {
  const currentDateStr = viewDate.toISOString().slice(0, 10);
  if (currentDateStr === getTodayUtcDateStr(now)) return null;

  const maxDateStr = isRangeMode && rangeEndDateStr ? rangeEndDateStr : getTodayUtcDateStr(now);
  if (currentDateStr < maxDateStr) {
    const nextDay = new Date(viewDate);
    nextDay.setUTCDate(nextDay.getUTCDate() + 1);
    return { date: nextDay, minutes: 0 };
  }

  const startDateStr = isRangeMode && rangeStartDateStr ? rangeStartDateStr : currentDateStr;
  const [year, month, day] = startDateStr.split('-').map(Number);
  return { date: new Date(Date.UTC(year, month - 1, day)), minutes: 0 };
}

export const getTodayDateStr = (now = serverNow()) => {
  const parts = new Intl.DateTimeFormat('en-GB', {
    timeZone: 'Asia/Kolkata', year: 'numeric', month: '2-digit', day: '2-digit',
  }).formatToParts(now);
  const part = (type) => parts.find(p => p.type === type)?.value;
  return `${part('year')}-${part('month')}-${part('day')}`;
};

export function getHistoricalQueryWindow(date, minutes, windowMinutes) {
  const centre = new Date(Date.UTC(
    date.getUTCFullYear(), date.getUTCMonth(), date.getUTCDate(), 0, minutes, 0, 0,
  ));
  return {
    centre: centre.toISOString(),
    windowStart: new Date(centre.getTime() - windowMinutes * 60 * 1000).toISOString(),
    windowEnd: new Date(centre.getTime() + windowMinutes * 60 * 1000).toISOString(),
  };
}

export function getVisibleTimeWindow(rangeStartMs, rangeEndMs, zoomLevel, timestampMs) {
  const fullSpan = Math.max(60_000, rangeEndMs - rangeStartMs);
  const zoom = Math.max(1, Math.min(8, Number(zoomLevel) || 1));
  const span = Math.max(60_000, fullSpan / zoom);
  const center = Math.max(rangeStartMs, Math.min(rangeEndMs, timestampMs ?? rangeStartMs));
  const startMs = Math.max(rangeStartMs, Math.min(rangeEndMs - span, center - span / 2));
  return { startMs, endMs: Math.min(rangeEndMs, startMs + span) };
}

export function mapZoneEventsToStrips(events, rangeStartMs, rangeEndMs, nowMs = serverNowMs()) {
  const span = rangeEndMs - rangeStartMs;
  if (!Number.isFinite(span) || span <= 0) return [];
  return (Array.isArray(events) ? events : []).flatMap(event => {
    const start = Date.parse(event.entered_at);
    const end = event.exited_at ? Date.parse(event.exited_at) : nowMs;
    if (!Number.isFinite(start) || !Number.isFinite(end) || end < rangeStartMs || start > rangeEndMs) return [];
    const clippedStart = Math.max(start, rangeStartMs);
    const clippedEnd = Math.min(end, rangeEndMs);
    if (clippedEnd < clippedStart) return [];
    return [{
      left: ((clippedStart - rangeStartMs) / span) * 100,
      width: ((clippedEnd - clippedStart) / span) * 100,
      zone: String(event.zone || event.border_zone || 'UNKNOWN').toUpperCase(),
    }];
  });
}

/** Compute tight bounds from an array of {lat, lon} objects, with padding. */
export function computeBounds(rows, pad = 2) {
  const valid = (rows || []).filter(r => r && r.lat != null && r.lon != null);
  if (!valid.length) return DEFAULT_BOUNDS;
  const lats = valid.map(r => r.lat);
  const lons  = valid.map(r => r.lon);
  return {
    latMin: Math.min(...lats) - pad,
    latMax: Math.max(...lats) + pad,
    lonMin: Math.min(...lons) - pad,
    lonMax: Math.max(...lons) + pad,
  };
}

/** Convert lat/lon → SVG x/y in 0-100 space (margins 5–95). */
export function toSVG(lat, lon, bounds) {
  const b = bounds || DEFAULT_BOUNDS;
  const x = 5 + ((lon - b.lonMin) / (b.lonMax - b.lonMin)) * 90;
  const y = 5 + ((b.latMax - lat) / (b.latMax - b.latMin)) * 90;
  return [
    Math.max(2, Math.min(98, x)),
    Math.max(2, Math.min(98, y)),
  ];
}

/** Generate evenly-spaced label values across a range. */
export function genLabels(min, max, count, suffix) {
  return Array.from({ length: count }, (_, i) => {
    const val = max - (i / (count - 1)) * (max - min);
    return `${val.toFixed(1)}${suffix}`;
  });
}

// ─── Flight-type derivation ───────────────────────────────────────────────────

/** db_flags bit-field: bit 0 = military */
function isMilitary(row) {
  // db_flags comes back as integer from asyncpg — coerce defensively
  return row && !!((parseInt(row.db_flags, 10) || 0) & 1);
}

const UAV_CATS  = new Set(['B6', 'B7']);

export function getFlightType(row) {
  if (!row) return 'other';
  if (row.is_foreign_military || row.is_military) return 'military';

  // 1. Prefer the 4-category aircraft_category field (Military/Private/UAV/Other/Unknown)
  const acCat = String(row.aircraft_category || '').trim().toLowerCase();
  if (acCat === 'military') return 'military';
  if (acCat === 'private')  return 'private';
  if (acCat === 'uav')      return 'uav';
  if (acCat === 'other')    return 'other';
  if (acCat === 'unknown')  return 'unknown';

  // 2. Fallback: legacy aircraft_type flat string (old rows / backward compat)
  const acType = String(row.aircraft_type || '').toLowerCase();
  if (acType === 'military' || acType === 'military_helicopter') return 'military';
  if (acType === 'uav')                                          return 'uav';
  if (acType === 'private' || acType === 'private_jet' ||
      acType === 'light_aircraft' || acType === 'high_performance_airplane' ||
      acType === 'airplane')                                     return 'private';
  if (acType === 'other' || acType === 'commercial' || acType === 'airliner') return 'other';
  if (acType === 'unknown')                                      return 'unknown';

  // 3. Client-side derivation from db_flags / category emitter codes
  if (isMilitary(row)) return 'military';
  const cat = String(row.category || '').toUpperCase();
  if (UAV_CATS.has(cat))  return 'uav';
  return 'other';
}

// ─── Status derivation ────────────────────────────────────────────────────────

const EMERGENCY_SQUAWKS = new Set(['7700', '7600', '7500']);

export function isVerifiedIndianAircraft(row) {
  if (!row) return false;
  const hex = String(row.hex || '').trim().toUpperCase();
  if (/^8[0-3][0-9A-F]{4}$/.test(hex)) return true;
  const registration = String(row.registration || row.reg || '').trim().toUpperCase();
  if (/^VT-?[A-Z]{3}$/.test(registration)) return true;
  const country = String(row.reg_country || '').trim().toLowerCase();
  return row.is_user_verified === true && row.is_country_predicted !== true &&
    ['india', 'in', 'ind'].includes(country);
}

export function getFlightStatus(row) {
  if (!row) return 'normal';
  const em = String(row.emergency || '').toLowerCase().trim();
  if (em && em !== 'none' && em !== 'normal' && em !== 'false' && em !== '0' && em !== 'null') return 'anomaly';
  if (EMERGENCY_SQUAWKS.has(String(row.squawk || '').trim())) return 'anomaly';
  // a stored rule-engine alert (last 24 h) makes the aircraft an anomaly aircraft, so it shows red like the legend says
  if (row.is_anomaly === true) return 'anomaly';
  if (row.is_foreign_military || (row.border_zone && ['INNER', 'BREACH'].includes(String(row.border_zone).toUpperCase()))) return 'watch';
  return 'normal';
}

// ─── Aircraft label ───────────────────────────────────────────────────────────

export function getAircraftLabel(row) {
  if (!row) return 'Unknown Type';
  if (row.aircraft_model && row.manufacturer) return `${row.manufacturer} ${row.aircraft_model}`;
  if (row.aircraft_model) return row.aircraft_model;
  if (row.icao_type_code) return row.icao_type_code;
  if (row.aircraft_type)  return row.aircraft_type;
  return 'Unknown Type';
}

// ─── Altitude parsing ─────────────────────────────────────────────────────────

export function parseAltitude(alt_baro, alt_geom) {
  if (alt_geom != null && !isNaN(Number(alt_geom))) return Math.round(Number(alt_geom));
  if (alt_baro === 'ground' || alt_baro == null)    return 0;
  const n = parseFloat(alt_baro);
  return isNaN(n) ? 0 : Math.round(n);
}

// ─── Color assignment (deterministic per hex ICAO) ───────────────────────────

export function checkIsGrounded(row) {
  if (!row) return false;
  
  // 1. Explicit DB/source onground/ground flags
  if (row.onground === true || row.ground === true || row.on_ground === true) return true;
  
  // 2. Explicit ground altitude values
  if (row.alt_baro === 'ground' || row.alt_baro === 'GND' ||
      (typeof row.alt_baro === 'string' && row.alt_baro.toLowerCase().includes('gnd'))) {
    return true;
  }
  
  // 3. Speed is 0/stationary
  const gs = row.ground_speed ?? row.speed ?? row.gs;
  const isSpeedStationary = gs != null && (gs === 0 || gs <= 1.0);
  
  if (isSpeedStationary) {
    // If speed is 0/stationary, it must be grounded (could be parked at high elevation or sending stale transponder data)
    return true;
  }
  
  // 4. Low altitude fallback
  const alt = parseAltitude(row.alt_baro, row.alt_geom);
  if (alt === 0 || alt <= 100) {
    return true;
  }
  
  return false;
}

export function getFlightColor(row) {
  if (!row) return '#10b981';

  const squawk = String(row.squawk || '').trim();
  const isCriticalSquawk = squawk === '7700' || squawk === '7600' || squawk === '7500';
  const isEmergency = row.emergency && row.emergency !== 'none' && row.emergency !== 'normal';

  // Determine anomaly severity level if an anomaly/alert exists
  const rawSev = (
    row.anomaly_severity ||
    row.severity_level ||
    (Array.isArray(row.anomalies) && row.anomalies.length > 0 ? row.anomalies[0].severity_level : null)
  );

  const anomalySev = rawSev ? String(rawSev).toLowerCase().trim() : null;
  const hasAnomaly = Boolean(
    anomalySev ||
    row.anomaly_type ||
    row.is_anomaly ||
    (Array.isArray(row.anomalies) && row.anomalies.length > 0) ||
    (row.anomaly_score != null && Number(row.anomaly_score) > 0) ||
    isEmergency ||
    isCriticalSquawk ||
    row.status === 'CRITICAL' ||
    row.status === 'ALERT'
  );

  // Special anomaly severity color mapping when an anomaly/alert occurs:
  if (hasAnomaly) {
    if (anomalySev === 'critical' || row.status === 'CRITICAL' || isCriticalSquawk || isEmergency) {
      return '#ef4444'; // RED for Critical alert / anomaly
    }
    if (anomalySev === 'high' || anomalySev === 'medium' || row.status === 'ALERT') {
      return '#f59e0b'; // YELLOW for High / Medium alert / anomaly
    }
    if (anomalySev === 'low') {
      return '#10b981'; // GREEN for Low alert / anomaly
    }
    // Default fallback when anomaly type exists without explicit level:
    return '#ef4444';
  }

  // Normal non-anomaly color mapping:
  const fType = getFlightType(row);
  const typeStr = (fType || row.aircraft_type || row.aircraft_category || '').toLowerCase();
  const modelStr = (row.aircraft_model || row.model || '').toLowerCase();
  const catStr = (row.category || '').toUpperCase();

  const isMilitary = 
    fType === 'military' || 
    typeStr.includes('military') || 
    modelStr.includes('military') ||
    Boolean(row.is_foreign_military || row.is_military || (row.db_flags & 1));

  const isUAV = 
    fType === 'uav' || 
    typeStr.includes('uav') || 
    typeStr.includes('drone') || 
    typeStr.includes('rpas') ||
    modelStr.includes('uav') || 
    modelStr.includes('drone') ||
    catStr === 'B6' || catStr === 'B7';

  if (isMilitary || isUAV) {
    return '#f59e0b'; // Amber / Yellow for Military Aircraft & UAVs
  }

  return '#10b981'; // Green for Other / Civilian Aircraft
}

// ─── Row → UI flight object ───────────────────────────────────────────────────

/**
 * Maps a raw DB row to the flight shape expected by all UI components.
 *
 * Handles both:
 *  - tactical_flights rows (full live column set)
 *  - tactical_flight_history rows (partial column set, same field names)
 *
 * @param {Object} row         - raw DB row
 * @param {Object} bounds      - current map bounds
 * @param {Array}  pathLatLon  - [[lat, lon], ...] (oldest first)
 */
export function mapRowToFlight(inputRow, bounds, pathLatLon = []) {
  const row = applyAlertPin(inputRow);   // aircraft opened from an alert stay red (see alertPins.js)
  if (!row) return null;

  const b = bounds || DEFAULT_BOUNDS;
  const lat = row.lat ?? 0;
  const lon = row.lon ?? 0;
  const [x, y] = toSVG(lat, lon, b);

  const svgPath = pathLatLon.length
    ? pathLatLon.map(([la, lo]) => toSVG(la, lo, b))
    : [[x, y]];

  // Prefer updated_at (live table), fall back to timestamp (history table)
  const ts = row.updated_at || row.timestamp;
  const lastSeen = ts
    ? formatTime(ts, undefined, { seconds: true })
    : '—';

  const isGrounded = checkIsGrounded(row);

  const rawCallsign = (row.callsign || '').trim();
  const rawReg = (row.registration || '').trim();
  const rawHex = (row.hex || '').trim().toUpperCase();

  const isInvalidCall = (c) => !c || c.toUpperCase() === rawHex || c === '----' || c === 'N/A' || c === 'UNKNOWN';
  const isValidCall = rawCallsign && !isInvalidCall(rawCallsign);
  const isValidReg = rawReg && !isInvalidCall(rawReg);

  // Check if row has a valid alternate callsign or an existing preserved callsign
  const altCall = Array.isArray(row.alternate_callsigns)
    ? row.alternate_callsigns.find(c => c && !isInvalidCall(c))
    : null;
  const existingCall = row._existing_callsign && !isInvalidCall(row._existing_callsign)
    ? row._existing_callsign
    : null;

  const finalCallsign = isValidCall
    ? rawCallsign
    : (existingCall
        ? existingCall
        : (altCall
            ? altCall
            : (isValidReg
                ? rawReg
                : rawHex || 'N/A')));

  return {
    // Core identity
    id:  row.id != null ? String(row.id) : (rawHex ? (row.timestamp ? `${rawHex}_${row.timestamp}` : rawHex) : 'N/A'),
    hex: rawHex || 'N/A',
    callsign: finalCallsign,
    alternate_callsigns: row.alternate_callsigns || [],
    source_callsigns: row.source_callsigns || {},

    // Derived type / status / color
    type:   getFlightType(row),
    status: getFlightStatus(row),
    color:  isGrounded ? '#10b981' : getFlightColor(row),
    isGrounded,

    // Classification (new 4-category system)
    aircraft_category:    row.aircraft_category    || null,
    aircraft_subcategory: row.aircraft_subcategory || null,

    // Displayed flight data
    aircraft:     getAircraftLabel(row),
    altitude:     parseAltitude(row.alt_baro, row.alt_geom),
    speed:        Math.round(row.ground_speed ?? 0),
    heading:      Math.round(row.heading ?? row.true_heading ?? 0),
    squawk:       row.squawk || '----',
    vertical_rate: row.vertical_rate ?? 0,

    // Route
    origin:                   row.origin_airport_icao || row.origin_airport_iata || row.origin || row.origin_iata || '----',
    origin_airport_name:      row.origin_airport_name || row.origin_name || null,
    origin_country_code:      row.origin_country_code || row.origin_country || null,
    destination:              row.destination_airport_icao || row.destination_airport_iata || row.destination || row.destination_iata || '----',
    destination_airport_name: row.destination_airport_name || row.destination_name || null,
    destination_country_code: row.destination_country_code || row.destination_country || null,

    // Time
    lastSeen,

    // SVG coordinate space (0-100)
    position: [x, y],
    path:     svgPath,

    // Real GPS for Leaflet
    latLon:    [lat, lon],
    pathLatLon: pathLatLon.length ? pathLatLon : [[lat, lon]],

    // OverviewTab detail fields
    registration:     row.registration,
    registered_owner: row.registered_owner,
    operator_code:    row.operator_code,
    manufacturer:     row.manufacturer,
    aircraft_model:   row.aircraft_model,
    in_inner_zone:    row.in_inner_zone || false,
    in_restricted_zone: row.in_restricted_zone || false,
    border_proximity_km: row.border_proximity_km,
    border_closing_speed: row.border_closing_speed,
    emergency:        row.emergency,
    wind_direction:   row.wind_direction,
    wind_speed:       row.wind_speed,
    oat:              row.oat,
    category:         row.category,
    reg_country:      row.reg_country,
    is_country_predicted: row.is_country_predicted || false,

    // Full raw row — OverviewTab reads raw.tas, raw.mach, raw.icao_type_code, etc.
    raw: row,
  };
}
