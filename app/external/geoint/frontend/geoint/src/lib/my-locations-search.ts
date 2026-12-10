/**
 * Registers "my locations" — the mosaic-timeline site list — as the priority
 * layer both {@link setMyLocationsSearchHandler} (forward: name -> point) and
 * {@link setMyLocationsReverseHandler} (reverse: point -> name) plug into
 * `geocodeForward`/`geocodeReverse` (see `@geoint/core`'s geocoding.ts): a
 * place the user has already surveyed/imaged surfaces first on a forward
 * search, and names the site instead of an external geocoder's guess when
 * reverse-geocoding a click near it -- with the configured geocoding
 * provider (Nominatim by default, or a self-hosted one) still providing
 * every other result either direction.
 *
 * Backed by the same `/mosaics/locations` sidecar endpoint the on-map
 * location pins use, not a duplicate database connection.
 */

import {
  type GeocodeMatch,
  type ReverseGeocodeDisplay,
  setMyLocationsReverseHandler,
  setMyLocationsSearchHandler,
} from "@geoint/core";

interface MyLocation {
  name: string;
  lat: number;
  lon: number;
  /** The AOI's own radius in meters (`locations.radius_m`), when the sidecar
   * provides one -- used to size the reverse-geocode "close enough to be
   * this site" check per-location rather than one blanket distance for
   * every site (see initMyLocationsReverse). */
  radiusM: number | null;
}

/**
 * Resolve the sidecar base URL the same way the other sidecar clients do
 * (`duckdb-ingest-client.ts`, `mosaic-timeline.ts`, ...). Duplicated rather
 * than imported — see those modules' own comments on why.
 */
function resolveSidecarBaseUrl(): string {
  if (typeof window === "undefined" || !window.location) return "http://127.0.0.1:8765";
  const { protocol, hostname, origin } = window.location;
  const isTauri = protocol === "tauri:" || hostname === "tauri.localhost";
  if (isTauri) return "http://127.0.0.1:8765";
  return `${origin}/sidecar`;
}

/** One raw location row from either sidecar endpoint's differing field names. */
interface RawLocationRow {
  location_name?: unknown;
  name?: unknown;
  center_lat?: unknown;
  centerLat?: unknown;
  center_lon?: unknown;
  centerLng?: unknown;
  radius_m?: unknown;
}

function normalizeRow(row: RawLocationRow): MyLocation | null {
  const name = String(row.location_name ?? row.name ?? "").trim();
  const lat = Number(row.center_lat ?? row.centerLat);
  const lon = Number(row.center_lon ?? row.centerLng);
  if (!name || !Number.isFinite(lat) || !Number.isFinite(lon)) return null;
  const radiusM = Number(row.radius_m);
  return { name, lat, lon, radiusM: Number.isFinite(radiusM) && radiusM > 0 ? radiusM : null };
}

let cachedLocations: MyLocation[] | null = null;
let fetchPromise: Promise<MyLocation[]> | null = null;

async function fetchLocations(path: string): Promise<MyLocation[] | null> {
  try {
    const response = await fetch(`${resolveSidecarBaseUrl()}${path}`);
    if (!response.ok) return null;
    const data: unknown = await response.json();
    const rows = (data as { locations?: unknown } | null)?.locations;
    if (!Array.isArray(rows)) return null;
    const locations = rows
      .map((row) => normalizeRow(row as RawLocationRow))
      .filter((loc): loc is MyLocation => loc !== null);
    return locations.length > 0 ? locations : null;
  } catch {
    return null;
  }
}

/**
 * Fetches and caches the user's known locations from the mosaic-timeline's
 * own location table (the same one the on-map location pins use). Resolves
 * to an empty list rather than rejecting on failure, so a missing sidecar
 * never breaks the geocoder fallback in `geocodeForward`.
 */
function loadMyLocations(): Promise<MyLocation[]> {
  if (cachedLocations) return Promise.resolve(cachedLocations);
  if (fetchPromise) return fetchPromise;

  fetchPromise = (async () => {
    const locations = (await fetchLocations("/mosaics/locations")) ?? [];
    cachedLocations = locations;
    return locations;
  })();
  return fetchPromise;
}

/** Registers the search handler. Call once at app boot. */
export function initMyLocationsSearch(): void {
  setMyLocationsSearchHandler(async (query: string, limit = 5): Promise<GeocodeMatch[]> => {
    const trimmed = query.trim().toLowerCase();
    if (!trimmed) return [];

    const locations = await loadMyLocations();
    const matches: GeocodeMatch[] = [];
    for (const loc of locations) {
      const lower = loc.name.toLowerCase();
      if (!lower.includes(trimmed)) continue;
      matches.push({
        lat: loc.lat,
        lon: loc.lon,
        displayName: loc.name,
        // A prefix match ranks above a mid-string match; both still win
        // against any external geocoder result for the same name (the
        // geoint-core merge places every "my locations" match first
        // regardless of score — this only orders matches against each other).
        score: lower.startsWith(trimmed) ? 1 : 0.75,
      });
    }
    // Highest score first, ties broken by name so results are stable.
    matches.sort((a, b) => (b.score ?? 0) - (a.score ?? 0) || a.displayName.localeCompare(b.displayName));
    return matches.slice(0, limit);
  });
}

// A generous fallback for a location whose radius_m the sidecar didn't
// provide (older backend, or a row genuinely missing it) -- matches the
// value every real row currently has (3000m) rather than guessing wildly.
const DEFAULT_LOCATION_RADIUS_M = 3000;
// A click doesn't have to land exactly on the AOI's registered center to
// clearly mean that site -- padding the DB's own radius by 50% covers a
// click near the edge of the monitored area without growing the radius so
// much it starts claiming a genuinely different, merely nearby place.
const REVERSE_RADIUS_BUFFER = 1.5;
const KM_PER_DEGREE_LAT = 111.32;

/** Great-circle-ish planar approximation, matching boundsFromChangeDetection's
 * own (see rag-client.ts) — plenty accurate at this radius/latitude range,
 * and keeps this module free of a trig/haversine dependency for one check. */
function distanceKm(lat1: number, lon1: number, lat2: number, lon2: number): number {
  const dLat = (lat2 - lat1) * KM_PER_DEGREE_LAT;
  const kmPerDegreeLon = KM_PER_DEGREE_LAT * Math.max(0.1, Math.cos((lat1 * Math.PI) / 180));
  const dLon = (lon2 - lon1) * kmPerDegreeLon;
  return Math.sqrt(dLat * dLat + dLon * dLon);
}

/** Registers the reverse-geocode handler. Call once at app boot. */
export function initMyLocationsReverse(): void {
  setMyLocationsReverseHandler(async (lon: number, lat: number): Promise<ReverseGeocodeDisplay | null> => {
    const locations = await loadMyLocations();
    // Each site has its own radius, so "closest overall" isn't necessarily
    // the right match -- a click could be numerically nearer a large site's
    // center while still outside its own (smaller) padded radius, and
    // farther-but-inside a different site's. Filter to sites the click
    // actually falls within first, then take the closest of those.
    let nearest: MyLocation | null = null;
    let nearestKm = Infinity;
    for (const loc of locations) {
      const km = distanceKm(lat, lon, loc.lat, loc.lon);
      const radiusKm = ((loc.radiusM ?? DEFAULT_LOCATION_RADIUS_M) / 1000) * REVERSE_RADIUS_BUFFER;
      if (km <= radiusKm && km < nearestKm) {
        nearest = loc;
        nearestKm = km;
      }
    }
    if (!nearest) return null;
    return { displayName: nearest.name, parts: {} };
  });
}

// Auto-initialize on import, matching the other side-effect `./lib/*` boot
// registrations imported once from main.tsx (basemap-style, geoagent-style, ...).
initMyLocationsSearch();
initMyLocationsReverse();
