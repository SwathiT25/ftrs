import { OSM_STANDARD_BASEMAP_SENTINEL } from "@geoint/core";
import type { GeoIntAppAPI, GeoIntPlugin } from "../types";

export const osmBasemapPlugin: GeoIntPlugin = {
  id: "osm-basemap",
  name: "OpenStreetMap Basemap",
  version: "0.1.0",
  activate: (app: GeoIntAppAPI) => {
    // Same source as the main basemap picker: the deployment's OSM server (light PNG tiles), or public OSM tiles when none is configured.
    app.setBasemap(OSM_STANDARD_BASEMAP_SENTINEL);
  },
  deactivate: () => {
    /* basemap remains until user changes it */
  },
};
