/**
 * AircraftLayer.jsx — Native Leaflet L.marker aircraft layer
 */

import { useEffect, useRef } from 'react';
import { VIP_REGS, VIP_HEXES } from '../../lib/highInterest';
import { useMap } from 'react-leaflet';
import L from 'leaflet';
import AircraftCanvas from './AircraftCanvas';
import { wrapLonNear, unwrapLons } from '../../lib/mapWrap';
import { symbolClassOf, symbolSvg } from '../../lib/aircraftSymbols';
import { photoSlotHtml, attachPhoto } from '../../lib/aircraftPhoto';
import { getFlightStatus, isVerifiedIndianAircraft } from '../../lib/flightUtils';

function haversineM(lat1, lon1, lat2, lon2) {
  const R = 6371000;
  const dLat = (lat2 - lat1) * Math.PI / 180;
  const dLon = (lon2 - lon1) * Math.PI / 180;
  const a =
    Math.sin(dLat / 2) ** 2 +
    Math.cos((lat1 * Math.PI) / 180) *
      Math.cos((lat2 * Math.PI) / 180) *
      Math.sin(dLon / 2) ** 2;
  return R * 2 * Math.atan2(Math.sqrt(a), Math.sqrt(1 - a));
}

const ICON_NORMAL   = 22;
const ICON_SELECTED = 30;

function getFlightCategoryColor(flight) {
  if (!flight) return '#10b981';

  const raw = flight.raw || {};
  const regStr = String(flight.registration || raw.registration || '').toUpperCase().trim();
  const hexStr = (flight.hex || raw.hex || '').toLowerCase().trim();
  const isIndian = isVerifiedIndianAircraft({ ...raw, hex: flight.hex || raw.hex,
    registration: flight.registration || raw.registration || raw.reg,
    reg_country: flight.reg_country || raw.reg_country,
    is_country_predicted: flight.is_country_predicted ?? raw.is_country_predicted,
    is_user_verified: flight.is_user_verified ?? raw.is_user_verified });
  const typeStr = (flight.type || raw.aircraft_type || raw.aircraft_category || '').toLowerCase();
  const catStr = (flight.category || raw.category || '').toUpperCase();
  const isEmergency = getFlightStatus({ ...raw,
    squawk: flight.squawk || raw.squawk,
    emergency: flight.emergency || raw.emergency }) === 'anomaly';
  if (isEmergency) return '#ef4444';

  const anomType = String(raw.anomaly_type || flight.anomaly_type || '').toLowerCase();
  const anomDesc = String(raw.description || flight.description || '').toLowerCase();

  // 0. High Interest Aircraft Series (IL76) & All 26 VIP Fleet Aircraft -> RED (#ef4444)
  const modelStr = String(flight.aircraft || raw.aircraft_model || raw.model || raw.aircraft_type || '').toLowerCase();
  const isIL76Series = modelStr.includes('il76') || modelStr.includes('il-76') || modelStr.includes('ilyushin 76') || modelStr.includes('ilyushin-76');
  
  const isVIPFleet = Boolean(
    flight.is_vip || raw.is_vip ||
    VIP_HEXES.includes(hexStr) ||
    VIP_REGS.some(vr => regStr.includes(vr))
  );

  const isAirbaseAlert = Boolean(
    raw.anomaly_type === 'priority_airbase_alert' ||
    flight.anomaly_type === 'priority_airbase_alert' ||
    anomType.includes('priority_airbase') ||
    anomDesc.includes('priority airbase') ||
    raw.rule_code === 'AIR-001' ||
    flight.rule_code === 'AIR-001' ||
    (flight.anomalies && flight.anomalies.some(a => a.rule_code === 'AIR-001' || a.anomaly_type === 'priority_airbase_alert'))
  );

  const isGeofenceAlert = Boolean(
    raw.anomaly_type === 'geofence_incursion_alert' ||
    flight.anomaly_type === 'geofence_incursion_alert' ||
    anomType.includes('geofence_incursion') ||
    anomDesc.includes('geofence') ||
    raw.rule_code === 'GEO-001' ||
    flight.rule_code === 'GEO-001' ||
    (flight.anomalies && flight.anomalies.some(a => a.rule_code === 'GEO-001' || a.anomaly_type === 'geofence_incursion_alert'))
  );

  if (isIL76Series || isVIPFleet || isAirbaseAlert || isGeofenceAlert) {
    return '#ef4444'; // Red for IL-76 series, VIP fleet, Priority Airbase Alert (AIR-001), and Geofence Alert (GEO-001)
  }

  // 2. Anomaly & Alert Evaluation (MUST run BEFORE general Military check so military flights with anomalies show in RED)
  const isCriticalOrHighAlert = (
    String(flight.status || raw.status || '').toLowerCase() === 'critical' ||
    (raw.severity_level || '').toLowerCase() === 'critical' ||
    (flight.severity_level || '').toLowerCase() === 'critical' ||
    (raw.severity_level || '').toLowerCase() === 'high' ||
    (flight.severity_level || '').toLowerCase() === 'high' ||
    raw.anomaly_type === 'boundary_violation' ||
    raw.anomaly_type === 'military_cross_border' ||
    flight.anomaly_type === 'boundary_violation' ||
    flight.anomaly_type === 'military_cross_border'
  );

  const hasAnom = Boolean(
    flight.hasAnomaly || raw.has_anomaly ||
    flight.has_anomaly ||
    (flight.anomalies && flight.anomalies.length > 0) ||
    (flight.anomaly_count && flight.anomaly_count > 0) ||
    (raw.anomaly_count && raw.anomaly_count > 0) ||
    anomType ||
    String(flight.status || raw.status || '').toLowerCase() === 'anomaly' ||
    flight.is_alert || raw.is_alert || flight.is_interest || raw.is_interest ||
    isCriticalOrHighAlert
  );

  const isBoundaryAlert = ['boundary_violation', 'military_cross_border'].includes(anomType);
  // Nationality excludes only positively identified Indian boundary alerts.
  if (!(isIndian && isBoundaryAlert) && (hasAnom || isCriticalOrHighAlert)) {
    return '#ef4444';
  }

  const isMilitary = 
    typeStr === 'military' || 
    typeStr.includes('military') || 
    modelStr.includes('military') || 
    Boolean(raw.is_foreign_military || raw.is_military || flight.is_military);

  const isUAV = 
    typeStr === 'uav' || 
    typeStr.includes('uav') || 
    typeStr.includes('drone') || 
    typeStr.includes('rpas') ||
    modelStr.includes('uav') || 
    modelStr.includes('drone') || 
    catStr === 'B6' || catStr === 'B7';

  if (isMilitary || isUAV) {
    return '#f59e0b'; // Amber
  }

  return '#10b981'; // Green
}

function escapeHtml(value) {
  return String(value).replace(/[&<>"']/g, (char) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[char]);
}

function buildFlightHoverHtml(flight) {
  const raw = flight.raw || {};
  const callsign = escapeHtml(String(flight.callsign || flight.hex || raw.callsign || raw.hex || 'UNKNOWN').toUpperCase());
  const altNum = flight.altitude ?? raw.altitude;
  const alt = altNum != null ? `${Number(altNum).toLocaleString()} ft` : 'N/A';
  const spdNum = flight.velocity ?? flight.speed ?? raw.velocity ?? raw.speed;
  const spd = spdNum != null ? `${spdNum} kts` : 'N/A';
  const category = escapeHtml(String(flight.type || raw.aircraft_type || raw.category || 'unknown').toLowerCase());
  const categoryBadge = category === 'military' ? 'MIL' : category === 'uav' ? 'UAV' : category === 'private' ? 'PRIVATE' : category === 'other' ? 'OTHER' : 'UNKNOWN';
  
  const regStr = escapeHtml(String(flight.registration || raw.registration || '').toUpperCase()) || null;
  const rawRegCountry = flight.reg_country || raw.reg_country || '';
  const isPredicted = flight.is_country_predicted || raw.is_country_predicted || rawRegCountry.toLowerCase().includes('(predicted)');
  const countryPred = rawRegCountry || null;
  // Build display: strip the " (predicted)" suffix if present since we show it separately
  const countryDisplay = countryPred ? escapeHtml(String(countryPred).replace(/ \(predicted\)/i, '')) : null;
  const lat = flight.latLon ? Number(flight.latLon[0]).toFixed(4) : (flight.lat ? Number(flight.lat).toFixed(4) : null);
  const lon = flight.latLon ? Number(flight.latLon[1]).toFixed(4) : (flight.lon ? Number(flight.lon).toFixed(4) : null);
  const borderStatus = flight.border_status || raw.border_status || null;
  return `
    <div style="background-color:#181820; border-left:4px solid #f59e0b; border-radius:12px; padding:12px 14px; color:#ffffff; font-family:sans-serif; min-width:240px; box-shadow:0 10px 25px rgba(0,0,0,0.8); border-top:1px solid #282835; border-right:1px solid #282835; border-bottom:1px solid #282835;">
      <div style="display:flex; justify-content:space-between; align-items:center; margin-bottom:8px;">
        <span style="font-weight:800; font-size:16px; color:#f59e0b; letter-spacing:0.5px;">${callsign}</span>
        <div style="background:rgba(245,158,11,0.2); border:1px solid rgba(245,158,11,0.4); border-radius:6px; padding:4px 7px; display:flex; align-items:center; justify-content:center;">
          <svg width="12" height="12" viewBox="0 0 24 24" fill="#f59e0b"><path d="M21 16v-2l-8-5V3.5c0-.83-.67-1.5-1.5-1.5S10 2.67 10 3.5V9l-8 5v2l8-2.5V19l-2 1.5V22l3.5-1 3.5 1v-1.5L13 19v-5.5l8 2.5z"/></svg>
        </div>
      </div>
      <div style="border-top:1px solid rgba(255,255,255,0.12); margin-bottom:10px;"></div>
      ${photoSlotHtml(flight)}

      <div style="display:grid; grid-template-columns: 1fr 1fr; gap:8px; margin-bottom:8px;">
        <div>
          <div style="font-size:9px; font-weight:700; color:#85889e; letter-spacing:1px; text-transform:uppercase;">ALTITUDE</div>
          <div style="font-size:14px; font-weight:800; color:#ffffff;">${alt}</div>
        </div>
        <div>
          <div style="font-size:9px; font-weight:700; color:#85889e; letter-spacing:1px; text-transform:uppercase;">SPEED</div>
          <div style="font-size:14px; font-weight:800; color:#ffffff;">${spd}</div>
        </div>
      </div>
      <div style="font-size:10px; color:#94a3b8; font-style:normal; margin-bottom:4px;"><span style="font-weight:700; border:1px solid #64748b; border-radius:4px; padding:2px 5px;">${categoryBadge}</span> ${category}</div>
      ${countryDisplay ? `<div style="font-size:11px; color:#cbd5e1; margin-bottom:2px;">Country: <span style="font-weight:600; color:#ffffff;">${countryDisplay}${isPredicted ? ' (predicted)' : ''}</span></div>` : ''}
      ${regStr ? `<div style="font-size:11px; color:#cbd5e1; margin-bottom:2px;">Reg: <span style="font-family:monospace; font-weight:600;">${regStr}</span></div>` : ''}
      ${lat && lon ? `<div style="font-size:11px; color:#94a3b8; margin-bottom:6px;">Pos: <span style="font-family:monospace; font-weight:600;">${lat}, ${lon}</span></div>` : ''}
      ${borderStatus ? `<div style="font-size:12px; font-weight:700; color:#a78bfa;">Border: ${escapeHtml(borderStatus)}</div>` : ''}
    </div>
  `;
}

function createAircraftIcon(flight, selected, isWatchlist = false) {
  const sz  = selected ? ICON_SELECTED : ICON_NORMAL;
  let col = getFlightCategoryColor(flight);
  const hdg = flight.heading ?? flight.track ?? 0;
  // No rings, halos or glows: the colour and the symbol carry the meaning (watchlist aircraft keep their amber unless they are red).
  if (isWatchlist && col !== '#ef4444') col = '#f59e0b';
  const pulseHtml = '';
  const haloHtml = '';

  const svgSz = Math.round(sz * 0.75);

  const html = `
    <div style="position:relative;width:${sz}px;height:${sz}px;cursor:pointer;pointer-events:auto;">
      ${pulseHtml}
      ${haloHtml}
      <div data-ac-rot style="width:100%;height:100%;display:flex;align-items:center;justify-content:center;transform:rotate(${hdg}deg);transition:transform 0.3s ease;">
        <span style="filter:drop-shadow(0 2px 4px rgba(0,0,0,0.75));display:block;line-height:0;">${symbolSvg(symbolClassOf(flight), col, svgSz, { animate: true })}</span>
      </div>
    </div>
  `;

  return L.divIcon({
    className: 'custom-aircraft-marker-icon',
    html: html,
    iconSize: [sz, sz],
    iconAnchor: [sz / 2, sz / 2],
  });
}

class OverlayCanvas {
  constructor(map) {
    this.map = map;
    this.canvas = document.createElement('canvas');
    this.canvas.className = 'leaflet-zoom-animated';
    this.canvas.style.cssText =
      'position:absolute;pointer-events:none;z-index:350;';
    this.ctx = this.canvas.getContext('2d');
    this.trail = [];
    map.getPanes().overlayPane.appendChild(this.canvas);
    this._cb = () => this.render();
    map.on('move zoom viewreset resize', this._cb);
    this._sync();
  }

  _sync() {
    const s = this.map.getSize();
    const pos = this.map.containerPointToLayerPoint([0, 0]);
    L.DomUtil.setPosition(this.canvas, pos);
    if (this.canvas.width !== s.x || this.canvas.height !== s.y) {
      this.canvas.width  = s.x;
      this.canvas.height = s.y;
    }
  }

  _project(lat, lng) {
    if (lat == null || lng == null || isNaN(Number(lat)) || isNaN(Number(lng))) return [0, 0];
    try {
      const pt = this.map.latLngToLayerPoint([Number(lat), Number(lng)]);
      const origin = this.map.containerPointToLayerPoint([0, 0]);
      return [pt.x - origin.x, pt.y - origin.y];
    } catch {
      return [0, 0];
    }
  }

  setTrail(pts)  { this.trail = pts || []; }

  /** The trail on the copy of the world nearest the view, continuous across the antimeridian. */
  wrappedTrail() {
    const t = this.trail || [];
    if (!t.length) return t;
    const lons = unwrapLons(t.map((p) => p.lon), this.map.getCenter().lng);
    return t.map((p, i) => ({ ...p, lon: lons[i] }));
  }
  setPred() {}

  render() {
    try {
      this._sync();
      const { ctx, canvas } = this;
      ctx.clearRect(0, 0, canvas.width, canvas.height);

      if (this.trail && this.trail.length >= 2) {
        const allPts = this.wrappedTrail();

        // 1. Draw glowing polyline, supporting multi-colored segments by sortie and leg
        ctx.save();
        ctx.setLineDash([5, 5]);
        ctx.lineCap = 'round';
        ctx.lineJoin = 'round';
        ctx.lineWidth = 2.0;

        const firstFix = allPts[0].is_origin ? 1 : 0;
        for (let i = firstFix; i < allPts.length - 1; i++) {
          const p1 = allPts[i];
          const p2 = allPts[i + 1];
          const rawSegColor = p2.sortie_color || p2.color || p1.sortie_color || p1.color || '#3b82f6';
          const segColor = (typeof rawSegColor === 'string' && rawSegColor.trim()) ? rawSegColor : '#3b82f6';

          ctx.beginPath();
          ctx.strokeStyle = segColor;
          ctx.shadowColor = segColor;
          ctx.shadowBlur = 4;

          const [px1, py1] = this._project(p1.lat, p1.lon);
          const [px2, py2] = this._project(p2.lat, p2.lon);
          ctx.moveTo(px1, py1);
          ctx.lineTo(px2, py2);
          ctx.stroke();
        }

        // The origin airport's connector is drawn fainter: it joins the airport to the first fix
        if (firstFix && allPts.length > 1) {
          ctx.globalAlpha = 0.35;
          ctx.beginPath();
          const rawOrigColor = allPts[1].sortie_color || allPts[1].color || '#3b82f6';
          const origColor = (typeof rawOrigColor === 'string' && rawOrigColor.trim()) ? rawOrigColor : '#3b82f6';
          ctx.strokeStyle = origColor;
          ctx.moveTo(...this._project(allPts[0].lat, allPts[0].lon));
          ctx.lineTo(...this._project(allPts[1].lat, allPts[1].lon));
          ctx.stroke();
          ctx.globalAlpha = 1.0;
        }
        ctx.restore();

        // 2. Draw intermediate waypoint / fix circles along the path
        const step = Math.max(1, Math.floor(allPts.length / 5));
        for (let i = 0; i < allPts.length; i += step) {
          if (i === allPts.length - 1) continue; // Skip active plane location
          const pt = allPts[i];
          const rawPtColor = pt.sortie_color || pt.color || '#3b82f6';
          const ptColor = (typeof rawPtColor === 'string' && rawPtColor.trim()) ? rawPtColor : '#3b82f6';
          const [wpx, wpy] = this._project(pt.lat, pt.lon);

          // Outer ring
          ctx.save();
          ctx.beginPath();
          ctx.arc(wpx, wpy, 4.5, 0, 2 * Math.PI);
          ctx.fillStyle = ptColor.startsWith('#') ? `${ptColor}40` : 'rgba(59, 130, 246, 0.25)';
          ctx.fill();
          ctx.lineWidth = 1.5;
          ctx.strokeStyle = ptColor;
          ctx.stroke();

          // Inner solid white circle
          ctx.beginPath();
          ctx.arc(wpx, wpy, 2.2, 0, 2 * Math.PI);
          ctx.fillStyle = '#ffffff';
          ctx.fill();
          ctx.restore();
        }

        // 3. Draw origin marker (concentric white-and-color circle)
        const startPt = allPts[firstFix] || allPts[0];
        const rawMarkerColor = startPt.sortie_color || startPt.color || '#3b82f6';
        const origMarkerColor = (typeof rawMarkerColor === 'string' && rawMarkerColor.trim()) ? rawMarkerColor : '#3b82f6';
        const [spx, spy] = this._project(allPts[0].lat, allPts[0].lon);
        ctx.save();
        ctx.beginPath();
        ctx.arc(spx, spy, 5.5, 0, 2 * Math.PI);
        ctx.fillStyle = origMarkerColor.startsWith('#') ? `${origMarkerColor}50` : 'rgba(37, 99, 235, 0.4)';
        ctx.fill();
        ctx.lineWidth = 1.5;
        ctx.strokeStyle = origMarkerColor;
        ctx.stroke();

        ctx.beginPath();
        ctx.arc(spx, spy, 2.5, 0, 2 * Math.PI);
        ctx.fillStyle = '#ffffff';
        ctx.fill();
        ctx.restore();
      }
    } catch (renderErr) {
      console.warn('OverlayCanvas render error:', renderErr);
    }
  }

  destroy() {
    this.map.off('move zoom viewreset resize', this._cb);
    if (this.canvas.parentNode) this.canvas.parentNode.removeChild(this.canvas);
  }
}

const EMPTY_SET = new Set();

/** Same condition createAircraftIcon uses to add the pulsing anomaly halo. */
function isAnomalous(flight) {
  const raw = flight.raw || {};
  const zone = String(raw.border_zone || 'NONE').toUpperCase();
  const squawk = String(flight.squawk || '').trim();
  return (zone !== 'NONE' && zone !== 'OUTER') || ['7700', '7600', '7500'].includes(squawk) ||
    ['critical', 'anomaly'].includes(String(flight.status || '').toLowerCase()) ||
    raw.anomaly_count > 0 || flight.anomaly_count > 0;
}

/** Everything the marker's look depends on except its heading (that is rotated in place). */
function iconLook(flight, selected, isWatchlist) {
  const raw = flight.raw || {};
  return [selected, isWatchlist, getFlightCategoryColor(flight), raw.border_zone, flight.squawk,
    flight.status, raw.anomaly_count > 0, flight.anomaly_count > 0].join('|');
}

const PATH_HIT_PX = 10;

export default function AircraftLayer({
  flights,
  selectedId,
  selectFlight,
  predictions,
  selectedPath: dbPath,
  onMouseEnter,
  onMouseLeave,
  watchlistSet = EMPTY_SET,
  onPathPick,
}) {
  const map = useMap();
  const poolRef = useRef(new Map());
  const canvasRef = useRef(null);
  const acRef = useRef(null); // AircraftCanvas for the ordinary aircraft
  // Latest handlers, read at event time: the parent passes new function identities on every
  // render (hover sets its state), and as effect dependencies they re-ran the whole marker
  // loop -- 1,300 tooltips rebuilt -- on every mouse-over and mouse-out.
  const handlersRef = useRef({ selectFlight, onMouseEnter, onMouseLeave, onPathPick });
  handlersRef.current = { selectFlight, onMouseEnter, onMouseLeave, onPathPick };

  // The trail is drawn on a pointer-events:none canvas, so clicks are hit-tested here: a map click within
  // PATH_HIT_PX of the selected aircraft's path reports where on the path it landed.
  useEffect(() => {
    if (!map) return undefined;
    const onClick = (e) => {
      const pick = handlersRef.current.onPathPick;
      // The origin airport is not a recorded position: its connector to the first fix has no History row to land on.
      const trail = (canvasRef.current?.wrappedTrail() || []).filter((p) => !p.is_origin);
      if (!pick || trail.length < 2) return;
      const c = e.containerPoint;
      let best = null;
      let prev = map.latLngToContainerPoint([trail[0].lat, trail[0].lon]);
      for (let i = 1; i < trail.length; i++) {
        const cur = map.latLngToContainerPoint([trail[i].lat, trail[i].lon]);
        const dx = cur.x - prev.x, dy = cur.y - prev.y, len2 = dx * dx + dy * dy;
        const t = len2 ? Math.max(0, Math.min(1, ((c.x - prev.x) * dx + (c.y - prev.y) * dy) / len2)) : 0;
        const px = prev.x + t * dx, py = prev.y + t * dy;
        const d = Math.hypot(c.x - px, c.y - py);
        if (!best || d < best.d) best = { d, x: px, y: py };
        prev = cur;
      }
      if (best && best.d <= PATH_HIT_PX) {
        const ll = map.containerPointToLatLng([best.x, best.y]);
        pick({ lat: ll.lat, lon: wrapLonNear(ll.lng, 0), token: Date.now() });
      }
    };
    map.on('click', onClick);
    return () => { map.off('click', onClick); };
  }, [map]);

  useEffect(() => {
    if (!map) return;
    const ov = new OverlayCanvas(map);
    canvasRef.current = ov;
    const markerPool = poolRef.current;
    const ac = new AircraftCanvas(map, { handlers: handlersRef, buildHtml: buildFlightHoverHtml });
    acRef.current = ac;
    return () => {
      if (canvasRef.current) { canvasRef.current.destroy(); canvasRef.current = null; }
      ac.destroy();
      acRef.current = null;
      // Markers belong to this map instance; drop them so a remount starts clean.
      for (const entry of markerPool.values()) entry.marker.remove();
      markerPool.clear();
    };
  }, [map]);

  // DOM markers follow the view to the nearest copy of the world (the canvas aircraft do so on their own redraw).
  useEffect(() => {
    if (!map) return undefined;
    const rewrap = () => {
      const ref = map.getCenter().lng;
      for (const entry of poolRef.current.values()) {
        const lon = wrapLonNear(entry.lon, ref);
        if (entry.marker.getLatLng().lng !== lon) entry.marker.setLatLng([entry.lat, lon]);
      }
    };
    map.on('moveend', rewrap);
    return () => { map.off('moveend', rewrap); };
  }, [map]);

  useEffect(() => {
    if (!map) return;
    const pool = poolRef.current;
    const current = new Set();
    const fts = flights || [];
    const ov = canvasRef.current;
    const ac = acRef.current;

    if (ov) {
      if (selectedId) {
        let trailPts = [];
        if (dbPath && dbPath.length > 0) {
          trailPts = dbPath.filter(r => r && r.lat != null).map(r => ({
            lat: Number(r.lat),
            lon: Number(r.lon),
            is_origin: Boolean(r.is_origin),
            origin_icao: r.origin_icao,
            origin_name: r.origin_name,
            color: r.sortie_color || r.color,
            sortie_color: r.sortie_color || r.color,
            sortie_id: r.sortie_id,
            day_key: r.day_key,
          }));
        } else {
          const selFlt = fts.find(f => String(f.id).toLowerCase() === String(selectedId).toLowerCase() || (f.hex && String(f.hex).toLowerCase() === String(selectedId).toLowerCase()));
          if (selFlt && selFlt.pathLatLon && selFlt.pathLatLon.length > 0) {
            trailPts = selFlt.pathLatLon.map(pt => ({ lat: Number(pt[0]), lon: Number(pt[1]), is_origin: false }));
          }
        }
        ov.setTrail(trailPts);
      } else {
        ov.setTrail([]);
      }
      ov.render();
    }

    const selKey = String(selectedId ?? '').toLowerCase();
    for (const fl of fts) {
      if (!fl || !fl.latLon || fl.latLon[0] == null || fl.latLon[1] == null) continue;
      const hex = String(fl.hex || fl.id).toLowerCase();
      const callsign = String(fl.callsign || '').toLowerCase();
      current.add(hex);

      const lat = Number(fl.latLon[0]);
      const lon = Number(fl.latLon[1]);
      // selectFlight stores the flight's id (the DB row id), not its hex: match either.
      const isSel = selKey !== '' && (hex === selKey || String(fl.id ?? '').toLowerCase() === selKey);
      const isWatchlistItem = watchlistSet.has(hex) || (callsign && watchlistSet.has(callsign));

      const heading = fl.heading ?? fl.track ?? 0;

      // Ordinary aircraft: one shared canvas. Selected / watchlist / anomalous keep DOM markers.
      if (ac && !isSel && !isWatchlistItem && !isAnomalous(fl)) {
        const old = pool.get(hex);
        if (old) { old.marker.remove(); pool.delete(hex); }
        ac.set(hex, fl, lat, lon, getFlightCategoryColor(fl), heading);
        continue;
      }
      if (ac) ac.remove(hex);

      const look = iconLook(fl, isSel, isWatchlistItem);
      if (!pool.has(hex)) {
        const icon = createAircraftIcon(fl, isSel, isWatchlistItem);
        const marker = L.marker([lat, wrapLonNear(lon, map.getCenter().lng)], { icon, zIndexOffset: isSel ? 3000 : (isWatchlistItem ? 2000 : 500) });
        const entry = { marker, look, lat, lon, heading, flight: fl };

        // Built only when the tooltip opens, from this aircraft's latest data -- not for
        // every aircraft on every refresh.
        marker.bindTooltip(() => buildFlightHoverHtml(entry.flight), {
          className: 'custom-flight-hover-tooltip',
          direction: 'top',
          offset: [0, -10],
          opacity: 1
        });

        let tipOpen = false;
        marker.on('tooltipopen', (ev) => { tipOpen = true; attachPhoto(ev.tooltip && ev.tooltip.getElement && ev.tooltip.getElement(), entry.flight, () => tipOpen); });
        marker.on('tooltipclose', () => { tipOpen = false; });
        marker.on('click', () => handlersRef.current.selectFlight?.(hex));
        marker.on('mouseover', (e) => { handlersRef.current.onMouseEnter?.(e, entry.flight); });
        marker.on('mouseout', () => { handlersRef.current.onMouseLeave?.(); });
        marker.addTo(map);
        pool.set(hex, entry);
      } else {
        const entry = pool.get(hex);
        entry.flight = fl;
        if (entry.lat !== lat || entry.lon !== lon) {
          entry.marker.setLatLng([lat, wrapLonNear(lon, map.getCenter().lng)]);
          entry.lat = lat;
          entry.lon = lon;
        }
        if (entry.look !== look) {
          entry.marker.setIcon(createAircraftIcon(fl, isSel, isWatchlistItem));
          entry.marker.setZIndexOffset(isSel ? 3000 : (isWatchlistItem ? 2000 : 500));
          entry.look = look;
          entry.heading = heading;
        } else if (entry.heading !== heading) {
          // Heading only: rotate the existing element instead of rebuilding the marker's DOM.
          const rot = entry.marker.getElement()?.querySelector('[data-ac-rot]');
          if (rot) rot.style.transform = `rotate(${heading}deg)`;
          else entry.marker.setIcon(createAircraftIcon(fl, isSel, isWatchlistItem));
          entry.heading = heading;
        }
        if (entry.marker.isTooltipOpen()) entry.marker.setTooltipContent(() => buildFlightHoverHtml(entry.flight));
      }
    }

    for (const [hex, entry] of pool.entries()) {
      if (!current.has(hex)) {
        entry.marker.remove();
        pool.delete(hex);
      }
    }
    if (ac) {
      for (const hex of Array.from(ac.items.keys())) if (!current.has(hex)) ac.remove(hex);
      ac.flush();
    }
  }, [flights, selectedId, map, dbPath, watchlistSet]);

  return null;
}
