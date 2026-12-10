// Shared bits for user areas: labels, default alert settings, conversions. Colours: violet = my areas, amber = import preview.
export const AREA_COLOR = '#A78BFA';
export const PREVIEW_COLOR = '#F59E0B';
export const MAX_VERTICES = 200;

export const EVENT_OPTIONS = [
  ['enter', 'Enters the area'],
  ['exit', 'Leaves the area'],
  ['landing', 'Lands inside the area'],
  ['takeoff', 'Takes off inside the area'],
  ['approach', 'Approaches (within 25 km of the edge, heading in)'],
  ['dwell', 'Stays inside for a while'],
];
export const EVENT_SHORT = { enter: 'enter', exit: 'exit', landing: 'landing', takeoff: 'take-off', approach: 'approach', dwell: 'dwell' };
export const CATEGORY_OPTIONS = [
  ['military', 'Military'],
  ['uav', 'UAV / drone'],
  ['helicopter', 'Helicopter'],
  ['any_identified', 'Any identified aircraft'],
];
export const CATEGORY_SHORT = { any: 'all aircraft', any_identified: 'identified', military: 'military', uav: 'UAV', helicopter: 'helicopter' };

// Everything alerts by default (the user narrows it down).
export const defaultSettings = () => ({
  events: EVENT_OPTIONS.map(([k]) => k),
  dwell_minutes: '10',
  categories: ['any'],
  country_mode: 'any',
  countries: '',
  min_alt_ft: '',
  max_alt_ft: '',
  min_speed_kts: '',
  severity: 'high',
  notify_email: true,
  cooldown_minutes: '60',
});

const numOrNull = (v) => (v === '' || v == null || !Number.isFinite(Number(v)) ? null : Math.round(Number(v)));

/** Form state -> API settings body. Throws Error with a plain message when something is wrong. */
export function settingsToBody(s) {
  if (!s.events.length) throw new Error('Pick at least one occurrence to alert on.');
  if (!s.categories.length) throw new Error('Pick the aircraft types to alert on.');
  const countries = String(s.countries || '').split(/[,;\n]+/).map(c => c.trim()).filter(Boolean);
  if (s.country_mode === 'list' && !countries.length) throw new Error('Type at least one country, or choose Any / Foreign.');
  const lo = numOrNull(s.min_alt_ft), hi = numOrNull(s.max_alt_ft);
  if (lo != null && hi != null && lo > hi) throw new Error('The minimum altitude is above the maximum.');
  return {
    events: s.events,
    dwell_minutes: Math.max(1, Number(s.dwell_minutes) || 10),
    categories: s.categories,
    country_mode: s.country_mode,
    countries,
    min_alt_ft: lo,
    max_alt_ft: hi,
    min_speed_kts: numOrNull(s.min_speed_kts),
    severity: s.severity,
    notify_email: !!s.notify_email,
    cooldown_minutes: Math.max(1, Number(s.cooldown_minutes) || 60),
  };
}

/** API settings (from a saved area) -> form state. */
export function settingsFromArea(st = {}) {
  const d = defaultSettings();
  const t = (v) => (v == null ? '' : String(v));
  return {
    ...d,
    events: st.events?.length ? st.events : d.events,
    dwell_minutes: t(st.dwell_minutes ?? 10),
    categories: st.categories?.length ? st.categories : d.categories,
    country_mode: st.country_mode || 'any',
    countries: (st.countries || []).join(', '),
    min_alt_ft: t(st.min_alt_ft), max_alt_ft: t(st.max_alt_ft), min_speed_kts: t(st.min_speed_kts),
    severity: st.severity || 'high',
    notify_email: st.notify_email !== false,
    cooldown_minutes: t(st.cooldown_minutes ?? 60),
  };
}

export function settingsSummary(st = {}) {
  const ev = (st.events || []);
  const events = ev.length >= EVENT_OPTIONS.length ? 'all occurrences' : ev.map(e => EVENT_SHORT[e] || e).join(', ');
  const cats = (st.categories || ['any']).map(c => CATEGORY_SHORT[c] || c).join(', ');
  return `${events} · ${cats}`;
}

export function fileToBase64(file) {
  return new Promise((resolve, reject) => {
    const r = new FileReader();
    r.onerror = () => reject(new Error('Could not read the file'));
    r.onload = () => {
      const bytes = new Uint8Array(r.result);
      let bin = '';
      for (let i = 0; i < bytes.length; i += 0x8000) bin += String.fromCharCode(...bytes.subarray(i, i + 0x8000));
      resolve(btoa(bin));
    };
    r.readAsArrayBuffer(file);
  });
}

/** GeoJSON ring [[lon,lat],...] (closed) -> leaflet positions [[lat,lon],...] (open). */
export const ringToPoints = (geometry) => {
  const ring = geometry?.coordinates?.[0] || [];
  const pts = ring.map(([lon, lat]) => [lat, lon]);
  if (pts.length > 1 && pts[0][0] === pts[pts.length - 1][0] && pts[0][1] === pts[pts.length - 1][1]) pts.pop();
  return pts;
};

const flip = (ring) => ring.map(([lon, lat]) => [lat, lon]);
/** Leaflet positions for a stored geometry: Polygon -> [outer, holes...], MultiPolygon -> [[outer, holes...], ...] (as [lat, lon]). */
export function geometryPositions(geometry) {
  if (geometry?.type === 'MultiPolygon') return (geometry.coordinates || []).map(poly => poly.map(flip));
  return (geometry?.coordinates || []).map(flip);
}
/** A shape from a file that the corner table cannot edit: several parts, holes, or very many corners. */
export function describeComplex(geometry) {
  const polys = geometry?.type === 'MultiPolygon' ? geometry.coordinates : [geometry?.coordinates || []];
  const parts = polys.length;
  const holes = polys.reduce((n, p) => n + Math.max(0, p.length - 1), 0);
  const corners = polys.reduce((n, p) => n + (p[0]?.length || 1) - 1, 0);
  return { parts, holes, corners, complex: parts > 1 || holes > 0 || corners > 200 };
}
