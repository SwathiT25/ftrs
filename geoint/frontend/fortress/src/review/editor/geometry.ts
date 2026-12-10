import area from "@turf/area";
import booleanPointInPolygon from "@turf/boolean-point-in-polygon";
import kinks from "@turf/kinks";
import union from "@turf/union";
import type { Feature, FeatureCollection, Polygon, MultiPolygon } from "geojson";
import type { AreaGeometry } from "../types";

export type Pt = [number, number];
/** One corner of a polygon: which polygon (for a multi-polygon), which ring (0 = outside edge, 1+ = holes) and which corner. */
export interface VertexRef { poly: number; ring: number; idx: number }

const same = (a: Pt, b: Pt) => a[0] === b[0] && a[1] === b[1];

export const polygonsOf = (g: AreaGeometry): number[][][][] => (g.type === "Polygon" ? [g.coordinates] : g.coordinates);
const fromPolygons = (polys: number[][][][]): AreaGeometry =>
  polys.length === 1 ? { type: "Polygon", coordinates: polys[0] } : { type: "MultiPolygon", coordinates: polys };
export const clone = <T,>(v: T): T => JSON.parse(JSON.stringify(v)) as T;

/** The corners of a ring without the repeated closing point. */
const open = (ring: number[][]): Pt[] => {
  const pts = ring.map((p) => [p[0], p[1]] as Pt);
  return pts.length > 1 && same(pts[0], pts[pts.length - 1]) ? pts.slice(0, -1) : pts;
};
const close = (pts: Pt[]): number[][] => [...pts, pts[0]].map((p) => [p[0], p[1]]);

export function vertexRefs(g: AreaGeometry): VertexRef[] {
  const out: VertexRef[] = [];
  polygonsOf(g).forEach((rings, poly) => rings.forEach((ring, r) => open(ring).forEach((_, idx) => out.push({ poly, ring: r, idx }))));
  return out;
}

export const vertexAt = (g: AreaGeometry, ref: VertexRef): Pt => open(polygonsOf(g)[ref.poly][ref.ring])[ref.idx];

/** The middle of every edge: dragging or clicking one adds a corner there. `idx` is the corner the edge starts from. */
export function midpoints(g: AreaGeometry): Array<VertexRef & { at: Pt }> {
  const out: Array<VertexRef & { at: Pt }> = [];
  polygonsOf(g).forEach((rings, poly) => rings.forEach((ring, r) => {
    const pts = open(ring);
    pts.forEach((p, idx) => { const q = pts[(idx + 1) % pts.length]; out.push({ poly, ring: r, idx, at: [(p[0] + q[0]) / 2, (p[1] + q[1]) / 2] }); });
  }));
  return out;
}

function mapRing(g: AreaGeometry, ref: VertexRef, fn: (pts: Pt[]) => Pt[] | null): AreaGeometry | null {
  const polys = clone(polygonsOf(g));
  const pts = fn(open(polys[ref.poly][ref.ring]));
  if (!pts) return null;
  polys[ref.poly][ref.ring] = close(pts);
  return fromPolygons(polys);
}

export const moveVertex = (g: AreaGeometry, ref: VertexRef, to: Pt): AreaGeometry =>
  mapRing(g, ref, (pts) => pts.map((p, i) => (i === ref.idx ? to : p))) as AreaGeometry;

export function translateGeometry(g: AreaGeometry, dx: number, dy: number): AreaGeometry {
  const shift = (coordinates: number[][][][]) => coordinates.map((polygon) => polygon.map((ring) => ring.map(([x, y]) => [x + dx, y + dy])));
  if (g.type === "Polygon") return { type: "Polygon", coordinates: shift([g.coordinates])[0] };
  return { type: "MultiPolygon", coordinates: shift(g.coordinates) };
}

/** Add a corner on the edge that starts at ``ref.idx``. */
export const insertVertex = (g: AreaGeometry, ref: VertexRef, at: Pt): AreaGeometry =>
  mapRing(g, ref, (pts) => [...pts.slice(0, ref.idx + 1), at, ...pts.slice(ref.idx + 1)]) as AreaGeometry;

/** Remove a corner; a ring keeps at least three. */
export const removeVertex = (g: AreaGeometry, ref: VertexRef): AreaGeometry | null =>
  mapRing(g, ref, (pts) => (pts.length <= 3 ? null : pts.filter((_, i) => i !== ref.idx)));

/** Exterior rings counter-clockwise, holes clockwise (what GeoJSON asks for). */
function winding(ring: Pt[]): number {
  let s = 0;
  ring.forEach((p, i) => { const q = ring[(i + 1) % ring.length]; s += p[0] * q[1] - q[0] * p[1]; });
  return s;
}

export function polygonFromPoints(points: Pt[]): AreaGeometry | null {
  const pts = points.filter((p, i) => i === 0 || !same(p, points[i - 1]));
  if (pts.length < 3) return null;
  const ring = winding(pts) < 0 ? [...pts].reverse() : pts;
  return { type: "Polygon", coordinates: [close(ring)] };
}

export function rectangle(a: Pt, b: Pt): AreaGeometry | null {
  if (a[0] === b[0] || a[1] === b[1]) return null;
  return polygonFromPoints([[a[0], a[1]], [b[0], a[1]], [b[0], b[1]], [a[0], b[1]]]);
}

const asFeature = (g: AreaGeometry): Feature<Polygon | MultiPolygon> => ({ type: "Feature", properties: {}, geometry: g });

export const areaSqM = (g: AreaGeometry): number => area(asFeature(g));
export const containsPoint = (g: AreaGeometry, p: Pt): boolean => booleanPointInPolygon(p, asFeature(g));

/** Plain-words problem with a shape, or ``null`` when it can be saved. */
export function problemWith(g: AreaGeometry): string | null {
  for (const rings of polygonsOf(g)) for (const ring of rings) if (open(ring).length < 3) return "A shape needs at least three corners.";
  if (kinks(asFeature(g)).features.length > 0) return "The outline crosses itself. Move a corner so the edges do not cross.";
  if (areaSqM(g) < 1) return "That shape is too small to keep.";
  return null;
}

/** One shape from two or more that touch or overlap. */
export function merge(geoms: AreaGeometry[]): AreaGeometry | null {
  if (geoms.length < 2) return geoms[0] ?? null;
  const fc: FeatureCollection<Polygon | MultiPolygon> = { type: "FeatureCollection", features: geoms.map(asFeature) };
  const u = union(fc);
  return u ? (u.geometry as AreaGeometry) : null;
}

export const sameShape = (a: AreaGeometry | null, b: AreaGeometry | null): boolean => !!a && !!b && JSON.stringify(a.coordinates) === JSON.stringify(b.coordinates);

export function bounds(g: AreaGeometry): [number, number, number, number] {
  const b: [number, number, number, number] = [Infinity, Infinity, -Infinity, -Infinity];
  for (const rings of polygonsOf(g)) for (const p of rings[0]) { b[0] = Math.min(b[0], p[0]); b[1] = Math.min(b[1], p[1]); b[2] = Math.max(b[2], p[0]); b[3] = Math.max(b[3], p[1]); }
  return b;
}
