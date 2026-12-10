// Pure geodesy helpers for the map measure / area tools. No Leaflet, no DOM.
// All points are [lat, lon] in degrees. Sphere radius = IUGG mean radius.

export const EARTH_RADIUS_KM = 6371.0088;
export const KM_PER_NM = 1.852;
const KM2_PER_NM2 = KM_PER_NM * KM_PER_NM;

const toRad = (d) => (d * Math.PI) / 180;
const toDeg = (r) => (r * 180) / Math.PI;

export const kmToNm = (km) => km / KM_PER_NM;
export const nmToKm = (nm) => nm * KM_PER_NM;

export function haversineKm(a, b) {
  const dLat = toRad(b[0] - a[0]);
  const dLon = toRad(b[1] - a[1]);
  const h = Math.sin(dLat / 2) ** 2
    + Math.cos(toRad(a[0])) * Math.cos(toRad(b[0])) * Math.sin(dLon / 2) ** 2;
  return 2 * EARTH_RADIUS_KM * Math.asin(Math.min(1, Math.sqrt(h)));
}

/** Initial true bearing a -> b, 0..360 (360 is never returned). */
export function initialBearingDeg(a, b) {
  const p1 = toRad(a[0]);
  const p2 = toRad(b[0]);
  const dl = toRad(b[1] - a[1]);
  const y = Math.sin(dl) * Math.cos(p2);
  const x = Math.cos(p1) * Math.sin(p2) - Math.sin(p1) * Math.cos(p2) * Math.cos(dl);
  const deg = (toDeg(Math.atan2(y, x)) + 360) % 360;
  return deg >= 360 ? 0 : deg;
}

/**
 * n+1 points (n segments) along the great circle a -> b, endpoints included.
 * Longitudes are unwrapped to be continuous with a's longitude (they may leave
 * -180..180 when the leg crosses the antimeridian) so a Leaflet polyline does not
 * streak across the whole map.
 */
export function greatCirclePoints(a, b, n = 32) {
  const steps = Math.max(1, Math.floor(n));
  const d = haversineKm(a, b) / EARTH_RADIUS_KM; // angular distance
  if (!(d > 1e-9)) return [[a[0], a[1]], [b[0], b[1]]];
  const p1 = toRad(a[0]); const l1 = toRad(a[1]);
  const p2 = toRad(b[0]); const l2 = toRad(b[1]);
  const sinD = Math.sin(d);
  const out = [];
  let prevLon = a[1];
  for (let i = 0; i <= steps; i += 1) {
    const f = i / steps;
    const A = Math.sin((1 - f) * d) / sinD;
    const B = Math.sin(f * d) / sinD;
    const x = A * Math.cos(p1) * Math.cos(l1) + B * Math.cos(p2) * Math.cos(l2);
    const y = A * Math.cos(p1) * Math.sin(l1) + B * Math.cos(p2) * Math.sin(l2);
    const z = A * Math.sin(p1) + B * Math.sin(p2);
    const lat = toDeg(Math.atan2(z, Math.sqrt(x * x + y * y)));
    let lon = toDeg(Math.atan2(y, x));
    while (lon - prevLon > 180) lon -= 360;
    while (lon - prevLon < -180) lon += 360;
    prevLon = lon;
    out.push([lat, lon]);
  }
  out[0] = [a[0], a[1]];
  return out;
}

/** Point at the middle of the great-circle leg a -> b. */
export function greatCircleMidpoint(a, b) {
  const pts = greatCirclePoints(a, b, 2);
  return pts[1];
}

export function polylineLengthKm(points) {
  let total = 0;
  for (let i = 1; i < (points?.length || 0); i += 1) total += haversineKm(points[i - 1], points[i]);
  return total;
}

function sameVertex(a, b) {
  return a[0] === b[0] && a[1] === b[1];
}

/** Drop a repeated closing vertex so open and closed inputs behave the same. */
function openRing(points) {
  if (!points || points.length < 2) return points ? points.slice() : [];
  const last = points[points.length - 1];
  return sameVertex(points[0], last) ? points.slice(0, -1) : points.slice();
}

/**
 * Area of a polygon on the sphere (geodesic edges), km^2. Open or closed input.
 * Sums signed polar-triangle areas per edge (exact for great-circle edges).
 * Meaningful for polygons smaller than a hemisphere; winding-independent.
 */
export function polygonAreaKm2(points) {
  const ring = openRing(points);
  if (ring.length < 3) return 0;
  let sum = 0;
  for (let i = 0; i < ring.length; i += 1) {
    const p1 = ring[i];
    const p2 = ring[(i + 1) % ring.length];
    let dl = toRad(p2[1] - p1[1]);
    dl = ((dl + Math.PI) % (2 * Math.PI) + 2 * Math.PI) % (2 * Math.PI) - Math.PI;
    const t1 = Math.tan(toRad(p1[0]) / 2);
    const t2 = Math.tan(toRad(p2[0]) / 2);
    sum += 2 * Math.atan2(Math.tan(dl / 2) * (t1 + t2), 1 + t1 * t2);
  }
  return Math.abs(sum) * EARTH_RADIUS_KM * EARTH_RADIUS_KM;
}

export function polygonPerimeterKm(points) {
  const ring = openRing(points);
  if (ring.length < 2) return 0;
  return polylineLengthKm(ring) + haversineKm(ring[ring.length - 1], ring[0]);
}

/**
 * Ray-casting point-in-polygon in plain lon/lat space. Open or closed ring.
 * LIMITATION: the polygon is treated as planar lon/lat, so it must not cross the
 * antimeridian (+-180) or contain a pole; edges are straight in lon/lat, not great
 * circles (negligible for the sizes drawn on this map). Points exactly on an edge
 * may land either side.
 */
export function pointInPolygon(point, polygon) {
  const ring = openRing(polygon);
  if (ring.length < 3) return false;
  const y = point[0]; const x = point[1];
  let inside = false;
  for (let i = 0, j = ring.length - 1; i < ring.length; j = i, i += 1) {
    const yi = ring[i][0]; const xi = ring[i][1];
    const yj = ring[j][0]; const xj = ring[j][1];
    if ((yi > y) !== (yj > y) && x < ((xj - xi) * (y - yi)) / (yj - yi) + xi) inside = !inside;
  }
  return inside;
}

function orient(p, q, r) {
  // lon (x) / lat (y) cross product
  return (q[1] - p[1]) * (r[0] - p[0]) - (q[0] - p[0]) * (r[1] - p[1]);
}

function onSegment(p, q, r) {
  return Math.min(p[0], r[0]) <= q[0] && q[0] <= Math.max(p[0], r[0])
    && Math.min(p[1], r[1]) <= q[1] && q[1] <= Math.max(p[1], r[1]);
}

/** True when segments p1-p2 and p3-p4 share any point (touching counts). */
export function segmentsIntersect(p1, p2, p3, p4) {
  const o1 = Math.sign(orient(p1, p2, p3));
  const o2 = Math.sign(orient(p1, p2, p4));
  const o3 = Math.sign(orient(p3, p4, p1));
  const o4 = Math.sign(orient(p3, p4, p2));
  if (o1 !== o2 && o3 !== o4) return true;
  if (o1 === 0 && onSegment(p1, p3, p2)) return true;
  if (o2 === 0 && onSegment(p1, p4, p2)) return true;
  if (o3 === 0 && onSegment(p3, p1, p4)) return true;
  if (o4 === 0 && onSegment(p3, p2, p4)) return true;
  return false;
}

/** True when any two non-adjacent edges of the polygon cross. Open or closed ring. */
export function isSelfIntersecting(polygon) {
  const ring = openRing(polygon);
  const n = ring.length;
  if (n < 4) return false;
  for (let i = 0; i < n; i += 1) {
    const a1 = ring[i]; const a2 = ring[(i + 1) % n];
    for (let j = i + 1; j < n; j += 1) {
      if (j === i + 1 || (i === 0 && j === n - 1)) continue; // adjacent edges share a vertex
      if (segmentsIntersect(a1, a2, ring[j], ring[(j + 1) % n])) return true;
    }
  }
  return false;
}

/** Area-weighted centroid in lon/lat space (falls back to the vertex mean). For label placement. */
export function centroid(points) {
  const ring = openRing(points);
  if (!ring.length) return null;
  let a = 0; let cx = 0; let cy = 0;
  for (let i = 0; i < ring.length; i += 1) {
    const p = ring[i]; const q = ring[(i + 1) % ring.length];
    const cross = p[1] * q[0] - q[1] * p[0];
    a += cross;
    cx += (p[1] + q[1]) * cross;
    cy += (p[0] + q[0]) * cross;
  }
  if (Math.abs(a) < 1e-12) {
    const lat = ring.reduce((s, p) => s + p[0], 0) / ring.length;
    const lon = ring.reduce((s, p) => s + p[1], 0) / ring.length;
    return [lat, lon];
  }
  return [cy / (3 * a), cx / (3 * a)];
}

export function fmtDist(km) {
  if (!Number.isFinite(km)) return '-';
  const nm = kmToNm(km);
  const whole = Math.abs(km) >= 100;
  const opts = whole
    ? { maximumFractionDigits: 0 }
    : { minimumFractionDigits: 1, maximumFractionDigits: 1 };
  return `${nm.toLocaleString('en-US', opts)} NM (${km.toLocaleString('en-US', opts)} km)`;
}

export function fmtArea(km2) {
  if (!Number.isFinite(km2)) return '-';
  const nm2 = km2 / KM2_PER_NM2;
  const whole = Math.abs(km2) >= 100;
  const opts = whole
    ? { maximumFractionDigits: 0 }
    : { minimumFractionDigits: 1, maximumFractionDigits: 1 };
  return `${km2.toLocaleString('en-US', opts)} km² (${nm2.toLocaleString('en-US', opts)} NM²)`;
}

export function fmtBearing(deg) {
  if (!Number.isFinite(deg)) return '-';
  const r = Math.round(((deg % 360) + 360) % 360) % 360;
  return `${String(r).padStart(3, '0')}°`;
}

/** Travel time at ground speed (kts) over km: "14 min", "1 h 05 min". */
export function fmtDuration(km, speedKts) {
  if (!(speedKts > 0) || !Number.isFinite(km)) return '';
  const totalMin = Math.round((kmToNm(km) / speedKts) * 60);
  if (totalMin < 60) return `${totalMin} min`;
  const h = Math.floor(totalMin / 60);
  const m = totalMin % 60;
  return `${h} h ${String(m).padStart(2, '0')} min`;
}

/** True when two screen points ({x,y} or [x,y]) are within `tol` px (inclusive). Used to drop duplicate clicks. */
export function pxClose(p, q, tol = 4) {
  const px = Array.isArray(p) ? p[0] : p.x; const py = Array.isArray(p) ? p[1] : p.y;
  const qx = Array.isArray(q) ? q[0] : q.x; const qy = Array.isArray(q) ? q[1] : q.y;
  return Math.hypot(px - qx, py - qy) <= tol;
}

const NUM = '\\d+(?:\\.\\d+)?';

function parseOnePart(part) {
  const letters = part.match(/[NSEW]/g) || [];
  if (letters.length > 1) return null;
  const hemi = letters[0] || null;
  const body = part.replace(/[NSEW]/g, ' ').trim();
  const m = body.match(new RegExp(`^(-)?\\s*(${NUM})(?:\\s+(${NUM}))?(?:\\s+(${NUM}))?$`));
  if (!m) return null;
  if (m[1] && hemi) return null;
  const deg = Number(m[2]);
  const min = m[3] == null ? 0 : Number(m[3]);
  const sec = m[4] == null ? 0 : Number(m[4]);
  if (m[3] != null && min >= 60) return null;
  if (m[4] != null && sec >= 60) return null;
  if (m[3] != null && !Number.isInteger(deg)) return null;
  if (m[4] != null && !Number.isInteger(min)) return null;
  let v = deg + min / 60 + sec / 3600;
  if (m[1] || hemi === 'S' || hemi === 'W') v = -v;
  return { value: v, hemi };
}

/**
 * Parse a coordinate pair: "28.6139, 77.2090", "28.6139 77.2090", "28.6139N 77.2090E",
 * "N 28.6139 E 77.2090", DMS like 28°36'50"N 77°12'32"E (also 28 36 50 N 77 12 32 E, ′ ″ marks).
 * Returns {lat, lon} (range-checked) or null.
 */
export function parseLatLon(input) {
  if (typeof input !== 'string') return null;
  let s = input.toUpperCase().replace(/[°º˚′’‘'″”“"]/g, ' ').replace(/\s+/g, ' ').trim();
  if (!s) return null;
  let parts;
  if (/[,;]/.test(s)) {
    parts = s.split(/[,;]/).map(x => x.trim());
  } else if (/[NSEW]/.test(s)) {
    parts = s.match(new RegExp(`[NSEW]\\s*-?${NUM}(?:\\s+${NUM}){0,2}|-?${NUM}(?:\\s+${NUM}){0,2}\\s*[NSEW]`, 'g'))?.map(x => x.trim()) || null;
  } else {
    const nums = s.split(' ');
    if (nums.length === 2) parts = nums;
    else if (nums.length === 6) parts = [nums.slice(0, 3).join(' '), nums.slice(3).join(' ')];
    else if (nums.length === 4) parts = [nums.slice(0, 2).join(' '), nums.slice(2).join(' ')];
  }
  if (!parts || parts.length !== 2) return null;
  let a = parseOnePart(parts[0]); let b = parseOnePart(parts[1]);
  if (!a || !b) return null;
  if (a.hemi === 'E' || a.hemi === 'W' || b.hemi === 'N' || b.hemi === 'S') [a, b] = [b, a];
  if ((a.hemi && a.hemi !== 'N' && a.hemi !== 'S') || (b.hemi && b.hemi !== 'E' && b.hemi !== 'W')) return null;
  if (Math.abs(a.value) > 90 || Math.abs(b.value) > 180) return null;
  return { lat: a.value, lon: b.value };
}

export function fmtLatLon(lat, lon, digits = 5) {
  return `${lat.toFixed(digits)}, ${lon.toFixed(digits)}`;
}

function dms(v, pos, neg) {
  const hemi = v < 0 ? neg : pos;
  let total = Math.round(Math.abs(v) * 3600 * 10) / 10; // tenths of a second
  const d = Math.floor(total / 3600); total -= d * 3600;
  const m = Math.floor(total / 60); total -= m * 60;
  return `${d}°${String(m).padStart(2, '0')}'${total.toFixed(1).padStart(4, '0')}"${hemi}`;
}

export function fmtLatLonDms(lat, lon) {
  return `${dms(lat, 'N', 'S')} ${dms(lon, 'E', 'W')}`;
}

/**
 * Corridor rings (each a list of [lat, lon] corners) minus far outliers: keeps rings whose first
 * corner lies within `maxKm` of the median corner, so one stray cell (e.g. a bad position on another
 * continent) doesn't stretch a fit-to-corridors view across the globe. Returns all rings if fewer
 * than 3, and never returns an empty list for a non-empty input.
 */
export function mainClusterRings(rings, maxKm = 2000) {
  const ok = (rings || []).filter(r => Array.isArray(r) && Array.isArray(r[0])
    && Number.isFinite(Number(r[0][0])) && Number.isFinite(Number(r[0][1])));
  if (ok.length < 3) return ok;
  const med = (xs) => { const s = [...xs].sort((a, b) => a - b); return s[Math.floor(s.length / 2)]; };
  const centre = [med(ok.map(r => Number(r[0][0]))), med(ok.map(r => Number(r[0][1])))];
  const kept = ok.filter(r => haversineKm([Number(r[0][0]), Number(r[0][1])], centre) <= maxKm);
  return kept.length ? kept : ok;
}
