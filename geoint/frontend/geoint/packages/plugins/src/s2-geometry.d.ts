/**
 * Minimal ambient types for `s2-geometry` — it ships no TypeScript
 * declarations of its own (plain ES5.1 JS, `module.exports.S2 = {...}`).
 * Covers only the surface `maplibre-graticule.ts`'s S2 grid type actually
 * uses.
 */
declare module "s2-geometry" {
  interface S2LatLng {
    lat: number;
    lng: number;
  }

  class S2Cell {
    static FromLatLng(latLng: S2LatLng, level: number): S2Cell;
    static FromHilbertQuadKey(key: string): S2Cell;
    getLatLng(): S2LatLng;
    /** The cell's four corners, in order, as a closed-able ring (not repeating the first point). */
    getCornerLatLngs(): S2LatLng[];
    getNeighbors(): S2Cell[];
    toHilbertQuadkey(): string;
    toString(): string;
  }

  const S2: {
    S2Cell: typeof S2Cell;
    latLngToKey(lat: number, lng: number, level: number): string;
    keyToLatLng(key: string): S2LatLng;
  };

  // `S2Cell`/`S2LatLng` are not real named exports of the actual module (only
  // `S2` is, with `S2Cell` reachable as `S2.S2Cell`) — exported here as
  // types only, for annotating variables that hold an `S2.S2Cell` instance
  // (e.g. `import { S2, type S2Cell } from "s2-geometry"`). Never import
  // them as values.
  export { S2 };
  export type { S2Cell, S2LatLng };
}
