/* Place search for the map (Fortress-style top-right control). Offline: queries the local GeoNames gazetteer served next to the
 * TileServer (window.NL_TILES.geocode, port 8092). Selecting a result flies the map there and drops a temporary pin. */
(function () {
  "use strict";
  const $ = (id) => document.getElementById(id);
  const btn = $("mapSearchBtn"), panel = $("mapSearchPanel"), input = $("mapSearchInput"), list = $("mapSearchResults");
  if (!btn || !panel || !input || !list) return;
  const ENDPOINT = (window.NL_TILES && window.NL_TILES.geocode) || "";
  // Zoom (Leaflet scale) by GeoNames feature class: a searched place is shown close up. Country -> 6, admin1 -> 8, admin2/3 -> 10, populated place -> 12, else 13.
  const zoomFor = (t) => (/^PCL/.test(t) ? 6 : t === "ADM1" ? 8 : /^ADM[23]/.test(t) ? 10 : /^PPL/.test(t) ? 12 : 13);
  const mlMap = () => { const m = window.worldMapState && window.worldMapState.map; return m && m._m ? m._m : null; };
  let timer = 0, token = 0, items = [], active = -1, pin = null, home = null;   // home = where the map was before the first search jump

  const open = (v) => {
    panel.hidden = !v; btn.setAttribute("aria-expanded", String(v));
    if (v) { input.focus(); input.select(); } else { list.replaceChildren(); items = []; active = -1; }
  };
  const msg = (text) => { const li = document.createElement("li"); li.className = "msg"; li.textContent = text; list.replaceChildren(li); };
  const render = () => {
    list.replaceChildren(...items.map((r, i) => {
      const li = document.createElement("li"); li.setAttribute("role", "option"); li.dataset.i = i; if (i === active) li.className = "active";
      const a = document.createElement("span"); a.textContent = r.display_name; const b = document.createElement("small"); b.textContent = r.type || "";
      li.append(a, b); return li;
    }));
  };
  const go = (r) => {
    const map = window.worldMapState && window.worldMapState.map, ml = window.maplibregl, m = mlMap();
    const lat = Number(r.lat), lng = Number(r.lon);
    if (!map || !Number.isFinite(lat) || !Number.isFinite(lng)) return;
    if (!home) { const c = map.getCenter(); home = { lat: c.lat, lng: c.lng, zoom: map.getZoom() }; }
    map.setView([lat, lng], zoomFor(r.type));
    if (m && ml) {
      if (pin) pin.remove();
      const el = document.createElement("div"); el.className = "map-search-pin"; el.title = r.display_name;
      pin = new ml.Marker({ element: el }).setLngLat([lng, lat]).addTo(m);
    }
    input.value = r.display_name; open(false);
  };
  // The search box is emptied: remove the pin and go back to where the map was before the search.
  const clearSearch = () => {
    if (pin) { pin.remove(); pin = null; }
    const map = window.worldMapState && window.worldMapState.map;
    if (home && map) { map.setView([home.lat, home.lng], home.zoom, { animate: true }); }
    home = null;
  };
  const search = async (q) => {
    const my = ++token;
    if (!q) clearSearch();
    if (q.length < 2) { list.replaceChildren(); items = []; return; }
    msg("Searching…");
    try {
      const res = await fetch(`${ENDPOINT}?q=${encodeURIComponent(q)}&format=json&limit=6`);
      if (!res.ok) throw new Error(String(res.status));
      const data = await res.json();
      if (my !== token) return;
      items = Array.isArray(data) ? data : []; active = items.length ? 0 : -1;
      if (items.length) render(); else msg("No places found");
    } catch (e) { if (my === token) msg("Search unavailable (gazetteer offline)"); }
  };

  btn.addEventListener("click", () => open(panel.hidden));
  input.addEventListener("input", () => { clearTimeout(timer); timer = setTimeout(() => search(input.value.trim()), 250); });
  input.addEventListener("keydown", (e) => {
    if (e.key === "Escape") { open(false); btn.focus(); }
    else if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      if (!items.length) return; e.preventDefault();
      active = (active + (e.key === "ArrowDown" ? 1 : -1) + items.length) % items.length; render();
    } else if (e.key === "Enter") { e.preventDefault(); if (items[active]) go(items[active]); else search(input.value.trim()); }
  });
  list.addEventListener("click", (e) => { const li = e.target.closest("li[data-i]"); if (li) go(items[Number(li.dataset.i)]); });
  document.addEventListener("mousedown", (e) => { if (!panel.hidden && !$("mapSearchWrap").contains(e.target)) open(false); });
})();
