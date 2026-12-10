/**
 * Pure formatting and GeoJSON helpers for the integrated `osm_liveserver_nas` basemap
 * replication & continental diff views (unit-tested in `osm.test.ts`).
 */
import type { TileSyncFeature, TileSyncRegion } from "./tilesyncApi";

export const CONTINENT_REGIONS = [
  { id: "asia", label: "Asia" },
  { id: "central-america", label: "Central America" },
  { id: "antarctica", label: "Antarctica" },
  { id: "australia-oceania", label: "Australia & Oceania" },
  { id: "south-america", label: "South America" },
  { id: "africa", label: "Africa" },
  { id: "north-america", label: "North America" },
  { id: "europe", label: "Europe" },
] as const;

export function regionBadge(r: Pick<TileSyncRegion, "status" | "gap_days">): { tone: "ok" | "warn" | "info" | "neutral"; text: string } {
  if (r.status === "UP_TO_DATE") return { tone: "ok", text: "Up to date" };
  if (r.status === "BEHIND") return { tone: "warn", text: `${r.gap_days} diff${r.gap_days === 1 ? "" : "s"} behind` };
  if (r.status === "SNAPSHOT") return { tone: "info", text: "Snapshot" };
  return { tone: "neutral", text: "Offline" };
}

export function actionTone(action: TileSyncFeature["action"]): "ok" | "warn" | "bad" {
  if (action === "created") return "ok";
  if (action === "deleted") return "bad";
  return "warn";
}

export function featureCollectionForTileDiff(feature: TileSyncFeature | null): GeoJSON.FeatureCollection {
  if (!feature) return { type: "FeatureCollection", features: [] };
  const features: GeoJSON.Feature[] = [];
  if (Array.isArray(feature.geometry_coords) && feature.geometry_coords.length >= 2) {
    features.push({
      type: "Feature",
      geometry: { type: "LineString", coordinates: feature.geometry_coords },
      properties: { name: feature.name, action: feature.action, category: feature.category },
    });
  }
  if (feature.lat !== null && feature.lon !== null && Number.isFinite(feature.lat) && Number.isFinite(feature.lon)) {
    features.push({
      type: "Feature",
      geometry: { type: "Point", coordinates: [feature.lon, feature.lat] },
      properties: { name: feature.name, action: feature.action, category: feature.category },
    });
  }
  return { type: "FeatureCollection", features };
}

export function boundsForTileFeature(feature: TileSyncFeature): [[number, number], [number, number]] | null {
  const pts: [number, number][] = [];
  if (Array.isArray(feature.geometry_coords)) {
    for (const c of feature.geometry_coords) {
      if (Array.isArray(c) && c.length >= 2 && Number.isFinite(c[0]) && Number.isFinite(c[1])) {
        pts.push([c[0], c[1]]);
      }
    }
  }
  if (feature.lat !== null && feature.lon !== null && Number.isFinite(feature.lat) && Number.isFinite(feature.lon)) {
    pts.push([feature.lon, feature.lat]);
  }
  if (!pts.length) return null;
  let minLon = Infinity, minLat = Infinity, maxLon = -Infinity, maxLat = -Infinity;
  for (const [lo, la] of pts) {
    if (lo < minLon) minLon = lo;
    if (la < minLat) minLat = la;
    if (lo > maxLon) maxLon = lo;
    if (la > maxLat) maxLat = la;
  }
  const pad = pts.length === 1 ? 0.008 : 0.002;
  return [[minLon - pad, minLat - pad], [maxLon + pad, maxLat + pad]];
}

export const CRON_PRESETS: ReadonlyArray<{ label: string; time_ist: string }> = [
  { label: "22:00 IST", time_ist: "22:00" },
  { label: "23:00 IST", time_ist: "23:00" },
  { label: "00:00 IST", time_ist: "00:00" },
  { label: "01:00 IST", time_ist: "01:00" },
  { label: "02:00 IST", time_ist: "02:00" },
  { label: "03:00 IST", time_ist: "03:00" },
];

export const DAYS_OF_WEEK: ReadonlyArray<{ value: number; label: string }> = [
  { value: 0, label: "Sunday" },
  { value: 1, label: "Monday" },
  { value: 2, label: "Tuesday" },
  { value: 3, label: "Wednesday" },
  { value: 4, label: "Thursday" },
  { value: 5, label: "Friday" },
  { value: 6, label: "Saturday" },
];

export function autosyncCronExpr(cadence: "daily" | "weekly", timeIst: string, dayOfWeek = 0): string {
  const m = /^([01]\d|2[0-3]):([0-5]\d)$/.exec(timeIst.trim());
  const hour = m ? Number(m[1]) : 22;
  const minute = m ? Number(m[2]) : 0;
  return cadence === "weekly" ? `${minute} ${hour} * * ${dayOfWeek}` : `${minute} ${hour} * * *`;
}

export function autosyncHumanSummary(cadence: "daily" | "weekly", timeIst: string, dayOfWeek = 0): string {
  const day = DAYS_OF_WEEK.find((d) => d.value === dayOfWeek)?.label ?? "Sunday";
  return cadence === "weekly" ? `Every ${day} at ${timeIst} IST` : `Every day at ${timeIst} IST`;
}
