/** Small helpers of the night-light Regions page (pure, tested). */
import type { RegionRow } from "./api";

export type RegionShape = "box" | "circle" | "point" | "drawn";

/** True when geometry is an axis-aligned 5-point square from `box_geojson`. */
export function isBox(g: GeoJSON.Polygon): boolean {
  const ring = g.coordinates[0] ?? [];
  if (ring.length !== 5) return false;
  const xs = new Set(ring.map((p) => p[0].toFixed(6))), ys = new Set(ring.map((p) => p[1].toFixed(6)));
  return xs.size === 2 && ys.size === 2;
}

/** True when geometry is a circular polygon created by `circle_geojson` (37-vertex ring). */
export function isCircle(g: GeoJSON.Polygon): boolean {
  const ring = g.coordinates[0] ?? [];
  return ring.length === 37 && !isBox(g);
}

/** Infer the shape kind of a stored region from its polygon ring. */
export function regionShape(r: RegionRow): RegionShape {
  if (isBox(r.geometry)) return "box";
  if (isCircle(r.geometry)) return halfWidthKm(r) < 0.8 ? "point" : "circle";
  return "drawn";
}

/** How far a square or circle reaches east-west from its centre, in km. */
export function halfWidthKm(r: RegionRow): number {
  const xs = (r.geometry.coordinates[0] ?? []).map((p) => p[0]);
  if (!xs.length) return 0;
  const span = (Math.max(...xs) - Math.min(...xs)) / 2;
  return span * 111.32 * Math.max(0.05, Math.cos((r.lat * Math.PI) / 180));
}

/** Formatted coordinates + shape label for a monitored region. */
export function whereText(r: RegionRow): string {
  const ns = r.lat >= 0 ? "N" : "S", ew = r.lon >= 0 ? "E" : "W";
  const head = `${Math.abs(r.lat).toFixed(4)}°${ns}, ${Math.abs(r.lon).toFixed(4)}°${ew}`;
  const shape = regionShape(r);
  const km = Math.round(halfWidthKm(r) * 10) / 10;
  if (shape === "box") return `${head} · ±${km} km`;
  if (shape === "point") return `${head} · point (~0.5 km)`;
  if (shape === "circle") return `${head} · ${km} km circle`;
  return `${head} · drawn outline`;
}

/** Search by name or by number (#id), like the places page. */
export function matchRegion(r: RegionRow, q: string): boolean {
  const n = q.trim().toLowerCase();
  return !n || r.name.toLowerCase().includes(n) || String(r.region_id) === n.replace(/^#/, "");
}

export const addedBy = (r: RegionRow): string => (r.created_by ? r.created_by.replace(/^(user|service):/, "") : r.kind === "preset" ? "JPSS preset" : "-");
