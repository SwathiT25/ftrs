import { call } from "./api";
import type { RegionShape } from "./borders";
import type { Marker } from "@app/features/monitoring/marker";

export interface DataPlace { marker?: Marker | null; location_id: number; location_name: string; center_lat: number | null; center_lon: number | null; pictures: number; last_picture: string | null; days_old: number | null }
export interface PlaceCounts { total: number; up_to_date: number; this_week: number; older: number; never: number }
export interface DataHealthItem { name: string; ok: boolean; detail: string }
export interface DataSummary {
  places: PlaceCounts; pictures: { stored: number; newest: string | null }; health: DataHealthItem[]; stale: DataPlace[]; storage_writable: boolean; today: string;
  ingest: { enabled: boolean; local_time: string; last: { checked_date: string; status: string; message: string | null; missing_places: number; ingested_places: number; unavailable_places: number; failed_places: number; finished_at_utc: string | null; scope: string | null } | null };
}
export interface BorderCoverageRow { code: string; country: string; border_tiles: number; planned_targets: number; scanned_targets: number; with_pictures: number; fresh_7d: number; newest_picture: string | null }
export interface OperationCoverageRow { operation_id: string; name: string; kind: string; targets: number; scanned: number; with_pictures: number; newest_picture: string | null }
export interface RegionAnalysis { places: DataPlace[]; counts: PlaceCounts }

export const getDataSummary = () => call<DataSummary>("/fortress/data/summary");
export const getDataPlaces = () => call<{ items: DataPlace[] }>("/fortress/data/places").then((r) => r.items);
export const getDataBorders = () => call<{ borders: BorderCoverageRow[]; operations: OperationCoverageRow[] }>("/fortress/data/borders");
export const analyseRegion = (region: RegionShape) => call<RegionAnalysis>("/fortress/regions/analyse", { method: "POST", body: JSON.stringify({ region }) });
export const ingestRegion = (region: RegionShape, date?: string) => call<{ check_id: string }>("/fortress/regions/ingest", { method: "POST", body: JSON.stringify({ region, date }) });
export const ingestOperation = (id: string, max_targets: number, date?: string) => call<{ check_id: string; targets: number }>(`/fortress/operations/${encodeURIComponent(id)}/ingest`, { method: "POST", body: JSON.stringify({ max_targets, date }) });

export const ageText = (days: number | null) => (days === null ? "no picture yet" : days === 0 ? "today" : days === 1 ? "yesterday" : `${days} days ago`);
export const yesterday = () => { const d = new Date(Date.now() - 86_400_000); return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`; };

export interface PlaceRef { location_id: number; location_name: string; center_lat: number | null; center_lon: number | null; days_old: number | null }
export interface BorderAreaQuery { codes: string[] | null; states?: string[]; india_n: number; foreign_n: number; block_tiles: number; operation_id?: string | null }
/** Monitored places inside the border area of tiles that gets scanned (a corridor, or the targets of one operation). */
export const placesAlongBorders = (q: BorderAreaQuery) =>
  call<{ places: PlaceRef[]; borders: string[]; label: string; targets: number }>("/fortress/borders/places", { method: "POST", body: JSON.stringify(q) });
/** Add a new monitored place (it joins the list of monitored locations straight away). */
export const createPlace = (name: string, lat: number, lon: number, radius_m: number, confirmOverlap = false) =>
  call<{ location_id: number; location_name: string }>("/fortress/locations", { method: "POST", body: JSON.stringify({ location_name: name, center_lat: lat, center_lon: lon, radius_m, confirm_overlap: confirmOverlap }) });
