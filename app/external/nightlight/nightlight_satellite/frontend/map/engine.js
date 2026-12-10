/* Map engine switch. Default is MapLibre (verified by e2e/*.mjs); Leaflet remains as a fallback until the shim is removed.
 *   ?engine=maplibre  -> window.L is replaced by the Leaflet-compatible layer running on MapLibre GL (map/leaflet_on_maplibre.js)
 *   ?engine=leaflet   -> original Leaflet
 * The choice is remembered in localStorage ("nl_engine"). */
(function () {
  var q = /[?&]engine=(maplibre|leaflet)/.exec(location.search), pick = q && q[1], saved = null;
  try { if (pick) localStorage.setItem("nl_engine", pick); saved = localStorage.getItem("nl_engine"); } catch (e) { /* storage blocked */ }
  var engine = pick || (saved === "leaflet" ? "leaflet" : "maplibre");
  window.NL_ENGINE = engine;
  if (engine === "maplibre") { window.Lleaflet = window.L; document.write('<script src="map/leaflet_on_maplibre.js?v=7"><\/script>'); }
})();
