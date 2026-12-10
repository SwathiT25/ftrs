/**
 * MapLibre can throw "Out of bounds. Index requested n=0 can't be >= this._numberToString.length 0" from inside its own
 * hover handling (queryRenderedFeatures on a symbol layer) when the pointer moves over a label tile that was replaced a
 * moment earlier (a basemap, weather or other source reloading). The tile's lookup table is simply empty at that
 * instant: the right answer for that mouse move is "no features here", not an uncaught error that fills the
 * diagnostics panel. Anything else still throws.
 */
export interface QueryableMap {
  queryRenderedFeatures: (...args: any[]) => unknown[];
}

const STALE_TILE_ERROR = /Out of bounds\. Index requested/i;

export function isStaleTileLookupError(error: unknown): boolean {
  return error instanceof Error && STALE_TILE_ERROR.test(error.message);
}

export function guardQueryRenderedFeatures<T extends QueryableMap>(map: T): T {
  const original = map.queryRenderedFeatures.bind(map);
  map.queryRenderedFeatures = (...args: any[]) => {
    try {
      return original(...args);
    } catch (error) {
      if (isStaleTileLookupError(error)) return [];
      throw error;
    }
  };
  return map;
}
