/** Drawing and uploading areas (polygons) to monitor: the client for the locations/polygon and locations/areas routes of the customer's API, and the plain logic around them
 *  (closing a drawn ring, texts for the facts and limits, the checklist of uploaded shapes, the polygon or circle a place is drawn as). No React in here. */
import { call } from "./api";

export type Pt = [number, number];                                  // [longitude, latitude]
export interface PolygonGeometry { type: "Polygon"; coordinates: number[][][] }
export interface AreaFacts {
  center_lat: number; center_lon: number; bounds: [number, number, number, number]; area_m2: number; area_km2: number; radius_m: number; vertices: number; tile_count: number; zoom: number;
}
export interface AreaLimits {
  max_area_km2: number; min_area_m2: number; max_tiles: number; max_vertices: number; max_places_per_person: number; max_shapes_per_upload: number; max_shapes_per_commit: number;
}
export interface PolygonCheck { ok: boolean; facts: AreaFacts; geometry: PolygonGeometry; limits: AreaLimits }
export interface AreaShape {
  index: number; name: string; source: string; geometry: PolygonGeometry | null; facts: AreaFacts | null; error: { code: string; message: string } | null;
}
export interface AreaPreview { shapes: AreaShape[]; usable: number; limits: AreaLimits }
export interface AreaCommitResult {
  created: { location_id: number; location_name: string; facts?: AreaFacts }[];
  failed: { name: string; code: string; message: string }[];
}
export interface AreaPlace { geometry_type?: string | null; aoi_geojson?: unknown; center_lat?: number | null; center_lon?: number | null; radius_m?: number | null }

export const AREA_ACCEPT = ".geojson,.json,.kml,.zip,.shp,.shx,.dbf,.prj,.cpg";
export const MIN_NAME = 2;

// ------------------------------------------------------------------------------------------------------------ drawing
/** The polygon a drawn list of corners makes (the ring closed), or null while there are fewer than three different corners. */
export function drawnPolygon(points: Pt[]): PolygonGeometry | null {
  const unique: Pt[] = [];
  for (const p of points) if (!unique.some((q) => q[0] === p[0] && q[1] === p[1])) unique.push(p);
  if (unique.length < 3) return null;
  const ring = [...points, points[0]];
  return { type: "Polygon", coordinates: [ring.map(([x, y]) => [x, y])] };
}
export const canFinish = (points: Pt[]): boolean => drawnPolygon(points) !== null;

type Feature = GeoJSON.Feature<GeoJSON.Geometry, { tone?: string; label?: string; kind?: string }>;
export interface DrawnShape { id: string; geometry: PolygonGeometry | null; tone: "good" | "bad" | "chosen" | "other"; label?: string }
/** Everything the map draws for a list of shapes (uploaded areas, existing places): one feature each, with its tone, skipping a shape without geometry. */
export function shapesCollection(shapes: DrawnShape[]): GeoJSON.FeatureCollection<GeoJSON.Geometry, { tone?: string; label?: string; kind?: string }> {
  return { type: "FeatureCollection", features: shapes.filter((s) => s.geometry).map((s): Feature => ({ type: "Feature", properties: { tone: s.tone, label: s.label, kind: "shape" }, geometry: s.geometry as GeoJSON.Polygon })) };
}
/** The drawing in progress: the filled polygon once there are three corners, the outline, and a dot on every corner. */
export function draftCollection(points: Pt[], finished: boolean): GeoJSON.FeatureCollection<GeoJSON.Geometry, { tone?: string; label?: string; kind?: string }> {
  const features: Feature[] = [];
  const polygon = drawnPolygon(points);
  if (polygon && (finished || points.length >= 3)) features.push({ type: "Feature", properties: { kind: "fill" }, geometry: polygon });
  if (points.length >= 2) features.push({ type: "Feature", properties: { kind: "line" }, geometry: { type: "LineString", coordinates: finished && polygon ? polygon.coordinates[0] : points } });
  points.forEach((p, i) => features.push({ type: "Feature", properties: { kind: "corner", label: String(i + 1) }, geometry: { type: "Point", coordinates: p } }));
  return { type: "FeatureCollection", features };
}
export function bboxOf(geometry: PolygonGeometry | null | undefined): [number, number, number, number] | null {
  const ring = geometry?.coordinates?.[0];
  if (!ring?.length) return null;
  let w = 180, s = 90, e = -180, n = -90;
  for (const [x, y] of ring) { w = Math.min(w, x); e = Math.max(e, x); s = Math.min(s, y); n = Math.max(n, y); }
  return w > e ? null : [w, s, e, n];
}
export function bboxOfMany(boxes: ([number, number, number, number] | null)[]): [number, number, number, number] | null {
  const real = boxes.filter((b): b is [number, number, number, number] => b !== null);
  if (!real.length) return null;
  return [Math.min(...real.map((b) => b[0])), Math.min(...real.map((b) => b[1])), Math.max(...real.map((b) => b[2])), Math.max(...real.map((b) => b[3]))];
}

/** A function that runs `fn` once, `ms` after the last call (the check while drawing). */
export function debouncer<A extends unknown[]>(fn: (...args: A) => void, ms: number): { call: (...args: A) => void; cancel: () => void } {
  let timer: ReturnType<typeof setTimeout> | null = null;
  return {
    call: (...args: A) => { if (timer) clearTimeout(timer); timer = setTimeout(() => { timer = null; fn(...args); }, ms); },
    cancel: () => { if (timer) clearTimeout(timer); timer = null; },
  };
}

// ----------------------------------------------------------------------------------------------------------------- texts
export function areaText(km2: number | null | undefined): string {
  if (km2 == null || !Number.isFinite(km2)) return "-";
  if (km2 < 0.01) return `${Math.round(km2 * 1e6).toLocaleString("en-US")} m²`;
  return `${km2 < 10 ? km2.toFixed(2) : km2 < 100 ? km2.toFixed(1) : Math.round(km2).toLocaleString("en-US")} km²`;
}
/** "12.50 km², about 56 picture tiles, 6 corners". */
export function factsText(f: Pick<AreaFacts, "area_km2" | "tile_count" | "vertices">, corners?: number): string {
  const n = corners ?? Math.max(0, f.vertices - 1);
  return `${areaText(f.area_km2)}, about ${f.tile_count} picture tile${f.tile_count === 1 ? "" : "s"} to download, ${n} corner${n === 1 ? "" : "s"}`;
}
export function limitsText(l: AreaLimits | null | undefined): string {
  if (!l) return "";
  return `Allowed: ${areaText(l.min_area_m2 / 1e6)} to ${areaText(l.max_area_km2)}, at most ${l.max_tiles} picture tiles and ${l.max_vertices} corners. `
    + `You can have up to ${l.max_places_per_person} places of your own.`;
}
/** The first problem of a whole-request error from the server, as one sentence ("" when there is none). */
export function shapeProblem(error: unknown): string {
  return error instanceof Error ? error.message : typeof error === "string" ? error : "";
}
export const nameProblem = (name: string): string => (name.trim().length < MIN_NAME ? `Give the area a name (at least ${MIN_NAME} letters).` : "");

// ---------------------------------------------------------------------------------------------------- upload checklist
export const usableIndexes = (shapes: AreaShape[]): number[] => shapes.filter((s) => !s.error && s.geometry).map((s) => s.index);
export const initialSelection = (shapes: AreaShape[]): Set<number> => new Set(usableIndexes(shapes));
export function toggleSelection(selected: Set<number>, index: number, shapes: AreaShape[]): Set<number> {
  const next = new Set(selected);
  if (!usableIndexes(shapes).includes(index)) return next;       // a shape with an error can never be chosen
  if (next.has(index)) next.delete(index); else next.add(index);
  return next;
}
export const allSelected = (selected: Set<number>, shapes: AreaShape[]): boolean => { const u = usableIndexes(shapes); return u.length > 0 && u.every((i) => selected.has(i)); };
export function defaultNames(shapes: AreaShape[]): Record<number, string> {
  const out: Record<number, string> = {};
  shapes.forEach((s, i) => { out[s.index] = s.name?.trim() || `Area ${i + 1}`; });
  return out;
}
export const needsCrs = (shapes: AreaShape[]): boolean => shapes.some((s) => s.error?.code === "needs_crs");
/** Why the chosen shapes cannot be saved yet ("" when they can): none chosen, a short name, or the same name twice. */
export function selectionProblem(shapes: AreaShape[], selected: Set<number>, names: Record<number, string>): string {
  const chosen = shapes.filter((s) => selected.has(s.index) && !s.error);
  if (!chosen.length) return "Choose at least one area.";
  const seen = new Set<string>();
  for (const s of chosen) {
    const name = (names[s.index] ?? "").trim();
    if (name.length < MIN_NAME) return `Give every chosen area a name (at least ${MIN_NAME} letters).`;
    const key = name.toLowerCase();
    if (seen.has(key)) return `Two chosen areas are called "${name}". Give each its own name.`;
    seen.add(key);
  }
  return "";
}
/** The body of a commit. With ``onlyNames`` only those areas are sent, and they are sent as confirmed overlaps (the second round, after the person saw the question). */
export function commitBody(shapes: AreaShape[], selected: Set<number>, names: Record<number, string>, password: string, onlyNames?: Set<string>) {
  return {
    areas: shapes.filter((s) => selected.has(s.index) && !s.error && s.geometry)
      .map((s) => ({ location_name: (names[s.index] ?? s.name).trim(), geometry: s.geometry as PolygonGeometry }))
      .filter((a) => !onlyNames || onlyNames.has(a.location_name))
      .map((a) => ({ ...a, confirm_overlap: Boolean(onlyNames) })),
    password,
  };
}
/** The areas a commit left out only because they overlap places that are already monitored. */
export const overlapped = (r: AreaCommitResult): AreaCommitResult["failed"] => r.failed.filter((f) => f.code === "overlap");
export function commitSummary(r: AreaCommitResult): string {
  const parts: string[] = [];
  if (r.created.length) parts.push(`${r.created.length} area${r.created.length === 1 ? "" : "s"} saved`);
  if (r.failed.length) parts.push(`${r.failed.length} not saved`);
  const stopped = r.failed.some((f) => f.code === "place_limit");
  const first = r.failed[0];
  return `${parts.join(", ") || "Nothing was saved"}.${first ? ` ${first.name}: ${first.message}` : ""}${stopped ? " The rest were not tried, because you are at your limit." : ""}`;
}

// ------------------------------------------------------------------------------------------------ how a place is drawn
function parseJson(value: unknown): unknown {
  if (typeof value !== "string") return value;
  try { return JSON.parse(value); } catch { return null; }
}
/** The outline of a polygon place (its aoi_geojson is a Feature, or a bare geometry); null for a circle place or anything that is not a polygon. */
export function polygonOfPlace(place: AreaPlace): PolygonGeometry | null {
  if (place.geometry_type !== "polygon") return null;
  const data = parseJson(place.aoi_geojson) as { type?: string; geometry?: unknown; coordinates?: unknown } | null;
  const geometry = (data && data.type === "Feature" ? data.geometry : data) as { type?: string; coordinates?: unknown } | null;
  if (!geometry) return null;
  if (geometry.type === "Polygon" && Array.isArray(geometry.coordinates)) return geometry as PolygonGeometry;
  if (geometry.type === "MultiPolygon" && Array.isArray(geometry.coordinates) && (geometry.coordinates as unknown[]).length === 1) return { type: "Polygon", coordinates: (geometry.coordinates as number[][][][])[0] };
  return null;
}
/** A circle as a polygon (good enough for drawing, not for measuring). */
export function circleGeometry(lat: number, lon: number, radiusM: number, steps = 64): PolygonGeometry {
  const dLat = radiusM / 111_320;
  const dLon = radiusM / (111_320 * Math.max(0.05, Math.cos((lat * Math.PI) / 180)));
  const ring: number[][] = [];
  for (let i = 0; i < steps; i += 1) { const a = (2 * Math.PI * i) / steps; ring.push([lon + dLon * Math.cos(a), lat + dLat * Math.sin(a)]); }
  ring.push(ring[0]);
  return { type: "Polygon", coordinates: [ring] };
}
/** What to draw for a place: its real outline when it is a drawn area, else its circle, else nothing. */
export function outlineOfPlace(place: AreaPlace): PolygonGeometry | null {
  const poly = polygonOfPlace(place);
  if (poly) return poly;
  if (place.geometry_type === "polygon") return null;
  return place.center_lat != null && place.center_lon != null && place.radius_m ? circleGeometry(place.center_lat, place.center_lon, place.radius_m) : null;
}
/** For a polygon place the stored radius is the radius of the circle with the same area, so the area is pi * r^2. */
export function placeAreaKm2(place: AreaPlace): number | null {
  return place.radius_m ? (Math.PI * place.radius_m * place.radius_m) / 1e6 : null;
}
export const isDrawnArea = (place: Pick<AreaPlace, "geometry_type">): boolean => place.geometry_type === "polygon";
/** "Drawn area, about 12.5 km²" or "radius 3.0 km" (blank when unknown). */
export function placeSizeText(place: AreaPlace): string {
  if (isDrawnArea(place)) { const km2 = placeAreaKm2(place); return km2 == null ? "Drawn area" : `Drawn area, about ${areaText(km2)}`; }
  return place.radius_m != null ? `radius ${(place.radius_m / 1000).toFixed(1)} km` : "";
}
/** "34.0000, 78.0000 · radius 3.0 km" / "34.0000, 78.0000 · Drawn area, about 12.5 km²". */
export function placeWhereText(place: AreaPlace): string {
  if (place.center_lat == null || place.center_lon == null) return "-";
  const size = placeSizeText(place);
  return `${place.center_lat.toFixed(4)}, ${place.center_lon.toFixed(4)}${size ? ` · ${size}` : ""}`;
}

// ------------------------------------------------------------------------------------------------------------- client
export const checkPolygon = (geometry: PolygonGeometry) =>
  call<PolygonCheck>("/locations/polygon/check", { method: "POST", body: JSON.stringify({ geometry }) });
export function previewAreas(files: File[], crs?: string) {
  const f = new FormData();
  for (const file of files) f.append("files", file, file.name);
  if (crs?.trim()) f.append("crs", crs.trim());
  return call<AreaPreview>("/locations/areas/preview", { method: "POST", body: f });
}
export const createPolygonPlace = (name: string, geometry: PolygonGeometry, password: string, confirmOverlap = false) =>
  call<{ location_id: number; location_name: string; facts: AreaFacts }>("/locations/polygon", { method: "POST", body: JSON.stringify({ location_name: name.trim(), geometry, password, confirm_overlap: confirmOverlap }) });

/** How much of a shape is already monitored (the server never refuses an overlap: the person confirms it). */
export interface OverlapReport {
  overlaps: boolean; fully_covered: boolean; new_area_km2: number; already_monitored_km2: number; already_monitored_pct: number; uncovered_km2: number; message: string;
  places: { name: string | null; visible: boolean; pct_of_new: number; pct_of_existing: number; overlap_km2: number }[];
}
export const checkOverlap = (geometry: PolygonGeometry) =>
  call<OverlapReport>("/locations/overlap/check", { method: "POST", body: JSON.stringify({ geometry }) });
export const commitAreas = (body: ReturnType<typeof commitBody>) =>
  call<AreaCommitResult>("/locations/areas/commit", { method: "POST", body: JSON.stringify(body) });
