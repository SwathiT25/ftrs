/** Internal `geoint://` basemap ids are app keys, never URLs for MapLibre to fetch. */
export function resolveInternalBasemapFallback<T>(
  styleUrl: string | undefined,
  makeDefaultStyle: () => T,
): T | null {
  return styleUrl?.trim().startsWith("geoint://") ? makeDefaultStyle() : null;
}
