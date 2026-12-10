/**
 * The night-light workspace's layers, in the shell's own Layers panel (so they have visibility, opacity, order and groups like any layer in QGIS): the night's picture, the brightness
 * classes and the quality masks on request, and the reference layers (boundaries, sea zones, offshore platforms) and the regions. Everything is tagged `metadata.workspace = "nightlight"`
 * so leaving the workspace removes it and nothing else.
 */
import { useAppStore, type GeoIntLayer } from "@geoint/core";
import { useSyncExternalStore } from "react";
import { addRasterToMap } from "@geoint/plugins";
import { createAppAPI } from "@app/hooks/usePlugins";
import type { MapController } from "@geoint/map";
import type { RefObject } from "react";
import { layerStamp } from "./logic";
import { clipUrl, fetchBbox, imageUrl, rasterUrl, referenceUrl, tierUrl, type NightDay, type SeaLight, type SpikeProps } from "./api";
import { getNightState, loadNights, resetNights, setLoadingLayer, subscribeNight } from "./night-state";

export type ImageRole = "display" | "bright" | "low" | "average" | "high" | "cloud" | "quality";
export type ClipRole = "border" | "region-light" | "rgb";
const TAG = "nightlight";
const GROUPS = { night: "Night light", reference: "Reference", spikes: "New and old lights", maritime: "Maritime" } as const;

/** The map's controller, handed over by the map overlay once the map exists: the night picture is a real raster layer, and adding one needs it. */
let controller: RefObject<MapController | null> | null = null;
export function bindMapController(ref: RefObject<MapController | null> | null): void {
  const first = !controller && !!ref;
  controller = ref;
  const day = getNightState().date;
  if (first && started && day) void applyNight(day);                                  // the first night was laid out before the map existed (as a plain picture): lay it out again as a raster
}

/** How the radiance raster starts out: a colour ramp from the lowest to the highest light, log stretch between 1 and 60 nW/cm²/sr: warm amber-orange to bright yellow cores (the JPSS look). The person edits all of it in the layer's Symbology. */
const START_STATE = { visible: true, mode: "single", bands: [1], colormap: "hot", reversed: false, rescale: [[1, 60]], stretch: "log", gamma: 1, nodata: "auto" } as const;
const KEEP = ["mode", "bands", "index", "colormap", "reversed", "rescale", "nodata", "stretch", "gamma"] as const;

const displayOpts = () => {
  const st = getNightState();
  return {
    passFolder: st.passFolder || undefined,
    minRad: st.minRad,
    maxRad: st.maxRad,
    gamma: st.gamma,
    pctStretch: st.pctStretch,
    medianFilter: st.medianFilter,
    minNeighbors: st.minNeighbors,
    cloudMask: st.cloudMask,
    moonFilter: st.moonFilter,
    szaFilter: st.szaFilter,
    vzaFilter: st.vzaFilter,
  };
};

const stateKey = (day: string) => {
  const st = getNightState();
  return `${day}|${st.satellite}|${st.passFolder}|${st.lowMax}|${st.avgMax}|${st.minRad}|${st.maxRad}|${st.gamma}|${st.pctStretch}|${st.medianFilter}|${st.minNeighbors}|${st.cloudMask}|${st.moonFilter}|${st.szaFilter}|${st.vzaFilter}`;
};

type Corners = [[number, number], [number, number], [number, number], [number, number]];
interface Spec { name: string; tag?: string; url: (d: string) => string; available: (d: NightDay) => boolean; opacity: number }
const SPECS: Record<ImageRole, Spec> = {
  display: { name: "Night light (radiance)", url: (d) => imageUrl(d, "display", getNightState().satellite, displayOpts()), available: (d) => d.has_display || Boolean(getNightState().passFolder), opacity: 0.85 },
  bright: { tag: "bright", name: "Bright picture (JPSS look)", url: (d) => imageUrl(d, "display", getNightState().satellite, displayOpts()), available: (d) => d.has_display || Boolean(getNightState().passFolder), opacity: 0.9 },
  low: { tag: "low", name: "Low intensity", url: (d) => tierUrl(d, "low", getNightState().satellite, getNightState().lowMax, getNightState().avgMax, getNightState().medianFilter, getNightState().minNeighbors), available: (d) => d.state === "accepted", opacity: 0.9 },
  average: { tag: "avg", name: "Average intensity", url: (d) => tierUrl(d, "average", getNightState().satellite, getNightState().lowMax, getNightState().avgMax, getNightState().medianFilter, getNightState().minNeighbors), available: (d) => d.state === "accepted", opacity: 0.9 },
  high: { tag: "high", name: "High intensity", url: (d) => tierUrl(d, "high", getNightState().satellite, getNightState().lowMax, getNightState().avgMax, getNightState().medianFilter, getNightState().minNeighbors), available: (d) => d.state === "accepted", opacity: 0.9 },
  cloud: { tag: "cloud", name: "Cloud confidence mask", url: (d) => imageUrl(d, "cloud"), available: (d) => d.has_cloud, opacity: 0.6 },
  quality: { tag: "quality", name: "Observation quality mask", url: (d) => imageUrl(d, "quality"), available: (d) => d.has_quality, opacity: 0.6 },
};
const ORDER: ImageRole[] = ["bright", "display", "low", "average", "high", "cloud", "quality"];

let wanted = new Set<ImageRole>(["display", "bright"]);
const groupIds: Partial<Record<keyof typeof GROUPS, string>> = {};
let started = false;
let unsubscribe: (() => void) | null = null;
let applied = "";
let seq = 0;
const lsub = new Set<() => void>();
const notify = () => { for (const l of lsub) l(); };

export const isWanted = (role: ImageRole): boolean => wanted.has(role);
export function useWantedRoles(): Set<ImageRole> {
  return useSyncExternalStore((l) => { lsub.add(l); return () => lsub.delete(l); }, () => wanted, () => wanted);
}

const store = () => useAppStore.getState();
const tagged = (role?: string): GeoIntLayer[] => store().layers.filter((l) => l.metadata?.workspace === TAG && (!role || l.metadata?.nlRole === role));

function ensureGroup(key: keyof typeof GROUPS): string {
  const s = store();
  let id = groupIds[key];
  if (!id || !s.layerGroups.some((g) => g.id === id)) { id = s.addLayerGroup(GROUPS[key], []); groupIds[key] = id; }
  return id;
}

/** The colour each picture layer wears in the Layers list (its pixels carry the meaning, so there is no vector style to take one from). */
const SWATCH: Record<string, string> = { display: "#f59e0b", bright: "#ffcd46", low: "#3b82f6", average: "#facc15", high: "#ef4444", cloud: "#7dd3fc", quality: "#f87171", border: "#fb923c", "region-light": "#fb923c", rgb: "#a855f7" };

/** What the colours of each picture mean: shown as the layer's Symbology (a picture layer has no vector style, so the legend is its symbology). */
const LEGEND: Record<string, { title: string; items: { label: string; color: string }[] }> = {
  display: { title: "Night light, radiance (nW/cm²/sr)", items: [{ label: "1 (dim)", color: "#420a68" }, { label: "5 (village, town)", color: "#dd513a" }, { label: "10 (city)", color: "#f98e09" }, { label: "20 and above (city core)", color: "#fcffa4" }] },
  bright: { title: "Bright picture, radiance (nW/cm²/sr)", items: [{ label: "2 (dimmest drawn)", color: "#ff8c1e" }, { label: "about 14", color: "#ffcd46" }, { label: "100 and above", color: "#fffae1" }] },
  low: { title: "Low intensity", items: [{ label: "Radiance under 5 nW/cm²/sr", color: "#38bdf8" }] },
  average: { title: "Average intensity", items: [{ label: "Radiance 5 to 30 nW/cm²/sr", color: "#facc15" }] },
  high: { title: "High intensity", items: [{ label: "Radiance over 30 nW/cm²/sr", color: "#f87171" }] },
  cloud: { title: "Cloud confidence", items: [{ label: "Cloud-affected cells", color: "#7dd3fc" }] },
  quality: { title: "Observation quality", items: [{ label: "Cells removed by quality checks", color: "#f87171" }] },
  border: { title: "Light near the border", items: [{ label: "Light inside the border corridor", color: "#fb923c" }] },
  "region-light": { title: "Light in the region", items: [{ label: "Light inside the region outline", color: "#fb923c" }] },
  rgb: { title: "RGB composite of three nights", items: [{ label: "Red: first night", color: "#ef4444" }, { label: "Green: second night", color: "#22c55e" }, { label: "Blue: third night", color: "#3b82f6" }] },
};

function tag(id: string, role: string): void {
  const l = store().layers.find((x) => x.id === id);
  if (l) store().updateLayer(id, { metadata: { ...l.metadata, workspace: TAG, nlRole: role, ...(SWATCH[role] ? { swatchColor: SWATCH[role] } : {}), ...(LEGEND[role] ? { legend: LEGEND[role] } : {}) } });
}

/** Take out every night-radiance raster except the current one. The raster reader adds its store layer before it hands the id back, so a layout that is overtaken (or a reader that is slow) can leave an untagged
 *  copy of an earlier night behind, hidden in the Layers list; they are found by their name ("NL dd-mm-yy hh:mm", the PNG overlays carry a word after "NL") and removed. */
function purgeNightRasters(keepId: string): void {
  for (const l of store().layers) if (l.id !== keepId && /^NL \d/.test(l.name) && (l.type === "raster" || l.metadata?.rasterState || l.metadata?.workspace === TAG)) store().removeLayer(l.id);
}

/** The night's radiance as a raster layer: the symbology the person set on the last night (ramp, range, stretch, opacity, visibility) carries over to the next. False when the raster could not be added. */
async function placeRaster(day: string, info: NightDay, old: GeoIntLayer | undefined, gid: string, mine: number): Promise<boolean> {
  const prev = old?.metadata?.rasterState as Record<string, unknown> | undefined;
  const visible = old?.visible ?? !info.has_display;       // the bright picture (the JPSS look) is what shows by default; the radiance raster is there, hidden, for symbology (and shows itself for a night that has no bright picture)
  const state = { ...START_STATE, ...(prev ? Object.fromEntries(KEEP.filter((k) => prev[k] !== undefined).map((k) => [k, prev[k]])) : {}), opacity: old?.opacity ?? SPECS.display.opacity, visible };
  if (old) store().removeLayer(old.id);
  try {
    const sat = getNightState().satellite;
    const id = await addRasterToMap(createAppAPI(controller as RefObject<MapController | null>), rasterUrl(day, sat, displayOpts()), { name: `NL ${sat ? `${sat.toUpperCase()} ` : ""}${layerStamp(day, info.registered_at)}`, defaults: { engine: "cog-tiler-wasm" }, state: state as never, zoomTo: false });
    if (mine !== seq || !started) { store().removeLayer(id); return true; }
    tag(id, "display");
    purgeNightRasters(id);
    window.setTimeout(() => { if (mine === seq && started && store().layers.some((l) => l.id === id)) { purgeNightRasters(id); store().moveLayerToGroup(id, gid); } }, 2500);      // after the raster reader has put it above the base map; moving it earlier left it under the base map
    // The raster reader adds its map layer only on a "styledata" event after the style is ready; one added while the style was still settling is never drawn (found in the browser). Prod it on each idle until its layer is in the map.
    const map = controller?.current?.getMap();
    const inMap = () => !!map?.getStyle()?.layers?.some((l) => l.id === id);
    let tries = 0;
    const prod = () => {
      if (!map || mine !== seq || !started || !store().layers.some((l) => l.id === id) || inMap() || tries++ > 12) return;
      map.fire("styledata");
      map.once("idle", () => window.setTimeout(prod, 600));
    };
    window.setTimeout(prod, 300);
    return true;
  } catch { return false; }
}

/** Put the picture layers of the chosen night in place (the ones asked for, the ones that exist for that night), keeping each one's visibility and opacity the person set. */
let queue: Promise<void> = Promise.resolve();
/** Runs one after another: two layouts at once would add the same raster twice and the raster reader drops one of them half-built. A layout that a newer request has overtaken does nothing. */
function applyNight(day: string): Promise<void> {
  const mine = ++seq;
  queue = queue.then(() => layOut(day, mine)).catch(() => undefined);
  return queue;
}

function preloadUrl(url: string): Promise<void> {
  if (typeof Image === "undefined") return Promise.resolve();
  return new Promise((resolve) => {
    const img = new Image();
    img.onload = () => resolve();
    img.onerror = () => resolve();
    img.src = url;
  });
}

async function layOut(day: string, mine: number): Promise<void> {
  if (mine !== seq) return;
  const st = getNightState();
  const info = st.days.find((d) => d.date === day);
  if (!info) return;
  setLoadingLayer(`Loading ${day}${st.passFolder ? ` (${st.passFolder})` : st.satellite ? ` (${st.satellite.toUpperCase()})` : ""}…`);
  try {
    let coordinates;
    try { coordinates = (await fetchBbox(day, st.satellite, st.passFolder || undefined)).coordinates; } catch { coordinates = null; }
    if (mine !== seq) return;
    const s = store();
    const gid = ensureGroup("night");
    for (const role of ["border", "region-light"] as ClipRole[]) for (const l of tagged(role)) s.removeLayer(l.id);        // a clipped picture is one night's: the panel that asked for it asks again
    const firstRef = tagged().find((l) => String(l.metadata?.nlRole).startsWith("ref-"));
    const pendingLoads: Promise<void>[] = [];
    for (const role of ORDER) {
      const all = tagged(role);
      const old = all[0];
      for (const extra of all.slice(1)) s.removeLayer(extra.id);                          // one layer per role: any stale copy of an earlier night is removed, not left hidden in the list
      const spec = SPECS[role];
      const corners = coordinates;
      if (role === "display" && controller?.current) {                                     // the night's picture is a real raster layer (full raster symbology); the PNG overlay below is the fast primary look
        if (!(wanted.has("display") && info.state === "accepted")) { if (old) s.removeLayer(old.id); continue; }
        const visible = old?.visible ?? !info.has_display;
        if (!visible) {                                                                    // when the radiance COG starts hidden behind "bright", hydrate it in the background so switching nights never stalls
          void placeRaster(day, info, old, gid, mine);
          continue;
        }
        const placed = await placeRaster(day, info, old, gid, mine);
        if (mine !== seq) return;
        if (placed) continue;
      }
      const ok = corners && wanted.has(role) && spec.available(info);
      if (old && (!ok)) { s.removeLayer(old.id); continue; }
      if (!ok) continue;
      const keep = old ? { visible: old.visible, opacity: old.opacity } : { visible: true, opacity: spec.opacity };
      if (old) s.removeLayer(old.id);
      const satTag = st.satellite ? ` ${st.satellite.toUpperCase()}` : "";
      const url = spec.url(day);
      pendingLoads.push(preloadUrl(url));
      const id = s.addImageOverlayLayer(`NL${spec.tag ? ` ${spec.tag}` : ""}${satTag} ${layerStamp(day, info.registered_at)}`, { url, coordinates: corners as never }, { visible: keep.visible, opacity: keep.opacity }, firstRef?.id ?? null);
      tag(id, role);
      s.moveLayerToGroup(id, gid);
    }
    if (pendingLoads.length > 0) await Promise.all(pendingLoads);
    if (mine !== seq) return;
    applied = stateKey(day);
  } finally {
    if (mine === seq) setLoadingLayer("");
  }
}

/** Ask for a picture layer (or drop it). */
export function wantLayer(role: ImageRole, on: boolean): void {
  if (on === wanted.has(role)) return;
  wanted = new Set(on ? [...wanted, role] : [...wanted].filter((r) => r !== role));
  notify();
  const day = getNightState().date;
  if (day) void applyNight(day);
}

/** Sea zones and offshore platforms: drawn only when asked for (the switch on the map), never loaded on start. The India boundary and the neighbouring countries are not offered: the base map has them. */
const REFERENCE_STYLE = {
  eez: { strokeColor: "#22d3ee", strokeWidth: 1, fillOpacity: 0 },
  rigs: { strokeColor: "#ffffff", strokeWidth: 1, fillColor: "#f97316", fillOpacity: 1, circleRadius: 5 },
} as const;
const REFERENCE_NAME = { eez: "Sea zones (EEZ)", rigs: "Offshore platforms" } as const;
export type ReferenceKey = keyof typeof REFERENCE_NAME;
let referenceOn = new Set<ReferenceKey>();
const rsub = new Set<() => void>();
export const useReferenceOn = (): Set<ReferenceKey> => useSyncExternalStore((l) => { rsub.add(l); return () => rsub.delete(l); }, () => referenceOn, () => referenceOn);

export async function setReference(key: ReferenceKey, on: boolean): Promise<void> {
  if (on === referenceOn.has(key)) return;
  referenceOn = new Set(on ? [...referenceOn, key] : [...referenceOn].filter((k) => k !== key));
  for (const l of rsub) l();
  const old = tagged(`ref-${key}`);
  if (!on) { for (const l of old) store().removeLayer(l.id); return; }
  if (old.length || !started) return;
  try {
    const gj = await (await fetch(referenceUrl(key), { credentials: "same-origin" })).json();
    if (!started || !referenceOn.has(key) || tagged(`ref-${key}`).length) return;
    const id = store().addGeoJsonLayer(REFERENCE_NAME[key], gj);
    const made = store().layers.find((l) => l.id === id);
    store().updateLayer(id, { style: { ...(made?.style ?? ({} as never)), ...REFERENCE_STYLE[key] } as never });
    tag(id, `ref-${key}`);
    store().moveLayerToGroup(id, ensureGroup("reference"));
  } catch {
    referenceOn = new Set([...referenceOn].filter((k) => k !== key));
    for (const l of rsub) l();
  }
}

/** The layer the person clicks, or switches on, comes to the top of the drawing order (and so is the one they see): the usual "the layer I am working with is the front one". Only night-light layers; the base map is never raised. */
let stopPriority: (() => void) | null = null;
function startPriority(): void {
  stopPriority?.();
  const raise = (id: string): void => {
    const s = store();
    const i = s.layers.findIndex((l) => l.id === id);
    const l = s.layers[i];
    if (!l || l.metadata?.workspace !== TAG || i === s.layers.length - 1) return;
    s.moveLayer(id, s.layers.length - 1);
  };
  stopPriority = useAppStore.subscribe((s, prev) => {
    if (s.selectedLayerId && s.selectedLayerId !== prev.selectedLayerId) raise(s.selectedLayerId);
    if (s.layers !== prev.layers) for (const l of s.layers) { const before = prev.layers.find((p) => p.id === l.id); if (before && !before.visible && l.visible && l.metadata?.workspace === TAG) raise(l.id); }
  });
}

/** Entering the workspace (also on a page load inside it): load the nights, follow the chosen night, put the layers in — or resume preserved layers without reloading when returning. */
export function startNightLayers(): void {
  if (started) return;
  started = true;
  startPriority();
  const hasRestored = getNightState().days.length > 0 && tagged().length > 0;
  if (!hasRestored) {
    wanted = new Set<ImageRole>(["display", "bright"]);
    void (async () => {
      await loadNights();
      const day = getNightState().date;
      if (day) await applyNight(day);
    })();
  }
  unsubscribe = subscribeNight(() => {
    const st = getNightState();
    const d = st.date;
    const key = stateKey(d);
    if (started && d && key !== applied) void applyNight(d);
  });
}

/** Suspending on workspace switch: stop subscriptions while DesktopShell preserves night-light layers & state in its snapshot. */
export function pauseNightLayers(): void {
  started = false;
  seq++;
  stopPriority?.(); stopPriority = null;
  unsubscribe?.(); unsubscribe = null;
}

/** Leaving cleanly with full reset (for tests / explicit teardown): take out every layer and group night light put in, and forget the state. */
export function stopNightLayers(): void {
  pauseNightLayers();
  const s = store();
  for (const l of tagged()) s.removeLayer(l.id);
  for (const key of Object.keys(groupIds) as (keyof typeof GROUPS)[]) {
    const id = groupIds[key];
    if (id && s.layerGroups.some((g) => g.id === id)) s.removeLayerGroup(id, { removeChildren: true });
    delete groupIds[key];
  }
  applied = "";
  referenceOn = new Set();
  for (const l of rsub) l();
  wanted = new Set<ImageRole>(["display", "bright"]);
  resetNights();
  notify();
}


/** A picture of the light inside one area (a border corridor, a region): replaces the one of the same kind. It is one night's, so it goes when the night changes (its panel asks again). */
export function showClip(role: ClipRole, name: string, token: string, coordinates: [[number, number], [number, number], [number, number], [number, number]]): void {
  if (!started) return;
  const s = store();
  const old = tagged(role)[0];
  if (old) s.removeLayer(old.id);
  const first = tagged().find((l) => String(l.metadata?.nlRole).startsWith("ref-"));
  const url = clipUrl(token);
  setLoadingLayer(`Loading ${name}…`);
  void preloadUrl(url).finally(() => {
    if (getNightState().loadingLayer === `Loading ${name}…`) setLoadingLayer("");
  });
  const id = s.addImageOverlayLayer(name, { url, coordinates: coordinates as never }, { visible: true, opacity: 1 }, first?.id ?? null);
  tag(id, role);
  s.moveLayerToGroup(id, ensureGroup("night"));
}

export function clearClip(role: ClipRole): void {
  const s = store();
  for (const l of tagged(role)) s.removeLayer(l.id);
}

const SPIKE_STYLE: Record<string, { name: string; colour: string }> = {
  NEW_HIGH: { name: "New high lights", colour: "#ef4444" }, NEW_SPIKE: { name: "New lights", colour: "#22c55e" }, MAIN_SPIKE: { name: "Main bright spot", colour: "#f59e0b" },
  SPIKE: { name: "Bright spots", colour: "#fbbf24" }, LOST_SPIKE: { name: "Lost lights", colour: "#94a3b8" }, NOT_COMPARED: { name: "Not compared", colour: "#475569" },
};

/** New and old lights of a region as points on the map, one layer per kind (so each has its own colour and switch in the Layers list). */
export function showSpikes(fc: GeoJSON.FeatureCollection<GeoJSON.Point, SpikeProps>): void {
  clearSpikes();
  if (!started) return;
  const s = store();
  const gid = ensureGroup("spikes");
  for (const [status, st] of Object.entries(SPIKE_STYLE)) {
    const feats = fc.features.filter((f) => f.properties.status === status);
    if (!feats.length) continue;
    const id = s.addGeoJsonLayer(st.name, { type: "FeatureCollection", features: feats } as never);
    const made = s.layers.find((l) => l.id === id);
    s.updateLayer(id, { style: { ...(made?.style ?? ({} as never)), fillColor: st.colour, strokeColor: "#ffffff", strokeWidth: 1, fillOpacity: 1, circleRadius: 7 } as never });
    tag(id, "spikes");
    s.moveLayerToGroup(id, gid);
  }
}

export function clearSpikes(): void {
  for (const l of tagged("spikes")) store().removeLayer(l.id);
}

const SEA_STYLE: Record<SeaLight["class"], { name: string; colour: string }> = {
  platform: { name: "Lights at sea: platform", colour: "#f97316" }, ais: { name: "Lights at sea: ship reporting", colour: "#22c55e" },
  no_ais: { name: "Lights at sea: nobody reporting", colour: "#ef4444" }, unknown: { name: "Lights at sea: AIS not recorded", colour: "#94a3b8" },
};

/** Bright lights at sea as points, one layer per explanation (platform, ship reporting, nobody reporting, no AIS that day). */
export function showSeaLights(lights: SeaLight[]): void {
  clearSeaLights();
  if (!started) return;
  const s = store();
  const gid = ensureGroup("maritime");
  for (const [cls, st] of Object.entries(SEA_STYLE) as [SeaLight["class"], { name: string; colour: string }][]) {
    const feats = lights.filter((l) => l.class === cls).map((l) => ({ type: "Feature", geometry: { type: "Point", coordinates: [l.lon, l.lat] }, properties: { radiance: l.radiance, class: l.class } }));
    if (!feats.length) continue;
    const id = s.addGeoJsonLayer(st.name, { type: "FeatureCollection", features: feats } as never);
    const made = s.layers.find((l) => l.id === id);
    s.updateLayer(id, { style: { ...(made?.style ?? ({} as never)), fillColor: st.colour, strokeColor: "#ffffff", strokeWidth: 1, fillOpacity: 0.95, circleRadius: 5 } as never });
    tag(id, "sea");
    s.moveLayerToGroup(id, gid);
  }
}

export function clearSeaLights(): void {
  for (const l of tagged("sea")) store().removeLayer(l.id);
}

export function showWaterMask(name: string, url: string, coordinates: Corners): void {
  clearWaterMask();
  if (!started) return;
  const s = store();
  const id = s.addImageOverlayLayer(name, { url, coordinates: coordinates as never }, { visible: true, opacity: 0.85 }, null);
  tag(id, "water-mask");
  s.moveLayerToGroup(id, ensureGroup("maritime"));
}

export function clearWaterMask(): void {
  for (const l of tagged("water-mask")) store().removeLayer(l.id);
}
