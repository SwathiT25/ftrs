import type { Feature, Point } from "geojson";
import { getGeocodingEndpointOverride, getRuntimeEnvironment } from "./runtime-env";

/**
 * Geocoding client and pure helpers shared by the batch-geocode dialog and the
 * reverse-geocode plugin.
 *
 * This module lives in `@geoint/core` rather than `@geoint/processing`
 * because `@geoint/plugins` depends on core but not on processing, and the
 * reverse-geocode plugin needs the same client. The pure helpers (URL builders,
 * result mappers, pacing) carry no React or MapLibre dependency so they can be
 * unit-tested without a browser or network.
 *
 * Providers: geocoding is dispatched through a small {@link GeocodingProvider}
 * registry so alternatives to Nominatim (ArcGIS World Geocoder, Pelias) can be
 * selected per project. Each provider builds its own request URLs and
 * normalizes its response into a {@link GeocodeMatch} (forward) or a
 * {@link ReverseGeocodeDisplay} (reverse), so the dialog and plugin stay
 * provider-agnostic. Nominatim is the default. Mapbox and Google's geocoders
 * are deliberately not offered — both need a paid, billed account.
 *
 * The 1 request/second throttle and the row cap are part of Nominatim's public
 * usage policy and are therefore applied ONLY to the default public host; a
 * self-hosted endpoint relaxes both, and keyed providers (ArcGIS) are paced by
 * their own quotas, not by us.
 *
 * Browser fetch cannot set `User-Agent`/`Referer`, so the app is identified to
 * Nominatim via the optional `email` query parameter plus the automatically
 * sent `Referer`. The desktop build overrides this with a native (Tauri) fetch
 * via {@link setGeocodingFetch} — see the note there. See
 * docs/user-guide/data-integrations.md#geocoding.
 */

export const DEFAULT_FORWARD_GEOCODE_ENDPOINT = "https://nominatim.openstreetmap.org/search";
export const DEFAULT_REVERSE_GEOCODE_ENDPOINT = "https://nominatim.openstreetmap.org/reverse";

/** Host whose public usage policy (1 req/sec, bulk limits) we must respect. */
export const NOMINATIM_PUBLIC_HOST = "nominatim.openstreetmap.org";

/** Minimum spacing between requests to the public Nominatim endpoint. */
export const NOMINATIM_MIN_INTERVAL_MS = 1100;

/** Max rows a single batch run will geocode against the public endpoint. */
export const PUBLIC_GEOCODE_ROW_CAP = 1000;

/** Property keys added to each geocoded feature. */
export const GEOCODE_LAT_KEY = "geocode_lat";
export const GEOCODE_LON_KEY = "geocode_lon";
export const GEOCODE_DISPLAY_NAME_KEY = "geocode_display_name";
export const GEOCODE_SCORE_KEY = "geocode_importance";

/** Identifier of a selectable geocoding backend. Mapbox and Google are not
 * offered (both need a paid, billed account) — see {@link GEOCODING_PROVIDERS}. */
export type GeocodingProviderId = "nominatim" | "pelias" | "arcgis";

/** The provider used when none is configured. */
export const DEFAULT_GEOCODING_PROVIDER_ID: GeocodingProviderId = "nominatim";

export interface GeocoderConfig {
  /** Which backend to dispatch through. */
  providerId: GeocodingProviderId;
  /** Forward (address -> point) endpoint. */
  forwardEndpoint: string;
  /** Reverse (point -> address) endpoint. */
  reverseEndpoint: string;
  /** Contact email sent as the `email` query param to identify the client. */
  email?: string;
  /** API key / access token for providers that require one. */
  apiKey?: string;
}

/** Per-request options passed to a provider's forward URL builder. */
export interface ForwardRequestOptions {
  email?: string;
  limit?: number;
}

/** Per-request options passed to a provider's reverse URL builder. */
export interface ReverseRequestOptions {
  email?: string;
  zoom?: number;
}

/**
 * A normalized forward-geocoding match. Each provider maps its own response
 * shape onto this so {@link geocodeMatchToFeature} can build a point feature
 * without knowing which backend produced it. `score` is the provider's match
 * confidence/importance on its own scale (Nominatim importance 0..1, ArcGIS
 * 0..100, ...), or null when the provider reports none.
 */
export interface GeocodeMatch {
  lat: number;
  lon: number;
  displayName: string;
  score: number | null;
}

/**
 * A geocoding backend. Builds provider-specific request URLs and normalizes the
 * raw response into the shared {@link GeocodeMatch} / {@link ReverseGeocodeDisplay}
 * shapes. Implementations are pure (no fetch) so they unit-test without a
 * network; {@link geocodeForward}/{@link geocodeReverse} own the actual fetch.
 */
export interface GeocodingProvider {
  id: GeocodingProviderId;
  /** Human-readable name shown in the provider picker. */
  label: string;
  /** Whether forward (address -> point) geocoding is supported. */
  forward: boolean;
  /** Whether reverse (point -> address) geocoding is supported. */
  reverse: boolean;
  /**
   * Whether the provider's default configuration cannot work without an API
   * key / access token. Drives the "missing key" warning and disables the run.
   */
  requiresApiKey: boolean;
  /**
   * Whether the provider can use an API key at all, so the Settings UI shows a
   * key field. True for every keyed provider plus Pelias (the hosted
   * geocode.earth endpoint needs a key, a self-hosted instance does not).
   */
  acceptsApiKey: boolean;
  /**
   * Whether the provider's API blocks browser cross-origin requests, so it
   * needs a same-origin proxy to work in the webview. The UI surfaces a hint
   * when true. No current provider sets this (Google's Geocoding API used to,
   * before it was removed — see {@link GEOCODING_PROVIDERS}); kept for a
   * future CORS-restricted provider.
   */
  browserCorsRestricted?: boolean;
  /** Default forward endpoint used when the project does not override it. */
  defaultForwardEndpoint: string;
  /** Default reverse endpoint used when the project does not override it. */
  defaultReverseEndpoint: string;
  buildForwardUrl(config: GeocoderConfig, query: string, options: ForwardRequestOptions): string;
  parseForward(data: unknown): GeocodeMatch[];
  buildReverseUrl(
    config: GeocoderConfig,
    lon: number,
    lat: number,
    options: ReverseRequestOptions,
  ): string;
  parseReverse(data: unknown): ReverseGeocodeDisplay | null;
}

/** A single Nominatim forward-geocoding result (jsonv2). */
export interface NominatimForwardResult {
  lat: string;
  lon: string;
  display_name?: string;
  importance?: number | string;
  [key: string]: unknown;
}

/** A Nominatim reverse-geocoding result (jsonv2). */
export interface NominatimReverseResult {
  lat?: string;
  lon?: string;
  display_name?: string;
  address?: Record<string, string>;
  /** Present (e.g. "Unable to geocode") when no match was found. */
  error?: string;
  [key: string]: unknown;
}

/** A row queued for geocoding, paired with its source CSV row. */
export interface GeocodeRequest {
  /** Zero-based index among the parsed data rows. */
  index: number;
  /** The composed address string sent to the geocoder. */
  address: string;
  /** The original CSV row, copied onto the output feature's properties. */
  row: Record<string, string>;
}

/** A reverse-geocode result resolved to a display string plus address parts. */
export interface ReverseGeocodeDisplay {
  displayName: string;
  parts: Record<string, string>;
}

function coerceScore(value: number | string | undefined | null): number | null {
  if (value === undefined || value === null || value === "") return null;
  const num = Number(value);
  return Number.isFinite(num) ? num : null;
}

/** Append `base` to `existing`, suffixing `_2`, `_3`, ... if the key collides. */
function uniqueKey(base: string, existing: Record<string, unknown>): string {
  if (!(base in existing)) return base;
  let suffix = 2;
  while (`${base}_${suffix}` in existing) suffix += 1;
  return `${base}_${suffix}`;
}

/**
 * Coerce an address-parts record to `Record<string, string>`. Provider address
 * objects can carry numbers (ArcGIS `Score`/`X`/`Y`, Pelias coordinates), so
 * values are stringified rather than unsafely cast; null/undefined are dropped.
 */
function stringifyParts(obj: Record<string, unknown>): Record<string, string> {
  const parts: Record<string, string> = {};
  for (const [key, value] of Object.entries(obj)) {
    if (value === null || value === undefined) continue;
    parts[key] = typeof value === "string" ? value : String(value);
  }
  return parts;
}

/** Read a string property off an unknown object, or undefined. */
function readString(obj: unknown, key: string): string | undefined {
  if (obj && typeof obj === "object" && key in obj) {
    const value = (obj as Record<string, unknown>)[key];
    if (typeof value === "string") return value;
    if (typeof value === "number") return String(value);
  }
  return undefined;
}

/** Build a Nominatim forward-geocoding URL (jsonv2, address details on). */
export function buildForwardGeocodeUrl(
  endpoint: string,
  query: string,
  options: { email?: string; limit?: number } = {},
): string {
  const url = new URL(endpoint);
  url.searchParams.set("q", query);
  url.searchParams.set("format", "jsonv2");
  url.searchParams.set("addressdetails", "1");
  url.searchParams.set("limit", String(options.limit ?? 1));
  if (options.email) url.searchParams.set("email", options.email);
  return url.toString();
}

/** Build a Nominatim reverse-geocoding URL (jsonv2, address details on). */
export function buildReverseGeocodeUrl(
  endpoint: string,
  lon: number,
  lat: number,
  options: { email?: string; zoom?: number } = {},
): string {
  const url = new URL(endpoint);
  url.searchParams.set("lat", String(lat));
  url.searchParams.set("lon", String(lon));
  url.searchParams.set("format", "jsonv2");
  url.searchParams.set("addressdetails", "1");
  if (options.zoom !== undefined) url.searchParams.set("zoom", String(options.zoom));
  if (options.email) url.searchParams.set("email", options.email);
  return url.toString();
}

/** Map one Nominatim forward result onto a normalized match, or null. */
function nominatimForwardResultToMatch(result: NominatimForwardResult): GeocodeMatch | null {
  const lat = Number(result.lat);
  const lon = Number(result.lon);
  if (!Number.isFinite(lat) || !Number.isFinite(lon)) return null;
  return {
    lat,
    lon,
    displayName: result.display_name ?? "",
    score: coerceScore(result.importance),
  };
}

/**
 * Convert a normalized {@link GeocodeMatch} into a point Feature whose
 * properties carry the original CSV row plus `geocode_lat`/`geocode_lon`/
 * `geocode_display_name`/`geocode_importance`. The added keys are de-duplicated
 * against the original columns so an existing `geocode_lat` is not clobbered.
 * Geometry coordinates are `[lon, lat]`. Returns null when the match has no
 * finite coordinates.
 */
export function geocodeMatchToFeature(
  match: GeocodeMatch,
  originalRow: Record<string, string> = {},
): Feature<Point> | null {
  if (!Number.isFinite(match.lat) || !Number.isFinite(match.lon)) return null;

  const properties: Record<string, unknown> = { ...originalRow };
  const added: Record<string, unknown> = {
    [GEOCODE_LAT_KEY]: match.lat,
    [GEOCODE_LON_KEY]: match.lon,
    [GEOCODE_DISPLAY_NAME_KEY]: match.displayName ?? "",
    [GEOCODE_SCORE_KEY]: match.score,
  };
  for (const [key, value] of Object.entries(added)) {
    properties[uniqueKey(key, properties)] = value;
  }

  return {
    type: "Feature",
    geometry: { type: "Point", coordinates: [match.lon, match.lat] },
    properties,
  };
}

/**
 * Convert a Nominatim forward result into a point Feature. Retained as a thin
 * wrapper over {@link geocodeMatchToFeature} for callers and tests that work
 * directly with Nominatim results. Returns null when the result has no finite
 * coordinates.
 */
export function nominatimResultToFeature(
  result: NominatimForwardResult,
  originalRow: Record<string, string> = {},
): Feature<Point> | null {
  const match = nominatimForwardResultToMatch(result);
  return match ? geocodeMatchToFeature(match, originalRow) : null;
}

/**
 * Resolve a Nominatim reverse result to a display string and address parts, or
 * null when the point could not be reverse-geocoded.
 */
export function nominatimReverseResultToDisplay(
  result: NominatimReverseResult | null,
): ReverseGeocodeDisplay | null {
  if (!result || result.error) return null;
  const displayName = result.display_name?.trim();
  if (!displayName) return null;
  return { displayName, parts: result.address ?? {} };
}

// --- Provider implementations ----------------------------------------------

const nominatimProvider: GeocodingProvider = {
  id: "nominatim",
  label: "Nominatim (OpenStreetMap)",
  forward: true,
  reverse: true,
  requiresApiKey: false,
  acceptsApiKey: false,
  // Getters, not static fields: `resolveGeocoderConfig` (a fresh project's
  // real fallback, with no Settings override saved) reads these live, so a
  // self-hosted endpoint set via VITE_GEOCODING_FORWARD_URL/
  // VITE_GEOCODING_REVERSE_URL/GEOINT_RUNTIME_ENV takes over immediately --
  // no rebuild, no per-project Settings edit needed. Falls back to the
  // public Nominatim endpoint when unset. See getGeocodingEndpointOverride's
  // own doc comment.
  get defaultForwardEndpoint() {
    return getGeocodingEndpointOverride("forward") ?? DEFAULT_FORWARD_GEOCODE_ENDPOINT;
  },
  get defaultReverseEndpoint() {
    return getGeocodingEndpointOverride("reverse") ?? DEFAULT_REVERSE_GEOCODE_ENDPOINT;
  },
  buildForwardUrl: (config, query, options) =>
    buildForwardGeocodeUrl(config.forwardEndpoint, query, {
      email: options.email,
      limit: options.limit,
    }),
  parseForward: (data) =>
    Array.isArray(data)
      ? (data as NominatimForwardResult[])
          .map(nominatimForwardResultToMatch)
          .filter((m): m is GeocodeMatch => m !== null)
      : [],
  buildReverseUrl: (config, lon, lat, options) =>
    buildReverseGeocodeUrl(config.reverseEndpoint, lon, lat, {
      email: options.email,
      zoom: options.zoom,
    }),
  parseReverse: (data) =>
    nominatimReverseResultToDisplay(
      data && typeof data === "object" ? (data as NominatimReverseResult) : null,
    ),
};

/** Read a GeoJSON FeatureCollection's features array, or []. */
function geojsonFeatures(data: unknown): Record<string, unknown>[] {
  if (
    data &&
    typeof data === "object" &&
    Array.isArray((data as { features?: unknown }).features)
  ) {
    return (data as { features: unknown[] }).features.filter(
      (f): f is Record<string, unknown> => !!f && typeof f === "object",
    );
  }
  return [];
}

/** Pull `[lon, lat]` from a GeoJSON Point geometry, or null. */
function pointCoords(feature: Record<string, unknown>): [number, number] | null {
  const geometry = feature.geometry as { coordinates?: unknown } | undefined;
  const coords = geometry?.coordinates;
  if (Array.isArray(coords) && coords.length >= 2) {
    const lon = Number(coords[0]);
    const lat = Number(coords[1]);
    if (Number.isFinite(lon) && Number.isFinite(lat)) return [lon, lat];
  }
  return null;
}

const peliasProvider: GeocodingProvider = {
  id: "pelias",
  label: "Pelias",
  forward: true,
  reverse: true,
  // The default endpoint is hosted geocode.earth (key required), but a
  // self-hosted Pelias needs none, so the key is accepted yet not mandatory.
  requiresApiKey: false,
  acceptsApiKey: true,
  defaultForwardEndpoint: "https://api.geocode.earth/v1/search",
  defaultReverseEndpoint: "https://api.geocode.earth/v1/reverse",
  buildForwardUrl: (config, query, options) => {
    const url = new URL(config.forwardEndpoint);
    url.searchParams.set("text", query);
    if (options.limit) url.searchParams.set("size", String(options.limit));
    if (config.apiKey) url.searchParams.set("api_key", config.apiKey);
    return url.toString();
  },
  parseForward: (data) =>
    geojsonFeatures(data)
      .map((feature) => {
        const coords = pointCoords(feature);
        if (!coords) return null;
        const props = (feature.properties as Record<string, unknown>) ?? {};
        return {
          lon: coords[0],
          lat: coords[1],
          displayName: readString(props, "label") ?? "",
          score: coerceScore(props.confidence as number | undefined),
        } satisfies GeocodeMatch;
      })
      .filter((m): m is GeocodeMatch => m !== null),
  buildReverseUrl: (config, lon, lat) => {
    const url = new URL(config.reverseEndpoint);
    url.searchParams.set("point.lat", String(lat));
    url.searchParams.set("point.lon", String(lon));
    if (config.apiKey) url.searchParams.set("api_key", config.apiKey);
    return url.toString();
  },
  parseReverse: (data) => {
    const feature = geojsonFeatures(data)[0];
    if (!feature) return null;
    const props = (feature.properties as Record<string, unknown>) ?? {};
    const displayName = readString(props, "label")?.trim();
    return displayName ? { displayName, parts: stringifyParts(props) } : null;
  },
};

const arcgisProvider: GeocodingProvider = {
  id: "arcgis",
  label: "ArcGIS World Geocoder",
  forward: true,
  reverse: true,
  requiresApiKey: true,
  acceptsApiKey: true,
  defaultForwardEndpoint:
    "https://geocode.arcgis.com/arcgis/rest/services/World/GeocodeServer/findAddressCandidates",
  defaultReverseEndpoint:
    "https://geocode.arcgis.com/arcgis/rest/services/World/GeocodeServer/reverseGeocode",
  buildForwardUrl: (config, query, options) => {
    const url = new URL(config.forwardEndpoint);
    url.searchParams.set("SingleLine", query);
    url.searchParams.set("f", "json");
    url.searchParams.set("outFields", "Match_addr");
    if (options.limit) url.searchParams.set("maxLocations", String(options.limit));
    if (config.apiKey) url.searchParams.set("token", config.apiKey);
    return url.toString();
  },
  parseForward: (data) => {
    const candidates =
      data &&
      typeof data === "object" &&
      Array.isArray((data as { candidates?: unknown }).candidates)
        ? ((data as { candidates: unknown[] }).candidates as Record<string, unknown>[])
        : [];
    return candidates
      .map((candidate) => {
        const location = candidate.location as { x?: unknown; y?: unknown } | undefined;
        const lon = Number(location?.x);
        const lat = Number(location?.y);
        if (!Number.isFinite(lon) || !Number.isFinite(lat)) return null;
        return {
          lon,
          lat,
          displayName: readString(candidate, "address") ?? "",
          score: coerceScore(candidate.score as number | undefined),
        } satisfies GeocodeMatch;
      })
      .filter((m): m is GeocodeMatch => m !== null);
  },
  buildReverseUrl: (config, lon, lat) => {
    const url = new URL(config.reverseEndpoint);
    url.searchParams.set("location", `${lon},${lat}`);
    url.searchParams.set("f", "json");
    if (config.apiKey) url.searchParams.set("token", config.apiKey);
    return url.toString();
  },
  parseReverse: (data) => {
    const address =
      data && typeof data === "object" ? (data as { address?: unknown }).address : undefined;
    if (!address || typeof address !== "object") return null;
    const displayName = (
      readString(address, "LongLabel") ?? readString(address, "Match_addr")
    )?.trim();
    return displayName
      ? { displayName, parts: stringifyParts(address as Record<string, unknown>) }
      : null;
  },
};

/** All selectable geocoding providers, Nominatim first (the default). Mapbox
 * and Google's geocoders are not offered — both need a paid, billed account;
 * ArcGIS World Geocoder stays because it has a usable free tier. */
export const GEOCODING_PROVIDERS: readonly GeocodingProvider[] = [
  nominatimProvider,
  peliasProvider,
  arcgisProvider,
];

const PROVIDERS_BY_ID = new Map<GeocodingProviderId, GeocodingProvider>(
  GEOCODING_PROVIDERS.map((provider) => [provider.id, provider]),
);

/** Coerce an arbitrary string to a known provider id, defaulting to Nominatim. */
export function normalizeGeocodingProviderId(
  value: string | undefined | null,
): GeocodingProviderId {
  const id = value?.trim() as GeocodingProviderId | undefined;
  return id && PROVIDERS_BY_ID.has(id) ? id : DEFAULT_GEOCODING_PROVIDER_ID;
}

/** Look up a provider by id, falling back to Nominatim for unknown ids. */
export function getGeocodingProvider(id: string | undefined | null): GeocodingProvider {
  return PROVIDERS_BY_ID.get(normalizeGeocodingProviderId(id)) ?? nominatimProvider;
}

/**
 * Resolve the geocoder configuration from runtime env, falling back to the
 * selected provider's default endpoints. `VITE_GEOCODER_PROVIDER` selects the
 * backend; `VITE_GEOCODER_ENDPOINT`/`VITE_GEOCODER_REVERSE_ENDPOINT` override
 * the endpoints; `VITE_GEOCODER_EMAIL` supplies the contact email; and
 * `VITE_GEOCODER_API_KEY` supplies the API key for keyed providers.
 */
export function getGeocoderConfig(): GeocoderConfig {
  const env = getRuntimeEnvironment();
  const provider = getGeocodingProvider(env.VITE_GEOCODER_PROVIDER);
  return {
    providerId: provider.id,
    forwardEndpoint: env.VITE_GEOCODER_ENDPOINT?.trim() || provider.defaultForwardEndpoint,
    reverseEndpoint: env.VITE_GEOCODER_REVERSE_ENDPOINT?.trim() || provider.defaultReverseEndpoint,
    email: env.VITE_GEOCODER_EMAIL?.trim() || undefined,
    apiKey: env.VITE_GEOCODER_API_KEY?.trim() || undefined,
  };
}

/** Inputs to {@link resolveGeocoderConfig}, mirroring the project preference. */
export interface GeocodingPreferenceInput {
  providerId?: string;
  /** Per-provider API keys keyed by provider id. */
  apiKeys?: Record<string, string>;
  /** Optional custom forward endpoint (else the provider default). */
  forwardEndpoint?: string;
  /** Optional custom reverse endpoint (else the provider default). */
  reverseEndpoint?: string;
  email?: string;
}

/**
 * Build a {@link GeocoderConfig} from structured project preferences. Used by
 * the geocode dialog so a per-run provider choice resolves the right endpoints
 * and API key without round-tripping through runtime env.
 */
export function resolveGeocoderConfig(input: GeocodingPreferenceInput): GeocoderConfig {
  const provider = getGeocodingProvider(input.providerId);
  return {
    providerId: provider.id,
    forwardEndpoint: input.forwardEndpoint?.trim() || provider.defaultForwardEndpoint,
    reverseEndpoint: input.reverseEndpoint?.trim() || provider.defaultReverseEndpoint,
    email: input.email?.trim() || undefined,
    apiKey: input.apiKeys?.[provider.id]?.trim() || undefined,
  };
}

/**
 * Whether requests to `endpoint` must be throttled/capped. True for the public
 * Nominatim host (its usage policy applies) and, defensively, for any endpoint
 * that does not parse as a URL. Every other host (a self-hosted Nominatim or a
 * keyed provider) returns false.
 */
export function shouldThrottle(endpoint: string): boolean {
  try {
    return new URL(endpoint).hostname === NOMINATIM_PUBLIC_HOST;
  } catch {
    return true;
  }
}

/** The row cap to apply for `endpoint`: a finite cap for the public host, else Infinity. */
export function rowCap(endpoint: string): number {
  return shouldThrottle(endpoint) ? PUBLIC_GEOCODE_ROW_CAP : Number.POSITIVE_INFINITY;
}

/**
 * Minimum spacing (ms) between requests for `endpoint`. Gated on the hostname
 * (like {@link rowCap}), not the selected provider, so pointing any provider at
 * the public Nominatim host still honors its 1 req/sec policy; keyed providers
 * and self-hosted endpoints are not paced by us.
 */
export function geocoderMinIntervalMs(endpoint: string): number {
  return shouldThrottle(endpoint) ? NOMINATIM_MIN_INTERVAL_MS : 0;
}

/** Hosted Pelias service that rejects keyless requests. */
const GEOCODE_EARTH_HOST_SUFFIX = "geocode.earth";

/**
 * Whether `config` cannot geocode without an API key. True for ArcGIS, and
 * for Pelias only when it targets the hosted geocode.earth endpoint (a
 * self-hosted Pelias needs no key). Drives the batch dialog's "missing key"
 * warning and disabled run.
 */
export function geocoderNeedsApiKey(config: GeocoderConfig): boolean {
  const provider = getGeocodingProvider(config.providerId);
  if (provider.requiresApiKey) return true;
  if (provider.id === "pelias") {
    try {
      const host = new URL(config.forwardEndpoint).hostname;
      return host === GEOCODE_EARTH_HOST_SUFFIX || host.endsWith(`.${GEOCODE_EARTH_HOST_SUFFIX}`);
    } catch {
      return false;
    }
  }
  return false;
}

/**
 * Milliseconds to wait before starting the next request so consecutive
 * requests are spaced at least `intervalMs` apart, measured from the previous
 * request's start time (not its completion) so a slow network does not double
 * the wait. Returns 0 for the first request or when enough time has elapsed.
 */
export function nextDelayMs(lastStartedAt: number | null, now: number, intervalMs: number): number {
  if (lastStartedAt === null) return 0;
  return Math.max(0, intervalMs - (now - lastStartedAt));
}

/**
 * Build geocoding requests from parsed CSV rows. The address for each row is
 * the selected columns trimmed and joined with ", " (so multi-part addresses
 * like street/city/country can be combined). Rows whose composed address is
 * empty are skipped.
 */
export function csvRowsToGeocodeRequests(
  rows: Record<string, string>[],
  addressColumns: string[],
): GeocodeRequest[] {
  const requests: GeocodeRequest[] = [];
  rows.forEach((row, index) => {
    const address = addressColumns
      .map((column) => (row[column] ?? "").trim())
      .filter(Boolean)
      .join(", ")
      .trim();
    if (!address) return;
    requests.push({ index, address, row });
  });
  return requests;
}

/**
 * The fetch implementation used by {@link geocodeForward}/{@link geocodeReverse}.
 * Null means "use the global browser `fetch`" (the default for the web and
 * embedded builds).
 */
let geocodingFetch: typeof globalThis.fetch | null = null;

/**
 * Override the fetch used for geocoding requests, or pass null to restore the
 * global browser `fetch`.
 *
 * The desktop shell sets this to Tauri's native HTTP fetch so geocoding requests
 * are made from the Rust side, which:
 *   - bypasses the WebView's CORS enforcement. Public Nominatim's CDN
 *     intermittently omits the `Access-Control-Allow-Origin` header on cached
 *     responses, which the browser then rejects — surfacing to the user as
 *     "Search failed. Try again." (the symptom that failed Microsoft Store
 *     certification); and
 *   - can send a `User-Agent` identifying the app, as Nominatim's usage policy
 *     requires (browser fetch cannot set that header).
 *
 * Safe to call multiple times; only the most recent implementation is used.
 */
export function setGeocodingFetch(fetchImpl: typeof globalThis.fetch | null): void {
  geocodingFetch = fetchImpl;
}

/** The active geocoding fetch: the injected override, else the global fetch. */
function geocodeFetch(): typeof globalThis.fetch {
  return geocodingFetch ?? fetch;
}

/**
 * Searches the user's own known mosaic-timeline locations for a query, returning normalized matches — same shape as a regular
 * geocoder provider's, so callers can merge the two lists.
 */
export type MyLocationsSearchHandler = (
  query: string,
  limit?: number,
) => Promise<GeocodeMatch[]>;

/**
 * The registered "my locations" search handler, or null when none has been
 * registered (e.g. no project has loaded location data, or the
 * host app never called {@link setMyLocationsSearchHandler}).
 */
let myLocationsSearchHandler: MyLocationsSearchHandler | null = null;

/**
 * Registers the handler {@link geocodeForward} consults first, ahead of the
 * configured geocoding provider. The desktop shell calls this once at boot
 * (see `lib/my-locations-search.ts`) with a handler backed by the sidecar's
 * mosaic-timeline location list, so a place the user has
 * already surveyed/imaged surfaces before an external geocoder's guess at the
 * same name. Pass null to unregister (mainly for tests).
 */
export function setMyLocationsSearchHandler(handler: MyLocationsSearchHandler | null): void {
  myLocationsSearchHandler = handler;
}

/** Case-insensitive dedupe key: exact display-name match is enough here since
 * "my locations" results and geocoder results naming the same place almost
 * always share the same label (both ultimately come from a place name), and
 * a coordinate-distance check would false-negative on two genuinely distinct
 * places that happen to share a name. */
function dedupeKey(match: GeocodeMatch): string {
  return match.displayName.trim().toLowerCase();
}

/**
 * Forward-geocode a single query through the configured provider, returning
 * normalized matches. When a "my locations" handler is registered, its
 * matches are searched too and placed first — a location the user has
 * already surveyed/imaged is almost always what they meant, ahead of an
 * external geocoder's guess — topped up with the provider's own results
 * (skipping any that duplicate a "my locations" match) up to `limit`.
 */
export async function geocodeForward(
  query: string,
  options: { signal?: AbortSignal; config?: GeocoderConfig; limit?: number } = {},
): Promise<GeocodeMatch[]> {
  const limit = options.limit ?? 5;
  const config = options.config ?? getGeocoderConfig();
  const provider = getGeocodingProvider(config.providerId);
  const url = provider.buildForwardUrl(config, query, {
    email: config.email,
    limit,
  });

  const fetchProviderMatches = async (): Promise<GeocodeMatch[]> => {
    const response = await geocodeFetch()(url, {
      signal: options.signal,
      headers: { Accept: "application/json" },
    });
    if (!response.ok) {
      throw new Error(`Geocoder returned HTTP ${response.status}`);
    }
    const data: unknown = await response.json();
    return provider.parseForward(data);
  };

  if (!myLocationsSearchHandler) return fetchProviderMatches();

  // Run both concurrently rather than waiting on "my locations" first: a slow
  // or offline geocoder must not delay a match that was already local.
  const [mine, providerResult] = await Promise.allSettled([
    myLocationsSearchHandler(query, limit),
    fetchProviderMatches(),
  ]);
  const mineMatches = mine.status === "fulfilled" ? mine.value : [];
  // A "my locations" lookup failure never surfaces (it's best-effort, on top
  // of the real geocoder); a provider failure only surfaces when there were
  // no local matches to fall back to, so the caller still sees *a* result set
  // whenever possible instead of an error.
  if (providerResult.status === "rejected") {
    if (mineMatches.length > 0) return mineMatches.slice(0, limit);
    throw providerResult.reason;
  }

  const seen = new Set(mineMatches.map(dedupeKey));
  const rest = providerResult.value.filter((match) => !seen.has(dedupeKey(match)));
  return [...mineMatches, ...rest].slice(0, limit);
}

/**
 * Reverse-geocode a single point ([lon, lat]) through the configured provider,
 * returning a normalized display result or null when no address was found.
 */
/**
 * Resolves a point ([lon, lat]) to a "my locations" match if it falls near
 * one of the user's own known sites, or null otherwise — same idea as
 * {@link MyLocationsSearchHandler} but for reverse geocoding.
 */
export type MyLocationsReverseHandler = (
  lon: number,
  lat: number,
) => Promise<ReverseGeocodeDisplay | null>;

/** The registered "my locations" reverse handler, or null when none has been
 * registered. See {@link myLocationsSearchHandler}'s own comment. */
let myLocationsReverseHandler: MyLocationsReverseHandler | null = null;

/**
 * Registers the handler {@link geocodeReverse} consults first, ahead of the
 * configured geocoding provider — the reverse-direction counterpart to
 * {@link setMyLocationsSearchHandler}: clicking inside (or near) a site the
 * user already surveys/images should name *that* site, not whatever
 * arbitrary place the external geocoder's nearest-point lookup happens to
 * return for the same coordinate. Pass null to unregister (mainly for tests).
 */
export function setMyLocationsReverseHandler(handler: MyLocationsReverseHandler | null): void {
  myLocationsReverseHandler = handler;
}

export async function geocodeReverse(
  lon: number,
  lat: number,
  options: { signal?: AbortSignal; config?: GeocoderConfig; zoom?: number } = {},
): Promise<ReverseGeocodeDisplay | null> {
  const config = options.config ?? getGeocoderConfig();
  const provider = getGeocodingProvider(config.providerId);
  const url = provider.buildReverseUrl(config, lon, lat, {
    email: config.email,
    zoom: options.zoom,
  });

  const fetchProviderResult = async (): Promise<ReverseGeocodeDisplay | null> => {
    const response = await geocodeFetch()(url, {
      signal: options.signal,
      headers: { Accept: "application/json" },
    });
    if (!response.ok) {
      throw new Error(`Geocoder returned HTTP ${response.status}`);
    }
    const data: unknown = await response.json();
    return provider.parseReverse(data);
  };

  if (!myLocationsReverseHandler) return fetchProviderResult();

  // Run both concurrently, same reasoning as geocodeForward: a slow/offline
  // external geocoder must not delay a match that was already local.
  const [mine, providerResult] = await Promise.allSettled([
    myLocationsReverseHandler(lon, lat),
    fetchProviderResult(),
  ]);
  const mineValue = mine.status === "fulfilled" ? mine.value : null;
  if (mineValue) return mineValue;
  if (providerResult.status === "rejected") throw providerResult.reason;
  return providerResult.value;
}
