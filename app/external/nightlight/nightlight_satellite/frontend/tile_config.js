/* Single source for the local TileServer GL endpoint (port 8091). Styles used as-is: dark-preview, basic-preview (OSM Carto). */
window.NL_TILES = (function () {
  const host = (window.location && window.location.hostname) || "localhost";
  const base = `${window.location.protocol === "https:" ? "https:" : "http:"}//${host}:8091/styles`;
  const geocode = `${window.location.protocol === "https:" ? "https:" : "http:"}//${host}:8092/search`;
  return { geocode, base, url: (style) => `${base}/${style}/{z}/{x}/{y}.png`, osm: `${base}/basic-preview/{z}/{x}/{y}.png`, attribution: "© OpenStreetMap contributors" };
})();
