/** The region the person last clicked, outlined on the map (a highlight, not a layer: it is not in the Layers list). */
import { useSyncExternalStore } from "react";

let current: GeoJSON.Polygon | null = null;
const listeners = new Set<() => void>();
export const setHighlight = (g: GeoJSON.Polygon | null): void => { current = g; for (const l of listeners) l(); };
export const getHighlight = (): GeoJSON.Polygon | null => current;
export const useHighlight = (): GeoJSON.Polygon | null => useSyncExternalStore((l) => { listeners.add(l); return () => listeners.delete(l); }, getHighlight, getHighlight);

/** [[west, south], [east, north]] of a polygon, for fitBounds. */
export function polygonBounds(g: GeoJSON.Polygon): [[number, number], [number, number]] {
  const xs = g.coordinates[0].map((p) => p[0]), ys = g.coordinates[0].map((p) => p[1]);
  return [[Math.min(...xs), Math.min(...ys)], [Math.max(...xs), Math.max(...ys)]];
}
