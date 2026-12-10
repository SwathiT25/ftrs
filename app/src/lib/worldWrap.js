import L from 'leaflet';

/**
 * worldWrap.js -- draw things on the copy of the world nearest the view (used by the S2 and ADS-B maps).
 *
 * A Leaflet map with worldCopyJump repeats the world sideways, but a marker, path or GeoJSON is placed at its literal
 * longitude, i.e. on one copy only. These helpers move a longitude by whole turns (360 deg) so it lands within 180 deg
 * of a reference longitude, normally the map centre. Nothing is fetched or drawn twice.
 */

/** `lon` moved by whole turns to within 180 deg of `ref`. */
export function wrapLonNear(lon, ref) {
  const n = Number(lon);
  if (!Number.isFinite(n) || !Number.isFinite(ref)) return n;
  return n + 360 * Math.round((ref - n) / 360);
}

/**
 * Longitudes of a path, continuous across the antimeridian: the first point goes to the copy nearest `ref`, every
 * later point to the copy nearest the previous one (so a track from Fiji to Samoa does not jump 360 deg).
 */
export function unwrapLons(lons, ref) {
  const out = new Array(lons.length);
  let prev = ref;
  for (let i = 0; i < lons.length; i++) {
    out[i] = wrapLonNear(lons[i], prev);
    if (Number.isFinite(out[i])) prev = out[i];
  }
  return out;
}

function firstLon(coords) {
  let c = coords;
  while (Array.isArray(c) && Array.isArray(c[0])) c = c[0];
  return Array.isArray(c) ? Number(c[0]) : NaN;
}

function addLon(coords, dx) {
  return typeof coords[0] === 'number' ? [coords[0] + dx, ...coords.slice(1)] : coords.map((c) => addLon(c, dx));
}

/**
 * A FeatureCollection with each feature moved by whole turns onto the copy nearest `ref` (per feature, so a world-wide
 * layer still works). The offset comes from the feature's first position; features already on that copy are returned
 * as they are, and the input itself when none moves, so the common case costs one look per feature.
 */
export function wrapFeatureCollection(fc, ref) {
  if (!fc || !Array.isArray(fc.features) || !Number.isFinite(ref)) return fc;
  let changed = false;
  const features = fc.features.map((f) => {
    const g = f && f.geometry;
    const lon0 = g && g.coordinates ? firstLon(g.coordinates) : NaN;
    const dx = Number.isFinite(lon0) ? wrapLonNear(lon0, ref) - lon0 : 0;
    if (!dx) return f;
    changed = true;
    return { ...f, geometry: { ...g, coordinates: addLon(g.coordinates, dx) } };
  });
  return changed ? { ...fc, features } : fc;
}

/** A longitude in [-180, 180). */
export function normLon(lon) {
  return ((((Number(lon) + 180) % 360) + 360) % 360) - 180;
}

/**
 * Viewport bounds as the S2/ADS-B APIs expect them: longitudes within [-180, 180], and west > east for a view that
 * straddles the antimeridian. Leaflet reports e.g. w=170, e=200 there, which a server reads as 170..180 only.
 */
export function apiBounds(b) {
  const w = b.getWest(), e = b.getEast();
  const whole = e - w >= 360;
  return { n: b.getNorth(), s: b.getSouth(), w: whole ? -180 : normLon(w), e: whole ? 180 : (normLon(e) === -180 && e > w ? 180 : normLon(e)) };
}

function shiftLatLngs(lls, dx) {
  return Array.isArray(lls) ? lls.map((x) => shiftLatLngs(x, dx)) : L.latLng(lls.lat, lls.lng + dx);
}

function firstLatLng(lls) {
  let x = lls;
  while (Array.isArray(x)) x = x[0];
  return x;
}

/**
 * Move every path of a built Leaflet layer group (e.g. an L.geoJSON of country borders) onto the copy nearest `ref`,
 * in place: each path keeps its original coordinates and is re-set only when its copy changes, so a 3.7 MB border file
 * is neither re-parsed nor re-created when the view crosses the antimeridian.
 */
export function wrapLayerGroup(group, ref) {
  if (!group || !Number.isFinite(ref)) return;
  group.eachLayer((lyr) => {
    if (typeof lyr.getLatLngs !== 'function') return;
    if (!lyr._wrapRaw) { lyr._wrapRaw = lyr.getLatLngs(); lyr._wrapDx = 0; }
    const first = firstLatLng(lyr._wrapRaw);
    if (!first) return;
    const dx = wrapLonNear(first.lng, ref) - first.lng;
    if (dx === lyr._wrapDx) return;
    lyr._wrapDx = dx;
    lyr.setLatLngs(dx ? shiftLatLngs(lyr._wrapRaw, dx) : lyr._wrapRaw);
  });
}
