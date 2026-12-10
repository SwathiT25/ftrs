import type maplibregl from "maplibre-gl";

/**
 * A fixed, always-on India state-boundary reference overlay -- not a user-toggleable `GeoIntLayer`, so it bypasses the usual
 * store-driven layer-sync path (see `MapController.syncLayers`) the same way the attribution control and globe popup occlusion
 * do: it is map furniture, not project data.
 *
 * The boundary is customer data, served by the active customer's backend (full resolution, nothing simplified). A deployment
 * without a customer module has no boundary: nothing is drawn and nothing is requested. The customer registers its URL with
 * `setIndiaBoundaryUrl` before the map is created.
 */
const INDIA_BOUNDARY_SOURCE_ID = "india-boundary";
const INDIA_BOUNDARY_LAYER_ID = "india-boundary-line";
let indiaBoundaryUrl: string | null = null;
let indiaBoundaryVisible = true;

export function setIndiaBoundaryUrl(url: string | null): void {
  indiaBoundaryUrl = url;
}

export function setIndiaBoundaryVisible(map: maplibregl.Map | null | undefined, visible: boolean): void {
  indiaBoundaryVisible = visible;
  if (!map || !map.getStyle()) return;
  if (map.getLayer(INDIA_BOUNDARY_LAYER_ID)) {
    map.setLayoutProperty(INDIA_BOUNDARY_LAYER_ID, "visibility", visible ? "visible" : "none");
  }
}

/**
 * Adds the India boundary source/layer if missing. Idempotent, so it is safe
 * to call from both the initial `load` handler and every subsequent
 * `style.load` (a basemap switch replaces the whole style, which drops any
 * source/layer not re-added afterward).
 */
export function ensureIndiaBoundaryLayer(map: maplibregl.Map): void {
  if (!indiaBoundaryUrl) return;
  if (!map.getSource(INDIA_BOUNDARY_SOURCE_ID)) {
    map.addSource(INDIA_BOUNDARY_SOURCE_ID, {
      type: "geojson",
      data: indiaBoundaryUrl,
      tolerance: 0.5,
      maxzoom: 14,
    });
  }
  if (!map.getLayer(INDIA_BOUNDARY_LAYER_ID)) {
    map.addLayer({
      id: INDIA_BOUNDARY_LAYER_ID,
      type: "line",
      source: INDIA_BOUNDARY_SOURCE_ID,
      layout: {
        "line-join": "round",
        "line-cap": "round",
        visibility: indiaBoundaryVisible ? "visible" : "none",
      },
      paint: {
        "line-color": "#ff7800",
        "line-width": 2,
        "line-opacity": 0.85,
      },
    });
  } else {
    map.setLayoutProperty(INDIA_BOUNDARY_LAYER_ID, "visibility", indiaBoundaryVisible ? "visible" : "none");
  }
}
