// Shared plumbing for the map measure / area tools.
import { useEffect, useRef, useState } from 'react';
import { useMap, useMapEvents } from 'react-leaflet';
import { haversineKm, initialBearingDeg, fmtDist, fmtBearing, fmtDuration } from '../../../lib/geo';

const STYLE_ID = 'adsb-map-tool-style';
const SNAP_PX = 12;

export function escapeHtml(value) {
  return String(value).replace(/[&<>"']/g, ch => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[ch]);
}

export function isTypingTarget(el) {
  const tag = el?.tagName;
  return tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT' || Boolean(el?.isContentEditable);
}

export function flightSpeedKts(f) {
  const raw = f?.raw || {};
  const v = Number(f?.velocity ?? f?.speed ?? raw.velocity ?? raw.speed ?? raw.ground_speed);
  return Number.isFinite(v) ? v : null;
}

export function flightLabel(f) {
  return String(f?.callsign || f?.hex || f?.id || 'AIRCRAFT').trim().toUpperCase();
}

/** Nearest aircraft within `px` screen pixels of latlng, or null. */
export function snapToFlight(map, flights, latlng, px = SNAP_PX) {
  if (!map || !flights?.length) return null;
  const cp = map.latLngToContainerPoint(latlng);
  let best = null; let bestD = px;
  for (const f of flights) {
    const ll = f?.latLon;
    if (!ll || ll[0] == null || ll[1] == null) continue;
    const p = map.latLngToContainerPoint(ll);
    const d = Math.hypot(p.x - cp.x, p.y - cp.y);
    if (d <= bestD) { bestD = d; best = f; }
  }
  return best;
}

function ensureStyle() {
  if (typeof document === 'undefined' || document.getElementById(STYLE_ID)) return;
  const el = document.createElement('style');
  el.id = STYLE_ID;
  el.textContent = '.adsb-tool-active, .adsb-tool-active .leaflet-grab, .adsb-tool-active .leaflet-interactive, '
    + '.adsb-tool-active .leaflet-marker-icon, .adsb-tool-active canvas { cursor: crosshair !important; }';
  document.head.appendChild(el);
}

/**
 * Wires pointer + keyboard input for a drawing tool while `active`.
 * - clicks are taken in the capture phase on the map container and stopped, so aircraft
 *   (canvas or DOM markers) are never selected and nothing else sees the click
 * - double-click zoom is disabled and restored; crosshair cursor
 * - Esc / Enter / Backspace are only handled while active, never while typing in a field, and
 *   Esc is swallowed (capture + stopPropagation) so the Dashboard's "deselect flight" never runs
 * handlers: { onPoint(latlng, e), onDouble(latlng), onFinish(), onMove(latlng), onKey(key) -> bool }
 */
export function useMapToolInput(active, handlers) {
  const map = useMap();
  const ref = useRef(handlers);
  ref.current = handlers;

  useEffect(() => {
    if (!active) return undefined;
    ensureStyle();
    const el = map.getContainer();
    const hadDouble = map.doubleClickZoom.enabled();
    map.doubleClickZoom.disable();
    el.classList.add('adsb-tool-active');

    let down = null;
    let raf = 0; let lastLatLng = null;
    const ignore = (e) => Boolean(e.target?.closest?.('.leaflet-control, .leaflet-popup, [data-adsb-tool-ui], .adsb-pin-marker'));
    const onDown = (e) => { down = { x: e.clientX, y: e.clientY }; };
    const onClick = (e) => {
      if (ignore(e)) return;
      e.stopPropagation();
      if (down && Math.hypot(e.clientX - down.x, e.clientY - down.y) > 4) return; // a drag, not a click
      ref.current.onPoint?.(map.mouseEventToLatLng(e), e);
    };
    const onDbl = (e) => {
      if (ignore(e)) return;
      e.stopPropagation(); e.preventDefault();
      ref.current.onDouble?.(map.mouseEventToLatLng(e));
    };
    const onCtx = (e) => {
      if (ignore(e)) return;
      e.preventDefault(); e.stopPropagation();
      ref.current.onFinish?.();
    };
    const onMove = (e) => {
      lastLatLng = e.latlng;
      if (raf) return;
      raf = requestAnimationFrame(() => { raf = 0; if (lastLatLng) ref.current.onMove?.(lastLatLng); });
    };
    const onKey = (e) => {
      if (e.altKey || e.ctrlKey || e.metaKey) return;
      if (isTypingTarget(document.activeElement)) return;
      if (e.key !== 'Escape' && e.key !== 'Enter' && e.key !== 'Backspace') return;
      e.preventDefault(); e.stopPropagation();
      ref.current.onKey?.(e.key);
    };
    el.addEventListener('mousedown', onDown, true);
    el.addEventListener('click', onClick, true);
    el.addEventListener('dblclick', onDbl, true);
    el.addEventListener('contextmenu', onCtx, true);
    map.on('mousemove', onMove);
    window.addEventListener('keydown', onKey, true);
    return () => {
      el.removeEventListener('mousedown', onDown, true);
      el.removeEventListener('click', onClick, true);
      el.removeEventListener('dblclick', onDbl, true);
      el.removeEventListener('contextmenu', onCtx, true);
      map.off('mousemove', onMove);
      window.removeEventListener('keydown', onKey, true);
      if (raf) cancelAnimationFrame(raf);
      el.classList.remove('adsb-tool-active');
      if (hadDouble) map.doubleClickZoom.enable();
    };
  }, [active, map]);
}

export function toolTheme(isDark) {
  return {
    bg: isDark ? 'rgba(10, 17, 43, 0.95)' : 'rgba(255,255,255,0.97)',
    border: isDark ? '#16223A' : '#e4e4e7',
    text: isDark ? '#EEEEF5' : '#0f172a',
    muted: isDark ? '#8492D3' : '#64748b',
    accent: '#3B82F6',
    rowBg: isDark ? 'rgba(255,255,255,0.04)' : 'rgba(15,23,42,0.04)',
  };
}

/** Re-render the caller after each zoom, so pixel-based layout (label offsets, arrows) stays right. */
export function useZoomTick() {
  const [tick, setTick] = useState(0);
  useMapEvents({ zoomend: () => setTick(n => n + 1) });
  return tick;
}

/** Legs + cumulative figures for a measurement. points: [{lat, lon, label}] */
export function measureLegs(points, speedKts) {
  const legs = [];
  let cum = 0;
  for (let i = 1; i < points.length; i += 1) {
    const a = [points[i - 1].lat, points[i - 1].lon];
    const b = [points[i].lat, points[i].lon];
    const km = haversineKm(a, b);
    cum += km;
    legs.push({
      n: i, km, cumKm: cum, bearing: initialBearingDeg(a, b),
      from: points[i - 1].label || '', to: points[i].label || '',
      eta: speedKts >= 50 ? fmtDuration(cum, speedKts) : '',
    });
  }
  return { legs, totalKm: cum };
}

export function measureText({ points, speedKts }) {
  const { legs, totalKm } = measureLegs(points, speedKts);
  const name = (p, i) => p.label || `P${i + 1}`;
  const lines = [`Measurement: ${points.length} point${points.length === 1 ? '' : 's'}`];
  legs.forEach((l, i) => {
    lines.push(`${l.n}. ${name(points[i], i)} -> ${name(points[i + 1], i + 1)}: ${fmtDist(l.km)}, ${fmtBearing(l.bearing)}`
      + (l.eta ? `, ≈ ${l.eta} at ${Math.round(speedKts)} kts` : ''));
  });
  lines.push(`Total: ${fmtDist(totalKm)}`);
  return lines.join('\n');
}

export const EMPTY_MEASURE = { points: [], finished: false, speedKts: null };
export const EMPTY_AREA = { points: [], closed: false };

function signedLonLatArea(ring) {
  let s = 0;
  for (let i = 0; i < ring.length; i += 1) {
    const p = ring[i]; const q = ring[(i + 1) % ring.length];
    s += p[1] * q[0] - q[1] * p[0];
  }
  return s / 2;
}

/** GeoJSON Feature, [lon, lat] order, exterior ring counter-clockwise and closed. */
export function polygonFeature(points, name, areaKm2, perimeterKm) {
  let ring = points.map(([lat, lon]) => [lon, lat]);
  if (signedLonLatArea(ring) < 0) ring = ring.reverse();
  ring.push(ring[0]);
  return {
    type: 'Feature',
    properties: { name, area_km2: Math.round(areaKm2 * 100) / 100, perimeter_km: Math.round(perimeterKm * 100) / 100, created_at: new Date().toISOString() },
    geometry: { type: 'Polygon', coordinates: [ring] },
  };
}


/**
 * Copy text to the clipboard. navigator.clipboard only exists on secure origins (https / localhost); the platform is also used over plain
 * http on the LAN, where it is undefined, so fall back to a hidden textarea and execCommand('copy'). Resolves true on success.
 */
export async function copyText(text) {
  try {
    if (navigator.clipboard && window.isSecureContext) {
      await navigator.clipboard.writeText(text);
      return true;
    }
  } catch { /* fall through to the textarea route */ }
  try {
    const ta = document.createElement('textarea');
    ta.value = text;
    ta.setAttribute('readonly', '');
    ta.style.cssText = 'position:fixed;top:0;left:0;width:1px;height:1px;opacity:0;pointer-events:none';
    document.body.appendChild(ta);
    ta.select();
    ta.setSelectionRange(0, text.length);
    const ok = document.execCommand('copy');
    ta.remove();
    return ok;
  } catch {
    return false;
  }
}
