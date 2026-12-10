/** Slippy-map tile maths for the border corridors (zoom 15 by default). */
export const ZOOM = 15;

export function tileBounds(x: number, y: number, zoom = ZOOM): { west: number; south: number; east: number; north: number } {
  const scale = 2 ** zoom;
  const north = (Math.atan(Math.sinh(Math.PI * (1 - (2 * y) / scale))) * 180) / Math.PI;
  const south = (Math.atan(Math.sinh(Math.PI * (1 - (2 * (y + 1)) / scale))) * 180) / Math.PI;
  return { west: (x / scale) * 360 - 180, east: ((x + 1) / scale) * 360 - 180, north, south };
}

export function lonLatToTile(lon: number, lat: number, zoom = ZOOM): { x: number; y: number } {
  const scale = 2 ** zoom;
  const clipped = Math.max(-85.05112878, Math.min(85.05112878, lat));
  const rad = (clipped * Math.PI) / 180;
  return { x: ((lon + 180) / 360) * scale, y: ((1 - Math.log(Math.tan(rad) + 1 / Math.cos(rad)) / Math.PI) / 2) * scale };
}

/** One rectangle per run of tiles (`[row, firstX, lastX]`) — a corridor of 7 million tiles is a few tens of thousands of shapes. */
export function runsToPolygons(runs: ReadonlyArray<readonly [number, number, number]>, zoom = ZOOM): GeoJSON.FeatureCollection<GeoJSON.Polygon> {
  const features: GeoJSON.Feature<GeoJSON.Polygon>[] = new Array(runs.length);
  for (let i = 0; i < runs.length; i++) {
    const [y, a, b] = runs[i];
    const first = tileBounds(a, y, zoom), last = tileBounds(b, y, zoom);
    features[i] = { type: "Feature", properties: { tiles: b - a + 1 }, geometry: { type: "Polygon", coordinates: [[[first.west, first.north], [last.east, first.north], [last.east, first.south], [first.west, first.south], [first.west, first.north]]] } };
  }
  return { type: "FeatureCollection", features };
}

export type TileRunList = ReadonlyArray<readonly [number, number, number]>;
export interface MapView { west: number; south: number; east: number; north: number }

/**
 * One square per tile (so all four sides are drawn) for the tiles of `runs` that lie inside a map view, or `null` when there are more
 * than `limit` of them (the map is zoomed too far out to read single tiles).
 */
export function tileSquaresInView(runs: TileRunList, view: MapView, limit = 20_000, zoom = ZOOM): GeoJSON.FeatureCollection<GeoJSON.Polygon> | null {
  const nw = lonLatToTile(view.west, view.north, zoom), se = lonLatToTile(view.east, view.south, zoom);
  const x0 = Math.floor(nw.x) - 1, x1 = Math.floor(se.x) + 1, y0 = Math.floor(nw.y) - 1, y1 = Math.floor(se.y) + 1;
  const scale = 2 ** zoom;
  const features: GeoJSON.Feature<GeoJSON.Polygon>[] = [];
  for (const [y, a, b] of runs) {
    if (y < y0 || y > y1 || b < x0 || a > x1) continue;
    const { north, south } = tileBounds(a, y, zoom);
    for (let x = Math.max(a, x0); x <= Math.min(b, x1); x++) {
      if (features.length >= limit) return null;
      const west = (x / scale) * 360 - 180, east = ((x + 1) / scale) * 360 - 180;
      features.push({ type: "Feature", properties: {}, geometry: { type: "Polygon", coordinates: [[[west, north], [east, north], [east, south], [west, south], [west, north]]] } });
    }
  }
  return { type: "FeatureCollection", features };
}
