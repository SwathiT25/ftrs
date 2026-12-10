/**
 * Shared request-header handling for 3D Tiles layers. Previously also handled
 * Google Photorealistic 3D Tiles' `X-GOOG-API-KEY` header (stripping it before
 * persisting a layer record, re-injecting it at render time from runtime env)
 * -- Google's paid 3D Tiles API is no longer integrated (see
 * `packages/plugins/src/plugins/maplibre-3d-tiles.ts`), so these are now
 * plain passthroughs. Kept as named functions (not inlined at each call site)
 * so the Cesium globe path (packages/map) and the MapLibre/deck.gl path
 * (packages/plugins) keep sharing one header-resolution contract, in case a
 * future non-Google authenticated tileset needs the same treatment.
 */

/** Collapse an empty record to `undefined`, otherwise pass it through. */
export function nonEmptyRecord(
  value: Record<string, string> | undefined,
): Record<string, string> | undefined {
  return value && Object.keys(value).length > 0 ? value : undefined;
}

/** Resolve the request headers a 3D Tiles layer should load with. */
export function resolveThreeDTilesRequestHeaders(
  _url: string,
  headers: Record<string, string> | undefined,
): Record<string, string> | undefined {
  return headers;
}

/** The request headers to persist on a 3D Tiles layer record. */
export function persistedThreeDTilesRequestHeaders(
  _url: string,
  headers: Record<string, string> | undefined,
): Record<string, string> | undefined {
  return headers;
}
