import type { GeoIntAppAPI, GeoIntMapControlPosition, GeoIntPlugin } from "../types";

let layerControlPosition: GeoIntMapControlPosition = "top-right";

/**
 * Controls the on-map basemap-selector button (a quick-access shortcut for
 * swapping the basemap, opening the same picker the sidebar Layer panel's
 * "Background" row does) -- see BasemapSelectorControl in @geoint/map.
 * Retains its original id/control-key ("maplibre-layer-control"/
 * "layer-control") for backward compatibility with saved projects that
 * reference either string, even though the on-map control it manages is no
 * longer the vendor `maplibre-gl-layer-control` layer list it's named after.
 */
export const maplibreLayerControlPlugin: GeoIntPlugin = {
  id: "maplibre-layer-control",
  name: "Basemap Selector",
  version: "0.16.0",
  activeByDefault: true,
  activate: (app: GeoIntAppAPI) => app.setBuiltInMapControlVisible("layer-control", true),
  deactivate: (app: GeoIntAppAPI) => {
    app.setBuiltInMapControlVisible("layer-control", false);
  },
  getMapControlPosition: () => layerControlPosition,
  setMapControlPosition: (app: GeoIntAppAPI, position: GeoIntMapControlPosition) => {
    layerControlPosition = position;
    return app.setBuiltInMapControlPosition("layer-control", position);
  },
};
