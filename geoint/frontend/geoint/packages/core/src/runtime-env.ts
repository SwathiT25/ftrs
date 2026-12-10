/**
 * Resolves runtime environment variables shared by the external-service clients
 * (geocoding, routing). Build-time Vite vars (`import.meta.env`) are overlaid
 * with project-supplied runtime vars (`window.__GEOINT_RUNTIME_ENV__`, set
 * from project preferences) so a self-hosted endpoint can be configured without
 * a rebuild. Carries no React/MapLibre dependency so callers stay unit-testable.
 */

const buildEnv = (
  import.meta as ImportMeta & {
    env?: Record<string, string | undefined>;
  }
).env;

/**
 * Merges build-time env with project runtime env (the latter wins). Falls back
 * to build-time env alone outside a browser (e.g. in tests).
 *
 * @returns The resolved environment variables.
 */
export function getRuntimeEnvironment(): Record<string, string | undefined> {
  if (typeof window === "undefined") return buildEnv ?? {};

  // __GEOINT_RUNTIME_ENV__ and __GEOINT_DEPLOYMENT_ENV__ are merged over build-time env
  const deploymentEnv = (window as unknown as { __GEOINT_DEPLOYMENT_ENV__?: Record<string, string | undefined> })
    .__GEOINT_DEPLOYMENT_ENV__;

  return {
    ...(buildEnv ?? {}),
    ...(deploymentEnv ?? {}),
    ...(window.__GEOINT_RUNTIME_ENV__ ?? {}),
  };
}

/**
 * Resolves a local DuckDB spatial extension path from the runtime environment.
 *
 * When `VITE_DUCKDB_SPATIAL_EXTENSION_PATH` is set, DuckDB consumers (the
 * desktop app's own loader and the Add Vector panel's maplibre-gl-vector
 * control) load the spatial extension from this path with `LOAD '<path>'`
 * instead of installing it from the remote repository, which hangs in
 * sandboxed or firewalled environments. Lives in `@geoint/core` so every
 * consumer shares one implementation.
 *
 * @param env - Environment record (defaults to the runtime environment);
 *   injectable for testing.
 * @returns The trimmed extension path, or undefined when unset.
 */
export function getSpatialExtensionPath(
  env?: Record<string, string | undefined>,
): string | undefined {
  const runtimeEnv = env ?? getRuntimeEnvironment();
  const trimmed = runtimeEnv.VITE_DUCKDB_SPATIAL_EXTENSION_PATH?.trim();
  return trimmed || undefined;
}

/**
 * Resolves the Protomaps API key from the runtime environment.
 *
 * Protomaps' hosted styles require an API key embedded in the style URL. The
 * key is supplied via `VITE_PROTOMAPS_API_KEY` (baked in at build time for the
 * web demo; see the deploy workflow). When unset, the Protomaps basemaps are
 * unavailable and should be hidden from the UI.
 *
 * @param env - Environment record (defaults to the runtime environment);
 *   injectable for testing.
 * @returns The trimmed API key, or undefined when unset.
 */
export function getProtomapsApiKey(env?: Record<string, string | undefined>): string | undefined {
  const runtimeEnv = env ?? getRuntimeEnvironment();
  const trimmed = runtimeEnv.VITE_PROTOMAPS_API_KEY?.trim();
  return trimmed || undefined;
}

/**
 * Resolves the Mapbox access token from the runtime environment.
 *
 * The basemap control's Mapbox styles authenticate with the user's own token.
 * It is supplied via `VITE_MAPBOX_ACCESS_TOKEN` (baked in at build time from the
 * bare `MAPBOX_TOKEN` env var, which `vite.config.ts` copies into the prefixed
 * name — the spelling Mapbox's own tooling uses) or set at runtime through
 * Settings → Environment variables (`window.__GEOINT_RUNTIME_ENV__`, which
 * bypasses Vite's envPrefix allowlist, so a bare `MAPBOX_TOKEN` entry works
 * there too). When unset, the Mapbox basemaps prompt for a token in the basemap
 * panel's API keys view instead.
 *
 * Note the precedence, shared with {@link getCesiumIonToken}: the prefixed
 * name always wins over the bare one, and `getRuntimeEnvironment` merges
 * build-time and runtime vars into one record. So a build that baked in
 * `VITE_MAPBOX_ACCESS_TOKEN` is overridden at runtime by a Settings entry
 * under that *same* prefixed name; a bare `MAPBOX_TOKEN` entry is a fallback
 * for when nothing was baked in, not a way to override a baked token.
 *
 * @param env - Environment record (defaults to the runtime environment);
 *   injectable for testing.
 * @returns The trimmed token, or undefined when unset.
 */
export function getMapboxAccessToken(env?: Record<string, string | undefined>): string | undefined {
  const runtimeEnv = env ?? getRuntimeEnvironment();
  const trimmed = runtimeEnv.VITE_MAPBOX_ACCESS_TOKEN?.trim() || runtimeEnv.MAPBOX_TOKEN?.trim();
  return trimmed || undefined;
}

/**
 * Resolves the Cesium Ion access token from the runtime environment.
 *
 * The 3D-globe view's world imagery and terrain need a Cesium Ion token. It is
 * supplied via `VITE_CESIUM_TOKEN` (baked in at build time from the bare
 * `CESIUM_TOKEN` env var, which `vite.config.ts` copies into the prefixed name)
 * or set at runtime through Settings → Environment variables
 * (`window.__GEOINT_RUNTIME_ENV__`, which bypasses Vite's envPrefix allowlist,
 * so a bare `CESIUM_TOKEN` entry works there too). When unset, the globe cannot
 * render and the 3D view is not offered.
 *
 * @param env - Environment record (defaults to the runtime environment);
 *   injectable for testing.
 * @returns The trimmed token, or undefined when unset.
 */
export function getCesiumIonToken(env?: Record<string, string | undefined>): string | undefined {
  const runtimeEnv = env ?? getRuntimeEnvironment();
  const trimmed = runtimeEnv.VITE_CESIUM_TOKEN?.trim() || runtimeEnv.CESIUM_TOKEN?.trim();
  return trimmed || undefined;
}

/**
 * Builds a full Protomaps v5 style URL for a flavor, injecting the API key.
 *
 * @param flavor - The Protomaps flavor name (e.g. `light`, `dark`, `white`,
 *   `grayscale`, `black`).
 * @param env - Environment record (defaults to the runtime environment);
 *   injectable for testing.
 * @returns The resolved style URL, or undefined when no API key is configured.
 */
export function getProtomapsStyleUrl(
  flavor: string,
  env?: Record<string, string | undefined>,
): string | undefined {
  const key = getProtomapsApiKey(env);
  if (!key) return undefined;
  return `https://api.protomaps.com/styles/v5/${encodeURIComponent(
    flavor,
  )}/en.json?key=${encodeURIComponent(key)}`;
}

/**
 * Resolves a self-hosted geocoding endpoint override from the runtime
 * environment (`VITE_GEOCODING_FORWARD_URL` / `VITE_GEOCODING_REVERSE_URL`,
 * or a Settings → Environment variables entry of the same name).
 *
 * `geocoding.ts`'s `nominatimProvider` falls back to the public
 * `nominatim.openstreetmap.org` when these are unset -- pointing them at a
 * self-hosted, Nominatim-response-shaped server (e.g. an offline gazetteer
 * API) removes the public API's rate limit (`NOMINATIM_MIN_INTERVAL_MS`
 * only throttles requests whose hostname is the public one -- see
 * `shouldThrottle`) with no other code changes, since the response shape is
 * unchanged.
 *
 * The configured value may be a same-origin relative path (e.g. `/geocode/
 * search`, the shape a reverse-proxy setup like GeoInt's own nginx `/geocode/`
 * route needs) -- `geocoding.ts` constructs `new URL(endpoint)` in several
 * places, which throws `Failed to construct 'URL': Invalid URL` for a bare
 * relative path (the WHATWG URL constructor requires an absolute URL, or a
 * base to resolve a relative one against), so a relative value here is
 * resolved against the page's own origin before being returned, giving every
 * caller a real absolute URL while keeping the configured value itself
 * origin-independent (the same `.env` value works unchanged regardless of
 * which host/port this deployment is actually reached at).
 *
 * @param kind - Which endpoint to resolve.
 * @param env - Environment record (defaults to the runtime environment);
 *   injectable for testing.
 * @returns The resolved absolute URL, or undefined when unset (falls back to
 *   the public Nominatim default).
 */
export function getGeocodingEndpointOverride(
  kind: "forward" | "reverse",
  env?: Record<string, string | undefined>,
): string | undefined {
  const runtimeEnv = env ?? getRuntimeEnvironment();
  const key = kind === "forward" ? "VITE_GEOCODING_FORWARD_URL" : "VITE_GEOCODING_REVERSE_URL";
  const explicit = runtimeEnv[key]?.trim();
  const base = runtimeEnv.VITE_GEOCODING_BASE_URL?.trim().replace(/\/+$/, "");
  const value = explicit || (base ? `${base}/${kind === "forward" ? "search" : "reverse"}` : undefined);
  if (!value) return undefined;
  if (typeof window === "undefined") return value;
  try {
    return new URL(value, window.location.origin).href;
  } catch {
    return value;
  }
}

/** Supported hosted OSM Live Server themes. */
export type OsmLiveServerTheme = "light" | "dark";

/**
 * Resolve one of the two styles served by the static OSM Live Server.
 *
 * The explicit theme URLs are useful when a deployment needs different paths,
 * while `VITE_OSM_LIVE_SERVER_BASE_URL` is the normal single-setting form:
 * `/styles/basic-preview/style.json` is the light style and
 * `/styles/dark-preview/style.json` is the dark style. The old singular
 * `VITE_OSM_LIVE_SERVER_STYLE_URL` remains the light-style compatibility alias.
 */
export function getOsmLiveServerStyleUrl(
  theme: OsmLiveServerTheme = "light",
  env?: Record<string, string | undefined>,
): string | undefined {
  const runtimeEnv = env ?? getRuntimeEnvironment();
  const explicitKey =
    theme === "dark"
      ? "VITE_OSM_LIVE_SERVER_DARK_STYLE_URL"
      : "VITE_OSM_LIVE_SERVER_LIGHT_STYLE_URL";
  const explicit = runtimeEnv[explicitKey]?.trim();
  if (explicit) return explicit;

  if (theme === "light") {
    const legacy = runtimeEnv.VITE_OSM_LIVE_SERVER_STYLE_URL?.trim();
    if (legacy) return legacy;
  }

  const base = runtimeEnv.VITE_OSM_LIVE_SERVER_BASE_URL?.trim().replace(/\/+$/, "");
  if (!base) return undefined;
  const styleName = theme === "dark" ? "dark-preview" : "basic-preview";
  return `${base}/styles/${styleName}/style.json`;
}

/**
 * The raster (PNG) tile URL template of one OSM Live Server theme: `<base>/styles/basic-preview/{z}/{x}/{y}.png` (light) or
 * `<base>/styles/dark-preview/{z}/{x}/{y}.png` (dark). An explicit style URL setting (`.../style.json`) is honoured by swapping its
 * file name for the tile template. `undefined` when no OSM server is configured.
 */
export function getOsmLiveServerTileUrl(
  theme: OsmLiveServerTheme = "light",
  env?: Record<string, string | undefined>,
): string | undefined {
  const styleUrl = getOsmLiveServerStyleUrl(theme, env);
  if (!styleUrl) return undefined;
  return styleUrl.replace(/\/style\.json(\?.*)?$/i, "") + "/{z}/{x}/{y}.png";
}
