import React, { useState, useEffect, useMemo } from 'react';
import { useTheme } from '../../../context/ThemeContext';
import { useFlight } from '../../../context/FlightContext';
import { api } from '../../../lib/api';
import { ADSB_API_BASE, adsbAuthHeaders } from '../../../apiBase';
import AircraftPhoto from '../../AircraftPhoto';
import PlaneIcon from '../../ui/PlaneIcon';
import VerifyAircraftModal from '../../VerifyAircraftModal';
import { formatTime } from '../../../../../../lib/dateFormat'
import { isPlaceholder, formatType, normalizeKey, prettyValue, borderDistanceKm } from '../../../lib/displayFormat';

// Session cache for finalized routes so refreshing or switching tabs preserves predicted airports
const ROUTE_CACHE_KEY = 'adsb_finalized_routes_v1';
function getPreservedRoute(hex) {
  if (!hex) return null;
  try {
    const raw = sessionStorage.getItem(ROUTE_CACHE_KEY);
    const map = raw ? JSON.parse(raw) : {};
    return map[String(hex).toUpperCase()] || null;
  } catch {
    return null;
  }
}
function savePreservedRoute(hex, data) {
  if (!hex) return;
  try {
    const raw = sessionStorage.getItem(ROUTE_CACHE_KEY);
    const map = raw ? JSON.parse(raw) : {};
    map[String(hex).toUpperCase()] = { ...(map[String(hex).toUpperCase()] || {}), ...data };
    sessionStorage.setItem(ROUTE_CACHE_KEY, JSON.stringify(map));
  } catch {}
}

function formatCoord(coord) {
  if (!coord || coord.lat == null || coord.lon == null) return '—';
  const lat = Number(coord.lat);
  const lon = Number(coord.lon);
  if (!Number.isFinite(lat) || !Number.isFinite(lon)) return '—';
  const latDir = lat >= 0 ? 'N' : 'S';
  const lonDir = lon >= 0 ? 'E' : 'W';
  return `${Math.abs(lat).toFixed(4)}°${latDir}, ${Math.abs(lon).toFixed(4)}°${lonDir}`;
}

function StatCard({ label, value, sub, isDark, highlight }) {
  return (
    <div className="p-2.5 rounded border"
      style={{ backgroundColor: isDark ? '#1c1c1c' : '#ffffff', borderColor: isDark ? '#333333' : '#e4e4e7' }}>
      <div className="text-[8px] font-display tracking-wider mb-1" style={{ color: isDark ? '#555555' : '#aaaaaa' }}>
        {label}
      </div>
      <div className="text-xs font-display font-bold" style={{ color: highlight || (isDark ? '#ffffff' : '#18181b') }}>
        {value ?? '—'}
      </div>
      {sub && <div className="text-[9px] mt-0.5" style={{ color: isDark ? '#555' : '#aaa' }}>{sub}</div>}
    </div>
  );
}

function Row({ label, value, isDark }) {
  const displayValue = (value != null && String(value).trim() && !isPlaceholder(value)) ? value : '—';
  return (
    <div className="flex items-baseline justify-between py-1.5 border-b"
      style={{ borderColor: isDark ? '#222' : '#f0f0f0' }}>
      <span className="text-[9px] font-display tracking-wider flex-shrink-0 mr-3"
        style={{ color: isDark ? '#555' : '#aaa' }}>{label}</span>
      <span className="text-[11px] font-medium text-right truncate max-w-[180px]"
        style={{ color: isDark ? '#d4d4d8' : '#18181b' }}>{displayValue}</span>
    </div>
  );
}

export default function OverviewTab({ flight }) {
  const { isDark } = useTheme();
  const { updateFlight, selectedPath } = useFlight();
  const raw = flight.raw || {};

  const [borderEvents, setBorderEvents] = useState([]);
  const [loadingEvents, setLoadingEvents] = useState(false);
  const [eventsError, setEventsError] = useState(null);
  const [isVerifyModalOpen, setIsVerifyModalOpen] = useState(false);
  const [showAllFields, setShowAllFields] = useState(false);
  const [resolvedNames, setResolvedNames] = useState({});
  const [verificationStatus, setVerificationStatus] = useState(null);

  const flightHex = flight?.hex ? String(flight.hex).toUpperCase() : null;

  useEffect(() => {
    let active = true;
    if (!flightHex) {
      setVerificationStatus(null);
      return;
    }
    const checkVerificationStatus = async () => {
      try {
        const res = await fetch(`${ADSB_API_BASE}/aircraft/registry/verification-status/${flightHex}`, {
          headers: adsbAuthHeaders()
        });
        if (res.ok && active) {
          const data = await res.json();
          setVerificationStatus(data);
        }
      } catch (err) {
        console.error("Verification status check error:", err);
      }
    };
    checkVerificationStatus();
    return () => { active = false; };
  }, [flightHex]);
  const [predictedRoute, setPredictedRoute] = useState(() => getPreservedRoute(flightHex));

  // Determine start & end coordinate bounds (from trajectory path or telemetry fixes)
  const startCoord = useMemo(() => {
    if (Array.isArray(selectedPath) && selectedPath.length > 0) {
      const p0 = selectedPath[0];
      const lat = p0.lat ?? p0.latitude;
      const lon = p0.lon ?? p0.longitude;
      if (lat != null && lon != null && Number.isFinite(Number(lat)) && Number.isFinite(Number(lon))) {
        return { lat: Number(lat), lon: Number(lon) };
      }
    }
    const lat = flight.first_lat ?? raw.first_lat ?? flight.start_lat ?? raw.start_lat ?? flight.lat ?? raw.lat;
    const lon = flight.first_lon ?? raw.first_lon ?? flight.start_lon ?? raw.start_lon ?? flight.lon ?? raw.lon;
    if (lat != null && lon != null && Number.isFinite(Number(lat)) && Number.isFinite(Number(lon))) {
      return { lat: Number(lat), lon: Number(lon) };
    }
    return null;
  }, [selectedPath, flight.first_lat, flight.first_lon, flight.start_lat, flight.lat, flight.lon, raw.first_lat, raw.first_lon, raw.start_lat, raw.lat, raw.lon]);

  const endCoord = useMemo(() => {
    if (Array.isArray(selectedPath) && selectedPath.length > 0) {
      const pEnd = selectedPath[selectedPath.length - 1];
      const lat = pEnd.lat ?? pEnd.latitude;
      const lon = pEnd.lon ?? pEnd.longitude;
      if (lat != null && lon != null && Number.isFinite(Number(lat)) && Number.isFinite(Number(lon))) {
        return { lat: Number(lat), lon: Number(lon) };
      }
    }
    const lat = flight.last_lat ?? raw.last_lat ?? flight.end_lat ?? raw.end_lat ?? flight.lat ?? raw.lat;
    const lon = flight.last_lon ?? raw.last_lon ?? flight.end_lon ?? raw.end_lon ?? flight.lon ?? raw.lon;
    if (lat != null && lon != null && Number.isFinite(Number(lat)) && Number.isFinite(Number(lon))) {
      return { lat: Number(lat), lon: Number(lon) };
    }
    return null;
  }, [selectedPath, flight.last_lat, flight.last_lon, flight.end_lat, flight.lat, flight.lon, raw.last_lat, raw.last_lon, raw.end_lat, raw.lat, raw.lon]);

  // Airport resolution & route preservation across reloads and history switches
  useEffect(() => {
    if (!flightHex) return;
    const cached = getPreservedRoute(flightHex);
    if (cached) {
      setPredictedRoute(cached);
    }

    const origCode = (flight.origin && flight.origin !== '----') ? flight.origin : (raw.origin || raw.origin_airport_icao || raw.origin_airport_iata || raw.from_iata);
    const origName = flight.origin_airport_name || raw.origin_airport_name || raw.origin_name;
    const hasOrigTelemetry = Boolean(origCode || origName);

    const destCode = (flight.destination && flight.destination !== '----') ? flight.destination : (raw.destination || raw.destination_airport_icao || raw.destination_airport_iata || raw.to_iata);
    const destName = flight.destination_airport_name || raw.destination_airport_name || raw.destination_name;
    const hasDestTelemetry = Boolean(destCode || destName);

    // If telemetry provided origin & destination, preserve them
    if (hasOrigTelemetry && hasDestTelemetry) {
      const updates = {
        dep_airport: origName || (origCode ? (resolvedNames[origCode] || origCode) : null),
        arr_airport: destName || (destCode ? (resolvedNames[destCode] || destCode) : null),
        dep_is_predicted: false,
        arr_is_predicted: false,
        orig_country: flight.origin_country_code || flight.origin_country || raw.origin_country || cached?.orig_country,
        dest_country: flight.destination_country_code || flight.destination_country || raw.destination_country || cached?.dest_country,
      };
      savePreservedRoute(flightHex, updates);
      setPredictedRoute(prev => ({ ...prev, ...updates }));
      return;
    }

    const needDep = !hasOrigTelemetry && !cached?.dep_airport && startCoord;
    const needArr = !hasDestTelemetry && !cached?.arr_airport && endCoord;

    if (!needDep && !needArr) {
      if (hasOrigTelemetry || hasDestTelemetry) {
        const updates = {
          ...(hasOrigTelemetry ? { dep_airport: origName || (origCode ? (resolvedNames[origCode] || origCode) : null), dep_is_predicted: false } : {}),
          ...(hasDestTelemetry ? { arr_airport: destName || (destCode ? (resolvedNames[destCode] || destCode) : null), arr_is_predicted: false } : {}),
          orig_country: flight.origin_country_code || flight.origin_country || raw.origin_country || cached?.orig_country,
          dest_country: flight.destination_country_code || flight.destination_country || raw.destination_country || cached?.dest_country,
        };
        savePreservedRoute(flightHex, updates);
        setPredictedRoute(prev => ({ ...prev, ...updates }));
      }
      return;
    }

    const points = [];
    if (needDep && startCoord) points.push({ id: 'dep', lat: startCoord.lat, lon: startCoord.lon });
    if (needArr && endCoord) points.push({ id: 'arr', lat: endCoord.lat, lon: endCoord.lon });

    if (points.length === 0) return;

    let active = true;
    api.airports.batchNearest(points)
      .then(results => {
        if (!active || !Array.isArray(results)) return;
        const updates = {};
        results.forEach(res => {
          if (!res.airport) return;
          const ap = res.airport;
          const code = (ap.iata && ap.icao) ? `${ap.iata}/${ap.icao}` : (ap.iata || ap.icao || '');
          const label = code ? `${ap.name} (${code})` : ap.name;
          if (res.id === 'dep') {
            updates.dep_airport = label;
            updates.dep_is_predicted = true;
            if (ap.country) updates.orig_country = ap.country;
          } else if (res.id === 'arr') {
            updates.arr_airport = label;
            updates.arr_is_predicted = true;
            if (ap.country) updates.dest_country = ap.country;
          }
        });
        if (Object.keys(updates).length > 0) {
          savePreservedRoute(flightHex, updates);
          setPredictedRoute(prev => ({ ...prev, ...updates }));
        }
      })
      .catch(err => {
        console.warn('[OverviewTab] batchNearest resolution error:', err);
      });

    return () => { active = false; };
  }, [flightHex, flight.origin, flight.destination, flight.origin_airport_name, flight.destination_airport_name, raw, resolvedNames, startCoord, endCoord]);

  useEffect(() => {
    const toResolve = [];
    const origCode = (flight.origin && flight.origin !== '----') ? flight.origin : (raw.origin || raw.origin_airport_icao || raw.origin_airport_iata || raw.from_iata);
    const destCode = (flight.destination && flight.destination !== '----') ? flight.destination : (raw.destination || raw.destination_airport_icao || raw.destination_airport_iata || raw.to_iata);
    const origName = flight.origin_airport_name || raw.origin_airport_name || raw.origin_name;
    const destName = flight.destination_airport_name || raw.destination_airport_name || raw.destination_name;

    if (origCode && (!origName || origName === '----' || origName === origCode) && !resolvedNames[origCode]) {
      toResolve.push(origCode);
    }
    if (destCode && (!destName || destName === '----' || destName === destCode) && !resolvedNames[destCode]) {
      toResolve.push(destCode);
    }

    if (!toResolve.length) return;

    let active = true;
    (async () => {
      for (const code of toResolve) {
        try {
          const res = await fetch(`${ADSB_API_BASE}/airports/search?q=${encodeURIComponent(code)}`, { headers: adsbAuthHeaders() });
          if (!res.ok) continue;
          const data = await res.json();
          const cleanCode = String(code).toUpperCase().trim();
          const match = Array.isArray(data) ? (data.find(a => String(a.ident || '').toUpperCase() === cleanCode || String(a.iata_code || '').toUpperCase() === cleanCode) || data[0]) : null;
          if (match && match.name && active) {
            setResolvedNames(prev => ({ ...prev, [code]: match.name }));
          }
        } catch {
          // ignore lookup errors
        }
      }
    })();

    return () => { active = false; };
  }, [flight.origin, flight.destination, flight.origin_airport_name, flight.destination_airport_name, raw]);


  useEffect(() => {
    setEventsError(null);
    if (!flight?.hex) {
      setBorderEvents([]);
      setLoadingEvents(false);
      return;
    }
    let active = true;
    setLoadingEvents(true);
    setBorderEvents([]);
    api.borderZones.getEvents(null, flight.hex)
      .then(data => {
        if (!active) return;
        if (Array.isArray(data)) setBorderEvents(data);
        else { setBorderEvents([]); setEventsError('Unexpected response while loading border history'); }
      })
      .catch(err => {
        if (!active) return;
        setBorderEvents([]);
        setEventsError(err?.message || 'Failed to load border history');
      })
      .finally(() => { if (active) setLoadingEvents(false); });
    return () => { active = false; };
  }, [flight?.hex]);

  const altBaro = raw.alt_baro != null && raw.alt_baro !== 'ground' ? `${parseFloat(raw.alt_baro).toLocaleString()} ft` : 'GND';
  const altGeom = raw.alt_geom != null ? `${raw.alt_geom.toLocaleString()} ft` : '—';
  const altDisplay = `Baro: ${altBaro}`;
  
  const vsSign     = flight.vertical_rate > 0 ? '↑' : flight.vertical_rate < 0 ? '↓' : '→';
  const vsColor    = flight.vertical_rate > 200 ? '#4ade80' : flight.vertical_rate < -200 ? '#f87171' : undefined;
  const vsDisplay  = `${vsSign} ${Math.abs(Math.round(flight.vertical_rate))} fpm`;
  const altSub = `GNSS: ${altGeom} · ${vsDisplay}`;

  const speedDisplay = `${flight.speed} kts (GS)`;
  const speedSubParts = [];
  if (raw.tas) speedSubParts.push(`TAS ${Math.round(raw.tas)}k`);
  if (raw.mach) speedSubParts.push(`M${raw.mach.toFixed(2)}`);
  const speedSub = speedSubParts.length > 0 ? speedSubParts.join(' · ') : '—';

  const surface      = isDark ? '#1c1c1c' : '#ffffff';
  const border       = isDark ? '#333333' : '#e4e4e7';
  const textMuted    = isDark ? '#555555' : '#aaaaaa';
  const textPrimary  = isDark ? '#ffffff'  : '#18181b';
  const textSecondary = isDark ? '#a1a1aa' : '#71717a';
  const borderDistKm = borderDistanceKm(raw.border_proximity_km ?? flight.border_proximity_km);

  let borderDistDisplay = '—';
  if (borderDistKm != null && Number.isFinite(Number(borderDistKm))) borderDistDisplay = `${Math.round(Number(borderDistKm))} km`;

  // Monitored Zone calculation
  const zone = raw.border_zone ? String(raw.border_zone).toUpperCase().trim() : 'UNKNOWN';

  // Nearest Border Region
  let borderCountry = raw.nearest_border_country;
  if (!borderCountry || borderCountry === 'Unknown' || borderCountry === '----') borderCountry = 'UNKNOWN';

  const closingSpeedVal = raw.border_closing_speed || 0.0;
  const zoneEnteredStr = raw.zone_entered_at 
    ? formatTime(raw.zone_entered_at, undefined, { seconds: true }) 
    : '—';

  // Foreign Military Classification (YES / NO / UNKNOWN)
  let foreignMilDisplay = 'UNKNOWN';
  let foreignMilColor = undefined;

  if (raw.is_foreign_military === true) {
    foreignMilDisplay = '🚨 YES (FOREIGN MILITARY)';
    foreignMilColor = '#ef4444';
  } else if (raw.is_foreign_military === false) {
    foreignMilDisplay = 'NO (Not identified as foreign military)';
  } else {
    foreignMilColor = '#f59e0b';
  }


  return (
    <div className="flex flex-col gap-3">

      {/* Emergency / Zone banners */}
      {flight.emergency && !['none','normal',''].includes(flight.emergency) && (
        <div className="px-3 py-2 rounded border text-[10px] font-display tracking-wide anomaly-blink"
          style={{ backgroundColor: 'rgba(239,68,68,0.08)', borderColor: 'rgba(239,68,68,0.3)', color: '#f87171' }}>
          ⚠ EMERGENCY: {flight.emergency.toUpperCase()}
        </div>
      )}
      {/* Core flight stats */}
      <div className="grid grid-cols-2 gap-2">
        <StatCard label="ALTITUDE" value={altDisplay} sub={altSub} isDark={isDark} highlight={vsColor} />
        <StatCard label="SPEED Profile" value={speedDisplay} sub={speedSub} isDark={isDark} />
        <StatCard label="HEADING" value={`${flight.heading}° T`}
          sub={raw.mag_heading ? `Mag ${Math.round(raw.mag_heading)}°` : undefined}
          isDark={isDark} />
        <StatCard label="SQUAWK" value={flight.squawk || '----'}
          sub={flight.squawk === '7700' ? 'GENERAL EMERG' : flight.squawk === '7600' ? 'COMMS LOSS' : flight.squawk === '7500' ? 'HIJACK' : undefined}
          highlight={['7700','7600','7500'].includes(flight.squawk) ? '#f87171' : undefined}
          isDark={isDark} />
      </div>

      {/* Aircraft identity */}
      <AircraftPhoto flight={flight} />
      <div className="rounded border overflow-hidden" style={{ borderColor: border }}>
        <div className="flex items-center justify-between px-3 py-2 text-[8px] font-display tracking-[0.15em]"
          style={{ backgroundColor: isDark ? '#111' : '#f8fafc', color: textMuted, borderBottom: `1px solid ${border}` }}>
          <span>AIRCRAFT IDENTITY</span>
          <div className="flex items-center gap-1.5">
            {verificationStatus?.has_pending ? (
              <span className="px-1.5 py-0.5 rounded text-[8.5px] font-semibold flex items-center gap-1 bg-amber-500/20 text-amber-400 border border-amber-500/40 animate-pulse"
                title={`Verification pending admin approval (submitted by ${verificationStatus.pending_request?.submitted_by_username || 'user'})`}>
                ⏳ Pending ({verificationStatus.pending_request?.submitted_by_username || 'Operator'})
              </span>
            ) : verificationStatus?.is_verified ? (
              <span className="px-1.5 py-0.5 rounded text-[8.5px] font-semibold flex items-center gap-1 bg-emerald-500/20 text-emerald-400 border border-emerald-500/30"
                title={`Master Registry verified & approved by ${verificationStatus.verified_record?.verified_by || 'Admin'}`}>
                🛡️ Verified
              </span>
            ) : null}
            <button
              onClick={() => setIsVerifyModalOpen(true)}
              className="px-2 py-0.5 rounded text-[9.5px] font-semibold flex items-center gap-1 transition-all bg-blue-500/10 hover:bg-blue-500/20 text-blue-400 border border-blue-500/30"
              title="Verify or correct metadata in Master Registry"
            >
              <span>✏️</span> Verify / Edit
            </button>
          </div>
        </div>
        <div className="px-3 py-1" style={{ backgroundColor: surface }}>
          {(() => {
            const category = flight.aircraft_category || raw.aircraft_category || flight.category || raw.category || '';
            const catKey = isPlaceholder(category) ? '' : String(category).trim().toLowerCase();
            // Drop values that merely repeat the category ("military" as model / type / ICAO type).
            const distinct = (v) => (isPlaceholder(v) || normalizeKey(v) === normalizeKey(catKey)) ? null : v;
            const rawType = flight.aircraft_type || raw.aircraft_type || flight.aircraft_code || raw.aircraft_code || flight.type || raw.type || '';
            const rc = flight.reg_country || raw.reg_country || flight.origin_country || raw.origin_country || flight.country || raw.country;
            const isUserVer = raw.is_user_verified || raw.source === 'user_verified';
            const isPred = !isUserVer && (flight.is_country_predicted || raw.is_country_predicted || (typeof rc === 'string' && rc.toLowerCase().includes('(predicted)')));
            const rcDisplay = rc ? String(rc).replace(/ \(predicted\)/i, '').trim() : null;
            const hasCountry = !isPlaceholder(rcDisplay);
            const subCat = flight.aircraft_subcategory || raw.aircraft_subcategory || flight.sub_category || raw.sub_category || '';
            const rows = [
              { label: 'CALLSIGN', value: flight.callsign },
              { label: 'HEX ICAO', value: flight.hex },
              { label: 'REGISTRATION', value: flight.registration || raw.registration },
              { label: 'CATEGORY', value: isPlaceholder(category) ? null : formatType(category).toUpperCase() },
              { label: 'SUB-CATEGORY', value: isPlaceholder(subCat) ? null : formatType(subCat).toUpperCase() },
              { label: 'AIRCRAFT TYPE', value: isPlaceholder(distinct(rawType)) ? null : formatType(rawType).toUpperCase() },
              { label: 'MODEL', value: (() => { const v = distinct(flight.aircraft_model || raw.aircraft_model || flight.model || raw.model); return (!v || normalizeKey(v) === normalizeKey(rawType)) ? null : prettyValue(v); })() },
              { label: 'MANUFACTURER', value: flight.manufacturer || raw.manufacturer || flight.aircraft_description || raw.aircraft_description },
              { label: 'ICAO TYPE', value: (() => { const v = distinct(flight.icao_type_code || raw.icao_type_code || flight.aircraft_type || raw.aircraft_type); return (!v || normalizeKey(v) === normalizeKey(rawType)) ? null : formatType(v).toUpperCase(); })() },
              {
                label: 'REG COUNTRY',
                value: hasCountry ? rcDisplay : null,
                node: hasCountry && (
                  <div key="REG COUNTRY" className="flex items-baseline justify-between py-1.5 border-b"
                    style={{ borderColor: isDark ? '#222' : '#f0f0f0' }}>
                    <span className="text-[9px] font-display tracking-wider flex-shrink-0 mr-3"
                      style={{ color: isDark ? '#555' : '#aaa' }}>REG COUNTRY</span>
                    <div className="flex items-center gap-1.5 text-right">
                      <span className="text-[11px] font-medium truncate max-w-[130px]"
                        style={{ color: isDark ? '#d4d4d8' : '#18181b' }}>{rcDisplay}</span>
                      {isUserVer ? (
                        <span className="text-[8.5px] px-1.5 py-0.5 rounded bg-emerald-500/20 text-emerald-400 border border-emerald-500/30 font-semibold" title="Verified by intelligence operator in Master Registry">
                          🛡️ Verified
                        </span>
                      ) : isPred ? (
                        <span className="text-[9px] text-amber-400 font-mono" title="Heuristic prediction (Click Verify to confirm)">
                          (predicted)
                        </span>
                      ) : (
                        <span className="text-[8.5px] px-1.5 py-0.5 rounded bg-blue-500/20 text-blue-400 border border-blue-500/30 font-semibold" title="Official ICAO / Data Source Verified Match">
                          ✓ Confirmed
                        </span>
                      )}
                    </div>
                  </div>
                ),
              },
              { label: 'OWNER', value: flight.registered_owner || raw.registered_owner || flight.owner || raw.owner || flight.airline_name || raw.operating_as },
              { label: 'OPERATOR', value: flight.operator_code || raw.operator_code || flight.operating_as || raw.operating_as || flight.registered_owner || raw.registered_owner || flight.airline_name },
            ].map(r => ({ ...r, empty: isPlaceholder(r.value) || !String(r.value).trim() }));
            const emptyCount = rows.filter(r => r.empty).length;
            return (
              <>
                {rows.filter(r => !r.empty || showAllFields).map(r => (
                  r.node || <Row key={r.label} label={r.label} value={r.value} isDark={isDark} />
                ))}
                {emptyCount > 0 && (
                  <button
                    type="button"
                    onClick={() => setShowAllFields(v => !v)}
                    className="w-full text-left py-1.5 text-[9px] font-display tracking-wider text-blue-400 hover:text-blue-300"
                  >
                    {showAllFields ? 'Hide empty fields' : `Show all fields (${emptyCount})`}
                  </button>
                )}
              </>
            );
          })()}
          <div className="pb-1" />
        </div>
      </div>


      {/* Platform Sources Callsigns */}
      {(() => {
        const srcCs = flight.source_callsigns || raw.source_callsigns || {};
        const fr24Cs = srcCs.fr24 || (raw.last_seen_source === 'FR24' ? flight.callsign : null);
        const adsbCs = srcCs.adsb_lol || srcCs.airplanes_live || (raw.last_seen_source?.includes('ADS-B') ? flight.callsign : null);
        const openskyCs = srcCs.opensky || (raw.last_seen_source === 'OpenSky' ? flight.callsign : null);

        if (fr24Cs || adsbCs || openskyCs) {
          return (
            <div className="rounded border overflow-hidden" style={{ borderColor: border }}>
              <div className="px-3 py-1.5 text-[8px] font-display tracking-[0.15em]"
                style={{ backgroundColor: isDark ? '#111' : '#f8fafc', color: textMuted, borderBottom: `1px solid ${border}` }}>
                DATA SOURCE CALLSIGNS
              </div>
              <div className="px-3 py-1" style={{ backgroundColor: surface }}>
                {fr24Cs && <Row label="FR24 CALLSIGN" value={fr24Cs} isDark={isDark} />}
                {adsbCs && <Row label="ADS-B CALLSIGN" value={adsbCs} isDark={isDark} />}
                {openskyCs && <Row label="OPENSKY CALLSIGN" value={openskyCs} isDark={isDark} />}
              </div>
            </div>
          );
        }
        return null;
      })()}



      {/* Route */}
      <div className="rounded border overflow-hidden" style={{ borderColor: border }}>
        <div className="px-3 py-2 text-[8px] font-display tracking-[0.15em] flex items-center justify-between"
          style={{ backgroundColor: isDark ? '#111' : '#f8fafc', color: textMuted, borderBottom: `1px solid ${border}` }}>
          <span>FLIGHT ROUTE</span>
        </div>
        <div className="p-3 flex flex-col gap-2.5" style={{ backgroundColor: surface }}>
          {(() => {
            let origCode = (flight.origin && flight.origin !== '----') ? flight.origin : (raw.origin || raw.origin_airport_icao || raw.origin_airport_iata || raw.from_iata);
            if (origCode === '----') origCode = null;
            let origName = flight.origin_airport_name || raw.origin_airport_name || raw.origin_name || (origCode ? resolvedNames[origCode] : null);

            let destCode = (flight.destination && flight.destination !== '----') ? flight.destination : (raw.destination || raw.destination_airport_icao || raw.destination_airport_iata || raw.to_iata);
            if (destCode === '----') destCode = null;
            let destName = flight.destination_airport_name || raw.destination_airport_name || raw.destination_name || (destCode ? resolvedNames[destCode] : null);

            const cached = predictedRoute || getPreservedRoute(flightHex) || {};

            let depAirfield = origName || (origCode ? `${origCode}` : null) || cached.dep_airport || '—';
            let depIsPredicted = !origName && !origCode && (cached.dep_is_predicted || Boolean(cached.dep_airport));

            let arrAirfield = destName || (destCode ? `${destCode}` : null) || cached.arr_airport || '—';
            let arrIsPredicted = !destName && !destCode && (cached.arr_is_predicted || Boolean(cached.arr_airport));

            // Tier 2: Coordinates
            const startStr = formatCoord(startCoord);
            const endStr = formatCoord(endCoord);

            // Tier 3: Countries
            let origCountry = flight.origin_country_code || flight.origin_country || raw.origin_country_code || raw.origin_country || cached.orig_country;
            let destCountry = flight.destination_country_code || flight.destination_country || raw.destination_country_code || raw.destination_country || cached.dest_country;

            if (origCountry === '----' || origCountry === 'Unknown') origCountry = cached.orig_country || null;
            if (destCountry === '----' || destCountry === 'Unknown') destCountry = cached.dest_country || null;

            const origCountryPredicted = !flight.origin_country_code && !raw.origin_country_code && Boolean(cached.orig_country);
            const destCountryPredicted = !flight.destination_country_code && !raw.destination_country_code && Boolean(cached.dest_country);

            return (
              <>
                {/* Tier 1: Departure & Arrival Airfields */}
                <div className="flex items-center gap-2">
                  <div className="text-center min-w-[90px] max-w-[145px] flex-1">
                    <div className="text-[7.5px] font-display uppercase tracking-wider text-slate-400 mb-0.5">
                      DEPARTURE AIRFIELD
                    </div>
                    <div className="font-display font-bold text-xs leading-snug line-clamp-2" style={{ color: textPrimary }} title={depAirfield}>
                      {depAirfield}
                    </div>
                    {depIsPredicted && depAirfield !== '—' && (
                      <div className="text-[7.5px] font-mono text-amber-400/90 mt-0.5">
                        (predicted)
                      </div>
                    )}
                  </div>

                  <div className="flex-1 flex items-center gap-1 min-w-[30px]">
                    <div className="flex-1 h-px" style={{ backgroundColor: border }} />
                    <PlaneIcon size={12} color={flight.color || '#38bdf8'} heading={0} />
                    <div className="flex-1 h-px" style={{ backgroundColor: border }} />
                  </div>

                  <div className="text-center min-w-[90px] max-w-[145px] flex-1">
                    <div className="text-[7.5px] font-display uppercase tracking-wider text-slate-400 mb-0.5">
                      ARRIVAL AIRFIELD
                    </div>
                    <div className="font-display font-bold text-xs leading-snug line-clamp-2" style={{ color: textPrimary }} title={arrAirfield}>
                      {arrAirfield}
                    </div>
                    {arrIsPredicted && arrAirfield !== '—' && (
                      <div className="text-[7.5px] font-mono text-amber-400/90 mt-0.5">
                        (predicted)
                      </div>
                    )}
                  </div>
                </div>

                {/* Tier 2: Start & End Coordinates */}
                <div className="flex items-center justify-between px-2 py-1 rounded text-[9px] font-mono"
                  style={{ backgroundColor: isDark ? 'rgba(0,0,0,0.3)' : '#f1f5f9', color: isDark ? '#94a3b8' : '#475569', border: `1px solid ${border}` }}>
                  <div className="flex items-center gap-1 truncate max-w-[46%]">
                    <span className="text-[7.5px] uppercase font-display text-slate-500 font-semibold">START:</span>
                    <span className="truncate" title={startStr}>{startStr}</span>
                  </div>
                  <span className="text-slate-500 font-bold px-1">➔</span>
                  <div className="flex items-center gap-1 truncate max-w-[46%] justify-end">
                    <span className="text-[7.5px] uppercase font-display text-slate-500 font-semibold">END:</span>
                    <span className="truncate" title={endStr}>{endStr}</span>
                  </div>
                </div>

                {/* Tier 3: Origin & Destination Country */}
                <div className="flex items-center justify-between px-1 text-[9px] font-display">
                  <div className="flex items-center gap-1 truncate max-w-[48%]">
                    <span className="text-[7.5px] text-slate-500 uppercase">ORIGIN COUNTRY:</span>
                    <span className="font-semibold text-blue-400 truncate" title={origCountry || '—'}>
                      {origCountry || '—'}
                    </span>
                    {origCountryPredicted && <span className="text-[7.5px] text-amber-400/75">(predicted)</span>}
                  </div>
                  <span className="text-slate-500 text-[8px] px-1">→</span>
                  <div className="flex items-center gap-1 truncate max-w-[48%] justify-end">
                    <span className="text-[7.5px] text-slate-500 uppercase">DEST COUNTRY:</span>
                    <span className="font-semibold text-blue-400 truncate text-right" title={destCountry || '—'}>
                      {destCountry || '—'}
                    </span>
                    {destCountryPredicted && <span className="text-[7.5px] text-amber-400/75">(predicted)</span>}
                  </div>
                </div>
              </>
            );
          })()}
        </div>
      </div>

      {/* Navigation intent */}
      {(raw.target_altitude || raw.target_heading || raw.nav_modes) && (
        <div className="rounded border overflow-hidden" style={{ borderColor: border }}>
          <div className="px-3 py-2 text-[8px] font-display tracking-[0.15em]"
            style={{ backgroundColor: isDark ? '#111' : '#f8fafc', color: textMuted, borderBottom: `1px solid ${border}` }}>
            NAVIGATION
          </div>
          <div className="px-3 py-1" style={{ backgroundColor: surface }}>
            <Row label="TARGET ALT"  value={raw.target_altitude  ? `${raw.target_altitude.toLocaleString()} ft` : null} isDark={isDark} />
            <Row label="TARGET HDG"  value={raw.target_heading   ? `${Math.round(raw.target_heading)}°`         : null} isDark={isDark} />
            <Row label="NAV MODES"   value={raw.nav_modes}                                                               isDark={isDark} />
            <div className="pb-1" />
          </div>
        </div>
      )}

      {/* Environmental */}
      {(flight.wind_direction != null || flight.wind_speed != null || flight.oat != null) && (
        <div className="grid grid-cols-3 gap-2">
          {flight.wind_direction != null && <StatCard label="WIND DIR"  value={`${Math.round(flight.wind_direction)}°`}  isDark={isDark} />}
          {flight.wind_speed     != null && <StatCard label="WIND SPD"  value={`${Math.round(flight.wind_speed)} kts`}   isDark={isDark} />}
          {flight.oat            != null && <StatCard label="OAT"       value={`${Math.round(flight.oat)}°C`}            isDark={isDark} />}
        </div>
      )}

      {/* Border Events History Timeline (NEW) */}
      <div className="rounded border overflow-hidden" style={{ borderColor: border }}>
        <div className="px-3 py-2 text-[8px] font-display tracking-[0.15em]"
          style={{ backgroundColor: isDark ? '#111' : '#f8fafc', color: textMuted, borderBottom: `1px solid ${border}` }}>
          SURVEILLANCE INCIDENT HISTORY
        </div>
        <div className="px-3 py-3 space-y-2.5 max-h-48 overflow-y-auto custom-scrollbar" style={{ backgroundColor: surface }}>
          {loadingEvents && (
            <div className="text-[10px] text-center py-4" style={{ color: textMuted }}>
              Loading history...
            </div>
          )}
          {!loadingEvents && eventsError && (
            <div className="text-[10px] p-2 rounded border"
              style={{ backgroundColor: 'rgba(239,68,68,0.08)', borderColor: 'rgba(239,68,68,0.3)', color: '#f87171' }}>
              ⚠ {eventsError}
            </div>
          )}
          {!loadingEvents && !eventsError && borderEvents.length === 0 && (
            <div className="text-[10px] text-center py-4 opacity-50" style={{ color: textMuted }}>
              No recorded border zone crossings.
            </div>
          )}
          {!loadingEvents && borderEvents.map(ev => {
            const entryStr = formatTime(ev.entered_at, undefined, { seconds: true });
            const exitStr = ev.exited_at 
              ? formatTime(ev.exited_at, undefined, { seconds: true }) 
              : 'Active';
            
            let badgeColor = '#f59e0b';
            let badgeBg = 'rgba(245,158,11,0.1)';
            if (ev.zone === 'INNER' || ev.zone === 'BREACH') {
              badgeColor = '#ef4444';
              badgeBg = 'rgba(239,68,68,0.1)';
            }
            
            return (
              <div key={ev.id} className="flex items-start gap-3 text-[11px] leading-tight border-b pb-2 last:border-b-0 last:pb-0"
                style={{ borderColor: border }}>
                <span className="px-1.5 py-0.5 rounded text-[8.5px] font-display font-black tracking-widest uppercase flex-shrink-0"
                  style={{ backgroundColor: badgeBg, color: badgeColor }}>
                  {ev.zone}
                </span>
                <div className="flex-1 min-w-0">
                  <div className="font-bold" style={{ color: textPrimary }}>
                    {ev.zone} Crossing · {ev.distance_km} km
                  </div>
                  <div className="text-[9px] mt-0.5" style={{ color: textSecondary }}>
                    In: {entryStr} · Out: {exitStr}
                  </div>
                  {ev.resolution_notes && (
                    <div className="text-[9.5px] mt-1 italic opacity-75 font-medium leading-normal" style={{ color: textMuted }}>
                      Note: {ev.resolution_notes}
                    </div>
                  )}
                </div>
              </div>
            );
          })}
        </div>
      </div>

      <div className="text-[9px] font-display pt-1" style={{ color: textMuted }}>
        LAST UPDATE &nbsp;{flight.lastSeen}
      </div>

      <VerifyAircraftModal
        isOpen={isVerifyModalOpen}
        onClose={() => setIsVerifyModalOpen(false)}
        flight={flight}
        onVerified={(updatedData) => {
          if (updatedData) {
            const changes = { raw: { ...updatedData, is_user_verified: true } };
            if (updatedData.reg_country) {
              changes.reg_country = updatedData.reg_country;
              changes.is_country_predicted = false;
            }
            if (updatedData.aircraft_model) changes.aircraft_model = updatedData.aircraft_model;
            if (updatedData.manufacturer) changes.manufacturer = updatedData.manufacturer;
            if (updatedData.registered_owner) changes.registered_owner = updatedData.registered_owner;
            if (updatedData.registration) changes.registration = updatedData.registration;
            if (updatedData.aircraft_category) changes.type = updatedData.aircraft_category.toLowerCase();
            updateFlight(flight.hex, changes);
          }
          if (flightHex) {
            fetch(`${ADSB_API_BASE}/aircraft/registry/verification-status/${flightHex}`, {
              headers: adsbAuthHeaders()
            })
              .then(r => r.json())
              .then(d => setVerificationStatus(d))
              .catch(() => {});
          }
        }}
      />
    </div>
  );
}
