import { useAppStore } from "@geoint/core";
import { buildWorldFileOverlay } from "../../lib/file-io";
import { CHANGE_POLYGON_STYLE, CLOUD_LAYER_STYLE, SNOW_LAYER_STYLE, applyCloudDefaults, groupPreprocessLayers, moveLayersToTop } from "../../lib/change-detection-layer-defaults";
import { validBox, type Box } from "./maptools";
import { analysisFileUrl, type Analysis } from "./uploads";

/** Put a finished comparison that has a position on the main map as layers: the change overlay on the pictures' own grid, and the outlines of the changed areas. The layers live only in
 *  the browser's map (remove them in the Layers panel); nothing is saved. `onLocated` gets the box to fly to. */
export async function showAnalysisOnMap(a: Analysis, onLocated?: (box: Box) => void): Promise<boolean> {
  const files = a.stats.files ?? {};
  const store = useAppStore.getState();
  const ids: (string | null)[] = [null, null];
  try {
    const kind = ["overlay", "mask", "heatmap"].find((k) => files[k]);
    if (kind && files.pgw) {
      const [bytes, pgw] = await Promise.all([
        fetch(analysisFileUrl(a.analysis_id, kind), { credentials: "same-origin" }).then((r) => r.arrayBuffer()),
        fetch(analysisFileUrl(a.analysis_id, "pgw"), { credentials: "same-origin" }).then((r) => r.text()),
      ]);
      const overlay = await buildWorldFileOverlay(`${a.analysis_id}_overlay.png`, new Uint8Array(bytes), pgw);
      if (overlay) {
        ids[0] = store.addImageOverlayLayer(`Change · ${a.label ?? "comparison"}`, { url: overlay.url, coordinates: overlay.coordinates }, { opacity: 0.85, bounds: overlay.bounds });
        const box = validBox(overlay.bounds);
        if (box) onLocated?.(box);
      }
    }
    if (files.geojson) {
      const collection = await fetch(analysisFileUrl(a.analysis_id, "geojson"), { credentials: "same-origin" }).then((r) => r.json());
      if (collection?.features?.length) {
        ids[1] = store.addGeoJsonLayer(`Changed areas · ${a.label ?? "comparison"}`, collection);
        useAppStore.getState().setLayerStyle(ids[1], CHANGE_POLYGON_STYLE);
      }
    }
    // Cloud and snow outlines of each picture, as in the review viewer: all in one "Preprocess" group (off at first), so the panel reads
    // Change, Preprocess (Cloud after, Cloud before, Snow after, Snow before). Snow is added first so cloud ends up above it.
    const preprocess: string[] = [];
    for (const [kind, word, style] of [["snow", "Snow", SNOW_LAYER_STYLE], ["cloud", "Cloud", CLOUD_LAYER_STYLE]] as const) {
      const file = kind === "snow" ? "snow_geojson" : "cloud_geojson";
      if (!files[file]) continue;
      try {
        const collection = await fetch(analysisFileUrl(a.analysis_id, file), { credentials: "same-origin" }).then((r) => r.json());
        for (const side of ["before", "after"] as const) {
          const features = (collection?.features ?? []).filter((f: { properties?: Record<string, unknown> }) => f.properties?.[`${kind}_side`] === side);
          if (!features.length) continue;
          const id = useAppStore.getState().addGeoJsonLayer(`${word} ${side} · ${(side === "before" ? a.stats.before_date : a.stats.after_date) ?? "date unavailable"}`, { type: "FeatureCollection", features });
          useAppStore.getState().setLayerStyle(id, style);
          applyCloudDefaults(id);
          preprocess.push(id);
        }
      } catch {
        /* an outline that cannot be read is just not drawn; the change itself is still shown */
      }
    }
    groupPreprocessLayers(preprocess);
    moveLayersToTop([ids[0], ids[1]]);
    return Boolean(ids[0] || ids[1]);
  } catch {
    return false;                      // the pictures are still available from the comparison's own list
  }
}
