/** Watched areas (the OSM Border Monitoring page's Watched areas tab and the Add area dialog): their shapes and API calls, and small plain helpers. */
import { call } from "../lib/api";

export interface OsmBorder { code: string; country: string }
export interface OsmArea {
  history_loading?: boolean;           // set on the answer to "add area": its last 30 days are loading in the background
  area_id: string; name: string; kind: "polygon" | "relation"; geometry: GeoJSON.Polygon | GeoJSON.MultiPolygon | GeoJSON.MultiLineString | null; relation_id: number | null; bbox: [number, number, number, number] | null;
  active: boolean; created_by: string | null; created_at: string | null; changes: number; sensitive: number; latest_change: string | null;
  /** who put it on the list: a person, a monitored place (kept in step with the places), or a configured region */
  origin: "user" | "place" | "default";
  /** border codes this area is assigned to (e.g. ["CHN", "BTN", "MMR"]) */
  border_codes?: string[];
  /** when a collector run last read it, how many edited objects that found, and why the last attempt failed (if it did) */
  last_read: string | null; last_found: number | null; last_error: string | null;
}
export interface OsmLimits { max_area_km2: number; max_areas_per_person: number; max_vertices: number; max_shapes_per_upload: number }
export interface ShapeCheck { ok: boolean; geometry: GeoJSON.Polygon; facts: { area_km2: number; vertices: number; bounds: [number, number, number, number] }; limits: OsmLimits }
export interface OsmShape { index: number; name: string; source: string; geometry: GeoJSON.Polygon | null; facts: ShapeCheck["facts"] | null; error: { code: string; message: string } | null }
export interface OsmPreview { shapes: OsmShape[]; usable: number; limits: OsmLimits }

/** The area id in `#/osm?area=<id>&run=<n>` (what an alert or an e-mail links to), or "". */
export function areaFromHash(hash: string): string {
  const q = hash.split("?")[1] ?? "";
  const id = new URLSearchParams(q).get("area") ?? "";
  return /^[a-zA-Z0-9_-]{2,40}$/.test(id) ? id : "";
}

export const isBorderRegion = (value: string): boolean => value.startsWith("border:");
export const borderCodeOf = (value: string): string => (isBorderRegion(value) ? value.slice("border:".length).toUpperCase() : "");

/** All watched areas belonging to the chosen selector ("All", "border:<CODE>", "border:ALL", or an area's name). */
export function areasForSelection(list: OsmArea[], value: string): OsmArea[] {
  if (!value || value === "All") return list;
  if (value === "border:ALL") return list.filter((a) => (a.border_codes?.length ?? 0) > 0);
  if (isBorderRegion(value)) {
    const code = borderCodeOf(value);
    return list.filter((a) => (a.border_codes ?? []).includes(code));
  }
  return list.filter((a) => a.name === value);
}

/** Human-readable label for a region selector ("All", "border:CHN", or an area name). */
export function regionLabel(value: string, borders: OsmBorder[] = []): string {
  if (!value || value === "All") return "All areas";
  if (value === "border:ALL") return "All borders";
  if (isBorderRegion(value)) {
    const code = borderCodeOf(value);
    const match = borders.find((b) => b.code === code);
    return match ? `${match.country} (${match.code})` : `${code} border`;
  }
  return value;
}

export interface BorderSummary { code: string; country: string; areaCount: number; activeCount: number; changes: number; sensitive: number }
/** Roll up watched areas per border in Border Atlas order. */
export function borderSummaries(list: OsmArea[], borders: OsmBorder[]): BorderSummary[] {
  return borders.map((b) => {
    const matched = list.filter((a) => (a.border_codes ?? []).includes(b.code));
    return {
      code: b.code,
      country: b.country,
      areaCount: matched.length,
      activeCount: matched.filter((a) => a.active).length,
      changes: matched.reduce((s, a) => s + a.changes, 0),
      sensitive: matched.reduce((s, a) => s + a.sensitive, 0),
    };
  });
}

/** What to say under an area about its last read, so "0 changes" can never mean "never looked". */
export function readLine(a: Pick<OsmArea, "last_read" | "last_found" | "last_error">, now: number = Date.now()): { tone: "ok" | "warn" | "bad" | "neutral"; text: string } {
  if (a.last_error && !a.last_read) return { tone: "bad", text: `Could not be read: ${a.last_error}` };
  if (!a.last_read) return { tone: "neutral", text: "Not read yet. The next check reads it." };
  const n = a.last_found ?? 0;
  const when = ago(a.last_read, now);
  if (a.last_error) return { tone: "warn", text: `The last attempt failed (${a.last_error}). Last good read ${when}.` };
  return { tone: "ok", text: `Read ${when}: ${n.toLocaleString("en-US")} object${n === 1 ? "" : "s"} edited in the window.` };
}

export const ORIGIN_LABEL: Record<OsmArea["origin"], string> = { user: "Added by a person", place: "Monitored place", default: "Region" };
export const AREA_GROUPS = [["all", "All areas"], ["changes", "With changes"], ["place", "Monitored places"], ["default", "Regions"], ["user", "Added by people"]] as const;
export type AreaGroup = (typeof AREA_GROUPS)[number][0];

/** The areas to list: the chosen group, text search on the name, and the ones with news first (sensitive, then changes, then A-Z). */
export function filterAreas(list: OsmArea[], group: AreaGroup, q: string): OsmArea[] {
  const needle = q.trim().toLowerCase();
  return list
    .filter((a) => (group === "all" ? true : group === "changes" ? a.changes > 0 : (a.origin ?? "user") === group))
    .filter((a) => !needle || a.name.toLowerCase().includes(needle))
    .sort((x, y) => y.sensitive - x.sensitive || y.changes - x.changes || x.name.localeCompare(y.name));
}

/** "100 watched: 98 monitored places, 2 regions, 0 added by people" */
export function areaCounts(list: OsmArea[]): string {
  const n = (o: OsmArea["origin"]) => list.filter((a) => (a.origin ?? "user") === o).length;
  return `${list.length} watched: ${n("place")} monitored place${n("place") === 1 ? "" : "s"}, ${n("default")} region${n("default") === 1 ? "" : "s"}, ${n("user")} added by people`;
}

export const areaTitle = (a: Pick<OsmArea, "name" | "kind" | "relation_id">): string => (a.kind === "relation" ? `${a.name} (OSM relation ${a.relation_id})` : a.name);
export const relationProblem = (text: string): string => (/^\d{1,11}$/.test(text.trim()) && Number(text) > 0 ? "" : "An OSM relation id is a whole number, for example 2027346.");
export const nameProblem = (name: string): string => (name.trim().length < 2 ? "Give the area a name (at least 2 letters)." : "");

/** "5 min ago", "3 h ago", "2 d ago" for a UTC ISO time. */
export function ago(iso: string | null | undefined, now: number = Date.now()): string {
  if (!iso) return "never";
  const s = Math.max(0, Math.round((now - Date.parse(iso)) / 1000));
  if (!Number.isFinite(s)) return "never";
  if (s < 90) return "just now";
  if (s < 5400) return `${Math.round(s / 60)} min ago`;
  if (s < 129600) return `${Math.round(s / 3600)} h ago`;
  return `${Math.round(s / 86400)} d ago`;
}

export const fetchAreas = () => call<{ areas: OsmArea[]; limits: OsmLimits; borders?: OsmBorder[] }>("/fortress/osm/areas");
export const checkShape = (geometry: GeoJSON.Polygon) => call<ShapeCheck>("/fortress/osm/areas/check", { method: "POST", body: JSON.stringify({ geometry }) });
export function previewFiles(files: File[], crs?: string) {
  const f = new FormData();
  for (const file of files) f.append("files", file, file.name);
  if (crs?.trim()) f.append("crs", crs.trim());
  return call<OsmPreview>("/fortress/osm/areas/preview", { method: "POST", body: f });
}
export const addArea = (body: { name: string; geometry?: GeoJSON.Polygon; relation_id?: number; border_codes?: string[]; password: string }) =>
  call<OsmArea>("/fortress/osm/areas", { method: "POST", body: JSON.stringify(body) });
export const patchArea = (id: string, body: { name?: string; active?: boolean; border_codes?: string[] }) => call<OsmArea>(`/fortress/osm/areas/${id}`, { method: "PATCH", body: JSON.stringify(body) });
export const deleteArea = (id: string) => call<{ deleted: boolean }>(`/fortress/osm/areas/${id}`, { method: "DELETE" });
