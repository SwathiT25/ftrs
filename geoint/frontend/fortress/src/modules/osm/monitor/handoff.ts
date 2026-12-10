/** Moving between the two places the OSM monitor lives: the map (looking at changes) and Administration (running it). Administration is a separate page, so the wish to open the map panel
 *  is kept in sessionStorage across the page load; the map screen reads it once and opens the panel. */
export const PANEL_ID = "osm-monitor";

/** Go to the map with the OSM monitor panel open (and the table, on `tab`, when asked). */
export function openOnMap(opts: { area?: string; tab?: "changes" | "changesets" | "editors" | "compare" | "areas" } = {}): void {
  try { sessionStorage.setItem("geoint.openRailPanel", PANEL_ID); sessionStorage.setItem("osm-open", JSON.stringify(opts)); } catch { /* the map still opens, just without the panel */ }
  window.location.assign("/");
}

/** Go to Administration -> OSM operations. */
export const openOperations = (): void => window.location.assign("/admin/osm");
