/* S2 grid UI. Leaflet draws; the server decides the S2 level from the zoom and does all the
   aggregation, so this file only has to ask for the current viewport and paint the answer. */

import { areaChart, divergingBars, stackedColumns, baselineLine, rankBars, decayChart, VIZ, fmt }
  from "/charts.js";
import "/dock.js";

const COLORS = { green: "#2ea86a", yellow: "#e3b23c", red: "#e0483c" };
const REGION_COLOR = "#b083ff";   // matches --region in style.css -- the alert-region highlight

// --- alert region selection: the set of grid cells (one S2 level) a new alert rule will
// watch, picked by clicking cells on the map while regionSelecting is on (see the bell panel's
// "select grid cells" toggle in the alert section below). Module-level so draw() can read it
// on every redraw, same pattern as selectedMarker/selectedCellLayer.
let regionSelecting = false;
let regionTokens = new Set();
let regionLevel = null;
// token -> its four corners (from the actual Leaflet polygon clicked, so this works whether the
// click came from gridLayer or fullGridLayer) -- kept only so a saved rule can send its region's
// bounding box to the server (see regionBBox()/alertSave), letting the rule list pan to and
// highlight it later without decoding cell_tokens back to geometry.
let regionCellCorners = new Map();

function regionBBox() {
  if (!regionCellCorners.size) return null;
  let n = -90, s = 90, e = -180, w = 180;
  for (const corners of regionCellCorners.values()) {
    for (const { lat, lng } of corners) {
      n = Math.max(n, lat); s = Math.min(s, lat);
      e = Math.max(e, lng); w = Math.min(w, lng);
    }
  }
  return { n, s, e, w };
}
// "event" watches its region for new matching events (the original design); "tier" watches the
// same kind of hand-picked region (whatever S2 level the user was zoomed to when picking, same
// as event mode -- no forced level) for a day-severity colour worsening instead.
let alertType = "event";
// CAMEO quad class, the ordered cooperation -> conflict scale.
const QUAD_LABELS = { 1: "verbal coop.", 2: "material coop.", 3: "verbal conflict",
                      4: "material conflict" };
const $ = (id) => document.getElementById(id);

const map = L.map("map", {
  minZoom: 2,
  maxZoom: 15,
  zoomControl: true,
  worldCopyJump: true,
  preferCanvas: true,           // thousands of circles: canvas, not one SVG node each
  maxBounds: [[-89, -200], [89, 200]],
  maxBoundsViscosity: 0.6,
}).setView([20, 10], 2);

// Added to the map before gridLayer so it stacks underneath: while picking an alert region
// (regionSelecting) this holds every S2 cell tiling the viewport, empty ones included --
// gridLayer's own cells (data-driven, only where an event landed) draw on top of it for the
// ones that overlap. See loadFullGrid()/api_grid.
const fullGridLayer = L.layerGroup().addTo(map);
const gridLayer = L.layerGroup().addTo(map);
const cellLabelLayer = L.layerGroup().addTo(map);
const pointLayer = L.layerGroup().addTo(map);
// On top of everything else: a saved alert rule's own cells, drawn temporarily when its card
// is clicked in the bell panel (see showRuleOnMap()). Cleared on the next click, or when
// nothing is expanded. A real Leaflet pane, not just "added last" -- fitBounds() re-triggers
// map/grid loads for the new viewport, and *those* polygons get added to the DOM after this
// one, which would otherwise paint right over the highlight. A pane's z-index wins regardless
// of insertion order.
map.createPane("ruleHighlight");
map.getPane("ruleHighlight").style.zIndex = 650;   // above the default overlayPane (400)
const ruleHighlightLayer = L.layerGroup().addTo(map);
window.map = map;                     // handy in the console; the module scope hides it otherwise
window.pointLayer = pointLayer;
window.gridLayer = gridLayer;

// Levels 3-8: cells cover enough ground that a dot per location is just clutter on top of the
// grid -- a count label carries the same "how much is here" signal without the noise. Dots come
// back at level 9+, where cells are small enough that individual locations are the point.
const LABEL_ONLY_MIN = 3, LABEL_ONLY_MAX = 8;
// Past this level the vendored borders are out of detail (see the tiles comment below) and cells
// are small enough that street context actually helps orient -- so bring OSM-style tiles in
// automatically instead of waiting for a manual toggle.
const AUTO_TILE_LEVEL = 10;

/* Borders instead of tiles: vendored Natural Earth GeoJSON, so the map works with no network
   at all. Countries (admin-0, 50m) are always drawn; states/provinces (admin-1, 10m, simplified
   by prepare_basemap.py) fade in from zoom 5, where country outlines stop being enough to tell
   you where you are. */
const labelLayer = L.layerGroup().addTo(map);
const STATE_ZOOM = 5;
let countryIdx = null, stateIdx = null, stateLayer = null, countryLayer = null;

fetch("/vendor/borders_countries.geojson").then((r) => r.json()).then((geo) => {
  countryIdx = indexLabels(geo, "lbl-country");
  countryLayer = L.geoJSON(geo, {
    style: { color: "#4d5866", weight: 1, fillColor: "#1c232c", fillOpacity: 1 },
    interactive: false,
  }).addTo(map).bringToBack();
  applyTileMode();
  drawLabels();

  // India is this project's region of interest -- its outline stays highlighted at every
  // zoom, independent of the state layer (zoom >= STATE_ZOOM) and the showBorders toggle.
  const india = { type: "FeatureCollection",
                   features: geo.features.filter((f) => f.properties.n === "India") };
//   L.geoJSON(india, {
//     style: { color: "#e3b23c", weight: 2, fill: false },
//     interactive: false,
//   }
// ).addTo(map).bringToFront();
});


fetch("/vendor/borders_states.geojson").then((r) => r.json()).then((geo) => {
  stateIdx = indexLabels(geo, "lbl-state");
  stateLayer = L.geoJSON(geo, {
    style: { color: "#39424e", weight: 0.6, fill: false, dashArray: "2 3" },
    interactive: false,
  });
  syncStateBorders();
  drawLabels();
});

// Same India state/UT shapes as above, standalone (prepare_basemap.py's india_states.geojson
// output) -- drawn highlighted and always on, same as the India country outline, instead of
// only appearing mixed into the rest of the world's states at zoom >= STATE_ZOOM.
fetch("/vendor/india_boundary.geojson").then((r) => r.json()).then((geo) => {
  L.geoJSON(geo, {
    style: { color: "#1656aa", weight: 1.2, fill: false, },
    interactive: false,
  }).addTo(map).bringToFront();
});

function syncStateBorders() {
  if (!stateLayer) return;
  const want = map.getZoom() >= STATE_ZOOM && $("showBorders").checked;
  if (want && !map.hasLayer(stateLayer)) stateLayer.addTo(map).bringToBack();
  if (!want && map.hasLayer(stateLayer)) map.removeLayer(stateLayer);
}

/* Place names. Every feature carries one, so drawing them all would be 4 500 overlapping words
   -- instead only features whose centre is on screen are labelled, largest first, and each
   label claims a rectangle that later ones may not overlap. Bounds are computed once per file,
   not once per redraw: 4 500 features x every pan is the difference between instant and janky. */

function ringArea(ring) {
  let a = 0;
  for (let i = 0; i < ring.length - 1; i++) {
    const [x1, y1] = ring[i], [x2, y2] = ring[i + 1];
    a += x1 * y2 - x2 * y1;
  }
  return a / 2;
}

/* A point guaranteed to sit ON the polygon's own interior, not just the bbox centre of every
   piece combined -- a state with far-flung exclaves (Puducherry: Kerala/Tamil Nadu x2/Andhra;
   Dadra & Nagar Haveli & Daman & Diu; island groups) has a combined bbox whose centre lands in
   open water or a neighbouring state, nowhere near the state itself (confirmed against the real
   geometry: 6 of 40 India features landed outside their own territory before this fix). Scan a
   horizontal line through the vertical middle of the LARGEST piece (by true polygon area, not
   bbox area, so a large-bbox sliver never wins over a compact real landmass) and take the
   midpoint of its longest inside-span -- works for concave/crescent shapes a plain centroid
   can still land outside on (also confirmed: Dadra & Nagar Haveli's own area-weighted centroid
   still misses, this doesn't). */
function labelPoint(ring) {
  const ys = ring.map((p) => p[1]);
  const y = (Math.min(...ys) + Math.max(...ys)) / 2;
  const xs = [];
  for (let i = 0; i < ring.length - 1; i++) {
    const [x1, y1] = ring[i], [x2, y2] = ring[i + 1];
    if ((y1 > y) !== (y2 > y)) xs.push(x1 + (y - y1) * (x2 - x1) / (y2 - y1));
  }
  xs.sort((a, b) => a - b);
  let bestSpan = -1, bestMid = null;
  for (let i = 0; i + 1 < xs.length; i += 2) {
    const span = xs[i + 1] - xs[i];
    if (span > bestSpan) { bestSpan = span; bestMid = (xs[i] + xs[i + 1]) / 2; }
  }
  return bestMid === null ? null : [bestMid, y];
}

function indexLabels(geo, cls) {
  const out = [];
  for (const f of geo.features) {
    let bestArea = -1, bestRing = null;
    for (const poly of f.geometry.coordinates) {
      const a = Math.abs(ringArea(poly[0]));
      if (a > bestArea) { bestArea = a; bestRing = poly[0]; }
    }
    if (!bestRing) continue;
    const pt = labelPoint(bestRing);
    if (!pt) continue;
    out.push({ name: f.properties.n, cls, size: bestArea, lon: pt[0], lat: pt[1] });
  }
  out.sort((a, b) => b.size - a.size);
  return out;
}

function labelsFor(index, cap, bounds) {
  const out = [];
  for (const l of index) {
    if (bounds.contains([l.lat, l.lon])) out.push(l);
    if (out.length >= cap) break;
  }
  return out;
}

let labelTimer = null;
function drawLabels() {
  clearTimeout(labelTimer);
  labelTimer = setTimeout(reallyDrawLabels, 120);
}

function reallyDrawLabels() {
  labelLayer.clearLayers();
  if (!$("showBorders").checked) return;
  const z = map.getZoom(), bounds = map.getBounds();
  let want = countryIdx ? labelsFor(countryIdx, z <= 3 ? 14 : 24, bounds) : [];
  if (z >= STATE_ZOOM && stateIdx) want = want.concat(labelsFor(stateIdx, 22, bounds));

  const taken = [];
  for (const l of want) {
    const p = map.latLngToContainerPoint([l.lat, l.lon]);
    const w = 4 * l.name.length + 10, h = 15;
    const box = [p.x - w / 2, p.y - h / 2, p.x + w / 2, p.y + h / 2];
    if (taken.some((t) => box[0] < t[2] && box[2] > t[0] && box[1] < t[3] && box[3] > t[1])) {
      continue;
    }
    taken.push(box);
    L.marker([l.lat, l.lon], {
      interactive: false,
      icon: L.divIcon({ className: "maplabel " + l.cls, html: escapeHtml(l.name),
                        iconSize: null }),
    }).addTo(labelLayer);
  }
}

map.on("zoomend moveend", () => { syncStateBorders(); drawLabels(); });
$("showBorders").addEventListener("change", () => { syncStateBorders(); drawLabels(); });

/* Opt-in street tiles (manually via the checkbox, or automatically past AUTO_TILE_LEVEL -- see
   autoTiles() below). Standard OSM raster tiles: no {r} retina variant (OSM's tile server only
   serves 256px tiles), and no dark styling of its own -- unlike CARTO's dark_nolabels basemap
   this used to point at, it's a plain light theme, so land reads lighter than the UI around it.
   Key-free, attribution required (shown bottom-right). */
const tileLayer = L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", {
  maxZoom: 19,
  attribution: "&copy; OpenStreetMap contributors",
});

/* Tiles live in Leaflet's tile pane (z 200) and the borders are an overlay (z 400), so an
   opaque country fill paints straight over the tiles -- land stays flat dark and only the sea,
   which no polygon covers, shows the map underneath. Whenever tiles are on the fill is dropped
   to zero and the outline is brightened, so the tiles are the land and the borders sit on top
   of them. */
function applyTileMode() {
  const on = $("tiles").checked;
  if (countryLayer) {
    countryLayer.setStyle({ fillOpacity: on ? 0 : 1, color: on ? "#7d8a99" : "#4d5866" });
  }
  if (stateLayer) stateLayer.setStyle({ color: on ? "#5d6b7c" : "#39424e" });
}

$("tiles").addEventListener("change", (e) => {
  if (e.target.checked) tileLayer.addTo(map).bringToBack();
  else map.removeLayer(tileLayer);
  applyTileMode();
});

/* Auto-follow the zoom past AUTO_TILE_LEVEL, but only react to actually *crossing* the
   threshold -- not on every redraw at a level that's already past it -- so a manual uncheck
   while zoomed in sticks until the next zoom-out-then-back-in, instead of being fought on the
   very next pan. */
let lastAutoLevel = null;
function autoTiles(level) {
  const wantOn = level >= AUTO_TILE_LEVEL;
  const crossed = lastAutoLevel === null || (lastAutoLevel >= AUTO_TILE_LEVEL) !== wantOn;
  lastAutoLevel = level;
  if (crossed && $("tiles").checked !== wantOn) {
    $("tiles").checked = wantOn;
    $("tiles").dispatchEvent(new Event("change"));
  }
}

/* Cell size readout, bottom-left -- plus, once a cell or dot is clicked, a second line with
   its coordinate. scaleCoordHTML is cleared on every redraw (draw()) so it never survives a
   pan/zoom past whatever it was describing, same lifetime as selectedMarker/selectedCellLayer. */
const scale = L.control({ position: "bottomleft" });
let scaleBaseHTML = "…", scaleCoordHTML = "";
scale.onAdd = function () {
  this._div = L.DomUtil.create("div", "scalebar");
  this._div.innerHTML = scaleBaseHTML;
  return this._div;
};
scale.addTo(map);

function renderScale() {
  scale._div.innerHTML = scaleBaseHTML + (scaleCoordHTML ? `<br>${scaleCoordHTML}` : "");
}

function showCoord(lat, lon) {
  scaleCoordHTML = `coord: <b>${lat.toFixed(4)}, ${lon.toFixed(4)}</b>`;
  renderScale();
}

/* --- filters ---------------------------------------------------------------- */

let META = null;

/* Date + code filters, as one query string. Everything that hits the API goes through here, so
   the map, the code lists, the news panel and the metrics panel can never disagree about what
   is selected. */
function ticked(listId) {
  return [...$(listId).querySelectorAll("input:checked")].map((i) => i.value);
}

function filterParams() {
  const p = new URLSearchParams();
  const roots = ticked("rootList"), codes = ticked("codeList"), countries = ticked("countryList");
  if (roots.length) p.set("roots", roots.join(","));
  if (codes.length) p.set("codes", codes.join(","));
  if (countries.length) p.set("countries", countries.join(","));
  if ($("allDates").checked) p.set("all", "1");
  else if ($("date").value) p.set("date", $("date").value);
  return p;
}

/* A short human sentence for whatever is ticked -- used as the metrics panel's subtitle. */
function selectionLabel() {
  const roots = ticked("rootList"), codes = ticked("codeList"), countries = ticked("countryList");
  const nameOf = (id, v) => {
    const el = $(id).querySelector(`input[value="${v}"]`);
    return el ? el.dataset.name : v;
  };
  let base;
  if (codes.length === 1) base = `${codes[0]} · ${nameOf("codeList", codes[0])}`;
  else if (codes.length > 1) base = `${codes.length} event codes`;
  else if (roots.length === 1) base = `${roots[0]} · ${nameOf("rootList", roots[0])}`;
  else if (roots.length > 1) base = `${roots.length} root codes`;
  else base = "all event types";
  if (countries.length === 1) return `${base} in ${nameOf("countryList", countries[0])}`;
  if (countries.length > 1) return `${base} in ${countries.length} countries`;
  return base;
}

function dateParams() {
  const p = new URLSearchParams();
  if ($("allDates").checked) p.set("all", "1");
  else if ($("date").value) p.set("date", $("date").value);
  return p;
}

fetch("/api/meta").then((r) => r.json()).then((m) => {
  META = m;
  const fmt = (s) => (s ? s.slice(0, 16).replace("T", " ") : "?");
  $("meta").textContent =
    `${m.n_events.toLocaleString()} mappable events · ${fmt(m.t0)} → ${fmt(m.t1)} UTC`;
  // The cuts live in app.py; showing them here keeps the legend honest if they are retuned.
  $("cutGreen").textContent = `w < ${m.tiers.yellow}`;
  $("cutYellow").textContent = `${m.tiers.yellow} – ${m.tiers.red}`;
  $("cutRed").textContent = `w ≥ ${m.tiers.red}`;

  // Default view is the most recent day in the data -- not "today", which in this window is
  // months after the last ingested file.
  const d = $("date");
  d.min = m.date_min;
  d.max = m.date_max;
  d.value = m.date_max;
  updateDateHint();
  loadRoots();
  loadCountries();
});

function updateDateHint() {
  const all = $("allDates").checked;
  $("date").disabled = all;
  $("prevDay").disabled = all;
  $("nextDay").disabled = all;
  $("dateHint").textContent = all
    ? `Whole window, ${META.date_min} → ${META.date_max}`
    : ($("date").value === META.date_max
        ? "Most recent day in the data (ends 09:45 UTC)"
        : `Events detected on ${$("date").value} UTC`);
}

function shiftDay(days) {
  const d = new Date($("date").value + "T00:00:00Z");
  d.setUTCDate(d.getUTCDate() + days);
  const iso = d.toISOString().slice(0, 10);
  if (iso < META.date_min || iso > META.date_max) return;
  $("date").value = iso;
  onDateChange();
}

function onDateChange() {
  updateDateHint();
  loadRoots();          // the per-code counts are day-specific, so the dropdowns reload too
  loadCountries();
  refresh();
}

$("prevDay").addEventListener("click", () => shiftDay(-1));
$("nextDay").addEventListener("click", () => shiftDay(1));
$("date").addEventListener("change", onDateChange);
$("allDates").addEventListener("change", onDateChange);

/* Tick lists. Both are multi-select: nothing ticked means "everything", which is also what an
   empty roots/codes parameter means server-side, so the two agree by construction. */
function renderTicks(listId, items, keep) {
  const box = $(listId);
  box.innerHTML = items.map((it) => `
    <label class="tick">
      <input type="checkbox" value="${it.code}" data-name="${escapeHtml(it.description)}"
             ${keep.includes(it.code) ? "checked" : ""}>
      <span class="tick-code">${it.code}</span>
      <span class="tick-name" title="${escapeHtml(it.description)}">${escapeHtml(it.description)}</span>
      <span class="tick-n">${it.n_events.toLocaleString()}</span>
    </label>`).join("") || '<p class="hint">nothing on this day.</p>';
}

function loadRoots() {
  const keepRoots = ticked("rootList"), keepCodes = ticked("codeList");
  fetch("/api/roots?" + dateParams()).then((r) => r.json()).then((d) => {
    renderTicks("rootList", d.roots, keepRoots);
    loadCodes(keepCodes);
    refresh();
  });
}

function loadCountries() {
  const keep = ticked("countryList");
  fetch("/api/countries?" + dateParams()).then((r) => r.json()).then((d) => {
    renderTicks("countryList", d.countries, keep);
    refresh();
  });
}

/* Only codes that actually occur under the ticked roots on the selected day are offered, so no
   selection can come back as an empty map. */
function loadCodes(keepCodes) {
  const roots = ticked("rootList");
  if (!roots.length) {
    $("codeList").innerHTML = '<p class="hint">tick a root code first.</p>';
    return;
  }
  const p = dateParams();
  p.set("roots", roots.join(","));
  fetch("/api/codes?" + p).then((r) => r.json()).then((d) => {
    if (ticked("rootList").join(",") !== d.roots.join(",")) return;  // a newer tick won the race
    renderTicks("codeList", d.codes, keepCodes || []);
    if ((keepCodes || []).length) refresh();
  });
}

$("rootList").addEventListener("change", () => { loadCodes(ticked("codeList")); refresh(); });
$("codeList").addEventListener("change", refresh);
$("countryList").addEventListener("change", refresh);

const PICK_LIST = { root: "rootList", code: "codeList", country: "countryList" };
for (const btn of document.querySelectorAll(".picks button")) {
  btn.addEventListener("click", () => {
    const which = btn.dataset.all || btn.dataset.none;
    const on = !!btn.dataset.all;
    const list = PICK_LIST[which];
    for (const i of $(list).querySelectorAll("input")) i.checked = on;
    if (which === "root") loadCodes([]);
    refresh();
  });
}

for (const id of ["showGrid", "showPoints", "growOnly"]) {
  $(id).addEventListener("change", refresh);
}

/* --- fetch + draw ------------------------------------------------------------ */

let inflight = null, timer = null, lastData = null;

function refresh() {
  clearTimeout(timer);
  timer = setTimeout(() => {
    load(); renderMetrics();
    if (regionSelecting) loadFullGrid();   // see toggleRegionCell section below
  }, 220);
}

map.on("moveend zoomend", refresh);

function viewport() {
  const b = map.getBounds();
  const p = { n: Math.min(90, b.getNorth()), s: Math.max(-90, b.getSouth()) };
  if (b.getEast() - b.getWest() >= 360) { p.w = -180; p.e = 180; return p; }
  const wrap = (x) => ((((x + 180) % 360) + 360) % 360) - 180;
  p.w = wrap(b.getWest());
  p.e = wrap(b.getEast());
  return p;
}

function load() {
  if (inflight) inflight.abort();
  const ctl = new AbortController();
  inflight = ctl;
  const p = filterParams();
  const v = viewport();
  for (const k in v) p.set(k, v[k].toFixed(4));
  p.set("zoom", Math.round(map.getZoom()));
  $("status").textContent = "loading…";
  fetch("/api/map?" + p.toString(), { signal: ctl.signal })
    .then((r) => r.json())
    .then((d) => { inflight = null; lastData = d; draw(d); })
    .catch((e) => { if (e.name !== "AbortError") $("status").textContent = "error: " + e; });
}

/* A cell touching the antimeridian has corners on both sides of ±180; nudging the western
   ones by +360 keeps the polygon compact instead of smeared across the whole map. */
function polyOf(corners) {
  const lons = corners.map((c) => c[1]);
  if (Math.max(...lons) - Math.min(...lons) > 180) {
    return corners.map(([la, lo]) => [la, lo < 0 ? lo + 360 : lo]);
  }
  return corners;
}

function radiusOf(n) {
  return Math.max(3.5, Math.min(15, 3.5 + 2.6 * Math.log10(n + 1)));
}

/* Plain average of the (already antimeridian-normalised) corners -- close enough to a real
   centroid for the near-square cells this draws, and cheap. */
function polyCenter(rawPoly) {
  const poly = polyOf(rawPoly);
  let lat = 0, lon = 0;
  for (const [la, lo] of poly) { lat += la; lon += lo; }
  lat /= poly.length; lon /= poly.length;
  return [lat, lon > 180 ? lon - 360 : lon];
}

/* Raw (unwrapped) bounds of a cell, in the same w/e convention _bbox_filter already uses --
   sent to the server so the metrics panel can be scoped to exactly this cell. */
function polyBBox(poly) {
  const lats = poly.map(([la]) => la), lons = poly.map(([, lo]) => lo);
  return { n: Math.max(...lats), s: Math.min(...lats), e: Math.max(...lons), w: Math.min(...lons) };
}

function draw(d) {
  gridLayer.clearLayers();
  cellLabelLayer.clearLayers();
  pointLayer.clearLayers();
  selectedMarker = null;      // the marker it pointed at no longer exists
  selectedCellLayer = null;   // ditto for whichever cell polygon was selected
  scaleCoordHTML = "";        // ditto for the coordinate line it was showing
  const growOnly = $("growOnly").checked;
  const labelOnly = d.level >= LABEL_ONLY_MIN && d.level <= LABEL_ONLY_MAX;

  if ($("showGrid").checked || regionSelecting || regionTokens.size) {
    for (const c of d.cells) {
      if (growOnly && !c.growing) continue;
      const col = COLORS[c.tier];
      const inRegion = regionTokens.has(c.token);
      const style = {
        color: inRegion ? REGION_COLOR : col, weight: inRegion ? 3 : (c.growing ? 1.6 : 1),
        opacity: inRegion ? 1 : (c.growing ? 0.85 : 0.55),
        fillColor: col, fillOpacity: 0.65 + 0.70 * Math.min(1, Math.log10(c.n + 1) / 3.5),
      };
      const poly = L.polygon(polyOf(c.poly), style).bindTooltip(
        `<b>S2 ${c.token}</b> · level ${d.level}<br>${c.n.toLocaleString()} events` +
        ` · ${c.n_loc} location${c.n_loc === 1 ? "" : "s"}<br>` +
        `severity ${c.sev.toFixed(2)} (${c.tier}) · growing ${Math.round(c.growth * 100)}%` +
        `<br><i>${regionSelecting ? "click to " + (inRegion ? "remove from" : "add to")
                  + " the alert region" : "click for this cell's stats and events"}</i>`,
        { sticky: true }
      ).addTo(gridLayer);
      poly._origStyle = style;
      poly._cellToken = c.token;   // matched by navigateToCell() when an alert is clicked
      poly.on("click", () => { if (regionSelecting) toggleRegionCell(c, d.level, poly);
                                else onCellClick(c, d.level, poly); });

      if (labelOnly) {
        L.marker(polyCenter(c.poly), {
          interactive: false,
          icon: L.divIcon({ className: "maplabel celllabel", html: fmt(c.n), iconSize: null }),
        }).addTo(cellLabelLayer);
      }
    }
  }

  if ($("showPoints").checked && !labelOnly) {
    for (const pt of d.points) {
      if (growOnly && !pt.growing) continue;
      const col = COLORS[pt.tier];
      const r = radiusOf(pt.n);
      // Growing -> a wider translucent halo behind the dot. Same colour, so severity still
      // reads first and growth is the second, quieter signal.
      if (pt.growing) {
        L.circleMarker([pt.lat, pt.lon], {
          radius: r * 2.2, color: col, weight: 1, opacity: 0.45,
          fillColor: col, fillOpacity: 0.16, interactive: false,
        }).addTo(pointLayer);
      }
      const dot = L.circleMarker([pt.lat, pt.lon], {
        radius: r, color: "#0b0f14", weight: 1,
        fillColor: col, fillOpacity: 0.92,
      });
      dot.on("click", () => showEvents(pt, dot)).addTo(pointLayer);
    }
  }

  autoTiles(d.level);

  scaleBaseHTML =
    `S2 level <b>${d.level}</b> · cell ≈ <b>${d.cell_km} km</b> · ${d.cells.length} cells`;
  renderScale();
  $("status").textContent =
    `${d.n_events.toLocaleString()} events · ${d.n_locations.toLocaleString()} locations` +
    (d.truncated ? ` (${d.points.length} drawn)` : "") + ` · ${d.ms} ms`;
}

/* --- click-through ----------------------------------------------------------- */

let selectedMarker = null;
let selectedCellLayer = null;

/* The bbox + token/level a clicked cell is scoped by -- every endpoint that can narrow to a
   cell (series, events, news) takes the same four params, so this is the one place that knows
   their names. */
function setCellParams(p, cell, level, bbox) {
  p.set("cn", bbox.n); p.set("cs", bbox.s); p.set("ce", bbox.e); p.set("cw", bbox.w);
  p.set("ctoken", cell.token); p.set("clevel", level);
  return p;
}

/* Clicking a dot: ring it on the map, list its events, and pull the coverage behind them into
   the news panel at the bottom of the sidebar. Clicking one event in the list narrows the news
   to that single event. */
function showEvents(pt, marker) {
  if (selectedMarker) selectedMarker.setStyle({ color: "#0b0f14", weight: 1 });
  selectedMarker = marker;
  if (marker) marker.setStyle({ color: "#ffffff", weight: 2.5 });
  if (selectedCellLayer) { selectedCellLayer.setStyle(selectedCellLayer._origStyle); selectedCellLayer = null; }
  showCoord(pt.lat, pt.lon);

  const panel = $("panel");
  panel.innerHTML = `<h3>${escapeHtml(pt.place)}</h3>
    <p class="where">${pt.lat.toFixed(4)}, ${pt.lon.toFixed(4)} · ${pt.n.toLocaleString()}
    event${pt.n === 1 ? "" : "s"} · severity ${pt.sev.toFixed(2)}
    ${pt.growing ? '<span class="tag growing">growing</span>' : ""}</p>
    <p class="hint">loading events…</p>`;
  const p = filterParams();
  p.set("lat", pt.lat);
  p.set("lon", pt.lon);
  // Follows the metrics panel's own duration (see the spans handler, below, which re-calls
  // this whole function on a span change) rather than staying pinned to the single day this
  // dot happened to be clicked on.
  if (!$("allDates").checked) p.set("span", mxSpan);

  showNews(p, `${escapeHtml(pt.place)} · all ${pt.n.toLocaleString()} ` +
              `event${pt.n === 1 ? "" : "s"} here`);
  setMode({ kind: "location", pt });        // the right-hand panel follows the map selection

  fetch("/api/events?" + p.toString())
    .then((r) => r.json())
    .then((d) => {
      const rows = d.events.map((e, i) => `
        <div class="ev" data-gid="${e.globaleventid}" data-i="${i}" tabindex="0">
          <div class="top">
            <span class="dot" style="background:${COLORS[e.tier]}"></span>
            <span class="code">${e.eventcode}</span>
            <span>${escapeHtml(e.description || "")}</span>
          </div>
          <div class="facts">
            ${(e.dateadded_ts || "").slice(0, 16).replace("T", " ")} ·
            tone ${(e.tone_mean ?? 0).toFixed(1)} ·
            ${e.n_mentions} mention${e.n_mentions === 1 ? "" : "s"}
            ${e.decay_state === "growing" ? ' · <span class="tag growing">growing</span>' : ""}
            ${e.cas_kill ? ` · killed ${e.cas_kill}` : ""}
            ${e.cas_wound ? ` · wounded ${e.cas_wound}` : ""}
            ${actorLine(e)}
          </div>
        </div>`).join("");
      panel.innerHTML = panel.innerHTML.replace(
        '<p class="hint">loading events…</p>',
        rows || '<p class="hint">no events matched.</p>'
      );
      for (const el of panel.querySelectorAll(".ev")) {
        const pick = () => {
          for (const o of panel.querySelectorAll(".ev")) o.classList.remove("sel");
          el.classList.add("sel");
          const e = d.events[+el.dataset.i];
          showNews(new URLSearchParams({ gid: el.dataset.gid }),
                   `${e.eventcode} · ${e.description || "event"} — ${escapeHtml(pt.place)}`);
          setMode({ kind: "event", gid: el.dataset.gid, from: mxMode });
        };
        el.addEventListener("click", pick);
        el.addEventListener("keydown", (ev) => { if (ev.key === "Enter") pick(); });
      }
    });
}

/* Clicking a grid cell: the same click-through as a dot (ring it, list its events, pull their
   coverage into the news panel) but scoped to every location inside the cell rather than one
   coordinate, and it drives the right-hand metrics panel too (setMode "cell") -- one click gets
   you the stats, the graph and the URLs together. */
function onCellClick(cell, level, layer) {
  if (selectedMarker) { selectedMarker.setStyle({ color: "#0b0f14", weight: 1 }); selectedMarker = null; }
  if (selectedCellLayer) selectedCellLayer.setStyle(selectedCellLayer._origStyle);
  selectedCellLayer = layer;
  layer.setStyle({ color: "#ffffff", weight: 2.5, opacity: 1 });
  const [ccLat, ccLon] = polyCenter(cell.poly);
  showCoord(ccLat, ccLon);

  const bbox = polyBBox(cell.poly);
  const panel = $("panel");
  panel.innerHTML = `<h3>S2 cell ${cell.token}</h3>
    <p class="where">level ${level} · ${cell.n_loc.toLocaleString()}
    location${cell.n_loc === 1 ? "" : "s"} · ${cell.n.toLocaleString()}
    event${cell.n === 1 ? "" : "s"} · severity ${cell.sev.toFixed(2)}
    ${cell.growing ? '<span class="tag growing">growing</span>' : ""}</p>
    <p class="hint">loading events…</p>`;
  const p = setCellParams(filterParams(), cell, level, bbox);
  // See showEvents()'s identical line -- follows the metrics panel's own duration instead of
  // staying pinned to the single day this cell happened to be clicked on.
  if (!$("allDates").checked) p.set("span", mxSpan);

  showNews(p, `S2 cell ${cell.token} · all ${cell.n.toLocaleString()} ` +
              `event${cell.n === 1 ? "" : "s"} here`);
  setMode({ kind: "cell", cell, level, bbox });   // the right-hand panel follows the map selection

  fetch("/api/events?" + p.toString())
    .then((r) => r.json())
    .then((d) => {
      const rows = d.events.map((e, i) => `
        <div class="ev" data-gid="${e.globaleventid}" data-i="${i}" tabindex="0">
          <div class="top">
            <span class="dot" style="background:${COLORS[e.tier]}"></span>
            <span class="code">${e.eventcode}</span>
            <span>${escapeHtml(e.description || "")}</span>
          </div>
          <div class="facts">
            ${escapeHtml(e.fullname || "")} ·
            ${(e.dateadded_ts || "").slice(0, 16).replace("T", " ")} ·
            tone ${(e.tone_mean ?? 0).toFixed(1)} ·
            ${e.n_mentions} mention${e.n_mentions === 1 ? "" : "s"}
            ${e.decay_state === "growing" ? ' · <span class="tag growing">growing</span>' : ""}
            ${e.cas_kill ? ` · killed ${e.cas_kill}` : ""}
            ${e.cas_wound ? ` · wounded ${e.cas_wound}` : ""}
            ${actorLine(e)}
          </div>
        </div>`).join("");
      panel.innerHTML = panel.innerHTML.replace(
        '<p class="hint">loading events…</p>',
        rows || '<p class="hint">no events matched.</p>'
      );
      for (const el of panel.querySelectorAll(".ev")) {
        const pick = () => {
          for (const o of panel.querySelectorAll(".ev")) o.classList.remove("sel");
          el.classList.add("sel");
          const e = d.events[+el.dataset.i];
          showNews(new URLSearchParams({ gid: el.dataset.gid }),
                   `${e.eventcode} · ${e.description || "event"} — ${escapeHtml(e.fullname || "this cell")}`);
          setMode({ kind: "event", gid: el.dataset.gid, from: mxMode });
        };
        el.addEventListener("click", pick);
        el.addEventListener("keydown", (ev) => { if (ev.key === "Enter") pick(); });
      }
    });
}

/* News panel. Headlines come from GKG page titles joined to the mention URLs; syndicated copies
   of one story are collapsed server-side and shown as a "+N" count. */
function showNews(params, heading) {
  const box = $("news");
  box.innerHTML = `<h2>News</h2><p class="where">${heading}</p>
                   <p class="hint">loading headlines…</p>`;
  box.scrollIntoView({ behavior: "smooth", block: "nearest" });
  fetch("/api/news?" + params.toString())
    .then((r) => r.json())
    .then((d) => {
      if (!d.news.length) {
        box.innerHTML = `<h2>News</h2><p class="where">${heading}</p>
          <p class="hint">no article found for this event in the raw GDELT feed.</p>`;
        return;
      }
      box.innerHTML = `<h2>News</h2><p class="where">${heading}</p>` + d.news.map((a) => `
        <article class="art">
          <a href="${encodeURI(a.url || "#")}" target="_blank" rel="noopener noreferrer">
            ${escapeHtml(a.title || a.url)}
          </a>
          <div class="facts">${escapeHtml(a.source || "")}${a.when ? " · " + a.when : ""}${
            a.n_copies > 1 ? ` · +${a.n_copies} syndicated` : ""}</div>
        </article>`).join("");
    });
}

/* Actors are CAMEO/TABARI dictionary labels, and either side can be blank (D-006), so the
   arrow only appears when there are in fact two of them. */
function actorLine(e) {
  const a = [e.actor1code, e.actor2code].filter(Boolean).map(escapeHtml);
  return a.length ? `<br>${a.join(" → ")}` : "";
}

function escapeHtml(s) {
  return String(s ?? "").replace(/[&<>"']/g,
    (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

/* --- metrics panel ----------------------------------------------------------- */

/* Three modes, in widening focus:
     general  — every event matching the ticked codes (the map's whole selection)
     location — one clicked dot: the same series narrowed to that coordinate, plus the frozen
                spec's stored metrics for that geo key
     event    — one clicked event row: its own values and its fitted decay curve
   The timeline selector drives the general and location series; an event's decay curve is its
   own lifetime, so the selector is hidden there. */

const SPAN_CHOICES = [
  ["1d", "today"], ["7d", "1 wk"], ["14d", "2 wk"], ["21d", "3 wk"],
  ["1m", "1 mo"], ["2m", "2 mo"], ["3m", "3 mo"],
];
let mxSpan = "1m";
let mxMode = { kind: "general" };
let mxToken = 0;

$("spans").innerHTML = SPAN_CHOICES.map(([v, l]) =>
  `<button type="button" data-span="${v}"${v === mxSpan ? ' class="on"' : ""}>${l}</button>`
).join("");
$("spans").addEventListener("click", (e) => {
  const b = e.target.closest("button[data-span]");
  if (!b) return;
  mxSpan = b.dataset.span;
  for (const x of $("spans").children) x.classList.toggle("on", x === b);
  renderMetrics();
  // The events list + news panel read mxSpan too (see showEvents()/onCellClick()'s `span`
  // param) but only refetch when re-run, so a duration change has to explicitly re-trigger
  // whichever one is currently selected -- otherwise they'd stay pinned to whatever window was
  // in effect the moment the dot/cell was first clicked. Re-running is safe: both functions
  // only re-apply the same marker/layer styling and rebuild the same panel, not a new selection.
  if (mxMode.kind === "location") showEvents(mxMode.pt, selectedMarker);
  else if (mxMode.kind === "cell") onCellClick(mxMode.cell, mxMode.level, selectedCellLayer);
});

$("mxBack").addEventListener("click", () => {
  if (mxMode.kind === "event" && mxMode.from) setMode(mxMode.from);
  else setMode({ kind: "general" });
});

function setMode(m) { mxMode = m; renderMetrics(); }

/* `desc` is a one-line "what this is measuring" explanation, shown as a native title="" tooltip
   on hover (the dotted underline on the label is the visual cue that one exists) -- the full
   version of each lives in METRICS.md for anyone who wants more than a hover's worth. */
function tile(label, value, note, cls, desc) {
  return `<div class="tile ${cls || ""}">
          <span class="t-label"${desc ? ` title="${escapeHtml(desc)}"` : ""}>${label}</span>
          <span class="t-value">${value}</span>
          ${note ? `<span class="t-note">${note}</span>` : ""}</div>`;
}

function statRows(pairs) {
  return `<table class="stat"><tbody>${pairs.map(([k, v, note, desc]) =>
    `<tr><th${desc ? ` title="${escapeHtml(desc)}"` : ""}>${k}</th>` +
    `<td>${v}${note ? ` <span class="t-note">${note}</span>` : ""}</td></tr>`
  ).join("")}</tbody></table>`;
}

function num(v, d = 2) {
  return v === null || v === undefined ? "–" : fmt(typeof v === "string" ? +v : v, d);
}

function pct(v) { return v === null || v === undefined ? "–" : (100 * v).toFixed(1) + "%"; }

function renderMetrics() {
  const token = ++mxToken;
  $("mxBack").hidden = mxMode.kind === "general";
  $("spans").hidden = mxMode.kind === "event";
  if (mxMode.kind === "event") return renderEventMetrics(token);
  const isLoc = mxMode.kind === "location";
  const isCell = mxMode.kind === "cell";

  $("mxTitle").textContent = isLoc ? mxMode.pt.place
    : isCell ? `S2 cell ${mxMode.cell.token}`
    : "Selection metrics";
  // The map shows one day; the graphs show the window ending on that day. Saying so here is
  // the difference between "the panel disagrees with the map" and "the panel has a timeline".
  const anchor = $("allDates").checked ? META.date_max : ($("date").value || META.date_max);
  const spanLabel = (SPAN_CHOICES.find(([v]) => v === mxSpan) || [0, mxSpan])[1];
  $("mxScope").textContent =
    `${selectionLabel()} · ${spanLabel} to ${anchor}` +
    (isLoc ? " · this location"
     : isCell ? ` · this grid cell · level ${mxMode.level} · `
                 + `${mxMode.cell.n_loc.toLocaleString()} location${mxMode.cell.n_loc === 1 ? "" : "s"}`
     : "");

  const p = filterParams();
  p.delete("all");                       // the graphs carry their own window; see api_series
  p.set("span", mxSpan);
  if (!$("allDates").checked && $("date").value) p.set("date", $("date").value);
  if (isLoc) { p.set("lat", mxMode.pt.lat); p.set("lon", mxMode.pt.lon); }
  if (isCell) setCellParams(p, mxMode.cell, mxMode.level, mxMode.bbox);

  $("mxTiles").innerHTML = '<p class="hint">loading metrics…</p>';
  $("mxCharts").innerHTML = "";
  $("mxStatic").innerHTML = "";

  fetch("/api/series?" + p).then((r) => r.json()).then((d) => {
    if (token !== mxToken) return;
    drawSeries(d);
    if (isLoc) return loadLocationStatics(token);
    $("mxStatic").innerHTML = statRows([
      ["Window", `${d.days} days to ${$("date").value || META.date_max}`, "",
       "The graph span selected above, always ending on the selected calendar day."],
      ["Bucket", d.bucket, "",
       "Time resolution of the charts -- hourly for short spans, daily for longer ones, so the "
       + "point count stays readable."],
      ["Quiet buckets", `${d.summary.n_quiet_buckets} of ${d.summary.n_buckets}`, "",
       "Buckets in this window with zero matching events."],
      ["Peak bucket", d.summary.peak_bucket ? d.summary.peak_bucket.replace("T", " ") : "–", "",
       "The single busiest bucket in this window, by event count."],
    ]) + (isCell
      ? `<p class="hint">Scoped to this S2 cell's bounding box, on the selected day: ` +
        `${fmt(mxMode.cell.n)} events across ${mxMode.cell.n_loc.toLocaleString()} ` +
        `location${mxMode.cell.n_loc === 1 ? "" : "s"}, mean severity ` +
        `${mxMode.cell.sev.toFixed(2)} (${mxMode.cell.tier}).</p>`
      : `<p class="hint">Per-location stored metrics (harm score, half-life, tone z-score,
          anomaly buckets) live at the geo-key grain — click a dot to see them.</p>`);
    // The stored table is per-location, not per-cell -- only unambiguous (and only fetched)
    // when the cell narrows down to exactly one place *on the selected day*. d.cell_locs is
    // all-time for this cell (no date filter, see _cell_locations on the server), so it's
    // intersected with lastData.points -- the same day-scoped set "Busiest locations" above
    // uses -- rather than compared on its own, which would almost never come out to 1 for any
    // cell with more than a handful of history.
    if (isCell && d.cell_locs && lastData) {
      const exact = new Set(d.cell_locs.map(([la, lo]) => `${la},${lo}`));
      const cellPts = lastData.points.filter((pp) => exact.has(`${pp.lat},${pp.lon}`));
      if (cellPts.length === 1) {
        fetchLocationStaticsHTML(token, cellPts[0].lat, cellPts[0].lon).then((html) => {
          if (token !== mxToken || !html) return;
          $("mxStatic").innerHTML += html;
        });
      }
    }
  });
}

function drawSeries(d) {
  const s = d.summary, b = d.buckets;
  const tierTotal = s.green + s.yellow + s.red || 1;
  $("mxTiles").innerHTML = [
    tile("Events", fmt(s.n_events), `${fmt(s.n_mentions)} mentions`, null,
         "Distinct GDELT events matching the current filters, date and window."),
    tile("Mean severity", num(s.sev_mean, 2),
         `${Math.round(100 * s.red / tierTotal)}% critical`,
         s.sev_mean >= 0.67 ? "red" : (s.sev_mean >= 0.34 ? "yellow" : "green"),
         "Average per-event harm weight w(e) -- a 0-1 blend of Goldstein scale, quad class and "
         + "casualty readings. Colour bands: green < 0.34, yellow 0.34-0.67, red >= 0.67."),
    tile("Velocity", num(s.vel_mean, 2) + " /h", `peak ${num(s.vel_peak, 1)}/h`, null,
         "Events per hour, averaged over the whole span including empty hours -- comparable "
         + "across different time windows, unlike a raw bucket count."),
    tile("Acceleration", (s.acc_peak > 0 ? "+" : "") + num(s.acc_peak, 1),
         `trough ${num(s.acc_trough, 1)}`, null,
         "Change in velocity between consecutive smoothed buckets. Positive = the arrival rate "
         + "is rising -- still escalating, not just busy."),
    tile("Conflict share", pct(s.conflict_share), `material ${pct(s.material_conflict_share)}`, null,
         "Share of events in CAMEO quad classes 3-4 (verbal + material conflict). \"Material\" "
         + "is the subset that is actual action, not just words."),
    tile("Casualty-flagged", fmt(s.n_cas), "events carrying a reading", null,
         "Events whose source document had a parseable casualty count. Never summed across "
         + "events -- one document is attributed to ~10.6 events on average."),
  ].join("");

  const host = $("mxCharts");
  host.innerHTML = `
    <div class="chart-box" id="cVol"></div>
    <div class="chart-box" id="cAcc"></div>
    <div class="chart-box" id="cSev"></div>
    <div class="chart-box" id="cQuad"></div>
    <div class="chart-box" id="cTone"></div>
    <div class="chart-box" id="cTop"></div>`;

  const bh = d.bucket_hours;
  areaChart($("cVol"), b, {
    key: "n", title: "Events per bucket", sub: `trend · ${d.bucket}`, bucketHours: bh,
    rowHtml: (r) => `<br>${fmt(r.n)} events · ${fmt(r.mentions)} mentions` +
                    `<br>velocity ${fmt(r.vel, 2)}/h`,
  });
  divergingBars($("cAcc"), b, {
    key: "acc", title: "Acceleration", sub: "change in events/hour between buckets",
    bucketHours: bh, unit: "/h²",
  });
  stackedColumns($("cSev"), b, {
    title: "Severity mix", sub: "share of events per bucket", share: true, bucketHours: bh,
    series: [
      { key: "green", label: "Normal", color: VIZ.tierGreen },
      { key: "yellow", label: "Elevated", color: VIZ.tierYellow },
      { key: "red", label: "Critical", color: VIZ.tierRed },
    ],
  });
  stackedColumns($("cQuad"), b, {
    title: "Cooperation ↔ conflict", sub: "CAMEO quad class share", share: true, bucketHours: bh,
    series: [
      { key: "q1", label: "Verbal coop.", color: VIZ.coopVerbal },
      { key: "q2", label: "Material coop.", color: VIZ.coopMaterial },
      { key: "q3", label: "Verbal conflict", color: VIZ.confVerbal },
      { key: "q4", label: "Material conflict", color: VIZ.confMaterial },
    ],
  });
  baselineLine($("cTone"), b, {
    key: "tone", title: "Tone", sub: "mean article tone, 0 = neutral", bucketHours: bh,
  });

  // Top locations comes from the map payload, so it is scoped to what is on screen -- said so
  // in the subtitle rather than implying it is global. In cell mode it's narrowed to d.cell_locs,
  // the exact locations api_series itself resolved the cell to (see _cell_locations on the
  // server) -- not a bbox re-check here, which for a rotated cell would keep a wedge of the
  // neighbouring one too.
  const isCellTop = mxMode.kind === "cell";
  if ((mxMode.kind === "general" || isCellTop) && lastData) {
    const exact = isCellTop && d.cell_locs
      ? new Set(d.cell_locs.map(([la, lo]) => `${la},${lo}`)) : null;
    const pts = exact
      ? lastData.points.filter((p) => exact.has(`${p.lat},${p.lon}`))
      : lastData.points;
    rankBars($("cTop"), pts.slice(0, 8).map((p) => ({
      label: p.place, value: p.n, color: VIZ[p.tier === "red" ? "tierRed"
        : p.tier === "yellow" ? "tierYellow" : "tierGreen"],
    })), { title: "Busiest locations",
           sub: isCellTop ? "in this cell, on the selected day" : "in view, on the selected day" });
  } else {
    $("cTop").remove();
  }
}

/* The stored per-location metrics: the frozen spec as built, over *all* codes at that geo key.
   Labelled as such — they are not filtered by the ticked codes and pretending otherwise would
   be the easiest way to mislead someone with this panel. Shared by location mode, event mode
   (the event's own lat/lon) and cell mode (only when the cell resolves to exactly one location --
   the stored table has nothing to say about a cell of many). */
function locationStaticsHTML(m) {
  return `
      <h3>Stored metrics for this location</h3>
      <p class="hint">filtered_ecv2_prod_metrics.geo_metrics at <code>loc</code> grain, over every event
      code at this place — not narrowed by the ticks above.</p>` + statRows([
      ["Harm score", num(m.harm_score, 2), `tier ${m.severity_tier}`,
       "0-100 composite severity, averaged over every event at this place. Tier A = has "
       + "casualty evidence, Tier B = does not -- never compare scores across tiers."],
      ["Velocity", `${num(m.velocity_mean, 2)}/h`, `peak ${num(m.velocity_peak, 1)}`,
       "Events per hour, averaged over this location's whole observed history."],
      ["Acceleration", `peak ${num(m.acceleration_peak, 2)}`,
       `trough ${num(m.acceleration_trough, 2)}`,
       "Peak and trough change in velocity between smoothed buckets -- needs >= 21 events and "
       + ">= 3 consecutive active buckets to compute at all, else blank."],
      ["Half-life", m.half_life_hours === null ? "–" : `${num(m.half_life_hours, 1)} h`,
       `fit r² ${num(m.fit_r2, 2)} over ${fmt(m.n_events_fitted)} events`,
       "Median hours for mention volume to halve, fit from an exponential decay curve. r² "
       + "shows the fit quality (corpus mean ~0.40) -- treat as an indicator, not a precise number."],
      ["Growing events", fmt(m.n_events_growing),
       `${pct(m.n_events_fitted ? m.n_events_growing / m.n_events_fitted : null)} of fitted`,
       "Events whose fitted decay is still rising rather than fading -- this is what draws the "
       + "halo ring on the map dot."],
      ["Tone", num(m.tone_mean, 2),
       `z latest ${num(m.tone_zscore_latest, 2)} · peak ${num(m.tone_zscore_peak, 2)}`,
       "Mean article tone (negative = more negative coverage), plus the latest/peak z-score "
       + "against this location's own 24-bucket trailing baseline."],
      ["Anomaly buckets", fmt(m.n_anomaly_buckets),
       "", "Hours where |tone z-score| >= 3 -- an unusually sharp shift in coverage tone versus "
       + "this location's own recent history, not versus other places."],
      ["Conflict share", pct(m.conflict_share), `material ${pct(m.material_conflict_share)}`,
       "Share of this location's events in CAMEO quad classes 3-4 (verbal + material conflict)."],
      ["Quad score", num(m.quad_score, 3),
       "", "Net cooperation-vs-conflict lean, from -1 (all verbal cooperation) to "
       + "+1 (all material conflict)."],
    ]);
}

/* Fetches the stored metrics for one lat/lon and resolves to its HTML block, or "" if this
   place has no geo_metrics row (or the request has been superseded). Used by location mode
   directly and appended after the existing panel content in event/cell mode. */
function fetchLocationStaticsHTML(token, lat, lon) {
  const p = new URLSearchParams({ lat, lon });
  return fetch("/api/location?" + p).then((r) => r.json()).then((d) =>
    (token !== mxToken || !d.metrics) ? "" : locationStaticsHTML(d.metrics));
}

function loadLocationStatics(token) {
  fetchLocationStaticsHTML(token, mxMode.pt.lat, mxMode.pt.lon).then((html) => {
    if (token !== mxToken) return;
    $("mxStatic").innerHTML = html;
  });
}

function renderEventMetrics(token) {
  $("mxTitle").textContent = "Event " + mxMode.gid;
  $("mxScope").textContent = "one GDELT event";
  $("mxTiles").innerHTML = '<p class="hint">loading event…</p>';
  $("mxCharts").innerHTML = "";
  $("mxStatic").innerHTML = "";
  fetch("/api/event?gid=" + encodeURIComponent(mxMode.gid)).then((r) => r.json()).then((d) => {
    if (token !== mxToken || !d.event) return;
    const e = d.event;
    $("mxTitle").textContent = `${e.eventcode} · ${e.description || "event"}`;
    $("mxScope").textContent = `${e.fullname} · ${String(e.dateadded_ts).slice(0, 16).replace("T", " ")} UTC`;
    $("mxTiles").innerHTML = [
      tile("Severity w(e)", num(e.sev, 2), e.tier, e.tier,
           "This event's own harm weight, 0-1 -- the same formula behind every severity "
           + "colour on the map, not averaged across any grain."),
      tile("Quad class", `${e.quadclass} · ${QUAD_LABELS[e.quadclass] || "–"}`,
           e.classification_method || "",
           "CAMEO's ordered cooperation-to-conflict category for this event's action, "
           + "1 (verbal cooperation) to 4 (material conflict)."),
      tile("Mentions", fmt(e.n_mentions), `tone ${num(e.tone_mean, 1)}`, null,
           "How many times this event was reported across GDELT's mention stream, and their "
           + "mean article tone."),
      tile("Half-life", e.half_life_hours === null ? "not fitted" : num(e.half_life_hours, 1) + " h",
           e.decay_state || "too few buckets", null,
           "Hours for this event's own mention rate to halve, fit from its individual decay "
           + "curve -- see the chart below for the fit quality."),
    ].join("");
    $("mxCharts").innerHTML = '<div class="chart-box" id="cDecay"></div>';
    decayChart($("cDecay"), d.curve, e,
               { title: "Mentions per hour", sub: e.lambda
                   ? `fitted λ ${(+e.lambda).toFixed(3)}/h · r² ${num(e.fit_r2, 2)} (dashed)`
                   : "no decay fit for this event" });
    $("mxStatic").innerHTML = statRows([
      ["Event id", e.globaleventid, "",
       "GDELT's GlobalEventID -- never repeats, but a re-coded happening can get more than "
       + "one (see collapse ratio on the location card)."],
      ["Root code", `${e.eventrootcode} · ${escapeHtml(e.root_description || "")}`, "",
       "The reclassified thematic root code (13-20 unchanged CAMEO, 21-39 from the rule "
       + "engine) -- not the original CAMEO code."],
      // The classifier's own audit trail: which rule fired and on what signal. Without it the
      // thematic code is an assertion; with it you can judge whether to believe it.
      ["Classified by", e.classification_method || "–",
       e.alt_candidate_root ? `runner-up root ${e.alt_candidate_root}` : "",
       "Which rule fired: topic_match (keyword/theme scoring) or entity_fallback (actor-type "
       + "scoring, only tried when no topic matched)."],
      ["Matched signals", e.matched_signals
        ? escapeHtml(e.matched_signals).replace(/,/g, ", ") : "–", "",
       "The literal keyword or theme tag that drove this classification -- the audit trail "
       + "for why this event landed on this code."],
      ["Actors", [e.actor1code, e.actor2code].filter(Boolean).join(" → ") || "–", "",
       "CAMEO/TABARI dictionary actor codes, not article text -- treat as coarse, not a "
       + "precise entity match."],
      ["Detected", String(e.dateadded_ts).slice(0, 16).replace("T", " ") + " UTC", "",
       "DATEADDED -- when GDELT coded this event. The only reliable time anchor (see Event day)."],
      ["Event day", String(e.event_day).slice(0, 10), "GDELT Day — not the detection date",
       "GDELT's own Day field -- when the article says the event happened, which can be years "
       + "before detection. Never used for filtering in this UI."],
      ["Location", `${e.fullname} (${num(e.lat, 4)}, ${num(e.lon, 4)})`, "",
       "Parsed place name and point coordinates this event was geolocated to."],
      // cas_doc is the source *document identifier* the readings were deduped on (D-003),
      // not a count -- printing it as a number would invent a statistic.
      ["Casualty readings", ["kill", "wound", "arrest", "affect"]
        .map((k) => e["cas_" + k] === null ? null : `${k} ${fmt(e["cas_" + k])}`)
        .filter(Boolean).join(" · ") || "none",
       e.cas_doc ? `<br>from <a href="${encodeURI(e.cas_doc)}" target="_blank"
                    rel="noopener noreferrer">the reporting document</a>` : "",
       "Parsed kill/wound/arrest/affect counts from the reporting document, each capped at a "
       + "plausibility ceiling -- raw GDELT extraction can otherwise return absurd values."],
      ["Decay fit", e.lambda === null ? "not fitted"
        : `λ ${(+e.lambda).toFixed(4)}/h · r² ${num(e.fit_r2, 2)} · ${e.n_buckets} buckets`, "",
       "This event's own fitted exponential decay parameters -- the rate λ and how well the "
       + "curve actually fits (r²)."],
      ["Observation", `${num(e.observation_hours, 1)} h`,
       e.is_censored_24h ? "censored <24 h" : "",
       "Hours between this event's detection and the data horizon -- under 24h means the "
       + "decay fit, if any, hasn't had time to stabilise."],
    ]);
    // Below the event's own fields, the stored per-location metrics for the place it happened
    // at -- same lookup location mode uses, just keyed off the event's own lat/lon instead of
    // a clicked dot.
    fetchLocationStaticsHTML(token, e.lat, e.lon).then((html) => {
      if (token !== mxToken || !html) return;
      $("mxStatic").innerHTML += html;
    });
  });
}

window.addEventListener("resize", () => { clearTimeout(window._mxrs);
  window._mxrs = setTimeout(renderMetrics, 250); });

/* --- alert rules -------------------------------------------------------------- */
/* A rule's scope is whatever is ticked in the country/root/code lists above, plus the set of
   grid cells picked on the map (regionTokens/regionLevel, below) -- nothing ticked in a
   dimension means "any" for it, same convention the map itself uses (filterParams()). No
   separate name field: the rule's name IS its scope description, computed once at creation
   time so there is nothing to type. */

/* Long lists (e.g. every root code ticked via "all") summarise to a count instead of a
   comma list of everything -- both more readable and what actually fixes a card overflowing
   its box, since a 26-item unbroken list has nowhere natural to wrap. */
function codesOrCount(codes, label) {
  if (!codes.length) return null;
  return codes.length <= 3 ? `${label} ${codes.join(", ")}` : `${codes.length} ${label} codes`;
}

function scopeLabel(countries, rootCodes, eventCodes, nCells) {
  const parts = [
    countries.length
      ? (countries.length <= 3 ? `country ${countries.join(", ")}` : `${countries.length} countries`)
      : null,
    codesOrCount(rootCodes, "root"),
    codesOrCount(eventCodes, "event"),
  ].filter(Boolean);
  if (!parts.length) parts.push("any event");
  parts.push(`${nCells} cell${nCells === 1 ? "" : "s"}`);
  return parts.join(" · ");
}

function renderAlertRules(rules) {
  lastAlertRules = rules;
  const box = $("alertRules");
  box.innerHTML = rules.length ? rules.map((r) => `
    <div class="alert-rule ${r.active ? "" : "inactive"}" data-rule="${r.id}">
      <div class="row1">
        <div class="name">${escapeHtml(r.name)}
          ${r.alert_type === "tier" ? '<span class="type-badge">colour</span>' : ""}</div>
        <span class="user-badge">${escapeHtml(r.user_name || "?")}</span>
      </div>
      ${r.id === expandedRuleId ? ruleDetailHTML(r) : ""}
      <div class="actions">
        ${r.alert_type === "tier" ? "" : `<button type="button" data-test="${r.id}">test now</button>`}
        <button type="button" data-del="${r.id}">delete</button>
      </div>
    </div>`).join("") : '<p class="hint">no alert rules yet.</p>';
}

/* Best-effort code -> name: reads it straight off whichever tick list is currently rendered
   (same trick selectionLabel() uses) -- reliable for countries and root codes, which are
   always fully populated, best-effort for event codes, whose list only holds whatever root is
   currently ticked. A rule's own bare code is still shown either way, just without the name. */
function codeName(listId, code) {
  const el = $(listId).querySelector(`input[value="${code}"]`);
  return el ? el.dataset.name : null;
}

let lastAlertRules = [];
let expandedRuleId = null;

function ruleDetailHTML(r) {
  const nCells = `${r.cell_tokens.length} cell${r.cell_tokens.length === 1 ? "" : "s"} `
                 + `at S2 level ${r.cell_level}`;
  if (r.alert_type === "tier") {
    return `<div class="rule-detail">
      <p class="hint">Watches this region's raw severity colour -- not scoped by country, root
        or event code -- and fires on green → yellow or yellow → red.</p>
      <p class="hint">${nCells}</p>
      ${r.bbox_n == null ? '<p class="hint">created before map preview existed -- no highlight.</p>' : ""}
    </div>`;
  }
  const fmt = (listId, codes) => codes.length
    ? codes.map((c) => { const n = codeName(listId, c); return n ? `${c} · ${escapeHtml(n)}` : c; }).join(", ")
    : "any";
  return `<div class="rule-detail">
    <p class="hint">Country: ${fmt("countryList", r.countries)}</p>
    <p class="hint">Root code: ${fmt("rootList", r.root_codes)}</p>
    <p class="hint">Event code: ${r.event_codes.length ? r.event_codes.join(", ") : "any"}</p>
    <p class="hint">${nCells}</p>
    ${r.bbox_n == null ? '<p class="hint">created before map preview existed -- no highlight.</p>' : ""}
  </div>`;
}

/* Pans to and highlights one rule's own cells -- the exact tokens it watches, not a
   re-derivation from country/root/event code, so this is honest even for a rule whose scope
   has since drifted from what those tick lists would now produce. Needs the rule's own
   cell_level (api_grid's `level` override), since that has nothing to do with the map's
   current zoom. Returns false (nothing drawn) for a rule saved before bbox existed. */
function showRuleOnMap(r) {
  ruleHighlightLayer.clearLayers();
  if (r.bbox_n == null) return false;
  map.fitBounds([[r.bbox_s, r.bbox_w], [r.bbox_n, r.bbox_e]], { maxZoom: 13, padding: [40, 40] });
  const p = new URLSearchParams({
    n: r.bbox_n, s: r.bbox_s, e: r.bbox_e, w: r.bbox_w, level: r.cell_level,
  });
  const tokens = new Set(r.cell_tokens);
  fetch("/api/grid?" + p.toString()).then((res) => res.json()).then((d) => {
    if (expandedRuleId !== r.id) return;   // collapsed (or a different rule expanded) meanwhile
    for (const c of d.cells) {
      if (!tokens.has(c.token)) continue;
      L.polygon(polyOf(c.poly), {
        pane: "ruleHighlight",
        color: REGION_COLOR, weight: 3, opacity: 1, fillColor: REGION_COLOR, fillOpacity: 0.28,
      }).addTo(ruleHighlightLayer);
    }
  });
  return true;
}

function loadAlertRules() {
  fetch("/api/alerts/rules").then((r) => r.json()).then((d) => renderAlertRules(d.rules));
}

function loadUsers() {
  fetch("/api/alerts/users").then((r) => r.json()).then((d) => {
    const sel = $("alertUser"), keep = sel.value;
    sel.innerHTML = '<option value="">choose a user…</option>' + d.users.map((u) =>
      `<option value="${u.id}">${escapeHtml(u.name)}${u.email ? ` (${escapeHtml(u.email)})` : ""}</option>`
    ).join("");
    if (keep) sel.value = keep;
    updateAlertSaveEnabled();
  });
}

/* --- alert region selection: pick the grid cells a new rule watches ----------- */
/* "Select grid cells" forces the S2 grid on (even if the user had it off) for the duration of
   picking, same idea as the old auto-tiles behaviour past AUTO_TILE_LEVEL -- restored to
   whatever it was on exit. Clicking a cell while active toggles it in/out of regionTokens
   instead of opening its stats (see draw()'s poly click handler). */
let regionShowGridWasOff = false;

function updateRegionHint() {
  $("regionCount").textContent = regionTokens.size
    ? `${regionTokens.size} cell${regionTokens.size === 1 ? "" : "s"} selected at S2 level ${regionLevel}`
    : (regionSelecting ? "click cells on the map to add them" : "no cells selected yet.");
  updateAlertSaveEnabled();
}

function updateAlertSaveEnabled() {
  $("alertSave").disabled = !(regionTokens.size && $("alertUser").value);
}

/* The complete S2 tiling of the current viewport at the zoom-derived level, empty cells
   included -- unlike gridLayer's own cells (drawn from /api/map, only where an event actually
   landed), so a region can be picked anywhere on the map, not just where there is data. Drawn
   into fullGridLayer, which sits *underneath* gridLayer -- data cells still show their
   severity colour on top; only the gaps between them get this neutral outline. Re-fetched on
   every pan/zoom while regionSelecting (see refresh()), so it always covers what's on screen.
   Same behaviour for both alert types -- a tier rule watches whatever level it was picked at,
   same as an event rule. */
function loadFullGrid() {
  const v = viewport();
  const p = new URLSearchParams();
  for (const k in v) p.set(k, v[k].toFixed(4));
  p.set("zoom", Math.round(map.getZoom()));
  fetch("/api/grid?" + p.toString()).then((r) => r.json()).then((d) => {
    if (!regionSelecting) return;   // toggled off while this request was in flight
    fullGridLayer.clearLayers();
    for (const c of d.cells) {
      const inRegion = regionTokens.has(c.token);
      const style = inRegion
        ? { color: REGION_COLOR, weight: 3, opacity: 1, fillColor: REGION_COLOR, fillOpacity: 0.12 }
        : { color: "#4d5866", weight: 1, opacity: 0.6, fillColor: "#4d5866", fillOpacity: 0.02 };
      const poly = L.polygon(polyOf(c.poly), style).addTo(fullGridLayer);
      poly._origStyle = style;
      poly.on("click", () => toggleRegionCell({ token: c.token }, d.level, poly));
    }
  });
}

function toggleRegionCell(c, level, poly) {
  // A rule watches one S2 level -- if the map's auto-level has moved on since the first pick
  // (zoomed in/out while selecting), starting a new pick at the new level makes more sense
  // than silently mixing levels a matching event could never satisfy both of at once.
  let cleared = false;
  if (regionTokens.size && regionLevel !== level) {
    if (!confirm(`Your selection so far is at S2 level ${regionLevel}. Picking a cell at ` +
                 `level ${level} will clear it and start over here. Continue?`)) return;
    regionTokens.clear();
    regionCellCorners.clear();
    cleared = true;
  }
  regionLevel = level;
  if (regionTokens.has(c.token)) { regionTokens.delete(c.token); regionCellCorners.delete(c.token); }
  else { regionTokens.add(c.token); regionCellCorners.set(c.token, poly.getLatLngs()[0]); }
  poly.setStyle(regionTokens.has(c.token)
    ? { ...poly._origStyle, color: REGION_COLOR, weight: 3, opacity: 1 }
    : poly._origStyle);
  updateRegionHint();
  // Other cells drawn purple from the cleared level are now stale (this click's own poly was
  // just fixed above, but any others -- in either grid layer -- were not touched). A full
  // redraw is the simplest way to resync every polygon's style to the new regionTokens.
  if (cleared) refresh();
}

/* Switching alert type mid-pick keeps whatever's selected -- both types now share the exact
   same region-picking mechanism (whatever S2 level the map's zoom implies), so a half-picked
   region carries over unchanged; only what "fires" means differs. */
$("alertTypeToggle").addEventListener("click", (ev) => {
  const btn = ev.target.closest("button[data-type]");
  if (!btn || btn.classList.contains("on")) return;
  alertType = btn.dataset.type;
  for (const b of $("alertTypeToggle").children) b.classList.toggle("on", b === btn);
  $("alertHintEvent").hidden = alertType !== "event";
  $("alertHintTier").hidden = alertType !== "tier";
  $("alertSave").textContent = alertType === "tier"
    ? "Create colour-change alert" : "Create alert for this region";
});

$("regionSelectToggle").addEventListener("click", () => {
  regionSelecting = !regionSelecting;
  $("regionSelectToggle").classList.toggle("on", regionSelecting);
  $("regionSelectToggle").textContent = regionSelecting
    ? "done selecting grid cells" : "select grid cells on map";
  if (regionSelecting) {
    regionShowGridWasOff = !$("showGrid").checked;
    if (regionShowGridWasOff) { $("showGrid").checked = true; }
    loadFullGrid();
    refresh();
  } else {
    if (regionShowGridWasOff && !regionTokens.size) $("showGrid").checked = false;
    fullGridLayer.clearLayers();
    refresh();
  }
  updateRegionHint();
});

$("alertUser").addEventListener("change", updateAlertSaveEnabled);

$("alertSave").addEventListener("click", () => {
  const user_id = Number($("alertUser").value);
  const cell_tokens = [...regionTokens];
  if (!user_id || !cell_tokens.length) return;
  const isTier = alertType === "tier";
  const countries = isTier ? [] : ticked("countryList"),
        root_codes = isTier ? [] : ticked("rootList"),
        event_codes = isTier ? [] : ticked("codeList");
  const body = {
    user_id, cell_level: regionLevel, cell_tokens, alert_type: alertType,
    name: isTier
      ? `Colour change · ${cell_tokens.length} cell${cell_tokens.length === 1 ? "" : "s"} `
        + `at S2 level ${regionLevel}`
      : scopeLabel(countries, root_codes, event_codes, cell_tokens.length),
    countries, root_codes, event_codes, bbox: regionBBox(),
  };
  const btn = $("alertSave");
  const savedLabel = btn.textContent;
  btn.disabled = true; btn.textContent = "creating…";
  fetch("/api/alerts/rules", {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  }).then((r) => r.json()).then((d) => {
    btn.textContent = savedLabel;
    if (d.error) { alert(`Error: ${d.error}`); updateAlertSaveEnabled(); return; }
    regionTokens = new Set();
    regionCellCorners.clear();
    regionLevel = null;
    if (regionSelecting) {
      regionSelecting = false;
      $("regionSelectToggle").classList.remove("on");
      $("regionSelectToggle").textContent = "select grid cells on map";
      if (regionShowGridWasOff) $("showGrid").checked = false;
      fullGridLayer.clearLayers();
    }
    refresh();
    updateRegionHint();
    loadAlertRules();
  });
});

$("alertRules").addEventListener("click", (ev) => {
  const testId = ev.target.dataset.test, delId = ev.target.dataset.del;
  if (testId) {
    const prev = ev.target.textContent;
    ev.target.textContent = "testing…";
    fetch("/api/alerts/test", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ id: Number(testId) }),
    }).then((r) => r.json()).then((d) => {
      ev.target.textContent = prev;
      alert(d.error ? `Error: ${d.error}` : `${d.matched} event(s) matched -- see the bell icon.`);
      loadBellList();
    });
    return;
  }
  if (delId) {
    if (!confirm("Delete this alert rule?")) return;
    fetch("/api/alerts/rules/delete", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ id: Number(delId) }),
    }).then((r) => r.json()).then(() => {
      if (Number(delId) === expandedRuleId) { expandedRuleId = null; ruleHighlightLayer.clearLayers(); }
      loadAlertRules();
    });
    return;
  }
  // Anywhere else on the card: toggle its detail panel (scope + cell count) and, if it has a
  // saved bounding box, highlight its region on the map.
  const card = ev.target.closest(".alert-rule[data-rule]");
  if (!card) return;
  const id = Number(card.dataset.rule);
  const wasExpanded = expandedRuleId === id;
  expandedRuleId = wasExpanded ? null : id;
  if (wasExpanded) ruleHighlightLayer.clearLayers();
  renderAlertRules(lastAlertRules);
  if (!wasExpanded) {
    const rule = lastAlertRules.find((r) => r.id === id);
    if (rule) showRuleOnMap(rule);
  }
});

/* --- notification bell --------------------------------------------------------- */
/* "Unread" is tracked client-side only (localStorage), by the highest alerts.log id already
   seen -- the server has no notion of per-viewer read state. */

const SEEN_KEY = "s2grid_alerts_seen_id";
const lastSeenId = () => Number(localStorage.getItem(SEEN_KEY) || 0);

function tierOf(sev) {
  const y = (META && META.tiers.yellow) || 0.34, r = (META && META.tiers.red) || 0.67;
  return sev >= r ? "red" : (sev >= y ? "yellow" : "green");
}

/* Flies the map to a triggered alert's location and, once the next data load has drawn there,
   tries to auto-click the same cell (by S2 token) so the right/left panels pick up its stats
   too -- not just the pan/zoom. Best-effort: it may no longer be the cell under the cursor at
   this zoom if the underlying data shifted, in which case this just leaves the map centred
   there with nothing auto-selected. */
/* Polls for the cell rather than guessing one fixed delay: refresh()'s own 220ms debounce plus
   a real network round trip to /api/map means "how long until the redraw lands" varies with
   connection speed, not just a constant -- a single setTimeout guess was routinely too short
   and missed a redraw that hadn't finished yet. Gives up quietly after ~5s (still just best
   -effort; see navigateToCell). */
function waitForCellAndClick(token, attemptsLeft = 20) {
  let target = null;
  gridLayer.eachLayer((poly) => { if (!target && poly._cellToken === token) target = poly; });
  if (target) { target.fire("click"); return; }
  if (attemptsLeft <= 0) return;
  setTimeout(() => waitForCellAndClick(token, attemptsLeft - 1), 250);
}

function navigateToCell(lat, lon, token) {
  if (!isFinite(lat) || !isFinite(lon)) return;
  // The listener has to be attached *before* setView(), not after: a jump this large (usually
  // from a world/regional view straight to zoom 10) is too big for Leaflet to animate, so it
  // moves instantly and fires 'moveend' synchronously inside setView() itself -- registering
  // .once() on the next line would attach after the event already fired and miss it entirely.
  if (token) map.once("moveend", () => setTimeout(() => waitForCellAndClick(token), 300));
  map.setView([lat, lon], 10);
}

/* Same "show the host, not the full URL" treatment the news panel already uses. */
function _host(url) {
  try { return new URL(url).host.replace(/^www\./, ""); }
  catch { return url; }
}

function renderBellList(log) {
  $("bellList").innerHTML = log.length ? log.map((a) => `
    <button type="button" class="alert-item tier-nav" data-lat="${a.lat}" data-lon="${a.lon}"
            data-token="${escapeHtml(a.cell_token || "")}">
      <div class="rule">${escapeHtml(a.rule_name)}</div>
      <div class="details">
        ${a.tier_from
          ? `<span class="sev-${a.tier_from}">${a.tier_from}</span> → `
            + `<span class="sev-${a.tier_to}">${a.tier_to}</span> in ${escapeHtml(a.place || "?")}`
          : `<span class="sev-${tierOf(a.severity)}">${escapeHtml(a.event_code || "?")}</span> `
            + `in ${escapeHtml(a.place || a.country || "?")}`}
        · for ${escapeHtml(a.user_name || "?")}
        · ${String(a.triggered_at).slice(0, 16).replace("T", " ")} UTC
      </div>
      ${a.url ? `<span class="alert-url">${escapeHtml(_host(a.url))}</span>` : ""}
    </button>`).join("") : '<p class="hint">nothing triggered yet.</p>';
}

$("bellList").addEventListener("click", (ev) => {
  const item = ev.target.closest(".tier-nav");
  if (!item) return;
  navigateToCell(parseFloat(item.dataset.lat), parseFloat(item.dataset.lon), item.dataset.token);
  $("bellPanel").hidden = true;   // out of the way of the map it just navigated
});

function loadBellList() {
  fetch("/api/alerts/log?limit=30").then((r) => r.json()).then((d) => {
    renderBellList(d.log);
    const unread = d.log.filter((a) => a.id > lastSeenId()).length;
    $("bellBadge").hidden = unread === 0;
    $("bellBadge").textContent = unread > 99 ? "99+" : String(unread);
  });
}

$("bell").addEventListener("click", () => {
  const panel = $("bellPanel");
  panel.hidden = !panel.hidden;
  if (!panel.hidden) loadBellList();
});

$("bellClear").addEventListener("click", () => {
  fetch("/api/alerts/log?limit=1").then((r) => r.json()).then((d) => {
    if (d.log.length) localStorage.setItem(SEEN_KEY, d.log[0].id);
    $("bellBadge").hidden = true;
  });
});

loadUsers();
loadAlertRules();
loadBellList();
// Picks up alerts the background poller fires on its own, every 5 min -- 60s here just keeps
// the wait from feeling stuck once one lands, not because anything changes faster than that.
setInterval(loadBellList, 60000);
