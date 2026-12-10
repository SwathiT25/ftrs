/** Pure helpers of the Data hub (the NASA download form): date presets, the area, and the options the collector's download takes. */

export const INDIA_AOI = [67.5, 5.5, 98.5, 38.0] as const;                 // west, south, east, north: the JPSS default domain
export const SATELLITES = [{ id: "NOAA20", label: "NOAA-20 (JPSS-1)" }, { id: "NOAA21", label: "NOAA-21 (JPSS-2)" }, { id: "SNPP", label: "Suomi-NPP (SNPP)" }] as const;
export const PRODUCTS = [
  { id: "dnb", label: "DNB radiance and geolocation", note: "VJ102DNB/VJ103DNB (NOAA-20), VJ2xx (NOAA-21), VNP02DNB/VNP03DNB (Suomi-NPP)" },
  { id: "cld", label: "Cloud mask (CLDMSK)", note: "CLDMSK_L2_VIIRS_NOAA20 / _NOAA21 / _SNPP: which pixels are clear" },
  { id: "img", label: "I-band 375 m and active fire", note: "VJ102IMG/103IMG/114IMG (NOAA-20), VJ2xx (NOAA-21), VNP02IMG/03IMG/14IMG (Suomi-NPP)" },
  { id: "mod", label: "M-band 750 m", note: "VJ102MOD/103MOD, VJ202MOD/203MOD, VNP02MOD/03MOD (M15 brightness temperature)" },
  { id: "bm_monthly", label: "Black Marble monthly", note: "VJ146A3, NOAA-20, searched by calendar range" },
  { id: "bm_yearly", label: "Black Marble yearly", note: "VJ146A4, NOAA-20, searched by calendar range" },
] as const;
export type PresetId = "pilot" | "latest" | "yesterday" | "p3" | "p7" | "custom";
export const PRESETS: { id: PresetId; label: string }[] = [{ id: "pilot", label: "Pilot (12 nights)" }, { id: "latest", label: "Latest night" }, { id: "yesterday", label: "Yesterday" }, { id: "p3", label: "Past 3 nights" }, { id: "p7", label: "Past 7 nights" }];

const iso = (d: Date): string => d.toISOString().slice(0, 10);
const addDays = (d: Date, n: number): Date => new Date(d.getTime() + n * 86_400_000);

/** The IST date and clock of an instant (IST = UTC + 5:30, no daylight saving). */
function ist(now: Date): { date: Date; minutes: number } {
  const t = new Date(now.getTime() + 330 * 60_000);
  return { date: new Date(Date.UTC(t.getUTCFullYear(), t.getUTCMonth(), t.getUTCDate())), minutes: t.getUTCHours() * 60 + t.getUTCMinutes() };
}

/** The newest night that has finished: a night runs 19:00 -> 05:30 IST and is named for the evening it starts. */
export function latestFinishedNight(now: Date): string {
  const { date, minutes } = ist(now);
  return iso(addDays(date, minutes >= 5 * 60 + 30 ? -1 : -2));
}

/** start / end of a preset (the nights, inclusive). */
export function presetRange(id: Exclude<PresetId, "custom">, now: Date): { start: string; end: string } {
  const last = latestFinishedNight(now);
  const end = id === "yesterday" ? iso(addDays(ist(now).date, -1)) : last;
  const span = { pilot: 12, latest: 1, yesterday: 1, p3: 3, p7: 7 }[id];
  return { start: iso(addDays(new Date(`${end}T00:00:00Z`), -(span - 1))), end };
}

/** A box around a point: [west, south, east, north] for a radius in km (longitude widens with latitude). */
export function boxAround(lat: number, lon: number, radiusKm: number): number[] {
  const dLat = radiusKm / 110.574, dLon = radiusKm / (111.32 * Math.max(0.05, Math.cos((lat * Math.PI) / 180)));
  return [lon - dLon, lat - dLat, lon + dLon, lat + dLat].map((v) => Math.round(v * 1e4) / 1e4);
}

/** Why an area cannot be searched ("" when it can). */
export function aoiProblem(a: number[]): string {
  if (a.length !== 4 || a.some((v) => !Number.isFinite(v))) return "Enter all four numbers: west, south, east, north.";
  const [w, s, e, n] = a;
  if (s >= n) return "South must be below north.";
  if (s < -90 || n > 90) return "Latitude must be between -90 and 90.";
  if (w < -180 || w > 180 || e < -180 || e > 360) return "Longitude must be between -180 and 180 (east may go to 360 across the date line).";
  return "";
}

/** Rough size of the area in km² (spherical band): shown beside the box so a request that is too big is obvious. */
export function areaKm2(a: number[]): number {
  const [w, s, e, n] = a;
  const dLon = ((e - w + 360) % 360 || (e === w ? 0 : 360)) * (Math.PI / 180);
  const R = 6371.0088;
  return Math.abs(R * R * dLon * (Math.sin((n * Math.PI) / 180) - Math.sin((s * Math.PI) / 180)));
}

export type PipelineMode = "primary" | "secondary";
export interface HubForm { pipeline?: PipelineMode; mode: "all_data" | "download"; preset: PresetId; start: string; end: string; aoi: number[]; polygon: string; satellites: string[]; products: string[]; noFire: boolean }

/** The options the collector's night-light feed takes for a download (the same names as its option list). */
export function buildOptions(f: HubForm, dry: boolean, now: Date, what: "download" | "process" = "download", alsoProcess = false): Record<string, unknown> {
  if (what === "process") {                                      // only turn the granules already on disk into nights (no NASA): the nights of the preset, or every night on disk
    const p: Record<string, unknown> = { process: true };
    if (f.preset === "latest") p.latest = true;
    else if (f.preset === "custom") { if (f.start) { p.start = f.start; p.end = f.end || f.start; } }
    else { const r = presetRange(f.preset, now); p.start = r.start; p.end = r.end; }
    if (dry) p.dry_run = true;
    return p;
  }
  const o: Record<string, unknown> = { acquire: true, mode: f.mode, satellites: f.satellites, aoi: f.aoi.join(",") };
  if (f.pipeline) o.pipeline = f.pipeline;
  if (alsoProcess) o.process = true;
  if (f.mode === "all_data") o.products = f.products;
  if (f.mode === "download" && f.noFire) o.no_fire = true;
  if (f.polygon.trim()) o.polygon = f.polygon.trim();
  if (f.preset === "latest") o.latest = true;
  else if (f.preset === "custom") { o.start = f.start; o.end = f.end || f.start; }
  else { const r = presetRange(f.preset, now); o.start = r.start; o.end = r.end; }
  if (dry) o.dry_run = true;
  return o;
}

/** Why the form cannot be sent ("" when it can). */
export function formProblem(f: HubForm): string {
  if (!f.satellites.length) return "Choose at least one satellite.";
  if (f.mode === "all_data" && !f.products.length) return "Choose at least one product.";
  if (f.preset === "custom") {
    if (!f.start) return "Choose the first night.";
    if (f.end && f.end < f.start) return "The last night is before the first.";
    if (f.end && (Date.parse(f.end) - Date.parse(f.start)) / 86_400_000 > 60) return "At most 61 nights in one request.";
  }
  if (f.polygon.trim()) { try { JSON.parse(f.polygon); } catch { return "The area outline is not valid JSON (GeoJSON or [[lat, lon], ...])."; } return ""; }
  return aoiProblem(f.aoi);
}

export const sizeText = (b: number): string => (b >= 1e9 ? `${(b / 1e9).toFixed(1)} GB` : b >= 1e6 ? `${(b / 1e6).toFixed(0)} MB` : b > 0 ? `${Math.round(b / 1e3)} kB` : "0");

export type RetentionStatus = "pending" | "kept" | "active" | "processed_only";
export function retentionStatusMeta(status: RetentionStatus): { label: string; tone: "warn" | "ok" | "neutral" | "info" } {
  if (status === "pending") return { label: "Review (>90d)", tone: "warn" };
  if (status === "kept") return { label: "Kept", tone: "ok" };
  if (status === "active") return { label: "Within 90d", tone: "info" };
  return { label: "Processed only", tone: "neutral" };
}
export function filterRetentionDates<T extends { status: RetentionStatus; raw_files: number }>(rows: T[], filter: "pending" | "all"): T[] {
  if (filter === "pending") return rows.filter((r) => r.status === "pending");
  return rows;
}
