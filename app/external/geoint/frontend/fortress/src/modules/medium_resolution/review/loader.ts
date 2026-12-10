import { useAppStore } from "@geoint/core";
import { askConfirm } from "@app/lib/confirm-ask";
import { hasUnsavedEdits } from "./editor/store";
import { formatDate } from "@app/lib/date-format";
import type { FeatureCollection } from "geojson";
import { applyCloudDefaults, CD_LAYER_DEFAULTS, groupPreprocessLayers, moveLayersToTop, removePreprocessGroup } from "@app/lib/change-detection-layer-defaults";
import { fetchMosaicBbox, fetchMosaicTileInfo, findMosaicByDate, findMosaicLocationByName, mosaicImageCoordinates, mosaicImageUrl, mosaicTileTemplate, type MosaicTileInfo } from "@app/lib/assistant/cd-outputs-client";
import { buildWorldFileOverlay } from "@app/lib/file-io";
import { requestLayersPanelExpand } from "@app/lib/layers-panel-signal";
import { closeBeforeAfterCompare, openBeforeAfterCompare } from "../../../components/BeforeAfterCompareOverlay";
import { fetchManifest } from "./api";
import { stopEditor } from "./editor/store";
import { getMapController, getReview, INITIAL, resetReview, setReview, type LayerKey } from "./store";
import type { ImageryRef, PartLoad, ReviewKey, ReviewManifest } from "./types";

import { CHANGE_STYLE, CLOUD_STYLE, SNOW_STYLE, ensureCorrectionLayer, setLayer, setLayerTag } from "./layers";
import { changeTag, cloudTag, snowTag } from "./tags";
type Bounds = [number, number, number, number];
let generation = 0;

const message = (e: unknown) => (e instanceof Error ? e.message : "Something went wrong");

function boundsOf(fc: FeatureCollection | null | undefined): Bounds | null {
  const b: Bounds = [Infinity, Infinity, -Infinity, -Infinity];
  const walk = (c: unknown): void => {
    if (!Array.isArray(c)) return;
    if (c.length >= 2 && typeof c[0] === "number" && typeof c[1] === "number") {
      b[0] = Math.min(b[0], c[0]); b[1] = Math.min(b[1], c[1]); b[2] = Math.max(b[2], c[0]); b[3] = Math.max(b[3], c[1]);
      return;
    }
    for (const x of c) walk(x);
  };
  for (const f of fc?.features ?? []) walk((f.geometry as { coordinates?: unknown } | null)?.coordinates);
  return Number.isFinite(b[0]) ? b : null;
}

function locationBounds(m: ReviewManifest): Bounds | null {
  const area = m.location.area as { type?: string; coordinates?: unknown } | null;
  if (area?.coordinates) return boundsOf({ type: "FeatureCollection", features: [{ type: "Feature", properties: {}, geometry: area as never }] });
  const { center_lat: lat, center_lon: lon, radius_m: r } = m.location;
  if (lat == null || lon == null) return null;
  const dLat = (r ?? 3000) / 111_320, dLon = dLat / Math.max(0.1, Math.cos((lat * Math.PI) / 180));
  return [lon - dLon, lat - dLat, lon + dLon, lat + dLat];
}

/** Every result opens at zoom 13, centred on the place (or, failing that, on what was found): wide enough to see the area, close enough to see the change. */
export const REVIEW_ZOOM = 13;
function fit(m: ReviewManifest): void {
  const controller = getMapController();
  if (!controller) return;
  const b = boundsOf(m.change.geojson) ?? locationBounds(m);
  const lon = m.location.center_lon ?? (b ? (b[0] + b[2]) / 2 : null);
  const lat = m.location.center_lat ?? (b ? (b[1] + b[3]) / 2 : null);
  if (lon == null || lat == null) { if (b) controller.fitBounds(b); return; }
  const map = controller.getMap();
  if (map) map.flyTo({ center: [lon, lat], zoom: REVIEW_ZOOM, duration: 900, essential: true });
  else controller.fitBounds(b ?? [lon - 0.02, lat - 0.02, lon + 0.02, lat + 0.02]);
}

/** Only admin-approved feedback replaces model geometry in operational views. */
function withPrimaryFeedback(m: ReviewManifest): ReviewManifest {
  if (!m.correction || m.correction.state === "none") return m;
  const geojson = m.correction.geojson;
  return {
    ...m,
    change: {
      ...m.change,
      state: geojson.features.length ? "found" : "none",
      source: "database",
      count: geojson.features.length,
      area_sq_m: m.correction.area_sq_m,
      geojson,
    },
  };
}

/** Refresh after saving feedback so deleted model polygons disappear immediately from the primary layer. */
export async function refreshPrimaryFeedback(): Promise<void> {
  const before = getReview();
  if (!before.key) return;
  const m = withPrimaryFeedback(await fetchManifest(before.key));
  const current = getReview();
  if (!current.key || JSON.stringify(current.key) !== JSON.stringify(before.key)) return;

  const draftId = current.layers.correction;
  if (draftId) useAppStore.getState().removeLayer(draftId);
  if (draftId) setReview((state) => {
    const layers = { ...state.layers };
    delete layers.correction;
    return { layers };
  });
  if (m.correction?.state !== "none") {
    ensureCorrectionLayer(m.correction.geojson, `Primary feedback · ${m.correction.count}`, "change");
  }
  setReview({ manifest: m });
}

/** Ask before leaving a result whose edits were not saved. True when it is fine to go on. */
export async function confirmLeaveReview(): Promise<boolean> {
  if (!hasUnsavedEdits()) return true;
  return askConfirm({ title: "Leave without saving?", message: "You have changes in the editor that are not saved.", confirmLabel: "Leave without saving" });
}

/** Remove everything the review added (layers, the compare slider) and go back to idle. */
export function closeReview(): void {
  generation += 1;
  const store = useAppStore.getState();
  for (const id of Object.values(getReview().layers)) if (id) store.removeLayer(id);
  removePreprocessGroup(getReview().preprocessGroup);                    // the empty "Preprocess" group goes with its layers
  for (const url of Object.values(getReview().imageryPreview)) if (url?.startsWith("blob:")) URL.revokeObjectURL(url);
  closeBeforeAfterCompare();
  stopEditor();
  resetReview();
}

function setPart(part: "change" | "cloud" | "before" | "after", value: PartLoad): void {
  setReview((s) => ({ parts: { ...s.parts, [part]: value } }));
}

/** A picture that has been fetched and is ready to be put on the map and in the After/Before review stack. */
type PreparedPicture = { previewUrl: string; commit: (below: string | undefined) => string };

/** A picture as a map tile layer, when the server can make tiles of it; ``null`` (so the caller uses the whole picture) when it cannot or the request fails. */
async function tilePicture(
  getInfo: () => Promise<MosaicTileInfo>,
  toTemplate: (info: MosaicTileInfo) => string | null,
  name: string,
  mosaicId: number | string | null,
  gen: number,
): Promise<PreparedPicture | null> {
  try {
    const info = await getInfo();
    const template = toTemplate(info);
    if (!template || !info.bounds || gen !== generation) return null;
    return {
      previewUrl: template,
      commit: (below) => useAppStore.getState().addTileLayer(
        name,
        { tiles: [template], type: "raster", tileSize: 256, minzoom: info.minzoom, maxzoom: info.maxzoom, bounds: info.bounds, opacity: CD_LAYER_DEFAULTS.imageryOpacity, metadata: { pictureTiles: true, mosaicId } },
        below ?? null,
      ),
    };
  } catch (error) {
    console.warn("Tiles are not available for this picture; using the whole picture", error);
    return null;
  }
}

async function loadImagery(side: "before" | "after", ref: ImageryRef, m: ReviewManifest, gen: number): Promise<PreparedPicture | null> {
  setPart(side, "loading");
  const date = formatDate(ref.date ?? m.dates[side], "date unavailable");
  const name = `${side === "before" ? "Before" : "After"} · ${date}`;
  const opts = { opacity: CD_LAYER_DEFAULTS.imageryOpacity };
  const add = (url: string, coordinates: [number, number][], bounds: Bounds): PreparedPicture => ({
    previewUrl: url,
    commit: (below) => useAppStore.getState().addImageOverlayLayer(name, { url, coordinates }, { ...opts, bounds }, below ?? null),
  });
  try {
    // 1. Authoritative catalogue mosaic via mosaic timeline georeferencing:
    // Uses the exact mosaic bounding box and pristine catalog imagery.
    let mosaicId: number | string | null = ref.mosaic_id;
    const rawDate = ref.date ?? m.dates[side];
    const targetDate = rawDate ? rawDate.slice(0, 10) : null;
    if (mosaicId == null && targetDate) {
      let locId = m.location.id;
      if (locId == null && m.location.name) {
        const foundLoc = await findMosaicLocationByName(m.location.name).catch(() => null);
        locId = foundLoc?.location_id ?? null;
      }
      if (locId != null) {
        const found = await findMosaicByDate(locId, targetDate).catch(() => null);
        mosaicId = found?.mosaic_id ?? null;
      }
    }
    if (mosaicId != null) {
      // Map tiles first: the date's original tiles (or tiles cut once from the stitched mosaic) load only what is in view, so a large mosaic appears at once and
      // nothing is decoded in the page. The whole picture below is the way back when a mosaic cannot be shown as tiles.
      const tiled = await tilePicture(() => fetchMosaicTileInfo(mosaicId), mosaicTileTemplate, name, mosaicId, gen);
      if (tiled) return tiled;
      try {
        const bbox = await fetchMosaicBbox(mosaicId);
        if (gen === generation) {
          return add(mosaicImageUrl(mosaicId), mosaicImageCoordinates(bbox), [bbox.west, bbox.south, bbox.east, bbox.north]);
        }
      } catch (catErr) {
        console.warn(`Could not load catalogue mosaic ${mosaicId}`, catErr);
      }
    }

    // 2. A comparison's own picture (an upload): resampled into tiles once on the server, so there is no size limit and nothing is decoded here
    if (ref.kind === "artifact" && ref.tiles_info_url) {
      const infoUrl = ref.tiles_info_url;
      const tiled = await tilePicture(async () => (await fetch(infoUrl, { credentials: "same-origin" })).json() as Promise<MosaicTileInfo>,
        // a plain concatenation, not new URL(): that would percent-encode the {z}/{x}/{y} placeholders
        (info) => (info.source !== "none" && info.url ? `${window.location.origin}${info.url}` : null), name, null, gen);
      if (tiled) return tiled;
    }

    // 3. Fallback: on-disk artifact (e.g. ad-hoc uploads without catalogue entries)
    if (ref.kind === "artifact" && ref.image_url && ref.world_file_url) {
      const [img, pgw] = await Promise.all([fetch(ref.image_url), fetch(ref.world_file_url)]);
      if (img.ok && pgw.ok) {
        const overlay = await buildWorldFileOverlay(name, new Uint8Array(await img.arrayBuffer()), await pgw.text(), { transparentBlackBorder: true });
        if (overlay && gen === generation) return add(overlay.url, overlay.coordinates, overlay.bounds as Bounds);
      }
    }
    return null;
  } catch {
    setPart(side, "error");
    return null;
  }
}

/** Open the one review viewer for a result: from an alert link (a scan result), from the assistant (an output id) or from a temporary comparison (an analysis id). */
export async function openReview(key: ReviewKey, source: "alert" | "assistant" | "other" = "alert"): Promise<void> {
  closeReview();
  const gen = ++generation;
  setReview({ ...INITIAL, phase: "loading", key, source });
  requestLayersPanelExpand();
  let m: ReviewManifest;
  try {
    m = withPrimaryFeedback(await fetchManifest(key));
  } catch (e) {
    if (gen === generation) setReview({ phase: "error", error: message(e) });
    return;
  }
  if (gen !== generation) return;
  const store = useAppStore.getState();

  // 1. Straight from the database, immediately: the change polygons and the cloud outlines. Only what exists is loaded and labelled: a part
  //    that was never stored gets no layer and no "no data" text; a part that was computed as nothing shows 0%.
  const layers: Partial<Record<LayerKey, string>> = {};
  const empty: FeatureCollection = { type: "FeatureCollection", features: [] };
  const hasChange = m.change.state === "found" || m.change.state === "none";
  const hasPrimaryFeedback = m.correction?.state !== "none";
  const idKey = m.key.change_run_id ?? m.key.file_id;
  let below: string | undefined;
  if (hasChange && !(hasPrimaryFeedback && !m.correction.count)) {
    const changeId = hasPrimaryFeedback
      ? ensureCorrectionLayer(m.change.geojson, `Primary feedback · ${m.correction.count}`, "change")
      : store.addGeoJsonLayer(`Change · ${formatDate(m.dates.after, "latest")}`, m.change.geojson.features.length ? m.change.geojson : empty, idKey);
    if (!hasPrimaryFeedback) store.setLayerStyle(changeId, CHANGE_STYLE);
    store.setLayerOpacity(changeId, 0.9);
    setLayerTag(changeId, changeTag(m.change.area_sq_m, m.change.geojson.features.length, m.change.valid_area_sq_m ?? m.change.total_area_sq_m, m.change.state));
    layers.change = changeId;
    below = changeId;
  }
  if (hasPrimaryFeedback) below = layers.change;
  const cloudComputed = m.cloud.state === "found" || m.cloud.state === "none";
  // The cloud and snow layers (the two preprocess models) go just under the change, in one "Preprocess" group that is OFF at first. They are added bottom first so the
  // panel reads: Change, Preprocess (Cloud after, Cloud before, Snow after, Snow before), After, Before.
  const snow = m.snow;
  const preprocess: Array<[LayerKey, "cloud" | "snow", "before" | "after"]> = [
    ["snowBefore", "snow", "before"], ["snowAfter", "snow", "after"], ["cloudBefore", "cloud", "before"], ["cloudAfter", "cloud", "after"],
  ];
  for (const [k, kind, side] of preprocess) {
    const part = kind === "cloud" ? m.cloud : snow;
    if (!part) continue;
    const percent = part[`${side}_percent`];
    if (percent == null && !part[side].features.length) continue;         // nothing is known about this picture's cloud / snow: no layer, no label
    const word = kind === "cloud" ? "Cloud" : "Snow";
    const id = store.addGeoJsonLayer(`${word} ${side} · ${formatDate(m.dates[side], "date unavailable")}`, part[side].features.length ? part[side] : empty, `${idKey}#${kind}-${side}`, below);
    store.setLayerStyle(id, kind === "cloud" ? CLOUD_STYLE : SNOW_STYLE);
    applyCloudDefaults(id);
    setLayerTag(id, kind === "cloud" ? cloudTag(percent, m.cloud.state) : snowTag(percent, part.state));
    layers[k] = id;
  }
  const preprocessGroup = groupPreprocessLayers(preprocess.map(([k]) => layers[k]));
  setReview({
    phase: "ready", manifest: m, layers, preprocessGroup,
    parts: { change: hasChange ? "done" : "missing", cloud: cloudComputed ? "done" : "missing", before: "loading", after: "loading" },
    visible: { change: true, correction: true, cloudBefore: true, cloudAfter: true, snowBefore: true, snowAfter: true, before: true, after: true },
  });
  fit(m);
  requestLayersPanelExpand();                       // now that the layers exist, show them (with their labels) in the Layers panel, where the review card and the editor sit above them

  // 2. Start the two image preparations together, but do not keep the review
  //    action waiting on them. The map and correction tools are usable as soon
  //    as the manifest and vector outlines are ready; each image keeps its own
  //    loading state while large files are fetched and georeferenced.
  const beneath = layers.snowBefore ?? layers.snowAfter ?? layers.cloudBefore ?? layers.cloudAfter ?? layers.change;        // the lowest of the Preprocess group
  void Promise.all([
    loadImagery("before", m.imagery.before, m, gen),
    loadImagery("after", m.imagery.after, m, gen),
  ]).then(([prepBefore, prepAfter]) => {
    if (gen !== generation) {
      for (const url of [prepBefore?.previewUrl, prepAfter?.previewUrl]) {
        if (url?.startsWith("blob:")) URL.revokeObjectURL(url);
      }
      return;
    }
    const b = prepBefore ? prepBefore.commit(beneath) : null;   // Before goes in first (lowest) ...
    const a = prepAfter ? prepAfter.commit(beneath) : null;     // ... then After just above it: the panel reads Change, Preprocess (cloud, snow), After, Before
    if (b) { setLayer("before", b); setPart("before", "done"); } else if (getReview().parts.before !== "error") setPart("before", "missing");
    if (a) { setLayer("after", a); setPart("after", "done"); } else if (getReview().parts.after !== "error") setPart("after", "missing");
    setReview({ imageryPreview: { after: prepAfter?.previewUrl ?? null, before: prepBefore?.previewUrl ?? null } });
    // Correction is first in the Layers ordering and must render above the
    // original red Change geometry so per-label colors are actually visible.
    moveLayersToTop([layers.correction, layers.change]);
    if (a && b) {
      openBeforeAfterCompare({
        beforeLayerId: b,
        afterLayerId: a,
        beforeLabel: formatDate(m.dates.before, "date unavailable"),
        afterLabel: formatDate(m.dates.after, "date unavailable"),
      });
    }
  }).catch((error: unknown) => {
    if (gen !== generation) return;
    console.warn("Could not finish loading review imagery", error);
    setPart("before", getReview().parts.before === "done" ? "done" : "error");
    setPart("after", getReview().parts.after === "done" ? "done" : "error");
  });
}

/** Turn one layer on or off (the review keeps its own switches so the dock and the Layers panel agree). */
export function setLayerOn(key: LayerKey, on: boolean): void {
  const id = getReview().layers[key];
  if (id) useAppStore.getState().setLayerVisibility(id, on);
  setReview((s) => ({ visible: { ...s.visible, [key]: on } }));
}
