import { useAppStore } from "@geoint/core";
import { formatDate } from "@app/lib/date-format";
import type { FeatureCollection } from "geojson";
import turfArea from "@turf/area";
import { applyCloudDefaults, CHANGE_POLYGON_COLOR, CHANGE_POLYGON_STYLE, groupPreprocessLayers, moveLayersToTop } from "@app/lib/change-detection-layer-defaults";
import { closeBeforeAfterCompare, openBeforeAfterCompare } from "../../../components/BeforeAfterCompareOverlay";
import { getReview, PREPROCESS_KEYS, setReview, type LayerKey } from "./store";
import { changeTag, cloudTag, type Tag } from "./tags";
import type { EditTarget } from "./types";
import { UNLABELED_FEEDBACK_COLOR, feedbackMapStyle, feedbackLabelForProperties } from "./labels";

/** One consistent red for detected change polygons in every place/review. */
export const CHANGE_RED = CHANGE_POLYGON_COLOR;
export const CHANGE_STYLE = CHANGE_POLYGON_STYLE;
export const CLOUD_STYLE = { fillColor: "#38bdf8", strokeColor: "#22d3ee", fillOpacity: 0.22, strokeWidth: 2.5 };       // a clear edge over a light fill: the picture under a cloud stays readable
export const SNOW_STYLE = { fillColor: "#d946ef", strokeColor: "#a21caf", fillOpacity: 0.25, strokeWidth: 2.5 };           // fuchsia: apart from the sky-blue cloud and the red change
export const CORRECTION_STYLE = { fillColor: UNLABELED_FEEDBACK_COLOR, strokeColor: "#111111", fillOpacity: 0.28, strokeWidth: 1.05 };

const areaOf = (g: Parameters<typeof turfArea>[0]) => turfArea(g);

/** Put (or change) the label shown next to a layer's name in the Layers panel; ``null`` takes it away. */
export function setLayerTag(id: string, tag: Tag | null): void {
  const store = useAppStore.getState();
  const layer = store.layers.find((l) => l.id === id);
  if (!layer) return;
  const { tag: _old, ...rest } = layer.metadata as Record<string, unknown>;
  store.updateLayer(id, { metadata: tag ? { ...rest, tag } : rest });
}

export function setLayer(key: LayerKey, id: string): void {
  setReview((s) => ({ layers: { ...s.layers, [key]: id } }));
}

/** Add per-feature GIAS fill/stroke values so changing a label changes the correction preview immediately. */
function withLabelColors(fc: FeatureCollection): FeatureCollection {
  return {
    ...fc,
    features: fc.features.map((feature) => {
      const properties = (feature.properties ?? {}) as Record<string, unknown>;
      const label = feedbackLabelForProperties(properties);
      const style = feedbackMapStyle(properties);
      return {
        ...feature,
        properties: {
          ...properties,
          ...(label ? { label_id: label.id, label: label.name } : {}),
          color: style.fill,
          fill: style.fill,
          stroke: style.stroke,
          "fill-opacity": style.fillOpacity,
          "stroke-opacity": style.strokeOpacity,
          "stroke-width": style.strokeWidth,
        },
      };
    }),
  };
}

/** Keep reviewed/draft geometry in a separate, label-colored layer; an empty correction never needs a map layer. */
export function ensureCorrectionLayer(fc: FeatureCollection, name?: string, key: LayerKey = "correction"): string {
  const store = useAppStore.getState();
  const current = getReview().layers[key];
  if (!fc.features.some((feature) => feature.geometry)) {
    if (current && store.layers.some((layer) => layer.id === current)) store.removeLayer(current);
    if (current) {
      setReview((state) => {
        const layers = { ...state.layers };
        delete layers[key];
        return { layers };
      });
    }
    return "";
  }
  const data = withLabelColors(fc);
  if (current && store.layers.some((layer) => layer.id === current)) {
    store.updateLayer(current, { geojson: data, name: name ?? store.layers.find((layer) => layer.id === current)!.name });
    store.setLayerStyle(current, { ...CORRECTION_STYLE, simpleStyleEnabled: true });
    return current;
  }
  const id = store.addGeoJsonLayer(name ?? "Correction", data);
  store.setLayerStyle(id, { ...CORRECTION_STYLE, simpleStyleEnabled: true });
  store.setLayerOpacity(id, 1);
  setLayer(key, id);
  moveLayersToTop([id]);
  return id;
}

const sumArea = (fc: FeatureCollection) => fc.features.reduce((sum, f) => sum + (f.geometry ? areaOf(f.geometry as never) : 0), 0);

/**
 * The layer for what the editor is correcting (the change outlines, or the cloud outline of one picture), created on demand: a result with
 * nothing stored has no such layer until the person draws something. Its label follows the shapes. Returns its id.
 */
export function ensureTargetLayer(target: EditTarget, fc: FeatureCollection): string {
  const store = useAppStore.getState();
  const key: LayerKey = target;
  const existing = getReview().layers[key];
  const m = getReview().manifest;
  const area = sumArea(fc);
  const stored = target === "change" ? m?.change.state : m?.cloud.state;
  const computed = stored === "found" || stored === "none";
  const tag = fc.features.length === 0 && !computed ? null : target === "change"
    ? changeTag(area, fc.features.length, m?.change.valid_area_sq_m ?? m?.change.total_area_sq_m ?? null, "found")
    : cloudTag(m?.change.total_area_sq_m ? (area / m.change.total_area_sq_m) * 100 : null, "found");
  if (existing && store.layers.some((l) => l.id === existing)) {
    const layer = store.layers.find((l) => l.id === existing)!;
    store.updateLayer(existing, { geojson: fc });
    setLayerTag(existing, tag ?? (target === "change" ? null : layer.metadata.tag as Tag | null ?? null));
    return existing;
  }
  const side = target === "cloudBefore" ? "before" : "after";
  const name = target === "change" ? `Change · ${formatDate(m?.dates.after, "latest")}` : `Cloud ${side} · ${formatDate(m?.dates[side], "date unavailable")}`;
  const id = store.addGeoJsonLayer(name, fc, "review-edit");
  store.setLayerStyle(id, target === "change" ? CHANGE_STYLE : CLOUD_STYLE);
  if (target !== "change") applyCloudDefaults(id);
  setLayerTag(id, tag);
  setLayer(key, id);
  if (target === "change") {
    moveLayersToTop([id]);
  } else {                                           // a cloud outline created now belongs in the Preprocess group, like the ones that were stored
    const group = getReview().preprocessGroup;
    if (group && useAppStore.getState().layerGroups.some((g) => g.id === group)) useAppStore.getState().moveLayerToGroup(id, group);
    else setReview({ preprocessGroup: groupPreprocessLayers([id]) });
  }
  return id;
}


type Shown = Partial<Record<LayerKey, boolean>>;

/**
 * Switch the review's layers on or off. The cloud and snow layers sit in the Preprocess group: each keeps its own switch (``preprocessRest``, on unless a
 * cloud outline is being corrected) and the GROUP decides whether they are drawn at all (``preprocessGroup``).
 */
function applyShown(shown: Shown, preprocessRest: boolean, preprocessGroup: boolean): void {
  const store = useAppStore.getState();
  const layers = getReview().layers;
  for (const key of Object.keys(layers) as LayerKey[]) {
    const id = layers[key];
    if (id) store.setLayerVisibility(id, shown[key] ?? (PREPROCESS_KEYS.includes(key) ? preprocessRest : false));
  }
  const group = getReview().preprocessGroup;
  if (group && store.layerGroups.some((g) => g.id === group)) store.setLayerGroupVisibility(group, preprocessGroup);
}

/**
 * While correcting one outline, show only what is needed to judge it: that outline and the picture it belongs to. The rest (the other
 * outlines and the other picture) is switched off, so nothing is in the way. The change outlines are judged on both pictures.
 */
export function focusTarget(target: EditTarget): void {
  const store = useAppStore.getState();
  const layers = getReview().layers;
  if (target === "change") {
    applyShown({ change: true, correction: true, before: true, after: true }, true, false);       // the Preprocess group stays off while the change is judged
    openCompareSlider();                           // both pictures are shown, so the before/after cross-fade slider stays at the bottom of the map
    return;
  }
  closeBeforeAfterCompare();                       // a single picture is shown: nothing to cross-fade
  const picture: LayerKey = target === "cloudBefore" ? "before" : "after";
  applyShown({ [target]: true, [picture]: true }, false, true);                  // the outline being corrected is the only Preprocess layer shown, so the group is on
  if (layers[picture]) store.setLayerOpacity(layers[picture]!, 1);
}

function openCompareSlider(): void {
  const layers = getReview().layers;
  if (!(layers.before && layers.after)) return;
  const m = getReview().manifest;
  openBeforeAfterCompare({
    beforeLayerId: layers.before,
    afterLayerId: layers.after,
    beforeLabel: formatDate(m?.dates.before, "date unavailable"),
    afterLabel: formatDate(m?.dates.after, "date unavailable"),
  });
}

/** Back to how a result opens: change and both pictures on, the Preprocess group (cloud and snow) off, the before/after slider ready. */
export function restoreDefaultView(): void {
  applyShown({ change: true, correction: true, before: true, after: true }, true, false);
  openCompareSlider();
}
