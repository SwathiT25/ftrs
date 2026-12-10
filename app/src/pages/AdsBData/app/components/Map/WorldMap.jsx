import { useState, useEffect, useMemo, memo, useCallback, useRef } from 'react';
import {
  MapContainer, TileLayer, GeoJSON,
  ZoomControl, useMap, useMapEvents, Marker, Tooltip, Circle, CircleMarker, Polygon, Popup,
} from 'react-leaflet';
import L from 'leaflet';
import { motion } from 'framer-motion';
import { useFlight } from '../../context/FlightContext';
import AircraftLayer from './AircraftLayer';
import { adsbAuthHeaders } from '../../apiBase';
import { api } from '../../lib/api';
import { createGeofenceId } from '../../lib/geofenceIds';
import { visibleCenterOffset } from '../../lib/visibleCenter';
import { mainClusterRings } from '../../lib/geo';
import { wrapLonNear, wrapFeatureCollection, useWrapRef } from '../../lib/mapWrap';
import { apiBounds } from '../../../../../lib/worldWrap';
import { useAuth } from '../../../../../auth/AuthContext';
import { startVisiblePolling } from '../../../../../lib/visiblePollingLoop';

import markerIcon from 'leaflet/dist/images/marker-icon.png';
import markerShadow from 'leaflet/dist/images/marker-shadow.png';
import { useHovering } from './hoverStore';
import MeasureTool from './tools/MeasureTool';
import MeasurePanel from './tools/MeasurePanel';
import AreaTool from './tools/AreaTool';
import AreaPanel from './tools/AreaPanel';
import PinTool from './tools/PinTool';
import PinPanel from './tools/PinPanel';
import { usePins } from './tools/pins';
import { useSavedPolygons } from './tools/savedPolygons';
import UserAreasLayer, { AreaFlyTo } from './areas/UserAreasLayer';
import AreaEditorPanel from './areas/AreaEditorPanel';
import AreaImportPanel from './areas/AreaImportPanel';
import MyAreasPanel from './areas/MyAreasPanel';
import { defaultSettings, settingsFromArea, ringToPoints, describeComplex } from './areas/areaUtils';
import { scheduleFromArea } from './areas/scheduleUtils';
import { flightLabel, flightSpeedKts, EMPTY_MEASURE, EMPTY_AREA } from './tools/toolUtils';
import { pointInPolygon } from '../../lib/geo';
import { ZoneOverlay } from './ZoneLayers';
L.Marker.prototype.options.icon = L.icon({
  iconUrl: markerIcon, shadowUrl: markerShadow,
  iconSize: [25, 41], iconAnchor: [12, 41],
});

const INDIA_STATES_LOCAL  = '/adsb/india_states.geojson';
const INDIA_STATES_REMOTE = 'https://raw.githubusercontent.com/datameet/maps/master/website/docs/data/geojson/states.geojson';

function isAllowedTileUrl(value) {
  if (/^[a-z][a-z0-9+.-]*:/i.test(value)) return /^https:\/\//i.test(value);
  return !value.startsWith('//');
}

function escapeAttribution(value) {
  return String(value).replace(/[&<>"']/g, char => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[char]);
}

const StatesLayer = memo(({ data, isDark, viewMode }) => {
  const wrapRef = useWrapRef();
  const wrapped = useMemo(() => wrapFeatureCollection(data, wrapRef), [data, wrapRef]);
  if (!data) return null;
  
  // Blend with base map borders (darker charcoal in dark theme, medium grey in light theme)
  const color = isDark ? '#555555' : '#888888';
    
  const style = {
    color: color,
    weight: 1.2,
    opacity: 0.7,
    fillColor: 'transparent',
    fillOpacity: 0
  };
  
  // Unique key ensures Leaflet recreates layer when theme/viewMode toggles
  const key = `${isDark}_${viewMode}_${wrapRef}`;   // GeoJSON does not update in place: rebuilt when the view's copy changes
  return <GeoJSON key={key} data={wrapped} style={style} />;
});
StatesLayer.displayName = 'StatesLayer';

// ─── One world fills the map ──────────────────────────────────────────────────
// The furthest zoom-out is the first level at which one world (256 * 2^z px) is at least as wide and as tall as the
// map, so zooming out never shows a second, empty copy of the world beside or a blank band above/below it.
function WorldFill() {
  const map = useMap();
  useEffect(() => {
    const fit = () => {
      const s = map.getSize();
      const z = Math.max(0, Math.ceil(Math.log2(Math.max(s.x, s.y) / 256)));
      if (map.getMinZoom() !== z) map.setMinZoom(z);
    };
    fit();
    map.on('resize', fit);
    return () => { map.off('resize', fit); };
  }, [map]);
  return null;
}

// ─── Map events ───────────────────────────────────────────────────────────────
function MapEventsHandler({ onBoundsChange, onZoomChange }) {
  const map = useMap();
  useMapEvents({
    moveend: () => { onBoundsChange(map.getBounds()); onZoomChange(map.getZoom()); },
    zoomend: () => { onBoundsChange(map.getBounds()); onZoomChange(map.getZoom()); },
  });
  useEffect(() => {
    onBoundsChange(map.getBounds());
    onZoomChange(map.getZoom());
    const ro = new ResizeObserver(() => map.invalidateSize());
    ro.observe(map.getContainer());
    return () => ro.disconnect();
  }, [map, onBoundsChange, onZoomChange]);
  return null;
}

// ─── Map controller: maintain current zoom and pan smoothly to selected flight ────
const FLY_SETTLE_MS = 320; // flight-list / nav-rail width transition is ~300 ms
const DEFAULT_DETAIL_PANEL_PX = 420;

// Right overlay (flight detail panel) width in px, published as --adsb-detail-panel-offset.
function readRightOverlay(hasSelection) {
  let px = 0;
  try {
    const root = document.querySelector('.adsb-root');
    if (root) px = parseFloat(getComputedStyle(root).getPropertyValue('--adsb-detail-panel-offset')) || 0;
  } catch { px = 0; }
  if (hasSelection && px <= 0) px = DEFAULT_DETAIL_PANEL_PX; // panel may not have rendered yet
  return px;
}

// Shift a target so it sits in the centre of the visible map area (excluding the right overlay).
function visibleCentreFor(map, latlng, zoom, hasSelection) {
  const off = visibleCenterOffset(map.getSize().x, readRightOverlay(hasSelection));
  if (!off) return L.latLng(latlng);
  const pt = map.project(L.latLng(latlng), zoom).add([off, 0]);
  return map.unproject(pt, zoom);
}

function flyToVisible(map, latlng, zoom, hasSelection, opts = {}) {
  map.flyTo(visibleCentreFor(map, latlng, zoom, hasSelection), zoom, { animate: true, duration: 0.8, ...opts });
}

function MapController({ selectedFlight, historySearchResults, isLive, sidebarMode }) {
  const map = useMap();
  const { mapFocusTarget, polCorridor, polCorridorFocusToken, areaSearchResults } = useFlight();
  const prevPolFocusRef = useRef(polCorridorFocusToken);
  const polRef = useRef(polCorridor);
  polRef.current = polCorridor;
  const prevIdRef     = useRef(null);
  const prevLatLonRef = useRef(null);
  const followingRef  = useRef(false);
  const prevHistorySigRef = useRef('');
  const prevAreaSigRef = useRef('');
  const prevFocusTokenRef = useRef(null);
  const flyTimerRef   = useRef(null);
  const selectedRef   = useRef(selectedFlight);
  selectedRef.current = selectedFlight;

  useMapEvents({
    dragstart: () => { followingRef.current = false; },
    zoomstart: () => { followingRef.current = false; },
  });

  // One pending fly at a time: a newer focus/selection supersedes an older one. Waits for the
  // sidebar/nav-rail width transition, re-measures the map, then flies to the visible centre.
  const scheduleFly = useCallback((getTarget) => {
    if (flyTimerRef.current) clearTimeout(flyTimerRef.current);
    flyTimerRef.current = setTimeout(() => {
      flyTimerRef.current = null;
      map.invalidateSize({ pan: false });
      const t = getTarget();
      if (t) flyToVisible(map, t.latlng, t.zoom, !!selectedRef.current);
    }, FLY_SETTLE_MS);
  }, [map]);

  useEffect(() => () => { if (flyTimerRef.current) clearTimeout(flyTimerRef.current); }, []);

  // "Zoom to corridors": fit the PoL rings (main cluster), clear of the right detail panel.
  useEffect(() => {
    if (prevPolFocusRef.current === polCorridorFocusToken) return;
    prevPolFocusRef.current = polCorridorFocusToken;
    const pts = [];
    // Fit the main cluster: one stray cell on another continent must not zoom the view out to the globe.
    mainClusterRings(Array.isArray(polRef.current) ? polRef.current : []).forEach(ring => {
      if (!Array.isArray(ring)) return;
      ring.forEach(pt => {
        const la = Array.isArray(pt) ? Number(pt[0]) : NaN;
        const lo = Array.isArray(pt) ? Number(pt[1]) : NaN;
        if (Number.isFinite(la) && Number.isFinite(lo)) pts.push([la, lo]);
      });
    });
    // Corridors only: including the aircraft zoomed out to the globe whenever it was away from
    // its routine area (RCH240: corridor in South Carolina, aircraft over Germany).
    if (!pts.length) return;
    let rightOverlay = selectedRef.current ? 420 : 0;
    try {
      const root = document.querySelector('.adsb-root');
      const v = root ? parseFloat(getComputedStyle(root).getPropertyValue('--adsb-detail-panel-offset')) : NaN;
      if (Number.isFinite(v)) rightOverlay = v;
    } catch { /* keep fallback */ }
    if (flyTimerRef.current) { clearTimeout(flyTimerRef.current); flyTimerRef.current = null; }
    followingRef.current = false; // stop follow-panTo from pulling the view back
    map.invalidateSize({ pan: false });
    map.fitBounds(L.latLngBounds(pts), {
      paddingTopLeft: [40, 90], paddingBottomRight: [rightOverlay + 40, 60], maxZoom: 12, animate: true,
    });
  }, [polCorridorFocusToken, map]);

  useEffect(() => {
    if (mapFocusTarget && mapFocusTarget.lat != null && mapFocusTarget.lon != null && mapFocusTarget.lat !== 0) {
      if (prevFocusTokenRef.current !== mapFocusTarget.token) {
        prevFocusTokenRef.current = mapFocusTarget.token;
        followingRef.current = true;
        const { lat, lon, zoom } = mapFocusTarget;
        scheduleFly(() => ({
          latlng: [lat, lon],
          // Never zoom out: an explicit zoom is a minimum (0 = keep the current zoom), default 8.5.
          zoom: Math.max(map.getZoom(), zoom ?? 8.5),
        }));
      }
    }
  }, [mapFocusTarget, map, scheduleFly]);

  useEffect(() => {
    if (areaSearchResults && areaSearchResults.length > 0) {
      const sig = areaSearchResults.map(f => f.id || f.hex).join(',');
      if (prevAreaSigRef.current !== sig) {
        prevAreaSigRef.current = sig;
        const validPts = areaSearchResults
          .filter(f => f && (f.lat != null || f.latLon?.[0] != null) && (f.lon != null || f.latLon?.[1] != null))
          .map(f => [f.lat ?? f.latLon?.[0], f.lon ?? f.latLon?.[1]])
          .filter(([lat, lon]) => Number.isFinite(lat) && Number.isFinite(lon) && lat !== 0 && lon !== 0);
        if (validPts.length === 1) {
          map.flyTo(validPts[0], 7.5, { animate: true });
        } else if (validPts.length > 1) {
          const b = L.latLngBounds(validPts);
          map.fitBounds(b, { padding: [60, 60], maxZoom: 8.5, animate: true });
        }
      }
    } else {
      prevAreaSigRef.current = '';
    }
  }, [areaSearchResults, map]);

  useEffect(() => {
    const isHist = !isLive || sidebarMode === 'history';
    if (isHist && historySearchResults && historySearchResults.length > 0) {
      const sig = historySearchResults.map(f => f.id || f.hex).join(',');
      if (prevHistorySigRef.current !== sig) {
        prevHistorySigRef.current = sig;
        const validPts = historySearchResults
          .filter(f => f && f.latLon && f.latLon[0] != null && f.latLon[1] != null && f.latLon[0] !== 0)
          .map(f => [f.latLon[0], f.latLon[1]]);
        if (validPts.length === 1) {
          map.flyTo(validPts[0], 8.5, { animate: true });
        } else if (validPts.length > 1) {
          const b = L.latLngBounds(validPts);
          map.fitBounds(b, { padding: [50, 50], maxZoom: 11, animate: true });
        }
      }
    } else {
      prevHistorySigRef.current = '';
    }
  }, [historySearchResults, isLive, sidebarMode, map]);

  useEffect(() => {
    if (!selectedFlight || !selectedFlight.latLon || selectedFlight.latLon[0] == null) {
      prevIdRef.current = null;
      prevLatLonRef.current = null;
      followingRef.current = false;
      return;
    }
    const currentLLKey = `${selectedFlight.latLon[0].toFixed(5)},${selectedFlight.latLon[1].toFixed(5)}`;
    if (prevIdRef.current !== selectedFlight.id) {
      prevIdRef.current = selectedFlight.id;
      prevLatLonRef.current = currentLLKey;
      followingRef.current = true;
      scheduleFly(() => {
        const ll = selectedRef.current?.latLon;
        if (!ll || ll[0] == null) return null;
        const currentZoom = map.getZoom();
        return { latlng: ll, zoom: currentZoom < 7 ? 8.5 : Math.max(currentZoom, 7) };
      });
    } else if (prevLatLonRef.current !== currentLLKey && followingRef.current && !flyTimerRef.current) {
      map.panTo(visibleCentreFor(map, selectedFlight.latLon, map.getZoom(), true), { animate: true, duration: 0.7, easeLinearity: 0.35 });
      prevLatLonRef.current = currentLLKey;
    }
  }, [selectedFlight, map, scheduleFly]);
  return null;
}

// ─── PoL corridor cells ───────────────────────────────────────────────────────
// A ~5 km cell is a few pixels wide below zoom 8, so there each cell is drawn as a fixed-size dot;
// from zoom 8 the real cell squares are drawn.
const POL_CELL_MIN_ZOOM = 8;
function PolCorridorLayer({ rings: rawRings, label }) {
  const map = useMap();
  const wrapRef = useWrapRef();
  // Each cell moved by whole turns onto the copy of the world nearest the view.
  const rings = useMemo(() => (rawRings || []).map(r => {
    if (!Array.isArray(r) || !Array.isArray(r[0])) return r;
    const dx = wrapLonNear(Number(r[0][1]), wrapRef) - Number(r[0][1]);
    return dx ? r.map(p => (Array.isArray(p) ? [p[0], Number(p[1]) + dx, ...p.slice(2)] : p)) : r;
  }), [rawRings, wrapRef]);
  const [zoom, setZoom] = useState(() => map.getZoom());
  useMapEvents({ zoomend: () => setZoom(map.getZoom()) });
  const valid = (rings || []).filter(boundsRing => Array.isArray(boundsRing) && boundsRing.length >= 3 && boundsRing.every(point =>
    Array.isArray(point) && point.length >= 2 && Number.isFinite(Number(point[0])) && Number.isFinite(Number(point[1]))));
  if (zoom < POL_CELL_MIN_ZOOM) {
    return valid.map((boundsRing, index) => {
      const la = boundsRing.reduce((t, p) => t + Number(p[0]), 0) / boundsRing.length;
      const lo = boundsRing.reduce((t, p) => t + Number(p[1]), 0) / boundsRing.length;
      return (
        <CircleMarker key={`pol-corridor-dot-${index}`} center={[la, lo]} radius={5}
          pathOptions={{ color: '#022c22', weight: 1.5, fillColor: '#4ade80', fillOpacity: 0.9 }}>
          <Tooltip sticky direction="top">PoL corridor cell — {label}</Tooltip>
        </CircleMarker>
      );
    });
  }
  return valid.map((boundsRing, index) => [
    <Polygon key={`pol-corridor-halo-${index}`} positions={boundsRing} interactive={false} pathOptions={{ color: '#022c22', weight: 3.5, opacity: 0.55, fill: false }} />,
    <Polygon key={`pol-corridor-${index}`} positions={boundsRing} pathOptions={{ color: '#4ade80', weight: 1.5, opacity: 1, fillColor: '#22c55e', fillOpacity: 0.28 }}>
      <Tooltip sticky direction="top">PoL corridor cell — {label}</Tooltip>
    </Polygon>,
  ]);
}

// ─── Airport icon helpers ─────────────────────────────────────────────────────
// Icons and cluster bubbles shrink and fade a bit as the user zooms out, so a
// world-level view reads as a light scatter instead of a wall of full-size,
// fully-saturated pins/bubbles crowding each other.
function getZoomVisualScale(zoom) {
  if (zoom >= 10) return 1;
  if (zoom >= 8)  return 0.82;
  if (zoom >= 6)  return 0.68;
  return 0.55;
}

function getAirportPinSize(airport, isHighlighted, zoom = 10) {
  let base = 12;
  if (airport.is_priority) base = 22;
  else if (airport.is_military) base = 20;
  else if (airport.type === 'large_airport') base = 22;
  else if (airport.type === 'medium_airport') base = 18;
  else if (airport.type === 'small_airport') base = 14;
  else if (airport.type === 'heliport' || airport.type === 'helipad') base = 14;
  const scaled = Math.max(6, Math.round(base * getZoomVisualScale(zoom)));
  return isHighlighted ? scaled + 4 : scaled;
}

function buildAirportIconHtml(airport, isHighlighted = false, isDark = false, zoom = 10) {
  const vars = {
    priority: ['#EC4899', '#DB2777'],
    military: ['#9D174D', '#7B0F3A'],
    large: ['#7C3AED', '#5B21B6'],
    medium: ['#A78BFA', '#8B5CF6'],
    small: ['#C4B5FD', '#A78BFA'],
    heliport: ['#D946EF', '#BE21D9'],
    other: ['#9CA3AF', '#6B7280'],
    highlight: ['#f59e0b', '#f59e0b'],
  };
  const pick = (key) => isDark ? vars[key][0] : vars[key][1] || vars[key][0];
  const isPriority = airport.is_priority;
  const isMilitary = airport.is_military;
  const isLarge    = airport.type === 'large_airport';
  const isMedium   = airport.type === 'medium_airport';
  let pinColor = isHighlighted ? pick('highlight')
    : isPriority ? pick('priority')
    : isMilitary ? pick('military')
    : isLarge    ? pick('large')
    : isMedium   ? pick('medium')
    : (airport.type === 'small_airport' ? pick('small') : (airport.type === 'heliport' || airport.type === 'helipad' ? pick('heliport') : pick('other')));
  const pinSize   = getAirportPinSize(airport, isHighlighted, zoom);
  const iconSize  = Math.max(7, Math.round(pinSize * 0.55));
  const pinHeight = pinSize + Math.round(pinSize * 0.25);
  // Fade toward the lighter/other color as the view zooms out, instead of
  // every tier staying fully saturated at world scale.
  const pinOpacity = isHighlighted ? 1 : Math.max(0.55, getZoomVisualScale(zoom));
  const pulseHtml = isHighlighted
    ? `<div style="position:absolute;inset:-4px;border-radius:50%;border:2px solid ${pick('highlight')};opacity:0.6;animation:ping 1.4s cubic-bezier(0,0,0.2,1) infinite;"></div>`
    : '';
  const towerSvg = `<svg width="${iconSize}" height="${iconSize}" viewBox="0 0 24 24" fill="white" xmlns="http://www.w3.org/2000/svg">
    <path d="M12 2L8 8h2v3H7l-3 5h4v6h8v-6h4l-3-5h-3V8h2L12 2z"/>
  </svg>`;
  return `<div style="position:relative;width:${pinSize}px;height:${pinHeight}px;opacity:${pinOpacity};">
    ${pulseHtml}
    <div style="
      width:${pinSize}px;height:${pinSize}px;border-radius:50% 50% 50% 0;
      background:${pinColor};transform:rotate(-45deg);
      box-shadow:0 2px 6px rgba(0,0,0,0.35);
      border:1.2px solid #ffffff;
      ${isHighlighted ? 'box-shadow:0 0 0 2px rgba(245,158,11,0.38),0 2px 8px rgba(0,0,0,0.5);' : ''}
    "></div>
    <div style="
      position:absolute;top:0;left:0;width:${pinSize}px;height:${pinSize}px;
      display:flex;align-items:center;justify-content:center;
      padding-bottom:2px;
    ">${towerSvg}</div>
  </div>`;
}

function createAirportIcon(airport, isHighlighted = false, isDark = false, zoom = 10) {
  const pinSize   = getAirportPinSize(airport, isHighlighted, zoom);
  const pinHeight = pinSize + Math.round(pinSize * 0.25);
  return L.divIcon({
    className: 'custom-airport-icon',
    html: buildAirportIconHtml(airport, isHighlighted, isDark, zoom),
    iconSize: [pinSize, pinHeight],
    iconAnchor: [pinSize / 2, pinHeight],
  });
}

// Progressive zoom-tiered reveal: at low zoom only the most important airports
// render, so zooming out doesn't carpet the map with every small/heliport pin.
// Priority/military ("major") always show once the legend checkbox is on;
// large/medium/small/heliport/other unlock one tier at a time as the user
// zooms in, matching the >>/<< decluttering the legend already does by type.
function getZoomAllowedAirportTypes(zoom) {
  if (zoom >= 10) return { priority: true, military: true, large: true, medium: true, small: true, heliport: true, other: true };
  if (zoom >= 8)  return { priority: true, military: true, large: true, medium: true, small: true, heliport: false, other: false };
  if (zoom >= 6)  return { priority: true, military: true, large: true, medium: false, small: false, heliport: false, other: false };
  return             { priority: true, military: true, large: false, medium: false, small: false, heliport: false, other: false };
}

// Grid-free pixel-radius clustering: greedily groups airports whose on-screen
// (container-point) positions fall within the zoom-scaled pixel radius of
// each other (see getClusterPixelRadius below).
// Because the radius is in screen pixels, not lat/lon, the same group of
// airports naturally dissolves into individual pins as the user zooms in
// (their pixel distance grows) and re-merges into a bubble as they zoom out
// -- no separate zoom bookkeeping needed beyond recomputing on pan/zoom.
// Highlighted (selected-flight origin/destination) airports are exempt so
// they never hide inside a cluster bubble.
// The radius widens as the view zooms out, so nearby bubbles merge into one
// instead of sitting edge-to-edge in a cluttered row.
function getClusterPixelRadius(zoom) {
  if (zoom >= 10) return 46;
  if (zoom >= 8)  return 52;
  if (zoom >= 6)  return 60;
  return 70;
}

function clusterAirports(airports, map, highlightedSet) {
  const clusterRadius = getClusterPixelRadius(map.getZoom());
  const ref = map.getCenter().lng;
  const points = airports.map(apt => {
    try { return map.latLngToContainerPoint([apt.latitude_deg, wrapLonNear(apt.longitude_deg, ref)]); }
    catch { return null; }
  });
  const used = new Array(airports.length).fill(false);
  const groups = [];

  for (let i = 0; i < airports.length; i++) {
    if (used[i]) continue;
    used[i] = true;
    const apt = airports[i];
    if (highlightedSet.has(apt.ident) || !points[i]) {
      groups.push({ type: 'single', airport: apt });
      continue;
    }
    const members = [i];
    for (let j = i + 1; j < airports.length; j++) {
      if (used[j] || highlightedSet.has(airports[j].ident) || !points[j]) continue;
      const dx = points[i].x - points[j].x, dy = points[i].y - points[j].y;
      if (Math.sqrt(dx * dx + dy * dy) <= clusterRadius) {
        used[j] = true;
        members.push(j);
      }
    }
    if (members.length === 1) {
      groups.push({ type: 'single', airport: apt });
    } else {
      let sumLat = 0, sumLon = 0;
      for (const idx of members) { sumLat += airports[idx].latitude_deg; sumLon += wrapLonNear(airports[idx].longitude_deg, ref); }
      groups.push({
        type: 'cluster',
        lat: sumLat / members.length,
        lon: sumLon / members.length,
        members: members.map(idx => airports[idx]),
      });
    }
  }
  return groups;
}

function dominantClusterColor(members, isDark) {
  const priorityColor = ['#EC4899', '#DB2777'];
  const militaryColor = ['#9D174D', '#7B0F3A'];
  const largeColor    = ['#7C3AED', '#5B21B6'];
  const mediumColor   = ['#A78BFA', '#8B5CF6'];
  const pick = (pair) => isDark ? pair[0] : pair[1];
  if (members.some(m => m.is_priority)) return pick(priorityColor);
  if (members.some(m => m.is_military)) return pick(militaryColor);
  if (members.some(m => m.type === 'large_airport')) return pick(largeColor);
  if (members.some(m => m.type === 'medium_airport')) return pick(mediumColor);
  return isDark ? '#9CA3AF' : '#6B7280';
}

function getClusterPinSize(count, zoom = 10) {
  const scale = getZoomVisualScale(zoom);
  return Math.max(20, Math.round(Math.min(56, 30 + Math.round(Math.log2(count + 1) * 9)) * scale));
}

function createClusterIcon(count, color, zoom = 10) {
  const scale     = getZoomVisualScale(zoom);
  const size      = getClusterPinSize(count, zoom);
  const opacity   = Math.max(0.6, scale);
  const fontSize  = Math.max(8, Math.round((count > 99 ? 10 : 12) * scale));
  const border    = Math.max(1, Math.round(2 * scale));
  const pinHeight = size + Math.round(size * 0.25);
  return L.divIcon({
    className: 'custom-airport-cluster-icon',
    html: `<div style="position:relative;width:${size}px;height:${pinHeight}px;opacity:${opacity};cursor:pointer;">
      <div style="
        width:${size}px;height:${size}px;border-radius:50% 50% 50% 0;
        background:${color};transform:rotate(-45deg);
        box-shadow:0 2px 8px rgba(0,0,0,0.45);
        border:${border}px solid #ffffff;
      "></div>
      <div style="
        position:absolute;top:0;left:0;width:${size}px;height:${size}px;
        display:flex;align-items:center;justify-content:center;
        color:#ffffff;font-family:sans-serif;font-weight:800;font-size:${fontSize}px;
        text-shadow:0 1px 2px rgba(0,0,0,0.6);
      ">${count > 99 ? '99+' : count}</div>
    </div>`,
    iconSize: [size, pinHeight],
    iconAnchor: [size / 2, pinHeight],
  });
}

// ─── Airport markers layer ────────────────────────────────────────────────────
function AirportMarkersLayer({ airports, highlightedIcaos = [], isDark }) {
  const map        = useMap();
  const poolRef    = useRef(new Map());
  const clusterRef = useRef([]);
  const [viewTick, setViewTick] = useState(0);

  // Cluster membership depends on on-screen pixel distance, so pan/zoom
  // (not just a change in the airport list) needs to re-trigger it.
  useEffect(() => {
    const bump = () => setViewTick(t => t + 1);
    map.on('zoomend moveend', bump);
    return () => map.off('zoomend moveend', bump);
  }, [map]);

  useEffect(() => {
    const pool  = poolRef.current;
    const zoom  = map.getZoom();
    const hlSet = new Set(highlightedIcaos);
    const groups = clusterAirports(airports, map, hlSet);
    const singles  = groups.filter(g => g.type === 'single').map(g => g.airport);
    const clusters = groups.filter(g => g.type === 'cluster');

    const current = new Set(singles.map(a => a.ident));
    for (const apt of singles) {
      const isHL = hlSet.has(apt.ident);
      const pinHeight = getAirportPinSize(apt, isHL, zoom) + 4;
      if (!pool.has(apt.ident)) {
        const icon   = createAirportIcon(apt, isHL, isDark, zoom);
        const marker = L.marker([apt.latitude_deg, wrapLonNear(apt.longitude_deg, map.getCenter().lng)], { icon, zIndexOffset: isHL ? 2000 : 100 });
        const flag = apt.iso_country ? ` · ${apt.iso_country}` : '';
        const iata = apt.iata_code ? ` / ${apt.iata_code}` : '';
        const municipality = apt.municipality ? `<div style="font-size:9px;margin-top:1px;color:#888;">${apt.municipality}</div>` : '';
        const typeLabels = {
          large_airport:  'Large Airport', medium_airport: 'Medium Airport',
          small_airport:  'Small Airport', heliport: 'Heliport',
          helipad: 'Helipad', seaplane_base: 'Seaplane Base',
          balloonport: 'Balloonport', closed: 'Closed / Decommissioned',
        };
        const rawType   = apt.type || '';
        const typeLabel = apt.is_military
          ? 'Military Airfield'
          : (typeLabels[rawType] || rawType.replace(/_/g, ' ') || 'Unknown');
        const isClosed  = rawType === 'closed';
        const typeColor = isClosed ? '#ef4444' : '#888';
        marker.bindTooltip(
          `<div style="min-width:140px;font-family:sans-serif;">
            <div style="font-weight:800;font-size:12px;color:#d97706;">${apt.name || apt.ident}</div>
            <div style="font-size:10px;margin-top:1px;color:#555;">${apt.ident}${iata}${flag}</div>
            ${municipality}
            <div style="font-size:9px;margin-top:2px;color:${typeColor};font-weight:${isClosed ? 700 : 400};">${typeLabel}</div>
          </div>`,
          { direction: 'top', offset: [0, -pinHeight], opacity: 1, className: 'airport-tooltip' }
        );
        marker.addTo(map);
        pool.set(apt.ident, { marker, isHL, zoom });
      } else {
        const entry = pool.get(apt.ident);
        const wlon = wrapLonNear(apt.longitude_deg, map.getCenter().lng);
        if (entry.marker.getLatLng().lng !== wlon) entry.marker.setLatLng([apt.latitude_deg, wlon]);
        if (entry.isHL !== isHL || entry.zoom !== zoom) {
          entry.marker.setIcon(createAirportIcon(apt, isHL, isDark, zoom));
          entry.marker.setZIndexOffset(isHL ? 2000 : 100);
          entry.isHL = isHL;
          entry.zoom = zoom;
        }
      }
    }

    for (const [ident, entry] of pool.entries()) {
      if (!current.has(ident) && !hlSet.has(ident)) {
        entry.marker.remove();
        pool.delete(ident);
      }
    }

    // Cluster bubbles have no stable identity across pans/zooms (their
    // membership is recomputed from scratch each time), so they're simpler
    // to fully rebuild than to diff.
    for (const m of clusterRef.current) m.remove();
    clusterRef.current = clusters.map(c => {
      const color  = dominantClusterColor(c.members, isDark);
      const pinHeight = getClusterPinSize(c.members.length, zoom) * 1.25;
      const marker = L.marker([c.lat, c.lon], { icon: createClusterIcon(c.members.length, color, zoom), zIndexOffset: 500 });
      marker.bindTooltip(
        `<div style="font-family:sans-serif;font-size:11px;font-weight:700;">${c.members.length} airports</div>`,
        { direction: 'top', offset: [0, -pinHeight], opacity: 1, className: 'airport-tooltip' }
      );
      marker.on('click', () => {
        map.flyTo([c.lat, c.lon], Math.min(map.getZoom() + 3, 12), { animate: true, duration: 0.5 });
      });
      marker.addTo(map);
      return marker;
    });
  }, [airports, highlightedIcaos, isDark, map, viewTick]);

  useEffect(() => {
    const pool = poolRef.current;
    return () => {
      for (const entry of pool.values()) entry.marker.remove();
      pool.clear();
      for (const m of clusterRef.current) m.remove();
      clusterRef.current = [];
    };
  }, []);

  return null;
}

function MapCoordinatesControl({ isDark, hoverStore }) {
  const [coords, setCoords] = useState(null);
  const isHoveringFlight = useHovering(hoverStore);
  useMapEvents({
    mousemove(e) {
      if (e?.latlng) {
        setCoords({ lat: e.latlng.lat, lng: e.latlng.lng });
      }
    },
    mouseout() {
      setCoords(null);
    }
  });

  if (!coords || isHoveringFlight) return null;

  return (
    <div
      className="leaflet-bottom leaflet-left"
      style={{ marginBottom: '14px', marginLeft: '60px', pointerEvents: 'none', zIndex: 1000 }}
    >
      <div
        className="px-2.5 py-1 rounded-lg text-[11px] font-mono font-bold tracking-wider shadow-lg border backdrop-blur-md flex items-center gap-1.5 select-none"
        style={{
          backgroundColor: isDark ? 'rgba(10, 17, 43, 0.90)' : 'rgba(255, 255, 255, 0.90)',
          borderColor: isDark ? '#16223A' : '#e4e4e7',
          color: isDark ? '#A6B0D0' : '#475569',
        }}
      >
        <span style={{ color: '#3B82F6' }}>📍</span>
        <span>LAT: {coords.lat.toFixed(4)}°</span>
        <span className="opacity-40">|</span>
        <span>LON: {coords.lng.toFixed(4)}°</span>
      </div>
    </div>
  );
}

// ─── Geofence Helpers & Overlay Components ─────────────────────────────────────
function getKmDistance(lat1, lon1, lat2, lon2) {
  const R = 6371;
  const dLat = (lat2 - lat1) * Math.PI / 180;
  const dLon = (lon2 - lon1) * Math.PI / 180;
  const a = Math.sin(dLat / 2) * Math.sin(dLat / 2) +
            Math.cos(lat1 * Math.PI / 180) * Math.cos(lat2 * Math.PI / 180) *
            Math.sin(dLon / 2) * Math.sin(dLon / 2);
  const c = 2 * Math.atan2(Math.sqrt(a), Math.sqrt(1 - a));
  return R * c;
}

const GeofenceDrawController = ({ isDrawing, onDrawComplete, drawState, setDrawState }) => {
  useMapEvents({
    click(e) {
      if (!isDrawing) return;
      const { lat, lng } = e.latlng;
      if (!drawState.center) {
        setDrawState({ center: { lat, lng }, radius_km: 10 });
      } else {
        const finalDist = getKmDistance(drawState.center.lat, drawState.center.lng, lat, lng);
        const radius_km = Math.max(1, parseFloat(finalDist.toFixed(1)));
        onDrawComplete({
          lat: drawState.center.lat,
          lon: drawState.center.lng,
          radius_km
        });
        setDrawState({ center: null, radius_km: 0 });
      }
    },
    mousemove(e) {
      if (!isDrawing || !drawState.center) return;
      const { lat, lng } = e.latlng;
      const dist = getKmDistance(drawState.center.lat, drawState.center.lng, lat, lng);
      setDrawState(prev => ({ ...prev, radius_km: Math.max(0.5, parseFloat(dist.toFixed(1))) }));
    }
  });

  if (!isDrawing || !drawState.center) return null;

  return (
    <Circle
      center={[drawState.center.lat, drawState.center.lng]}
      radius={drawState.radius_km * 1000}
      pathOptions={{ color: '#3B82F6', fillColor: '#3B82F6', fillOpacity: 0.3, weight: 2, dashArray: '6, 6' }}
    >
      <Tooltip permanent direction="top" className="bg-[#0A112B] text-white border border-[#3B82F6] text-xs font-mono">
        Radius: {drawState.radius_km} km (Click to set circle boundary)
      </Tooltip>
    </Circle>
  );
};

const GeofenceOverlayLayer = memo(({ geofences }) => {
  const wrapRef = useWrapRef();
  if (!geofences || !geofences.length) return null;
  return (
    <>
      {geofences.map(gf => {
        if (gf.lat === undefined || gf.lon === undefined) return null;
        const radiusMeters = (parseFloat(gf.radius_km) || 25) * 1000;
        return (
          <Circle
            key={gf.id || `${gf.lat}_${gf.lon}`}
            center={[gf.lat, wrapLonNear(gf.lon, wrapRef)]}
            radius={radiusMeters}
            pathOptions={{ color: '#3B82F6', fillColor: '#3B82F6', fillOpacity: 0.22, weight: 2.5 }}
          >
            <Tooltip permanent direction="top" opacity={0.95} className="bg-[#0A112B] text-white border border-[#3B82F6] text-xs font-mono font-bold shadow-lg">
              <span>📍 Shared by the administrator: {gf.name || 'Geofence Zone'} ({gf.radius_km} km)</span>
            </Tooltip>
          </Circle>
        );
      })}
    </>
  );
});
GeofenceOverlayLayer.displayName = 'GeofenceOverlayLayer';

// ─── Main WorldMap component ──────────────────────────────────────────────────
export default function WorldMap({
  flights, selectedId, selectFlight,
  onMouseEnter, onMouseLeave,
  isDark, predictions, hoverStore, zoneSelection,
}) {
  const { user, ready } = useAuth();
  const isVerifiedAdmin = Boolean(ready && user?.role === 'admin' && user?.id);
  const canDrawGeofence = Boolean(ready && user?.id);     // admins draw shared (GEO-001) fences; everyone else draws private ones
  const { bounds, selectedPath, setPathPick, classificationFilter, selectedFlight: contextSelectedFlight, selectAllCategories, historySearchResults, isLive, sidebarMode, polCorridor, polCorridorVisible, focusPolCorridor, setPolCorridorVisible, watchlistItems, areaSearchResults } = useFlight();

  const [viewMode, setViewMode] = useState('vector');
  const [showAirports, setShowAirports] = useState(false);
  const [watchlistOnly, setWatchlistOnly] = useState(false);
  const watchlistSet = useMemo(() => new Set(watchlistItems
    .filter(item => item.is_active !== false && item.icao_hex)
    .map(item => String(item.icao_hex).trim().toUpperCase())), [watchlistItems]);
  const [airportFilters, setAirportFilters] = useState({
    priority: true, military: false, large: false, medium: false, small: false, heliport: false, other: false,
  });
  const [showAirportLegend, setShowAirportLegend] = useState(true);
  const [airports, setAirports] = useState([]);
  const [mapBounds, setMapBounds] = useState(null);
  const [mapZoom,   setMapZoom]   = useState(5);
  const [geoData, setGeoData] = useState(null);

  const [activeGeofences, setActiveGeofences] = useState([]);
  const [isDrawingGeofence, setIsDrawingGeofence] = useState(false);
  const [drawState, setDrawState] = useState({ center: null, radius_km: 0 });
  const [geofenceModal, setGeofenceModal] = useState(null);
  const [myGeofences, setMyGeofences] = useState([]);     // a non-admin's own private fences (private custom rules with a radius condition)
  // The drawn circle can be fine-tuned before saving (typed values replace the dragged ones)
  const [gfEdit, setGfEdit] = useState({ lat: '', lon: '', radius: '' });
  useEffect(() => {
    if (geofenceModal) setGfEdit({ lat: String(Number(geofenceModal.lat).toFixed(4)), lon: String(Number(geofenceModal.lon).toFixed(4)), radius: String(geofenceModal.radius_km) });
  }, [geofenceModal]);
  const [savingGeofence, setSavingGeofence] = useState(false);
  const [geofenceSaveNotice, setGeofenceSaveNotice] = useState('');
  const geofenceRequestRef = useRef(0);

  // Measure / area tools: one active at a time, and never together with DRAW GEOFENCE.
  const [activeTool, setActiveTool] = useState(null); // 'measure' | 'area' | null
  const [measure, setMeasure] = useState(EMPTY_MEASURE);
  const [area, setArea] = useState(EMPTY_AREA);
  const [statsSource, setStatsSource] = useState('active'); // 'active' or a saved polygon id
  const [onlyInside, setOnlyInside] = useState(false);
  const savedPolys = useSavedPolygons();
  const pins = usePins();
  const measureActive = activeTool === 'measure';
  const areaActive = activeTool === 'area';
  const pinActive = activeTool === 'pin';
  // User areas (circle / polygon / imported), drawn with DRAW GEOFENCE. drawMode: 'circle' | 'polygon' | 'shared-circle' (admin, GEO-001).
  const [drawMode, setDrawMode] = useState(null);
  const [areaUi, setAreaUi] = useState(null);                 // 'menu' | 'list' | 'import' | 'editor'
  const [userAreasList, setUserAreasList] = useState([]);
  const [areasInfo, setAreasInfo] = useState({ limit: 50 });
  const [areaScope, setAreaScope] = useState('mine');         // admins can review 'all'
  const [showMyAreas, setShowMyAreas] = useState(true);
  const [areaDraft, setAreaDraft] = useState(null);
  const [gfPoly, setGfPoly] = useState(EMPTY_AREA);
  const [areaPreview, setAreaPreview] = useState([]);
  const [areaFlyTarget, setAreaFlyTarget] = useState(null);
  const [areaSaving, setAreaSaving] = useState(false);
  const [areaNotice, setAreaNotice] = useState('');
  const keepDraftRef = useRef(null);
  const toggleTool = useCallback((tool) => {
    setActiveTool(prev => (prev === tool ? null : tool));
    setIsDrawingGeofence(false);
    setDrawState({ center: null, radius_km: 0 });
    setDrawMode(null); setAreaDraft(null); setGfPoly(EMPTY_AREA); setAreaUi(null);
  }, []);
  const closeTools = useCallback(() => setActiveTool(null), []);
  useEffect(() => {
    if (activeTool !== 'measure') setMeasure(EMPTY_MEASURE);
    if (activeTool !== 'area') { setArea(EMPTY_AREA); setOnlyInside(false); setStatsSource('active'); }
  }, [activeTool]);
  useEffect(() => { if (area.closed) setStatsSource('active'); }, [area.closed]);
  const geofenceAliveRef = useRef(true);

  const fetchGeofences = useCallback(async () => {
    if (!geofenceAliveRef.current) return;
    const requestId = ++geofenceRequestRef.current;
    try {
      const data = await api.rules.getAll();
      if (!geofenceAliveRef.current || requestId !== geofenceRequestRef.current) return;
      const rulesList = Array.isArray(data) ? data : (data.rules || []);
      const geoRule = rulesList.find(r => r.rule_code === 'GEO-001');
      if (geoRule && Array.isArray(geoRule.monitored_geofences)) {
        setActiveGeofences(geoRule.monitored_geofences);
      }
      if (!isVerifiedAdmin) {
        const cr = await api.rules.getCustom();
        if (!geofenceAliveRef.current || requestId !== geofenceRequestRef.current) return;
        setMyGeofences((cr.custom_rules || cr.rules || []).filter(r => r.audience === 'private' && r.editable !== false).flatMap(r => {
          const c = (r.conditions || []).find(x => x.operator === 'within_radius_km');
          return c && Number.isFinite(Number(c.target_lat)) && Number.isFinite(Number(c.target_lon))
            ? [{ id: r.rule_code, name: r.name, lat: Number(c.target_lat), lon: Number(c.target_lon), radius_km: Number(c.value) }] : [];
        }));
      }
    } catch (e) {
      if (geofenceAliveRef.current && requestId === geofenceRequestRef.current) console.error("Failed to fetch geofences in WorldMap:", e);
    }
  }, [isVerifiedAdmin]);

  const fetchUserAreas = useCallback(async () => {
    if (!user?.id) return;
    try {
      const res = await api.userAreas.list(areaScope === 'all' && isVerifiedAdmin);
      setUserAreasList(res.areas || []);
      setAreasInfo({ limit: res.limit || 50 });
    } catch (e) { console.error('Failed to fetch areas in WorldMap:', e); }
  }, [user?.id, areaScope, isVerifiedAdmin]);
  useEffect(() => {
    fetchUserAreas();
    window.addEventListener('userAreasUpdated', fetchUserAreas);
    return () => window.removeEventListener('userAreasUpdated', fetchUserAreas);
  }, [fetchUserAreas]);

  useEffect(() => {                       // deep link from the Rule Builder: /adsb-data/?geofence=draw | import | list
    try {
      const q = new URLSearchParams(window.location.search).get('geofence');
      if (q && user?.id) { setAreaUi(q === 'import' ? 'import' : q === 'list' ? 'list' : 'menu'); window.history.replaceState(null, '', window.location.pathname); }
    } catch { /* no URL access */ }
  }, [user?.id]);

  const cancelAreaDrawing = useCallback(() => {
    setDrawMode(null); setIsDrawingGeofence(false); setDrawState({ center: null, radius_km: 0 });
    setGfPoly(EMPTY_AREA); setAreaDraft(null); setAreaUi(null); setAreaNotice(''); keepDraftRef.current = null;
  }, []);
  const newDraftBase = () => keepDraftRef.current || { name: `Area ${userAreasList.length + 1}`, enabled: true, settings: defaultSettings(), schedule: null };
  const startDraw = (mode) => {
    setActiveTool(null); setAreaUi(null); setAreaDraft(null); setGfPoly(EMPTY_AREA); setAreaNotice('');
    setDrawMode(mode); setIsDrawingGeofence(mode === 'circle' || mode === 'shared-circle');
    setDrawState({ center: null, radius_km: 0 });
    if (mode === 'shared-circle') fetchGeofences();
  };
  const redrawArea = () => {
    const keep = areaDraft;
    keepDraftRef.current = keep;
    startDraw(keep.shape === 'polygon' ? 'polygon' : 'circle');
  };
  const onCircleDrawn = (res) => {
    if (drawMode === 'shared-circle') { setGeofenceModal(res); return; }
    const base = newDraftBase(); keepDraftRef.current = null;
    setAreaDraft({ ...base, shape: 'circle', lat: String(res.lat.toFixed(4)), lon: String(res.lon.toFixed(4)), radius: String(res.radius_km) });
    setIsDrawingGeofence(false); setAreaUi('editor');
  };
  useEffect(() => {                       // a closed polygon opens the editor
    if (drawMode === 'polygon' && gfPoly.closed && gfPoly.points.length >= 3 && !areaDraft) {
      const base = newDraftBase(); keepDraftRef.current = null;
      setGfPoly(g => ({ ...g, points: g.points.map(p => [Number(p[0].toFixed(5)), Number(p[1].toFixed(5))]) }));   // ~1 m is plenty
      setAreaDraft({ ...base, shape: 'polygon', lat: '', lon: '', radius: '' }); setAreaUi('editor');
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [drawMode, gfPoly.closed, gfPoly.points.length, areaDraft]);
  const editArea = (a) => {
    setActiveTool(null); setAreaNotice('');
    const cx = a.shape === 'polygon' ? describeComplex(a.geometry) : { complex: false };
    setAreaDraft({ id: a.id, name: a.name, shape: a.shape, lat: String(a.center_lat), lon: String(a.center_lon), radius: a.radius_km == null ? '' : String(a.radius_km),
      enabled: a.enabled !== false, settings: settingsFromArea(a.settings), schedule: scheduleFromArea(a), complex: cx.complex ? cx : null });
    if (cx.complex) { setGfPoly(EMPTY_AREA); setDrawMode(null); }                       // a shape from a file: kept as it is, only name/alerts/dates change
    else if (a.shape === 'polygon') { setGfPoly({ points: ringToPoints(a.geometry), closed: true }); setDrawMode('polygon'); } else { setGfPoly(EMPTY_AREA); setDrawMode('circle'); }
    setIsDrawingGeofence(false); setAreaUi('editor');
    setAreaFlyTarget({ bbox: a.bbox, t: Date.now() });
  };
  const saveArea = async (body, err) => {
    if (!body) { setAreaNotice(err); return; }
    setAreaSaving(true); setAreaNotice('');
    try {
      if (areaDraft.id) await api.userAreas.update(areaDraft.id, body); else await api.userAreas.create(body);
      await fetchUserAreas();
      cancelAreaDrawing();
      setGeofenceSaveNotice('Area saved. Its alerts go only to you.');
    } catch (e) { setAreaNotice(`Could not save the area: ${e.message}`); } finally { setAreaSaving(false); }
  };
  const flyToAreas = (areas) => {
    if (!areas.length) return;
    const b = areas.map(a => a.bbox);
    setAreaFlyTarget({ bbox: [Math.min(...b.map(x => x[0])), Math.min(...b.map(x => x[1])), Math.max(...b.map(x => x[2])), Math.max(...b.map(x => x[3]))], t: Date.now() });
  };

  useEffect(() => {
    geofenceAliveRef.current = true;
    const handleGeofencesUpdated = () => fetchGeofences();
    window.addEventListener('geofencesUpdated', handleGeofencesUpdated);
    const stopPolling = startVisiblePolling(fetchGeofences, { intervalMs: 10000 });
    return () => {
      geofenceAliveRef.current = false;
      geofenceRequestRef.current += 1;
      window.removeEventListener('geofencesUpdated', handleGeofencesUpdated);
      stopPolling();
    };
  }, [fetchGeofences]);

  useEffect(() => {
    fetch(INDIA_STATES_LOCAL)
      .then(r => { if (!r.ok) throw new Error('local'); return r.json(); })
      .then(d => setGeoData(d))
      .catch(() => fetch(INDIA_STATES_REMOTE).then(r=>r.json()).then(d=>setGeoData(d)).catch(()=>{}));
  }, []);

  const configuredTileUrl = isDark ? import.meta.env.VITE_ADSB_DARK_TILE_URL : import.meta.env.VITE_ADSB_LIGHT_TILE_URL;
  const configuredTileAttribution = isDark ? import.meta.env.VITE_ADSB_DARK_TILE_ATTRIBUTION : import.meta.env.VITE_ADSB_LIGHT_TILE_ATTRIBUTION;
  // Default tiles come from the LAN tile server, re-published same-origin under
  // /adsb-tiles (vite.config.js + nginx.conf) so plain-HTTP upstream isn't mixed content.
  const defaultVectorTile = isDark
    ? '/adsb-tiles/styles/dark-preview/{z}/{x}/{y}.png'
    : '/adsb-tiles/styles/basic-preview/{z}/{x}/{y}.png';
  const vectorTile = configuredTileUrl || defaultVectorTile;
  const tileConfigError = configuredTileUrl && !isAllowedTileUrl(configuredTileUrl)
    ? 'Configured map tiles must use HTTPS or a same-origin relative URL.'
    : configuredTileUrl && !configuredTileAttribution?.trim()
      ? 'Configured map tiles require provider attribution. Set the corresponding VITE_ADSB_*_TILE_ATTRIBUTION value.'
      : null;
  const activeTileConfigError = viewMode === 'vector' ? tileConfigError : null;
  const vectorAttribution = configuredTileUrl
    ? escapeAttribution(configuredTileAttribution || '')
    : '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap contributors</a>';
  const satelliteTile = 'https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}';

  // Zoom-gated view of the legend checkboxes: a type only reaches the fetch
  // (and the network) once both the user has it checked AND the current zoom
  // tier unlocks it, so zooming out never re-requests the categories it just
  // hid.
  const zoomAllowedAirportTypes = useMemo(() => getZoomAllowedAirportTypes(mapZoom), [mapZoom]);
  const zoomGatedAirportFilters = useMemo(() => {
    const out = {};
    for (const k of Object.keys(airportFilters)) out[k] = !!airportFilters[k] && !!zoomAllowedAirportTypes[k];
    return out;
  }, [airportFilters, zoomAllowedAirportTypes]);

  const fetchAirportsTimerRef = useRef(null);
  useEffect(() => {
    if (!showAirports || !mapBounds) { setAirports([]); return; }
    if (fetchAirportsTimerRef.current) clearTimeout(fetchAirportsTimerRef.current);
    let cancelled = false;
    const controller = new AbortController();
    fetchAirportsTimerRef.current = setTimeout(async () => {
      try {
        const sw = mapBounds.getSouthWest();
        const ne = mapBounds.getNorthEast();
        const filterParams = [
          `priority=${zoomGatedAirportFilters.priority ? 'true' : 'false'}`,
          `military=${zoomGatedAirportFilters.military ? 'true' : 'false'}`,
          `large=${zoomGatedAirportFilters.large ? 'true' : 'false'}`,
          `medium=${zoomGatedAirportFilters.medium ? 'true' : 'false'}`,
          `small=${zoomGatedAirportFilters.small ? 'true' : 'false'}`,
          `heliport=${zoomGatedAirportFilters.heliport ? 'true' : 'false'}`,
          `other=${zoomGatedAirportFilters.other ? 'true' : 'false'}`,
        ].join('&');
        // The API takes one lon_min..lon_max range: a view across the antimeridian (w > e once normalised) is
        // asked for as its two sides, so the airports past 180 deg are not left out.
        const { w, e } = apiBounds(mapBounds);
        const ranges = w <= e ? [[w, e]] : [[w, 180], [-180, e]];
        const fetchRange = async ([lo, hi]) => {
          const qs = `lat_min=${sw.lat.toFixed(4)}&lat_max=${ne.lat.toFixed(4)}&lon_min=${lo.toFixed(4)}&lon_max=${hi.toFixed(4)}&zoom=${mapZoom}&${filterParams}`;
          let res = await fetch(`/api/airports?${qs}`, { headers: adsbAuthHeaders(), signal: controller.signal });
          if (cancelled) return null;
          if (!res.ok) {
            res = await fetch(`/api/adsb/api/airports?${qs}`, { headers: adsbAuthHeaders(), signal: controller.signal });
            if (cancelled) return null;
          }
          if (!res.ok) {
            console.error('Airport fetch failed:', res.status);
            return null;
          }
          return res.json();
        };
        const parts = await Promise.all(ranges.map(fetchRange));
        if (cancelled || parts.some(p => p == null)) return;
        const data = parts.length === 1 ? parts[0] : parts.flat();
        if (cancelled) return;
        setAirports(data);
      } catch (e) {
        if (cancelled || e?.name === 'AbortError') return;
        console.error('Airport fetch error:', e);
      }
    }, 150);
    return () => {
      cancelled = true;
      controller.abort();
      if (fetchAirportsTimerRef.current) clearTimeout(fetchAirportsTimerRef.current);
    };
  }, [showAirports, mapBounds, mapZoom, zoomGatedAirportFilters]);

  const visibleFlights = useMemo(() => {
    let list = (flights || []).filter(f => f.latLon && f.latLon[0] != null);
    
    if (!areaSearchResults && (!isLive || sidebarMode === 'history') && historySearchResults && historySearchResults.length > 0) {
      const addedIds = new Set(list.map(f => f.id));
      for (const hf of historySearchResults) {
        if (hf && hf.latLon && hf.latLon[0] != null && !addedIds.has(hf.id)) {
          list.push(hf);
          addedIds.add(hf.id);
        }
      }
    }

    if (contextSelectedFlight && contextSelectedFlight.latLon && contextSelectedFlight.latLon[0] != null) {
      if (!list.some(f => f.id === contextSelectedFlight.id)) {
        list.push(contextSelectedFlight);
      }
    }
    if (watchlistOnly) {
      list = list.filter(f => {
        const hex = String(f.hex || f.id || '').toUpperCase();
        const callsign = String(f.callsign || '').toUpperCase();
        return watchlistSet.has(hex);
      });
    }
    return list;
  }, [flights, contextSelectedFlight, watchlistOnly, watchlistSet, historySearchResults, isLive, areaSearchResults]);

  const selectedFlight = useMemo(
    () => flights.find(fl => fl.id === selectedId) || contextSelectedFlight,
    [flights, selectedId, contextSelectedFlight]);
  const polCallsign = String(selectedFlight?.callsign || selectedFlight?.hex || 'aircraft').trim().toUpperCase() || 'AIRCRAFT';
  const polCellCount = Array.isArray(polCorridor) ? polCorridor.length : 0;

  const statsPolygon = useMemo(() => {
    if (!areaActive) return null;
    if (statsSource !== 'active') return savedPolys.items.find(p => p.id === statsSource)?.points || null;
    return area.closed && area.points.length >= 3 ? area.points : null;
  }, [areaActive, statsSource, savedPolys.items, area]);
  // Recomputed when the polygon or the drawn flight list changes -- never on mouse move.
  const insideFlights = useMemo(() => {
    if (!statsPolygon) return [];
    return visibleFlights.filter(f => pointInPolygon(f.latLon, statsPolygon));
  }, [statsPolygon, visibleFlights]);
  // While a PoL corridor is on the map, only its aircraft is drawn so the corridor reads clearly.
  const corridorsShown = polCorridorVisible && Array.isArray(polCorridor) && polCorridor.length > 0;
  const mapFlights = useMemo(() => {
    if (corridorsShown) return visibleFlights.filter(f => f.id === selectedId);
    if (!(areaActive && onlyInside && statsPolygon)) return visibleFlights;
    const keep = new Set(insideFlights.map(f => f.id));
    return visibleFlights.filter(f => keep.has(f.id) || f.id === selectedId);
  }, [corridorsShown, areaActive, onlyInside, statsPolygon, visibleFlights, insideFlights, selectedId]);
  const noopSelect = useCallback(() => {}, []);
  const drawnSavedPolys = useMemo(
    () => savedPolys.items.filter(p => p.shown !== false && (areaActive || p.pinned)),
    [savedPolys.items, areaActive]);
  const flyToPin = useCallback((lat, lon) => {
    const map = mapRef.current;
    if (map) map.flyTo([lat, lon], Math.max(map.getZoom(), 8), { animate: true, duration: 0.8 });
  }, []);
  const startMeasureFromSelected = useCallback(() => {
    const f = selectedFlight;
    if (!f?.latLon || f.latLon[0] == null) return;
    const spd = flightSpeedKts(f);
    setMeasure({
      points: [{ lat: f.latLon[0], lon: f.latLon[1], label: flightLabel(f) }],
      finished: false, speedKts: spd != null && spd >= 50 ? spd : null,
    });
  }, [selectedFlight]);

  // Highlighted airport ICAO codes (origin + destination of selected flight, plus any airport in active alerts)
  const highlightedAirportIcaos = useMemo(() => {
    if (!selectedFlight) return [];
    const codes = [];
    if (selectedFlight.origin_airport_icao && selectedFlight.origin_airport_icao !== '----') codes.push(selectedFlight.origin_airport_icao);
    if (selectedFlight.destination_airport_icao && selectedFlight.destination_airport_icao !== '----') codes.push(selectedFlight.destination_airport_icao);
    if (selectedFlight.raw?.origin_airport_icao && selectedFlight.raw.origin_airport_icao !== '----') codes.push(selectedFlight.raw.origin_airport_icao);
    if (selectedFlight.raw?.destination_airport_icao && selectedFlight.raw.destination_airport_icao !== '----') codes.push(selectedFlight.raw.destination_airport_icao);
    if (selectedFlight.origin && selectedFlight.origin !== '----' && selectedFlight.origin.length >= 3 && selectedFlight.origin.length <= 16) codes.push(selectedFlight.origin);
    if (selectedFlight.destination && selectedFlight.destination !== '----' && selectedFlight.destination.length >= 3 && selectedFlight.destination.length <= 16) codes.push(selectedFlight.destination);

    // Extract any airbase/airport from alert descriptions or rule parameters
    // E.g. "[AIR-001] Priority Airbase Security Alert: China aircraft 11055 operating near Priority Airbase Dingxin Air Base (CN-AFB-027)"
    const textToScan = [
      selectedFlight.anomaly_description,
      selectedFlight.raw?.anomaly_description,
      selectedFlight.raw?.description,
      selectedFlight.description,
      selectedFlight.raw?.reason,
    ].filter(Boolean).join(' ');

    if (textToScan) {
      const parenMatches = textToScan.match(/\(([A-Za-z0-9_-]+)\)/g);
      if (parenMatches) {
        for (const pm of parenMatches) {
          const inner = pm.replace(/[()]/g, '').trim().toUpperCase();
          if (inner && inner.length >= 3 && inner.length <= 16 && !['UNKNOWN', 'MILITARY', 'CIVILIAN', 'CRITICAL', 'HIGH', 'MEDIUM', 'LOW'].includes(inner)) {
            codes.push(inner);
          }
        }
      }
    }

    if (selectedFlight.raw?.rule_parameters?.airport) {
      codes.push(selectedFlight.raw.rule_parameters.airport);
    }
    if (selectedFlight.raw?.rule_parameters?.airports) {
      const arr = Array.isArray(selectedFlight.raw.rule_parameters.airports) ? selectedFlight.raw.rule_parameters.airports : [selectedFlight.raw.rule_parameters.airports];
      codes.push(...arr);
    }
    if (selectedFlight.raw?.monitored_airports) {
      const arr = Array.isArray(selectedFlight.raw.monitored_airports) ? selectedFlight.raw.monitored_airports : [selectedFlight.raw.monitored_airports];
      codes.push(...arr);
    }

    return [...new Set(codes.map(c => String(c).toUpperCase().trim()).filter(Boolean))];
  }, [selectedFlight]);

  const [pinnedAirports, setPinnedAirports] = useState([]);
  const airportLookupCacheRef = useRef(new Map());
  useEffect(() => {
    if (!highlightedAirportIcaos.length) { setPinnedAirports([]); return; }
    let active = true;
    (async () => {
      const pinned = [];
      const pinnedIdents = new Set();

      // Gather any already present in `airports` state
      for (const a of airports) {
        const id = String(a.ident || '').toUpperCase();
        if (highlightedAirportIcaos.includes(id) && !pinnedIdents.has(id)) {
          pinned.push(a);
          pinnedIdents.add(id);
        }
      }

      // Fetch missing ones from search API
      const missing = highlightedAirportIcaos.filter(ic => !pinnedIdents.has(ic));
      for (const icao of missing) {
        const code = String(icao).toUpperCase();
        if (airportLookupCacheRef.current.has(code)) {
          const cached = airportLookupCacheRef.current.get(code);
          if (cached && !pinnedIdents.has(code)) {
            pinned.push(cached);
            pinnedIdents.add(code);
          }
          continue;
        }
        try {
          const res = await fetch(
            `/api/airports/search?q=${encodeURIComponent(icao)}`,
            { headers: adsbAuthHeaders() },
          );
          if (!res.ok) continue;
          const data = await res.json();
          const apt  = Array.isArray(data) ? (data.find(a => String(a.ident || '').toUpperCase() === code) || data[0]) : null;
          airportLookupCacheRef.current.set(code, apt || null);
          if (apt && !pinnedIdents.has(String(apt.ident || '').toUpperCase())) {
            pinned.push(apt);
            pinnedIdents.add(String(apt.ident || '').toUpperCase());
          }
        } catch { airportLookupCacheRef.current.set(code, null); }
      }
      if (active) setPinnedAirports(pinned);
    })();
    return () => { active = false; };
  }, [highlightedAirportIcaos, airports]);

  const allAirportsToShow = useMemo(() => {
    if (!showAirports && !pinnedAirports.length) return pinnedAirports;
    if (!showAirports) return pinnedAirports;
    const combined = [...airports];
    const existingIdents = new Set(airports.map(a => a.ident));
    for (const pa of pinnedAirports) {
      if (!existingIdents.has(pa.ident)) combined.push(pa);
    }
    return combined;
  }, [showAirports, airports, pinnedAirports]);

  const filteredAirports = useMemo(() => {
    const highlighted = new Set(highlightedAirportIcaos.map(c => String(c).toUpperCase()));
    
    // When showAirports layer toggle is OFF, STILL show pinned/alert/route airports for the selected flight!
    if (!showAirports) {
      return pinnedAirports.filter(apt => highlighted.has(String(apt.ident || '').toUpperCase()));
    }

    if (!allAirportsToShow || !allAirportsToShow.length) return [];
    return allAirportsToShow.filter(apt => {
      // Pinned origin/destination/alert airports stay visible regardless of zoom tier
      if (highlighted.has(String(apt.ident || '').toUpperCase())) return true;
      const gated = zoomGatedAirportFilters;
      if (apt.is_priority) return !!gated.priority;
      if (apt.is_military) return !!gated.military;
      if (apt.type === 'large_airport') return !!gated.large;
      if (apt.type === 'medium_airport') return !!gated.medium;
      if (apt.type === 'small_airport') return !!gated.small;
      if (apt.type === 'heliport' || apt.type === 'helipad') return !!gated.heliport;
      return !!gated.other;
    });
  }, [allAirportsToShow, zoomGatedAirportFilters, showAirports, highlightedAirportIcaos, pinnedAirports]);

  const mapRef = useRef(null);
  const handleOverview = useCallback(() => {
    const map = mapRef.current;
    if (!map) return;
    if (bounds) {
      map.fitBounds(L.latLngBounds([bounds.latMin, bounds.lonMin], [bounds.latMax, bounds.lonMax]), { padding: [50,50], animate: true });
    } else {
      map.setView([22, 79], 5, { animate: true });
    }
  }, [bounds]);

  const handleBoundsChange = useCallback((b) => setMapBounds(b), []);
  const handleZoomChange   = useCallback((z) => setMapZoom(z), []);

  return (
    <div className="relative w-full h-full">

      {/* ── Left-side Watchlist Filter Button Overlay ── */}
      <div className="absolute z-[1001]" style={{ top: '14px', left: '14px' }}>
        <button
          onClick={() => {
            setWatchlistOnly(v => {
              const nextState = !v;
              if (nextState && selectAllCategories) {
                selectAllCategories();
              }
              return nextState;
            });
          }}
          className={`flex items-center gap-2 px-3 py-2 rounded-xl text-[10px] font-mono font-bold tracking-wider shadow-xl border transition-all duration-200 cursor-pointer backdrop-blur-md ${
            watchlistOnly
              ? 'bg-amber-500 text-slate-950 border-amber-400 shadow-[0_0_15px_rgba(245,158,11,0.3)]'
              : (isDark ? 'bg-[#0A112B]/90 text-amber-400 border-[#16223A] hover:border-amber-400/50 hover:bg-[#0F1A2E]' : 'bg-white text-amber-600 border-slate-200 hover:bg-slate-50')
          }`}
          title="Filter map to display only aircraft registered in your User Preferences Watchlist"
        >
          <span className={`w-2 h-2 rounded-full flex-shrink-0 ${watchlistOnly ? 'bg-black animate-ping' : 'bg-amber-400 animate-pulse'}`} />
          <span>{watchlistOnly ? `WATCHLIST ACTIVE (${watchlistSet.size} WATCHED)` : 'WATCHLIST ONLY'}</span>
        </button>
      </div>

      {/* ── Control bar (top-right overlay) ── */}
      {/* Spans from just right of the WATCHLIST pill to the detail panel, so the buttons wrap into
          rows instead of sliding over the pill; empty space passes clicks through to the map. */}
      <div className="absolute z-[1001]" style={{ top: '14px', left: '180px', pointerEvents: 'none', right: contextSelectedFlight ? 'calc(var(--adsb-detail-panel-offset, 420px) + 16px)' : '14px' }}>
        <div className="flex flex-col gap-2 items-end [&>*]:pointer-events-auto">
         <div className="flex flex-wrap justify-end items-center gap-2 [&>*]:pointer-events-auto" style={{ pointerEvents: 'none' }}>

          {/* Overview (fit all) -- only while a flight is selected */}
          {selectedId && (
            <button onClick={handleOverview}
              className="flex items-center gap-1.5 px-3 py-1.5 rounded-xl text-[9px] font-mono font-bold tracking-wider shadow-xl border cursor-pointer backdrop-blur-md hover:scale-[1.02] active:scale-[0.98] transition-all duration-150"
              style={{ backgroundColor: isDark?'rgba(10, 17, 43, 0.92)':'rgba(255,255,255,0.95)', borderColor: isDark?'#16223A':'#e4e4e7', color: isDark?'#f8fafc':'#1e293b' }}>
              <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.5">
                <path d="M15 3h6v6M9 21H3v-6M21 3l-7 7M3 21l7-7" />
              </svg>
              OVERVIEW
            </button>
          )}

          {/* View mode toggle */}
          <div className="p-1 rounded-xl shadow-xl flex items-center gap-1 border backdrop-blur-md"
            style={{ backgroundColor: isDark ? 'rgba(10, 17, 43, 0.92)' : 'rgba(255,255,255,0.95)',
                     borderColor: isDark ? '#16223A' : '#e4e4e7' }}>
            {['vector','satellite'].map(mode => (
              <button key={mode} onClick={() => setViewMode(mode)}
                className="px-2.5 py-1 rounded-lg text-[9px] font-mono font-bold tracking-wider relative transition-colors"
                style={{ color: viewMode === mode ? (isDark ? '#ffffff' : '#1d4ed8') : (isDark ? '#8492D3' : '#64748b') }}>
                <span className="relative z-10">{mode === 'vector' ? '🗺 MAP' : '🛰 SAT'}</span>
                {viewMode === mode && (
                  <motion.div layoutId="mapModeBg" className="absolute inset-0 rounded-lg bg-[#3B82F6]/20 border border-[#3B82F6]/50"
                    style={{ boxShadow: '0 0 10px rgba(59,130,246,0.2)' }}
                    transition={{ type: 'spring', bounce: 0.2, duration: 0.4 }} />
                )}
              </button>
            ))}
          </div>

          <div className="flex flex-wrap justify-end items-center gap-2">
            {/* Admins draw shared geofences (GEO-001); every other signed-in user draws private ones that alert only them. */}
            {canDrawGeofence && <div className="relative"><button
              onClick={() => {
                setActiveTool(null);
                if (drawMode || areaUi === 'editor') { cancelAreaDrawing(); return; }
                setAreaUi(prev => (prev === 'menu' ? null : 'menu'));
              }}
              className={`flex items-center gap-1.5 px-3 py-1.5 rounded-xl text-[9px] font-mono font-bold tracking-wider shadow-xl border transition-all duration-150 backdrop-blur-md hover:scale-[1.02] active:scale-[0.98] ${
                (drawMode || areaUi === 'menu')
                  ? 'bg-blue-500/20 text-blue-400 border-blue-500 shadow-[0_0_12px_rgba(59,130,246,0.3)]'
                  : (isDark ? 'bg-[#0A112B]/90 text-slate-300 border-[#16223A] hover:border-blue-500/50' : 'bg-white text-slate-700 border-slate-200')
              }`}
              title="Draw a circle or a polygon, or import areas from a file, and choose what to be alerted about"
            >
              <span>📍</span>
              <span>{(drawMode || areaUi === 'editor') ? 'CANCEL DRAWING' : 'DRAW GEOFENCE'}</span>
            </button>
            {areaUi === 'menu' && !drawMode && (
              <div role="menu" className="absolute right-0 top-full mt-1 z-[1100] min-w-[230px] rounded-xl border shadow-2xl backdrop-blur-md p-1 flex flex-col font-mono text-[10px]"
                style={{ backgroundColor: isDark ? 'rgba(10,17,43,0.97)' : 'rgba(255,255,255,0.98)', borderColor: isDark ? '#16223A' : '#e4e4e7', color: isDark ? '#EEEEF5' : '#0f172a' }}>
                {[
                  ['circle', '◯  Circle', 'Click the centre, then click again for the radius', () => startDraw('circle')],
                  ['polygon', '⬠  Polygon', 'Click the corners; close on the first corner, double-click or press Enter', () => startDraw('polygon')],
                  ['import', '⬆  Import from file…', 'CSV, Excel, GeoJSON or KML, with a downloadable template', () => { setActiveTool(null); setAreaUi('import'); }],
                  ['list', `☰  My areas (${userAreasList.length})`, 'Review, edit, switch alerts on or off, delete', () => { setActiveTool(null); setAreaUi('list'); }],
                  ...(isVerifiedAdmin ? [['shared', '👥  Shared circle (GEO-001, everyone)', 'Admin: a circle every user is alerted about', () => startDraw('shared-circle')]] : []),
                ].map(([k, label, tip, fn]) => (
                  <button key={k} type="button" role="menuitem" title={tip} onClick={fn}
                    className="text-left px-3 py-1.5 rounded-lg hover:bg-blue-500/15 font-bold tracking-wide">{label}</button>
                ))}
              </div>
            )}</div>}

            {[
              ['measure', 'MEASURE', 'Measure distance and bearing',
                <svg key="i" width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
                  <path d="M3 17L17 3l4 4L7 21z" /><path d="M7 13l2 2M10 10l2 2M13 7l2 2" />
                </svg>],
              ['area', 'AREA', 'Draw a polygon: area, perimeter and aircraft inside',
                <svg key="i" width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinejoin="round">
                  <path d="M12 3l8 6-3 11H7L4 9z" />
                </svg>],
              ['pin', 'PIN', 'Drop pins from coordinates or by clicking the map',
                <svg key="i" width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
                  <path d="M12 21s-7-6.2-7-11.5a7 7 0 0 1 14 0C19 14.8 12 21 12 21z" /><circle cx="12" cy="9.5" r="2.5" />
                </svg>],
            ].map(([tool, label, tip, icon]) => {
              const on = activeTool === tool;
              return (
                <button key={tool} type="button" onClick={() => toggleTool(tool)} title={tip} aria-pressed={on}
                  className="flex items-center gap-1.5 px-3 py-1.5 rounded-xl text-[9px] font-mono font-bold tracking-wider shadow-xl border transition-all duration-150 backdrop-blur-md hover:scale-[1.02] active:scale-[0.98]"
                  style={{
                    backgroundColor: on
                      ? (isDark ? 'rgba(59, 130, 246, 0.15)' : 'rgba(37, 99, 235, 0.15)')
                      : (isDark ? 'rgba(10, 17, 43, 0.92)' : 'rgba(255, 255, 255, 0.95)'),
                    borderColor: on ? '#3B82F6' : (isDark ? '#16223A' : '#e4e4e7'),
                    color: on ? '#3B82F6' : (isDark ? '#8492D3' : '#64748b'),
                  }}>
                  {icon}
                  {label}
                </button>
              );
            })}

            {/* Show Airports toggle */}
            <button
              onClick={() => setShowAirports(v => !v)}
              className="flex items-center gap-1.5 px-3 py-1.5 rounded-xl text-[9px] font-mono font-bold tracking-wider shadow-xl border transition-all duration-150 backdrop-blur-md hover:scale-[1.02] active:scale-[0.98]"
              style={{
                backgroundColor: showAirports
                  ? (isDark ? 'rgba(59, 130, 246, 0.15)' : 'rgba(37, 99, 235, 0.15)')
                  : (isDark ? 'rgba(10, 17, 43, 0.92)' : 'rgba(255, 255, 255, 0.95)'),
                borderColor: showAirports ? '#3B82F6' : (isDark ? '#16223A' : '#e4e4e7'),
                color: showAirports ? '#3B82F6' : (isDark ? '#8492D3' : '#64748b'),
              }}>
              <svg width="12" height="12" viewBox="0 0 24 24" fill="currentColor">
                <path d="M12 2L8 8h2v3H7l-3 5h4v6h8v-6h4l-3-5h-3V8h2L12 2z"/>
              </svg>
              AIRPORTS
            </button>
          </div>
         </div>

          {showAirports && (
            <div className="mt-2 p-2 rounded-2xl shadow-2xl" style={{ backgroundColor: isDark?'rgba(12,12,12,0.9)':'rgba(255,255,255,0.95)', border:`1px solid ${isDark?'#222':'#e6e6e6'}` }}>
              <div className="flex items-center justify-between mb-2">
                <div className="text-[11px] font-semibold" style={{ color: isDark? '#f1f5f9' : '#0f172a' }}>Airports</div>
                <button onClick={() => setShowAirportLegend(s => !s)} className="text-[11px] px-2 py-1 rounded-md" style={{ color: isDark? '#9ca3af' : '#6b7280' }}>{showAirportLegend ? 'Hide' : 'Show'}</button>
              </div>
              {showAirportLegend && (
                <div className="flex flex-col gap-1.5">
                  {[
                    ['priority', 'Priority Airbases', '#EC4899', 'Customer airbases & priority airbases'],
                    ['military', 'Military',  '#9D174D',  'Air force, naval, army airbases'],
                    ['large',    'Large',     '#7C3AED',  'Major international airports'],
                    ['medium',   'Medium',    '#A78BFA',  'Regional & domestic airports'],
                    ['small',    'Small',     '#C4B5FD',  'GA, grass strips, local fields'],
                    ['heliport', 'Heliport',  '#D946EF',  'Helipads & rooftop heliports'],
                    ['other',    'Other',     '#9CA3AF',  'Closed · Seaplane · Balloonport'],
                  ].map(([k, label, color, subtitle]) => {
                    const hiddenByZoom = !!airportFilters[k] && !zoomAllowedAirportTypes[k];
                    return (
                    <label key={k} className="flex items-start gap-2 cursor-pointer" style={{ color: isDark ? '#e6eef8' : '#0f172a' }}>
                      <input
                        type="checkbox"
                        checked={!!airportFilters[k]}
                        onChange={() => setAirportFilters(prev => ({ ...prev, [k]: !prev[k] }))}
                        className="mt-0.5 cursor-pointer"
                        style={{ accentColor: color }}
                      />
                      <span className="w-3 h-3 mt-0.5 inline-block rounded-sm flex-shrink-0" style={{ background: color, boxShadow: '0 1px 3px rgba(0,0,0,0.25)' }} />
                      <div className="flex flex-col leading-tight">
                        <span className="text-[12px] font-medium">
                          {label}
                          {hiddenByZoom && (
                            <span className="ml-1.5 text-[8px] font-mono font-semibold tracking-wide opacity-70">(zoom in to see)</span>
                          )}
                        </span>
                        <span className="text-[9px] opacity-50">{subtitle}</span>
                      </div>
                    </label>
                    );
                  })}
                </div>
              )}
            </div>
          )}
        </div>
      </div>

      {/* The world repeats sideways like FlightRadar24 (worldCopyJump keeps the centre on the main copy), and every
          layer is drawn on the copy nearest the view (lib/mapWrap.js), so the Pacific reads continuously. WorldFill
          stops zooming out once the world would be narrower than the map, and panning stops at the poles. */}
      <MapContainer center={[22,79]} zoom={5} ref={mapRef}
        worldCopyJump maxBounds={[[-85, -1e5], [85, 1e5]]} maxBoundsViscosity={1.0}
        style={{ width:'100%', height:'100%', background: isDark?'#020617':'#f8fafc' }}
        zoomControl={false} attributionControl={true} preferCanvas={true}>

        <WorldFill />
        <MapEventsHandler onBoundsChange={handleBoundsChange} onZoomChange={handleZoomChange} />
        <MapController selectedFlight={selectedFlight} historySearchResults={historySearchResults} isLive={isLive} sidebarMode={sidebarMode} />

        {!activeTileConfigError && <TileLayer key={`${viewMode}_${isDark}`} url={viewMode==='vector' ? vectorTile : satelliteTile}
          attribution={viewMode === 'vector' ? vectorAttribution : 'Tiles &copy; Esri'} />}
        <ZoomControl position="bottomleft" />
        <MapCoordinatesControl isDark={isDark} hoverStore={hoverStore} />
        <StatesLayer data={geoData} isDark={isDark} viewMode={viewMode} />
        {zoneSelection && <ZoneOverlay selection={zoneSelection} isDark={isDark} />}

        {polCorridorVisible && Array.isArray(polCorridor) && (
          <PolCorridorLayer rings={polCorridor} label={polCallsign} />
        )}

        {activeTileConfigError && <div role="alert" className="absolute top-20 left-1/2 -translate-x-1/2 z-[1200] max-w-md rounded-lg border border-amber-500/50 bg-slate-950/95 px-4 py-3 text-center text-xs text-amber-200 shadow-xl">
          Map tiles unavailable: {activeTileConfigError}
        </div>}

        {/* ── Active GEO-001 Geofence Circles Overlay (Visible strictly when DRAW GEOFENCE mode is active) ── */}
        {(isDrawingGeofence || geofenceModal || areaUi !== null || drawMode !== null) && <GeofenceOverlayLayer geofences={[...activeGeofences, ...myGeofences]} />}
        <UserAreasLayer areas={userAreasList.filter(a => a.id !== areaDraft?.id || areaDraft?.complex)} show={showMyAreas && (areaUi !== null || drawMode !== null)} isDark={isDark} preview={areaPreview}
          draftCircle={areaDraft?.shape === 'circle' ? { lat: Number(areaDraft.lat), lon: Number(areaDraft.lon), radius_km: Number(areaDraft.radius) } : null} />
        <AreaFlyTo target={areaFlyTarget} />
        <AreaTool active={drawMode === 'polygon'} area={gfPoly} setArea={setGfPoly} saved={[]} isDark={isDark} onExit={cancelAreaDrawing} />

        {/* ── Interactive Drag & Draw Circle Handler ── */}
        <GeofenceDrawController
          isDrawing={isDrawingGeofence}
          drawState={drawState}
          setDrawState={setDrawState}
          onDrawComplete={onCircleDrawn}
        />

        {/* ── Measure / area tools (selection is gated off below while one is active) ── */}
        <MeasureTool active={measureActive} state={measure} setState={setMeasure} flights={mapFlights} isDark={isDark} onExit={closeTools} />
        <AreaTool active={areaActive} area={area} setArea={setArea} saved={drawnSavedPolys} isDark={isDark} onExit={closeTools} />

        <PinTool active={pinActive} pins={pins} isDark={isDark} onExit={closeTools} />

        {/* ── Airport markers (shown when airport layer is enabled or when an alert/flight airport is active) ── */}
        {(showAirports || filteredAirports.length > 0) && (
          <AirportMarkersLayer
            airports={filteredAirports}
            highlightedIcaos={highlightedAirportIcaos}
            isDark={isDark}
          />
        )}

        {/* ── FlightRadar24-style aircraft animation layer ── */}
        <AircraftLayer
          flights={mapFlights}
          selectedId={selectedId}
          selectFlight={activeTool ? noopSelect : selectFlight}
          predictions={predictions}
          selectedPath={selectedPath}
          onMouseEnter={onMouseEnter}
          onMouseLeave={onMouseLeave}
          watchlistSet={watchlistSet}
          onPathPick={activeTool || isDrawingGeofence ? undefined : setPathPick}
        />
      </MapContainer>

      {polCorridorVisible && polCellCount > 0 && (
        <div
          className="absolute z-[1001] flex items-center gap-2 px-3 py-1.5 rounded-xl border text-[10px] font-mono font-bold shadow-xl backdrop-blur-md"
          style={{
            bottom: '60px', left: '56px', maxWidth: 'calc(100% - 300px)',
            backgroundColor: isDark ? 'rgba(10, 17, 43, 0.92)' : 'rgba(255,255,255,0.95)',
            borderColor: isDark ? '#16223A' : '#e4e4e7',
            color: isDark ? '#EEEEF5' : '#0f172a',
          }}
        >
          <span className="inline-block w-2.5 h-2.5 rounded-sm shrink-0" style={{ background: '#22c55e', border: '1.5px solid #4ade80' }} />
          <span className="truncate" title="Other aircraft are hidden while the corridors are shown">PoL corridors · {polCallsign} · {polCellCount.toLocaleString('en-US')} cells · other aircraft hidden</span>
          <button type="button" onClick={() => setPolCorridorVisible(false)}
            className="px-2 py-0.5 rounded-md border border-emerald-500/50 text-emerald-500 hover:bg-emerald-500/10">Hide</button>
          <button type="button" onClick={focusPolCorridor}
            className="px-2 py-0.5 rounded-md border border-emerald-500/50 text-emerald-500 hover:bg-emerald-500/10">Zoom</button>
        </div>
      )}

      {areaUi === 'editor' && areaDraft && (
        <AreaEditorPanel isDark={isDark} mode={areaDraft.id ? 'edit' : 'create'} draft={areaDraft} setDraft={setAreaDraft}
          points={gfPoly.points} setPoints={(pts) => setGfPoly({ points: pts, closed: true })}
          onSave={saveArea} onCancel={cancelAreaDrawing} onRedraw={redrawArea} saving={areaSaving} notice={areaNotice} />
      )}
      {areaUi === 'import' && (
        <AreaImportPanel isDark={isDark}
          onPreview={(a) => { setAreaPreview(a); flyToAreas(a); }}
          onClose={() => { setAreaPreview([]); setAreaUi(null); }}
          onSaved={(res) => { fetchUserAreas(); setAreaPreview([]); setAreaUi('list'); flyToAreas(res.areas || []);
            setGeofenceSaveNotice(`${res.saved} area${res.saved === 1 ? '' : 's'} imported${res.errors?.length ? ` (${res.errors.length} skipped)` : ''}. Alerts go only to you.`); }} />
      )}
      {areaUi === 'list' && (
        <MyAreasPanel isDark={isDark} areas={userAreasList} limit={areasInfo.limit} isAdmin={isVerifiedAdmin} scope={areaScope} setScope={setAreaScope}
          showOnMap={showMyAreas} setShowOnMap={setShowMyAreas} onClose={() => setAreaUi(null)}
          onZoom={(a) => setAreaFlyTarget({ bbox: a.bbox, t: Date.now() })} onEdit={editArea} onChanged={fetchUserAreas}
          onNew={() => setAreaUi('menu')} onImport={() => setAreaUi('import')}
          sharedAreas={activeGeofences} onZoomShared={(g) => { const dLat = (Number(g.radius_km) || 25) / 111.195; const dLon = dLat / Math.max(0.2, Math.cos(Number(g.lat) * Math.PI / 180)); setAreaFlyTarget({ bbox: [g.lon - dLon, g.lat - dLat, g.lon + dLon, g.lat + dLat], t: Date.now() }); }} />
      )}

      {measureActive && (
        <MeasurePanel state={measure} isDark={isDark} onClose={closeTools}
          onClear={() => setMeasure(EMPTY_MEASURE)}
          onStartFromSelected={startMeasureFromSelected}
          canStartFromSelected={Boolean(selectedFlight?.latLon && selectedFlight.latLon[0] != null)} />
      )}
      {areaActive && (
        <AreaPanel area={area} isDark={isDark} onClose={closeTools}
          onClearArea={() => setArea(EMPTY_AREA)}
          statsSource={statsSource} setStatsSource={setStatsSource}
          insideFlights={insideFlights} onlyInside={onlyInside} setOnlyInside={setOnlyInside}
          saved={savedPolys} />
      )}

      {pinActive && (
        <PinPanel pins={pins} isDark={isDark} onClose={closeTools} onFlyTo={flyToPin}
          selectedLatLon={selectedFlight?.latLon && selectedFlight.latLon[0] != null ? selectedFlight.latLon : null} />
      )}

      {/* ── Save Drawn Geofence Modal ── */}
      {geofenceModal && (
        <div className="fixed inset-0 z-[9999] flex items-center justify-center bg-black/70 backdrop-blur-sm p-4">
          <div className="bg-[#0A112B] border border-[#3B82F6] rounded-2xl p-5 max-w-md w-full shadow-2xl space-y-4">
            <div className="flex items-center justify-between border-b border-[#16223A] pb-3">
              <h3 className="text-sm font-bold text-white font-mono flex items-center gap-2">
                <span>📍 Save New Circular Geofence{isVerifiedAdmin ? '' : ' (private)'}</span>
              </h3>
              <button onClick={() => setGeofenceModal(null)} className="text-slate-400 hover:text-white font-bold">✕</button>
            </div>

            <div className="grid grid-cols-3 gap-2 text-xs font-mono text-slate-300">
              {[['lat', 'Center Latitude (°N)', '-90', '90'], ['lon', 'Center Longitude (°E)', '-180', '180'], ['radius', 'Radius (km)', '0.1', '500']].map(([k, label, mn, mx]) => (
                <label key={k} className="flex flex-col gap-1">
                  <span className="text-[#A6B0D0] text-[10px]">{label}</span>
                  <input type="number" step="any" min={mn} max={mx} value={gfEdit[k]}
                    onChange={(e) => setGfEdit((g) => ({ ...g, [k]: e.target.value }))}
                    className="w-full bg-[#060814] border border-[#16223A] text-xs font-mono text-white rounded-lg px-2 py-1.5 focus:border-[#3B82F6] focus:outline-none" />
                </label>
              ))}
              <div className="col-span-3 text-[10px] text-[#A6B0D0]">Drawn on the map; edit any value to fine-tune. Radius up to 500 km.</div>
            </div>

            <div>
              <label className="block text-[11px] font-mono text-[#93C5FD] font-bold uppercase mb-1">Geofence Zone Name:</label>
              <input
                type="text"
                id="drawn-geofence-name-input"
                placeholder="e.g. Tactical Perimeter West"
                defaultValue={`Geofence Zone ${activeGeofences.length + 1}`}
                className="w-full bg-[#060814] border border-[#16223A] text-xs font-mono text-white rounded-lg px-3 py-2 focus:border-[#3B82F6] focus:outline-none"
                autoFocus
              />
            </div>

            <div className="flex items-center justify-end gap-2 pt-2 border-t border-[#16223A]">
              <button
                onClick={() => setGeofenceModal(null)}
                className="px-4 py-2 bg-[#16223A] text-slate-300 rounded-lg text-xs font-mono font-bold hover:bg-[#202E4C]"
              >
                Cancel
              </button>
              <span role="status" className="max-w-xs text-right text-[10px] text-amber-300">{geofenceSaveNotice}</span>
              <button
                disabled={savingGeofence}
                onClick={async () => {
                  const name = document.getElementById('drawn-geofence-name-input')?.value?.trim();
                  if (!name) {
                    setGeofenceSaveNotice('Enter a name before saving.');
                    return;
                  }
                  const lat = Number(gfEdit.lat), lon = Number(gfEdit.lon), radius = Number(gfEdit.radius);
                  if (gfEdit.lat === '' || !Number.isFinite(lat) || lat < -90 || lat > 90) { setGeofenceSaveNotice('Latitude must be between -90 and 90.'); return; }
                  if (gfEdit.lon === '' || !Number.isFinite(lon) || lon < -180 || lon > 180) { setGeofenceSaveNotice('Longitude must be between -180 and 180.'); return; }
                  if (gfEdit.radius === '' || !Number.isFinite(radius) || radius <= 0 || radius > 500) { setGeofenceSaveNotice('Radius must be greater than 0 and at most 500 km.'); return; }
                  setSavingGeofence(true);
                  setGeofenceSaveNotice('');
                  try {
                    let result;
                    if (isVerifiedAdmin) {
                      result = await api.rules.addGeofence({
                        id: createGeofenceId(),
                        name,
                        lat,
                        lon,
                        radius_km: radius,
                      });
                    } else {
                      // a private rule: aircraft inside the circle raise an alert for this user only
                      await api.rules.createCustom({
                        name: `Geofence: ${name}`,
                        category: 'Custom Geofence',
                        severity_level: 'high',
                        description: `Private geofence "${name}" (${radius} km around ${lat.toFixed(4)}, ${lon.toFixed(4)}).`,
                        logic_operator: 'AND',
                        conditions: [{ field: 'position', operator: 'within_radius_km', value: radius, target_lat: lat, target_lon: lon }],
                      });
                      await fetchGeofences();
                      result = { status: 'success', monitored_geofences: activeGeofences, cache_refreshed: true };
                    }
                    if (result?.status !== 'success' || !Array.isArray(result.monitored_geofences)) {
                      throw new Error('The server did not confirm the geofence save.');
                    }
                    setActiveGeofences(result.monitored_geofences);
                    window.dispatchEvent(new Event('geofencesUpdated'));
                    setIsDrawingGeofence(false);
                    setGeofenceModal(null);
                    if (result.cache_refreshed === false) {
                      setGeofenceSaveNotice(`Geofence saved, but alert cache refresh failed (${result.cache_refresh_action || 'refresh status unavailable'}). The save is committed; do not retry.`);
                    } else {
                      setGeofenceSaveNotice(isVerifiedAdmin ? 'Geofence saved.' : 'Geofence saved as your private rule. Alerts for it go only to you.');
                    }
                  } catch (error) {
                    setGeofenceSaveNotice(`Could not save geofence: ${error.message}`);
                  } finally {
                    setSavingGeofence(false);
                  }
                }}
                className="px-4 py-2 bg-blue-600 text-white rounded-lg text-xs font-mono font-bold hover:bg-blue-500 disabled:opacity-50"
              >
                {savingGeofence ? 'Saving…' : 'Save geofence'}
              </button>
            </div>
          </div>
        </div>
      )}
      {!geofenceModal && geofenceSaveNotice && (
        <div role="status" className="absolute bottom-16 left-1/2 z-[1200] -translate-x-1/2 rounded-lg border border-blue-500/40 bg-slate-950/95 px-4 py-2 text-xs text-blue-100 shadow-xl">
          {geofenceSaveNotice}
          <button type="button" className="ml-3 text-slate-300" onClick={() => setGeofenceSaveNotice('')} aria-label="Dismiss geofence status">✕</button>
        </div>
      )}
    </div>
  );
}
