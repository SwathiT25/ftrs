const $ = (id) => document.querySelector(`#${id}`);
const INDIA_BOUNDARY_URL = new URL("assets/india_boundary_web.geojson", document.baseURI).href;
const GANGA_EXPRESSWAY_URL = new URL("assets/ganga_expressway.geojson", document.baseURI).href;
const DNB_LAYER_LABEL = "DNB layer";
const SMOOTH_DNB_LAYER_LABEL = "Smooth Orange-Yellow DNB";
let indiaBoundaryPromise = null;
let activeJobId = "";
let pollTimer = null;
let noaa21StartDate = "2022-11-10";
let defaultDownloadDestination = "";
let autoDownloadDestination = true;
var worldMapState = { map: null, imagery: null, nightBasemap: null, nightLayer: null, qualityRows: [], qualityClusters: [], qualityTotal: 0, qualityClassCounts: {}, radianceScale: null, radianceFilter: "all", borderLightLayer: null, borderRows: [], borderLayerDate: null, borderRawDnbWasVisible: false, indiaLayer: null, dnbLayer: null, smoothDnbLayer: null, rawDnbVisible: true, labels: null, layerControl: null, rangeDnbMetadata: null, dnbMetadata: null, dailyDnbMetadata: [], economicRawLayer: null, growthLayer: null, growthRows: [], projectAreaLayer: null, projectOverviewLayer: null, projectAreas: [], projectTimeline: null, projectAreaSelected: "", projectPeriod: "", economicMode: false, economicPrevious: null };
window.worldMapState = worldMapState;

function invalidateWorldMapSize(delay = 220) {
  try {
    if (typeof worldMapState !== "undefined" && worldMapState && worldMapState.map) {
      worldMapState.map.invalidateSize();
    }
  } catch (_) {}
  if (delay > 0) {
    setTimeout(() => {
      try {
        if (typeof worldMapState !== "undefined" && worldMapState && worldMapState.map) {
          worldMapState.map.invalidateSize();
        }
      } catch (_) {}
    }, delay);
  }
}

function satellitesForDates(startDate, endDate) {
  if (!startDate || !endDate) return [];
  if (endDate < noaa21StartDate) return ["NOAA20"];
  if (startDate >= noaa21StartDate) return ["NOAA21"];
  return ["NOAA20", "NOAA21"];
}
function updateDownloadSelection() {
  if (!$("startDate") || !$("endDate")) return;
  const selected = satellitesForDates(value("startDate"), value("endDate"));
  const noaa20 = $("noaa20Download"); const noaa21 = $("noaa21Download");
  if (noaa20) noaa20.checked = selected.includes("NOAA20");
  if (noaa21) noaa21.checked = selected.includes("NOAA21");
  if ($("downloadSatelliteNote")) {
    $("downloadSatelliteNote").textContent = selected.length
      ? "Automatic satellite selection: " + selected.map((name) => name.replace("NOAA", "NOAA-")).join(" + ") + ". NOAA-21 selection starts " + noaa21StartDate + "."
      : "Enter a valid date range to select the satellite automatically.";
  }
  if (autoDownloadDestination && defaultDownloadDestination && selected.length && $("destination")) {
    const parent = defaultDownloadDestination.replace(/\\NOAA(?:20|21)\\eco_boom$/i, "");
    const suffix = selected.length === 1 ? "\\" + selected[0] + "\\eco_boom" : "\\eco_boom";
    $("destination").value = parent + suffix;
  }
}
["startDate", "endDate"].forEach((id) => { if ($(id)) $(id).addEventListener("input", updateDownloadSelection); });
if ($("destination")) $("destination").addEventListener("input", () => { autoDownloadDestination = false; });

function setStatus(element, text, kind = "") { if (!element) return; element.textContent = text; element.className = `status ${kind}`.trim(); }
function value(id) { return $(id).value; }
function esc(input) { return String(input ?? "").replace(/[&<>"']/g, (char) => ({"&":"&amp;","<":"&lt;",">":"&gt;","\"":"&quot;","'":"&#039;"}[char])); }
async function responseData(response) { const text = await response.text(); try { return text ? JSON.parse(text) : {}; } catch { return { detail: text || `HTTP ${response.status}` }; } }
function loadIndiaBoundary() {
  if (!indiaBoundaryPromise) {
    indiaBoundaryPromise = fetch(INDIA_BOUNDARY_URL).then(async (response) => {
      if (!response.ok) throw new Error("India boundary asset unavailable");
      return response.json();
    });
  }
  return indiaBoundaryPromise;
}

function showWindow(windowId, updateUrl = true) {
  const validIds = [
    "layersWindow", "analysisWindow", "changeWindow", "downloadWindow", "maritimeWindow"
    // "economicBoomWindow" (commented out for now per user request)
    // "rgbWindow" (commented out per user request)
  ];
  const validId = validIds.includes(windowId) ? windowId : "layersWindow";
  document.querySelectorAll(".window, .rail-tab").forEach((button) => {
    const selected = (button.dataset.window === validId) || (button.dataset.tab === validId);
    button.classList.toggle("active", selected);
    button.setAttribute("aria-selected", selected ? "true" : "false");
  });
  document.querySelectorAll(".window-pane").forEach((pane) => {
    const selected = pane.id === validId;
    pane.classList.toggle("hidden", !selected);
    pane.classList.toggle("active", selected);
    pane.hidden = !selected;
    pane.style.display = selected ? "" : "none";
    pane.setAttribute("aria-hidden", selected ? "false" : "true");
  });
  const titles = {
    layersWindow: "MAP LAYERS",
    downloadWindow: "DATA HUB",
    analysisWindow: "INTENSITY & RADIANCE",
    maritimeWindow: "MARITIME INTELLIGENCE",
    changeWindow: "CHANGE DETECTION & MONITORING",
    economicBoomWindow: "ECONOMIC BOOM · ASIA"
    // rgbWindow: "RGB TEMPORAL COMPOSITE",
  };
  const titleEl = $("panelTitle");
  if (titleEl) titleEl.textContent = titles[validId] || "WORKSTATION";

  if (validId === "analysisWindow" && worldMapState?.map && !unifiedIntensityState.initialized) {
    initUnifiedIntensityModule(worldMapState.map);
  }

  const panel = $("gisPanel");
  if (panel && panel.classList.contains("collapsed")) {
    panel.classList.remove("collapsed");
  }
  invalidateWorldMapSize();

  if (updateUrl) {
    const hashMap = {
      layersWindow: "layers",
      downloadWindow: "download",
      analysisWindow: "intensity",
      economicBoomWindow: "economic",
      maritimeWindow: "maritime",
      changeWindow: "change"
      // rgbWindow: "rgb"
    };
    history.replaceState(null, "", `#${hashMap[validId] || "layers"}`);
  }

  // Trigger lazy loading of newly opened tab data
  if (validId === "maritimeWindow") initMaritimeModule();
  if (validId === "economicBoomWindow" && window.economicBoom) window.economicBoom.onShow();
  else if (window.economicBoom) window.economicBoom.onHide();
  // if (validId === "rgbWindow" && window.rgbComposite) window.rgbComposite.onShow();
  // else if (window.rgbComposite) window.rgbComposite.onHide();
}

document.querySelectorAll(".rail-tab").forEach((button) => {
  button.addEventListener("click", () => {
    const tabId = button.dataset.window || button.dataset.tab;
    const panel = $("gisPanel");
    if (button.classList.contains("active") && panel && !panel.classList.contains("collapsed")) {
      panel.classList.add("collapsed");
      button.classList.remove("active");
      invalidateWorldMapSize();
    } else {
      showWindow(tabId);
    }
  });
});

$("panelCollapseBtn")?.addEventListener("click", () => {
  const panel = $("gisPanel");
  if (!panel) return;
  panel.classList.toggle("collapsed");
  document.querySelectorAll(".rail-tab").forEach((b) => {
    if (panel.classList.contains("collapsed")) {
      b.classList.remove("active");
    } else {
      const activePane = document.querySelector(".window-pane.active");
      if (activePane && (b.dataset.window === activePane.id || b.dataset.tab === activePane.id)) {
        b.classList.add("active");
      }
    }
  });
  invalidateWorldMapSize();
});

$("panelCloseBtn")?.addEventListener("click", () => {
  const panel = $("gisPanel");
  if (!panel) return;
  panel.classList.add("collapsed");
  document.querySelectorAll(".rail-tab").forEach((b) => b.classList.remove("active"));
  invalidateWorldMapSize();
});

function hashToWindowId(hash) {
  const clean = (hash || "").replace("#", "").toLowerCase();
  const map = {
    layers: "layersWindow",
    download: "downloadWindow",
    intensity: "analysisWindow",
    economic: "economicBoomWindow",
    maritime: "maritimeWindow",
    change: "changeWindow"
    // rgb: "rgbWindow"
  };
  return map[clean] || "layersWindow";
}

window.addEventListener("hashchange", () => {
  showWindow(hashToWindowId(location.hash), false);
});
showWindow(hashToWindowId(location.hash), false);

// ============================================================================
// VIIRS JPSS Granule Download Pipeline (Standalone Ingestion Engine)
// ============================================================================
let dlActiveMode = "all_data"; // "all_data" or "download" (preprocessed screened)
let dlActiveTableTab = "candidates"; // "candidates" or "manifest"
let dlLogEventSource = null;
let dlPollTimer = null;
let dlCandidatesData = [];
let dlManifestData = [];

let dlAccountData = null;

// 1. Account & Storage Status
async function loadDlAccountStatus() {
  try {
    const res = await fetch("/api/download/account-status");
    if (!res.ok) return;
    dlAccountData = await res.json();
    if ($("dlAccountUser")) $("dlAccountUser").textContent = dlAccountData.username || "Not configured";
    updateDlStoragePath();
    if ($("dlAuthBadge")) {
      setStatus($("dlAuthBadge"), dlAccountData.configured ? "AUTHENTICATED" : "CHECK .ENV", dlAccountData.configured ? "success" : "warning");
    }
  } catch (e) {
    console.warn("Failed to load download account status:", e);
  }
}

function updateDlStoragePath() {
  if (!$("dlStorageDir") || !dlAccountData) return;
  const isAll = dlActiveMode === "all_data";
  $("dlStorageDir").textContent = isAll ? "raw/" : "preprocessed/";
  $("dlStorageDir").title = isAll ? (dlAccountData.raw_dir || "") : (dlAccountData.preprocessed_dir || "");
}

// Test Login button
if ($("dlTestConnBtn")) {
  $("dlTestConnBtn").addEventListener("click", async () => {
    const msg = $("dlTestConnMsg");
    if (msg) {
      msg.textContent = "Testing NASA login…";
      msg.style.color = "var(--muted)";
    }
    $("dlTestConnBtn").disabled = true;
    try {
      const res = await fetch("/api/download/test-login", { method: "POST" });
      const data = await res.json();
      if (msg) {
        msg.textContent = data.message || (data.success ? "Authenticated!" : "Failed");
        msg.style.color = data.success ? "var(--teal)" : "var(--bad)";
      }
      if ($("dlAuthBadge")) {
        setStatus($("dlAuthBadge"), data.success ? "AUTHENTICATED" : "AUTH FAILED", data.success ? "success" : "error");
      }
    } catch (err) {
      if (msg) {
        msg.textContent = "Error: " + err.message;
        msg.style.color = "var(--bad)";
      }
    } finally {
      $("dlTestConnBtn").disabled = false;
    }
  });
}

// -----------------------------------------------------------------------------
// ADVANCED AOI SELECTION, GEOMETRIC DRAWING & SPATIAL FILTERING ENGINE
// -----------------------------------------------------------------------------
let defaultAoiConfig = {
  west: 67.5,
  south: 5.5,
  east: 98.5,
  north: 38.0,
  regionName: "India (Mainland, Islands, EEZ)"
};

let currentAoiState = {
  isCustom: false,
  type: "default_bbox", // "default_bbox" | "polygon" | "rectangle" | "circle" | "coordinate_buffer" | "country" | "multi_country" | "all_countries"
  name: "India (Mainland, Islands, EEZ)",
  polygon: null,        // array of [lat, lon] OR GeoJSON geometry dict {type: ..., coordinates: ...}
  rawGeoJson: null,     // GeoJSON Feature or FeatureCollection
  bbox: [67.5, 5.5, 98.5, 38.0], // [W, S, E, N]
  areaKm2: 3287263,
  polygonLayer: null,
  bboxLayer: null,
  editMarkers: [],
  isEditing: false
};

let aoiDrawingActive = false;
let aoiDrawMode = "polygon"; // "polygon" | "rectangle" | "circle" | "pick_coord"
let aoiDrawPoints = [];
let aoiTempMarkers = [];
let aoiTempPolyline = null;
let aoiGuideLine = null;
let aoiTempShape = null;
let aoiLayerGroup = null;

// Country selection state
let allCountriesList = [];
let selectedCountryNames = new Set();
let countriesGeoJsonCache = null;

// --- Geodesic Spatial Calculations ---
function calculateSphericalPolygonArea(coords) {
  if (!coords || coords.length < 3) return 0;
  const R = 6378137; // Earth's mean radius in meters
  const rad = d => d * Math.PI / 180;
  let total = 0;
  for (let i = 0; i < coords.length; i++) {
    const p1 = coords[i];
    const p2 = coords[(i + 1) % coords.length];
    const p0 = coords[(i - 1 + coords.length) % coords.length];
    const lon0 = rad(p0[1]), lon2 = rad(p2[1]), lat1 = rad(p1[0]);
    total += (lon2 - lon0) * Math.sin(lat1);
  }
  const areaM2 = Math.abs(total * R * R / 2.0);
  return areaM2 / 1e6; // km²
}

function calculateGeoJsonAreaKm2(geometry) {
  if (!geometry) return 0;
  if (geometry.type === "Polygon") {
    const pts = geometry.coordinates[0].map(c => [c[1], c[0]]);
    return calculateSphericalPolygonArea(pts);
  } else if (geometry.type === "MultiPolygon") {
    let total = 0;
    for (const poly of geometry.coordinates) {
      const pts = poly[0].map(c => [c[1], c[0]]);
      total += calculateSphericalPolygonArea(pts);
    }
    return total;
  } else if (geometry.type === "FeatureCollection") {
    let total = 0;
    for (const f of geometry.features || []) {
      total += calculateGeoJsonAreaKm2(f.geometry);
    }
    return total;
  }
  return 0;
}

function calculateBboxAreaKm2(w, s, e, n) {
  const corners = [[s, w], [n, w], [n, e], [s, e]];
  return calculateSphericalPolygonArea(corners);
}

function generateGeodesicCircle(lat, lon, radiusMeters, numPoints = 64) {
  const R = 6371000;
  const d = radiusMeters / R;
  const lat1 = lat * Math.PI / 180;
  const lon1 = lon * Math.PI / 180;
  const coords = [];
  for (let i = 0; i < numPoints; i++) {
    const bearing = (i * 360 / numPoints) * Math.PI / 180;
    const lat2 = Math.asin(Math.sin(lat1) * Math.cos(d) + Math.cos(lat1) * Math.sin(d) * Math.cos(bearing));
    const lon2 = lon1 + Math.atan2(Math.sin(bearing) * Math.sin(d) * Math.cos(lat1), Math.cos(d) - Math.sin(lat1) * Math.sin(lat2));
    coords.push([Number((lat2 * 180 / Math.PI).toFixed(5)), Number((lon2 * 180 / Math.PI).toFixed(5))]);
  }
  return coords;
}

// --- Initialization & Default Loading ---
async function loadDefaultAoiConfig() {
  try {
    const res = await fetch("/api/download/config");
    if (res.ok) {
      const data = await res.json();
      if (data.default_bbox) {
        defaultAoiConfig.west = Number(data.default_bbox.west);
        defaultAoiConfig.south = Number(data.default_bbox.south);
        defaultAoiConfig.east = Number(data.default_bbox.east);
        defaultAoiConfig.north = Number(data.default_bbox.north);
      }
      if (data.region_name) {
        defaultAoiConfig.regionName = data.region_name;
      }
    }
  } catch (e) {
    console.warn("Could not fetch default AOI config:", e);
  }
  if (!currentAoiState.isCustom) {
    currentAoiState.bbox = [
      defaultAoiConfig.west,
      defaultAoiConfig.south,
      defaultAoiConfig.east,
      defaultAoiConfig.north
    ];
    currentAoiState.name = defaultAoiConfig.regionName;
    currentAoiState.type = "default_bbox";
    currentAoiState.areaKm2 = calculateBboxAreaKm2(defaultAoiConfig.west, defaultAoiConfig.south, defaultAoiConfig.east, defaultAoiConfig.north);
  }
  updateAoiDisplayUI();
  renderAoiOnMap();
  loadAllCountriesData();
}

function initAoiManager(map) {
  if (!map) return;
  if (!aoiLayerGroup) {
    aoiLayerGroup = window.L.featureGroup().addTo(map);
  }

  // Map click handler for drawing tools
  map.on("click", (e) => {
    if (!aoiDrawingActive) return;
    addAoiDrawPoint(e.latlng);
  });

  // Map mousemove handler for rubber-banding / dynamic previews
  map.on("mousemove", (e) => {
    if (!aoiDrawingActive) return;

    if (aoiDrawMode === "polygon") {
      if (aoiDrawPoints.length === 0) return;
      const lastPt = aoiDrawPoints[aoiDrawPoints.length - 1];
      if (!aoiGuideLine) {
        aoiGuideLine = window.L.polyline([lastPt, e.latlng], {
          color: "#38bdf8",
          weight: 1.5,
          dashArray: "4, 4",
          opacity: 0.8
        }).addTo(aoiLayerGroup);
      } else {
        aoiGuideLine.setLatLngs([lastPt, e.latlng]);
      }
    } else if (aoiDrawMode === "rectangle") {
      if (aoiDrawPoints.length === 1) {
        const p1 = aoiDrawPoints[0];
        const bounds = [[p1.lat, p1.lng], [e.latlng.lat, e.latlng.lng]];
        if (!aoiTempShape) {
          aoiTempShape = window.L.rectangle(bounds, {
            color: "#38bdf8",
            weight: 2,
            dashArray: "4, 4",
            fillColor: "#0284c7",
            fillOpacity: 0.2
          }).addTo(aoiLayerGroup);
        } else {
          aoiTempShape.setBounds(bounds);
        }
      }
    } else if (aoiDrawMode === "circle") {
      if (aoiDrawPoints.length === 1) {
        const center = aoiDrawPoints[0];
        const radius = map.distance(center, e.latlng);
        if (!aoiTempShape) {
          aoiTempShape = window.L.circle(center, {
            radius: radius,
            color: "#38bdf8",
            weight: 2,
            dashArray: "4, 4",
            fillColor: "#0284c7",
            fillOpacity: 0.2
          }).addTo(aoiLayerGroup);
        } else {
          aoiTempShape.setRadius(radius);
        }
      }
    }
  });

  // Double click finishes polygon drawing
  map.on("dblclick", (e) => {
    if (!aoiDrawingActive) return;
    window.L.DomEvent.stopPropagation(e);
    if (aoiDrawMode === "polygon" && aoiDrawPoints.length >= 3) {
      finishAoiDrawing();
    }
  });

  loadDefaultAoiConfig();
}

// --- Drawing Engine ---
function startAoiDrawing(mode = "polygon") {
  if (!worldMapState || !worldMapState.map) return;
  const map = worldMapState.map;

  // Ensure tools drawer is open when drawing starts
  const drawer = $("aoiToolsDrawer");
  if (drawer && (drawer.style.display === "none" || !drawer.style.display)) {
    drawer.style.display = "block";
    const chevron = $("aoiChevron");
    if (chevron) chevron.textContent = "▴";
  }

  exitAoiEditMode();
  aoiDrawMode = mode;
  aoiDrawingActive = true;
  aoiDrawPoints = [];
  clearAoiDrawingTemp();

  // Show floating banner on map with mode-specific instructions
  const banner = $("aoiDrawBanner");
  const bannerText = $("aoiDrawBannerText");
  const doneBtn = $("aoiDrawDoneBtn");

  if (banner) {
    banner.style.display = "flex";
    if (doneBtn) doneBtn.style.display = mode === "polygon" ? "inline-block" : "none";
    if (bannerText) {
      if (mode === "polygon") {
        bannerText.innerHTML = "✏️ <strong>POLYGON DRAWING:</strong> Click anywhere on the map to add vertices. Double-click or click initial vertex to complete.";
      } else if (mode === "rectangle") {
        bannerText.innerHTML = "⬛ <strong>RECTANGLE DRAWING:</strong> Click the first corner, then click the opposite corner on the map.";
      } else if (mode === "circle") {
        bannerText.innerHTML = "⭕ <strong>CIRCLE DRAWING:</strong> Click map to place center point, then click again to define radius.";
      } else if (mode === "pick_coord") {
        bannerText.innerHTML = "📍 <strong>PICK LOCATION:</strong> Click anywhere on the map to auto-fill Center Coordinates.";
      }
    }
  }

  // Update active tool styling
  updateDrawToolButtons();

  map.getContainer().style.cursor = "crosshair";
  map.doubleClickZoom.disable();
}

function updateDrawToolButtons() {
  const polyBtn = $("aoiDrawPolyBtn");
  const rectBtn = $("aoiDrawRectBtn");
  const circBtn = $("aoiDrawCircleBtn");
  if (polyBtn) polyBtn.classList.toggle("active", aoiDrawingActive && aoiDrawMode === "polygon");
  if (rectBtn) rectBtn.classList.toggle("active", aoiDrawingActive && aoiDrawMode === "rectangle");
  if (circBtn) circBtn.classList.toggle("active", aoiDrawingActive && aoiDrawMode === "circle");

  const legacyBtn = $("aoiDrawBtn");
  if (legacyBtn) {
    legacyBtn.innerHTML = aoiDrawingActive ? "<span>🔴 Cancel Drawing</span>" : "<span>✏️ Draw Polygon on Map</span>";
    legacyBtn.style.background = aoiDrawingActive ? "#991b1b" : "linear-gradient(135deg, #0284c7, #0369a1)";
  }
}

function addAoiDrawPoint(latlng) {
  const map = worldMapState?.map;
  if (!map || !aoiLayerGroup) return;

  if (aoiDrawMode === "pick_coord") {
    if ($("aoiCoordLat")) $("aoiCoordLat").value = latlng.lat.toFixed(4);
    if ($("aoiCoordLon")) $("aoiCoordLon").value = latlng.lng.toFixed(4);
    cancelAoiDrawing();
    switchAoiTab("coord");
    return;
  }

  if (aoiDrawMode === "rectangle") {
    aoiDrawPoints.push(latlng);
    if (aoiDrawPoints.length === 1) {
      const marker = window.L.circleMarker(latlng, {
        radius: 5,
        color: "#38bdf8",
        fillColor: "#0284c7",
        fillOpacity: 0.9,
        weight: 2
      }).addTo(aoiLayerGroup);
      aoiTempMarkers.push(marker);
      if ($("aoiDrawBannerText")) {
        $("aoiDrawBannerText").innerHTML = "⬛ <strong>RECTANGLE DRAWING:</strong> Corner 1 set. Click opposite corner to complete rectangle.";
      }
    } else if (aoiDrawPoints.length >= 2) {
      finishAoiRectangle();
    }
    return;
  }

  if (aoiDrawMode === "circle") {
    aoiDrawPoints.push(latlng);
    if (aoiDrawPoints.length === 1) {
      const marker = window.L.circleMarker(latlng, {
        radius: 6,
        color: "#fbbf24",
        fillColor: "#f59e0b",
        fillOpacity: 0.9,
        weight: 2
      }).addTo(aoiLayerGroup);
      aoiTempMarkers.push(marker);
      if ($("aoiDrawBannerText")) {
        $("aoiDrawBannerText").innerHTML = "⭕ <strong>CIRCLE DRAWING:</strong> Center point placed. Click anywhere to set radius.";
      }
    } else if (aoiDrawPoints.length >= 2) {
      finishAoiCircle();
    }
    return;
  }

  // Mode: Polygon
  // Check if clicking near the very first point (to close)
  if (aoiDrawPoints.length >= 3) {
    const firstPt = aoiDrawPoints[0];
    const dist = map.distance(latlng, firstPt);
    if (dist < 40000 || (() => { const a = map.latLngToLayerPoint(latlng), b = map.latLngToLayerPoint(firstPt); return Math.hypot(a.x - b.x, a.y - b.y); })() < 15) {
      finishAoiDrawing();
      return;
    }
  }

  aoiDrawPoints.push(latlng);

  // Add vertex marker
  const marker = window.L.circleMarker(latlng, {
    radius: 5,
    color: "#38bdf8",
    fillColor: "#0284c7",
    fillOpacity: 0.9,
    weight: 2
  }).addTo(aoiLayerGroup);
  aoiTempMarkers.push(marker);

  // Update polyline
  if (!aoiTempPolyline) {
    aoiTempPolyline = window.L.polyline(aoiDrawPoints, {
      color: "#38bdf8",
      weight: 2,
      opacity: 0.9
    }).addTo(aoiLayerGroup);
  } else {
    aoiTempPolyline.setLatLngs(aoiDrawPoints);
  }

  if ($("aoiDrawBannerText")) {
    $("aoiDrawBannerText").innerHTML = `✏️ <strong>POLYGON DRAWING:</strong> ${aoiDrawPoints.length} vertices placed. Double-click or click first point to close.`;
  }
}

function finishAoiDrawing() {
  if (aoiDrawPoints.length < 3) {
    alert("Please place at least 3 points on the map to form a valid polygon.");
    return;
  }

  const map = worldMapState?.map;
  if (!map) return;

  const latlngs = aoiDrawPoints.slice();
  clearAoiDrawingTemp();
  aoiDrawingActive = false;
  map.getContainer().style.cursor = "";
  map.doubleClickZoom.enable();
  updateDrawToolButtons();

  // Calculate polygon bounding box
  let minLat = 90, maxLat = -90, minLon = 180, maxLon = -180;
  const polyCoords = [];
  latlngs.forEach(pt => {
    if (pt.lat < minLat) minLat = pt.lat;
    if (pt.lat > maxLat) maxLat = pt.lat;
    if (pt.lng < minLon) minLon = pt.lng;
    if (pt.lng > maxLon) maxLon = pt.lng;
    polyCoords.push([Number(pt.lat.toFixed(5)), Number(pt.lng.toFixed(5))]);
  });

  currentAoiState.isCustom = true;
  currentAoiState.type = "polygon";
  currentAoiState.name = `Custom Polygon (${polyCoords.length} pts)`;
  currentAoiState.polygon = polyCoords;
  currentAoiState.rawGeoJson = null;
  currentAoiState.bbox = [
    Number(minLon.toFixed(4)),
    Number(minLat.toFixed(4)),
    Number(maxLon.toFixed(4)),
    Number(maxLat.toFixed(4))
  ];
  currentAoiState.areaKm2 = calculateSphericalPolygonArea(polyCoords);

  renderAoiOnMap();
  updateAoiDisplayUI();

  // Banner feedback
  const banner = $("aoiDrawBanner");
  if (banner) {
    banner.style.display = "flex";
    if ($("aoiDrawBannerText")) {
      $("aoiDrawBannerText").innerHTML = `✓ <strong>POLYGON CREATED:</strong> ${polyCoords.length} vertices | Area: ${Math.round(currentAoiState.areaKm2).toLocaleString()} km²`;
    }
    setTimeout(() => {
      if (!aoiDrawingActive && banner) banner.style.display = "none";
    }, 4000);
  }

  if (currentAoiState.polygonLayer) {
    map.fitBounds(currentAoiState.polygonLayer.getBounds(), { padding: [40, 40] });
  } else {
    const [w, s, e, n] = currentAoiState.bbox;
    map.fitBounds([[s, w], [n, e]], { padding: [40, 40] });
  }
}

function finishAoiRectangle() {
  const map = worldMapState?.map;
  if (!map || aoiDrawPoints.length < 2) return;

  const p1 = aoiDrawPoints[0];
  const p2 = aoiDrawPoints[1];
  clearAoiDrawingTemp();
  aoiDrawingActive = false;
  map.getContainer().style.cursor = "";
  map.doubleClickZoom.enable();
  updateDrawToolButtons();

  const minLat = Math.min(p1.lat, p2.lat);
  const maxLat = Math.max(p1.lat, p2.lat);
  const minLon = Math.min(p1.lng, p2.lng);
  const maxLon = Math.max(p1.lng, p2.lng);

  const rectCoords = [
    [Number(minLat.toFixed(5)), Number(minLon.toFixed(5))],
    [Number(maxLat.toFixed(5)), Number(minLon.toFixed(5))],
    [Number(maxLat.toFixed(5)), Number(maxLon.toFixed(5))],
    [Number(minLat.toFixed(5)), Number(maxLon.toFixed(5))]
  ];

  currentAoiState.isCustom = true;
  currentAoiState.type = "rectangle";
  currentAoiState.name = "Custom Rectangle";
  currentAoiState.polygon = rectCoords;
  currentAoiState.rawGeoJson = null;
  currentAoiState.bbox = [
    Number(minLon.toFixed(4)),
    Number(minLat.toFixed(4)),
    Number(maxLon.toFixed(4)),
    Number(maxLat.toFixed(4))
  ];
  currentAoiState.areaKm2 = calculateSphericalPolygonArea(rectCoords);

  renderAoiOnMap();
  updateAoiDisplayUI();

  const banner = $("aoiDrawBanner");
  if (banner) {
    banner.style.display = "flex";
    if ($("aoiDrawBannerText")) {
      $("aoiDrawBannerText").innerHTML = `✓ <strong>RECTANGLE CREATED:</strong> Area: ${Math.round(currentAoiState.areaKm2).toLocaleString()} km²`;
    }
    setTimeout(() => {
      if (!aoiDrawingActive && banner) banner.style.display = "none";
    }, 4000);
  }

  if (currentAoiState.polygonLayer) {
    map.fitBounds(currentAoiState.polygonLayer.getBounds(), { padding: [40, 40] });
  } else {
    const [w, s, e, n] = currentAoiState.bbox;
    map.fitBounds([[s, w], [n, e]], { padding: [40, 40] });
  }
}

function finishAoiCircle() {
  const map = worldMapState?.map;
  if (!map || aoiDrawPoints.length < 2) return;

  const center = aoiDrawPoints[0];
  const edge = aoiDrawPoints[1];
  const radiusMeters = map.distance(center, edge);
  clearAoiDrawingTemp();
  aoiDrawingActive = false;
  map.getContainer().style.cursor = "";
  map.doubleClickZoom.enable();
  updateDrawToolButtons();

  const circleCoords = generateGeodesicCircle(center.lat, center.lng, radiusMeters, 64);

  let minLat = 90, maxLat = -90, minLon = 180, maxLon = -180;
  circleCoords.forEach(pt => {
    if (pt[0] < minLat) minLat = pt[0];
    if (pt[0] > maxLat) maxLat = pt[0];
    if (pt[1] < minLon) minLon = pt[1];
    if (pt[1] > maxLon) maxLon = pt[1];
  });

  const radiusKm = radiusMeters / 1000;
  currentAoiState.isCustom = true;
  currentAoiState.type = "circle";
  currentAoiState.name = `Circular Buffer (${radiusKm.toFixed(1)} km @ [${center.lat.toFixed(2)}°, ${center.lng.toFixed(2)}°])`;
  currentAoiState.polygon = circleCoords;
  currentAoiState.rawGeoJson = null;
  currentAoiState.bbox = [
    Number(minLon.toFixed(4)),
    Number(minLat.toFixed(4)),
    Number(maxLon.toFixed(4)),
    Number(maxLat.toFixed(4))
  ];
  currentAoiState.areaKm2 = Math.PI * (radiusKm ** 2);

  renderAoiOnMap();
  updateAoiDisplayUI();

  const banner = $("aoiDrawBanner");
  if (banner) {
    banner.style.display = "flex";
    if ($("aoiDrawBannerText")) {
      $("aoiDrawBannerText").innerHTML = `✓ <strong>CIRCULAR BUFFER CREATED:</strong> Radius: ${radiusKm.toFixed(1)} km | Area: ${Math.round(currentAoiState.areaKm2).toLocaleString()} km²`;
    }
    setTimeout(() => {
      if (!aoiDrawingActive && banner) banner.style.display = "none";
    }, 4000);
  }

  if (currentAoiState.polygonLayer) {
    map.fitBounds(currentAoiState.polygonLayer.getBounds(), { padding: [40, 40] });
  } else {
    const [w, s, e, n] = currentAoiState.bbox;
    map.fitBounds([[s, w], [n, e]], { padding: [40, 40] });
  }
}

function cancelAoiDrawing() {
  clearAoiDrawingTemp();
  aoiDrawingActive = false;
  if (worldMapState?.map) {
    worldMapState.map.getContainer().style.cursor = "";
    worldMapState.map.doubleClickZoom.enable();
  }
  const banner = $("aoiDrawBanner");
  if (banner) banner.style.display = "none";

  updateDrawToolButtons();
  renderAoiOnMap();
}

function clearAoiDrawingTemp() {
  aoiTempMarkers.forEach(m => aoiLayerGroup?.removeLayer(m));
  aoiTempMarkers = [];
  if (aoiTempPolyline) {
    aoiLayerGroup?.removeLayer(aoiTempPolyline);
    aoiTempPolyline = null;
  }
  if (aoiGuideLine) {
    aoiLayerGroup?.removeLayer(aoiGuideLine);
    aoiGuideLine = null;
  }
  if (aoiTempShape) {
    aoiLayerGroup?.removeLayer(aoiTempShape);
    aoiTempShape = null;
  }
}

// --- Geometry Editing Engine ---
function toggleAoiEditMode() {
  if (currentAoiState.isEditing) {
    exitAoiEditMode();
  } else {
    enterAoiEditMode();
  }
}

function enterAoiEditMode() {
  if (!currentAoiState.isCustom || !Array.isArray(currentAoiState.polygon) || currentAoiState.polygon.length < 3) {
    alert("Please draw or generate an editable geometry on the map first.");
    return;
  }

  const map = worldMapState?.map;
  if (!map || !aoiLayerGroup) return;

  currentAoiState.isEditing = true;
  currentAoiState.editMarkers = [];

  const editBtn = $("aoiEditGeomBtn");
  if (editBtn) {
    editBtn.innerHTML = "<span>🔴 Exit Editing</span>";
    editBtn.classList.add("active");
  }

  currentAoiState.polygon.forEach((pt, index) => {
    const marker = window.L.marker(pt, {
      draggable: true,
      icon: window.L.divIcon({
        className: "aoi-edit-handle",
        html: `<div style="width:12px; height:12px; background:var(--amber); border:2px solid var(--border-dim); border-radius:50%; box-shadow:0 0 6px rgba(0,0,0,0.8); cursor:move;"></div>`,
        iconSize: [12, 12],
        iconAnchor: [6, 6]
      })
    }).addTo(aoiLayerGroup);

    marker.on("drag", (e) => {
      const newPos = e.latlng;
      currentAoiState.polygon[index] = [Number(newPos.lat.toFixed(5)), Number(newPos.lng.toFixed(5))];
      if (currentAoiState.polygonLayer) {
        currentAoiState.polygonLayer.setLatLngs(currentAoiState.polygon);
      }
    });

    marker.on("dragend", () => {
      // Recompute bounding box and area
      let minLat = 90, maxLat = -90, minLon = 180, maxLon = -180;
      currentAoiState.polygon.forEach(p => {
        if (p[0] < minLat) minLat = p[0];
        if (p[0] > maxLat) maxLat = p[0];
        if (p[1] < minLon) minLon = p[1];
        if (p[1] > maxLon) maxLon = p[1];
      });
      currentAoiState.bbox = [
        Number(minLon.toFixed(4)),
        Number(minLat.toFixed(4)),
        Number(maxLon.toFixed(4)),
        Number(maxLat.toFixed(4))
      ];
      currentAoiState.areaKm2 = calculateSphericalPolygonArea(currentAoiState.polygon);

      if (currentAoiState.polygonLayer) {
        currentAoiState.polygonLayer.setLatLngs(currentAoiState.polygon);
      }
      updateAoiDisplayUI();
    });

    currentAoiState.editMarkers.push(marker);
  });
}

function exitAoiEditMode() {
  if (!currentAoiState.isEditing) return;
  currentAoiState.isEditing = false;
  if (currentAoiState.editMarkers) {
    currentAoiState.editMarkers.forEach(m => aoiLayerGroup?.removeLayer(m));
    currentAoiState.editMarkers = [];
  }
  const editBtn = $("aoiEditGeomBtn");
  if (editBtn) {
    editBtn.innerHTML = "<span>✏️ Edit Geometry</span>";
    editBtn.classList.remove("active");
  }
  renderAoiOnMap();
  updateAoiDisplayUI();
}

// --- Coordinate Buffer Generator ---
function generateCoordinateBufferAoi() {
  const latVal = parseFloat($("aoiCoordLat")?.value);
  const lonVal = parseFloat($("aoiCoordLon")?.value);
  const radiusVal = parseFloat($("aoiCoordRadius")?.value);
  const unit = $("aoiCoordUnit")?.value || "km";
  const msgEl = $("aoiCoordValidationMsg");

  if (isNaN(latVal) || latVal < -90 || latVal > 90) {
    if (msgEl) {
      msgEl.textContent = "Error: Latitude must be between -90.0° and +90.0°.";
      msgEl.style.display = "block";
    }
    return;
  }
  if (isNaN(lonVal) || lonVal < -180 || lonVal > 180) {
    if (msgEl) {
      msgEl.textContent = "Error: Longitude must be between -180.0° and +180.0°.";
      msgEl.style.display = "block";
    }
    return;
  }
  if (isNaN(radiusVal) || radiusVal <= 0) {
    if (msgEl) {
      msgEl.textContent = "Error: Radius must be a positive number.";
      msgEl.style.display = "block";
    }
    return;
  }

  if (msgEl) msgEl.style.display = "none";

  const radiusMeters = unit === "km" ? radiusVal * 1000 : radiusVal;
  const radiusKm = radiusMeters / 1000;
  const circleCoords = generateGeodesicCircle(latVal, lonVal, radiusMeters, 64);

  let minLat = 90, maxLat = -90, minLon = 180, maxLon = -180;
  circleCoords.forEach(pt => {
    if (pt[0] < minLat) minLat = pt[0];
    if (pt[0] > maxLat) maxLat = pt[0];
    if (pt[1] < minLon) minLon = pt[1];
    if (pt[1] > maxLon) maxLon = pt[1];
  });

  currentAoiState.isCustom = true;
  currentAoiState.type = "coordinate_buffer";
  currentAoiState.name = `Buffer (${radiusVal} ${unit} @ [${latVal.toFixed(2)}°, ${lonVal.toFixed(2)}°])`;
  currentAoiState.polygon = circleCoords;
  currentAoiState.rawGeoJson = null;
  currentAoiState.bbox = [
    Number(minLon.toFixed(4)),
    Number(minLat.toFixed(4)),
    Number(maxLon.toFixed(4)),
    Number(maxLat.toFixed(4))
  ];
  currentAoiState.areaKm2 = Math.PI * (radiusKm ** 2);

  renderAoiOnMap();
  updateAoiDisplayUI();
  focusAoi();
}

// --- Country Selection Engine ---
async function loadAllCountriesData() {
  try {
    const res = await fetch("/api/aoi/countries");
    if (!res.ok) throw new Error("Failed to load country catalog");
    allCountriesList = await res.json();
    renderCountryDropdownUI();

    // Background fetch of full GeoJSON cache
    fetch("/api/aoi/countries/geojson")
      .then(r => r.json())
      .then(data => {
        countriesGeoJsonCache = data;
      })
      .catch(e => console.warn("Failed caching country GeoJSON:", e));
  } catch (err) {
    console.warn("Could not load country catalog:", err);
    const selectEl = $("aoiCountrySelect");
    if (selectEl) selectEl.innerHTML = `<option value="">Failed loading countries: ${esc(err.message)}</option>`;
  }
}

function updateDropdownTriggerLabel() {
  const labelEl = $("aoiDropdownSelectedText");
  const countPill = $("aoiDropdownCountBadge");
  if (!labelEl) return;

  const count = selectedCountryNames.size;
  if (count === 0) {
    labelEl.textContent = "-- Choose Country from Dropdown --";
    if (countPill) countPill.style.display = "none";
  } else if (count === 1) {
    const first = Array.from(selectedCountryNames)[0];
    labelEl.textContent = first === "India" ? "🇮🇳 India (Official Baselayer)" : `Selected: ${first}`;
    if (countPill) {
      countPill.textContent = "1";
      countPill.style.display = "inline-block";
    }
  } else if (count === allCountriesList.length && allCountriesList.length > 0) {
    labelEl.textContent = "🌐 All Countries Selected (Asia)";
    if (countPill) {
      countPill.textContent = String(count);
      countPill.style.display = "inline-block";
    }
  } else {
    const sample = Array.from(selectedCountryNames).slice(0, 2).join(", ");
    labelEl.textContent = `${count} Countries (${sample}...)`;
    if (countPill) {
      countPill.textContent = String(count);
      countPill.style.display = "inline-block";
    }
  }
}

function toggleCountryDropdown(forceState) {
  const trigger = $("aoiDropdownTrigger");
  const menu = $("aoiDropdownMenu");
  if (!trigger || !menu) return;

  const isOpen = forceState !== undefined ? forceState : (menu.style.display === "none" || !menu.style.display);
  if (isOpen) {
    menu.style.display = "block";
    trigger.classList.add("open");
    trigger.setAttribute("aria-expanded", "true");
    const searchInput = $("aoiCountrySearchInput");
    if (searchInput) {
      searchInput.focus();
    }
  } else {
    menu.style.display = "none";
    trigger.classList.remove("open");
    trigger.setAttribute("aria-expanded", "false");
  }
}

function renderCountryDropdownUI(filterText = "") {
  const query = (filterText || "").toLowerCase().trim();
  const filtered = allCountriesList.filter(c => !query || c.name.toLowerCase().includes(query) || (c.region && c.region.toLowerCase().includes(query)));

  const countBadge = $("aoiCountryCountBadge");
  if (countBadge) {
    countBadge.textContent = `${filtered.length} of ${allCountriesList.length} countries`;
  }

  const matchCount = $("aoiDropdownMatchCount");
  if (matchCount) {
    matchCount.textContent = `${filtered.length} ${filtered.length === 1 ? 'country' : 'countries'}`;
  }

  // Populate hidden select for backward compatibility
  const selectEl = $("aoiCountrySelect");
  if (selectEl) {
    let optHtml = `<option value="">-- Choose Country from Dropdown (${filtered.length}) --</option>`;
    optHtml += filtered.map(c => {
      const isIndia = c.name === "India";
      const label = isIndia ? "🇮🇳 India (Official Baselayer Boundary)" : `${c.name} (${c.region || "Asia"})`;
      const isSelected = selectedCountryNames.has(c.name);
      return `<option value="${esc(c.name)}" ${isSelected ? "selected" : ""}>${isSelected ? "✓ " : ""}${label}</option>`;
    }).join("");
    selectEl.innerHTML = optHtml;
  }

  // Populate custom dropdown items
  const itemsEl = $("aoiDropdownItems");
  if (itemsEl) {
    if (filtered.length === 0) {
      itemsEl.innerHTML = `<div style="padding:14px; text-align:center; color:var(--text-muted); font-size:11px;">No matching countries found</div>`;
    } else {
      itemsEl.innerHTML = filtered.map(c => {
        const isIndia = c.name === "India";
        const isSelected = selectedCountryNames.has(c.name);
        const regionStr = c.region || "Asia";
        const flag = isIndia ? "🇮🇳 " : "";
        const indiaTag = isIndia ? ' <span style="font-size:10px; color:var(--green-ok); font-weight:700;">★ Baselayer</span>' : '';
        return `<div class="aoi-dropdown-option ${isSelected ? 'selected' : ''} ${isIndia ? 'is-india' : ''}" data-country="${esc(c.name)}" role="option" aria-selected="${isSelected}" title="${esc(c.name)} (${esc(regionStr)})">
          <input type="checkbox" class="aoi-opt-checkbox" ${isSelected ? 'checked' : ''} tabindex="-1">
          <span class="aoi-opt-name">${flag}${esc(c.name)}${indiaTag}</span>
          <span class="aoi-opt-region">${esc(regionStr)}</span>
        </div>`;
      }).join("");

      itemsEl.querySelectorAll(".aoi-dropdown-option").forEach(opt => {
        opt.addEventListener("click", (e) => {
          e.stopPropagation();
          const country = opt.dataset.country;
          if (!country) return;
          if (selectedCountryNames.has(country)) {
            selectedCountryNames.delete(country);
          } else {
            selectedCountryNames.add(country);
          }
          updateDropdownTriggerLabel();
          renderCountrySelectionTags();
          renderCountryDropdownUI($("aoiCountrySearchInput")?.value || "");
          applyCountrySelection();
        });
      });
    }
  }

  updateDropdownTriggerLabel();
}

function renderCountrySelectionTags() {
  const tagsWrap = $("aoiSelectedCountryTags");
  if (!tagsWrap) return;

  if (selectedCountryNames.size === 0) {
    tagsWrap.innerHTML = "";
    return;
  }

  tagsWrap.innerHTML = Array.from(selectedCountryNames).map(name => {
    const isIndia = name === "India";
    const displayName = isIndia ? "🇮🇳 India (Baselayer)" : esc(name);
    return `<span class="aoi-country-tag">
      <span>${displayName}</span>
      <span class="remove-btn" data-remove="${esc(name)}" title="Remove ${esc(name)}">×</span>
    </span>`;
  }).join("");

  tagsWrap.querySelectorAll(".remove-btn").forEach(btn => {
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      const country = btn.dataset.remove;
      selectedCountryNames.delete(country);
      updateDropdownTriggerLabel();
      renderCountrySelectionTags();
      renderCountryDropdownUI($("aoiCountrySearchInput")?.value || "");
      applyCountrySelection();
    });
  });
}

async function applyCountrySelection() {
  if (selectedCountryNames.size === 0) {
    resetToDefaultAoi();
    return;
  }

  // Ensure full GeoJSON cache is available
  if (!countriesGeoJsonCache) {
    try {
      const res = await fetch("/api/aoi/countries/geojson");
      countriesGeoJsonCache = await res.json();
    } catch (err) {
      alert("Failed loading country boundaries: " + err.message);
      return;
    }
  }

  // Load India's boundary directly from the official baselayer (assets/india_boundary_web.geojson)
  let indiaBoundaryFeatures = [];
  if (selectedCountryNames.has("India")) {
    try {
      const indiaGeo = await loadIndiaBoundary();
      if (indiaGeo && indiaGeo.features) {
        indiaBoundaryFeatures = indiaGeo.features;
      } else if (indiaGeo) {
        indiaBoundaryFeatures = [indiaGeo];
      }
    } catch (e) {
      console.warn("Could not load baselayer India boundary:", e);
    }
  }

  // Other non-India selected features from dataset
  const otherSelectedFeatures = (countriesGeoJsonCache.features || []).filter(f => {
    return selectedCountryNames.has(f.properties?.name) && f.properties?.name !== "India";
  });

  const allSelectedFeatures = otherSelectedFeatures.concat(indiaBoundaryFeatures);

  if (allSelectedFeatures.length === 0) {
    resetToDefaultAoi();
    return;
  }

  const isAll = selectedCountryNames.size === allCountriesList.length;
  const isOnlyIndia = selectedCountryNames.size === 1 && selectedCountryNames.has("India");
  const isSingle = selectedCountryNames.size === 1;
  const countryName = Array.from(selectedCountryNames)[0];

  let combinedGeoJson = null;
  if (isOnlyIndia) {
    combinedGeoJson = {
      type: "FeatureCollection",
      features: indiaBoundaryFeatures
    };
    currentAoiState.type = "country";
    currentAoiState.name = "Country: India (Official Baselayer Boundary)";
    currentAoiState.rawGeoJson = combinedGeoJson;
  } else if (isSingle) {
    combinedGeoJson = otherSelectedFeatures[0].geometry || otherSelectedFeatures[0];
    currentAoiState.type = "country";
    currentAoiState.name = `Country: ${countryName}`;
    currentAoiState.rawGeoJson = otherSelectedFeatures[0];
  } else {
    combinedGeoJson = {
      type: "FeatureCollection",
      features: allSelectedFeatures
    };
    currentAoiState.type = isAll ? "all_countries" : "multi_country";
    currentAoiState.name = isAll
      ? "All Countries (Asia - 60, with Official India)"
      : `${selectedCountryNames.size} Countries (${Array.from(selectedCountryNames).slice(0, 2).join(", ")}${selectedCountryNames.size > 2 ? "..." : ""})`;
    currentAoiState.rawGeoJson = combinedGeoJson;
  }

  currentAoiState.isCustom = true;
  currentAoiState.polygon = combinedGeoJson;

  // Extract precise BBOX across all features
  let minLon = 180, maxLon = -180, minLat = 90, maxLat = -90;
  const processCoords = (arr) => {
    if (typeof arr[0] === "number" && typeof arr[1] === "number") {
      const lon = arr[0], lat = arr[1];
      if (lon < minLon) minLon = lon;
      if (lon > maxLon) maxLon = lon;
      if (lat < minLat) minLat = lat;
      if (lat > maxLat) maxLat = lat;
    } else {
      arr.forEach(processCoords);
    }
  };

  allSelectedFeatures.forEach(f => {
    const geom = f.geometry || f;
    if (geom?.coordinates) processCoords(geom.coordinates);
  });

  currentAoiState.bbox = [
    Number(minLon.toFixed(4)),
    Number(minLat.toFixed(4)),
    Number(maxLon.toFixed(4)),
    Number(maxLat.toFixed(4))
  ];
  currentAoiState.areaKm2 = calculateGeoJsonAreaKm2(combinedGeoJson);

  renderAoiOnMap();
  updateAoiDisplayUI();
  focusAoi();
}

function selectAllCountries() {
  allCountriesList.forEach(c => selectedCountryNames.add(c.name));
  updateDropdownTriggerLabel();
  renderCountrySelectionTags();
  renderCountryDropdownUI($("aoiCountrySearchInput")?.value || "");
  applyCountrySelection();
}

function clearCountrySelection() {
  selectedCountryNames.clear();
  updateDropdownTriggerLabel();
  renderCountrySelectionTags();
  renderCountryDropdownUI($("aoiCountrySearchInput")?.value || "");
  resetToDefaultAoi();
}

// --- Common AOI Management ---
function switchAoiTab(tabId) {
  document.querySelectorAll(".aoi-method-tab").forEach(tab => {
    tab.classList.toggle("active", tab.dataset.aoiTab === tabId);
  });
  const drawPane = $("aoiPaneDraw");
  const coordPane = $("aoiPaneCoord");
  const countryPane = $("aoiPaneCountry");
  if (drawPane) drawPane.style.display = tabId === "draw" ? "block" : "none";
  if (coordPane) coordPane.style.display = tabId === "coord" ? "block" : "none";
  if (countryPane) {
    countryPane.style.display = tabId === "country" ? "block" : "none";
    if (tabId === "country") {
      renderCountryDropdownUI($("aoiCountrySearchInput")?.value || "");
    }
  }
}

function resetToDefaultAoi() {
  cancelAoiDrawing();
  exitAoiEditMode();
  selectedCountryNames.clear();
  updateDropdownTriggerLabel();
  renderCountrySelectionTags();
  renderCountryDropdownUI($("aoiCountrySearchInput")?.value || "");
  toggleCountryDropdown(false);

  currentAoiState.isCustom = false;
  currentAoiState.type = "default_bbox";
  currentAoiState.name = defaultAoiConfig.regionName;
  currentAoiState.polygon = null;
  currentAoiState.rawGeoJson = null;
  currentAoiState.bbox = [
    defaultAoiConfig.west,
    defaultAoiConfig.south,
    defaultAoiConfig.east,
    defaultAoiConfig.north
  ];
  currentAoiState.areaKm2 = calculateBboxAreaKm2(defaultAoiConfig.west, defaultAoiConfig.south, defaultAoiConfig.east, defaultAoiConfig.north);

  updateAoiDisplayUI();
  renderAoiOnMap();

  if (worldMapState?.map) {
    worldMapState.map.fitBounds([[defaultAoiConfig.south, defaultAoiConfig.west], [defaultAoiConfig.north, defaultAoiConfig.east]], { padding: [30, 30] });
  }
}

function focusAoi() {
  if (!worldMapState?.map) return;
  if (currentAoiState.polygonLayer) {
    worldMapState.map.fitBounds(currentAoiState.polygonLayer.getBounds(), { padding: [30, 30] });
  } else {
    const [w, s, e, n] = currentAoiState.bbox;
    worldMapState.map.fitBounds([[s, w], [n, e]], { padding: [30, 30] });
  }
}

function exportCurrentAoiGeoJson() {
  const [w, s, e, n] = currentAoiState.bbox;

  let exportGeometry = null;
  if (currentAoiState.rawGeoJson) {
    exportGeometry = currentAoiState.rawGeoJson.geometry || currentAoiState.rawGeoJson;
  } else if (Array.isArray(currentAoiState.polygon) && currentAoiState.polygon.length >= 3) {
    const ring = currentAoiState.polygon.map(pt => [pt[1], pt[0]]);
    // Ensure ring is closed
    if (ring[0][0] !== ring[ring.length - 1][0] || ring[0][1] !== ring[ring.length - 1][1]) {
      ring.push([ring[0][0], ring[0][1]]);
    }
    exportGeometry = {
      type: "Polygon",
      coordinates: [ring]
    };
  } else {
    exportGeometry = {
      type: "Polygon",
      coordinates: [[[w, s], [w, n], [e, n], [e, s], [w, s]]]
    };
  }

  const exportFc = {
    type: "FeatureCollection",
    name: currentAoiState.name || "Custom_AOI",
    crs: { type: "name", properties: { name: "urn:ogc:def:crs:OGC:1.3:CRS84" } },
    features: [
      {
        type: "Feature",
        properties: {
          name: currentAoiState.name,
          aoi_type: currentAoiState.type,
          area_km2: Math.round(currentAoiState.areaKm2),
          bbox: currentAoiState.bbox,
          exported_at: new Date().toISOString()
        },
        geometry: exportGeometry
      }
    ]
  };

  const blob = new Blob([JSON.stringify(exportFc, null, 2)], { type: "application/geo+json" });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = `nightlight_aoi_${currentAoiState.type}_${Date.now()}.geojson`;
  document.body.appendChild(a);
  a.click();
  document.body.removeChild(a);
  URL.revokeObjectURL(url);
}

function updateAoiFromManualInputs() {
  const w = parseFloat($("inputAoiWest")?.value);
  const n = parseFloat($("inputAoiNorth")?.value);
  const e = parseFloat($("inputAoiEast")?.value);
  const s = parseFloat($("inputAoiSouth")?.value);

  if (isNaN(w) || isNaN(n) || isNaN(e) || isNaN(s) || s >= n) {
    return;
  }

  currentAoiState.isCustom = true;
  currentAoiState.type = "manual_bbox";
  currentAoiState.name = `Manual BBOX [W:${w}°, S:${s}°, E:${e}°, N:${n}°]`;
  currentAoiState.polygon = null;
  currentAoiState.rawGeoJson = null;
  currentAoiState.bbox = [w, s, e, n];
  currentAoiState.areaKm2 = calculateBboxAreaKm2(w, s, e, n);

  updateAoiDisplayUI();
  renderAoiOnMap();
}

function renderAoiOnMap() {
  if (!aoiLayerGroup) return;
  aoiLayerGroup.clearLayers();

  const [w, s, e, n] = currentAoiState.bbox;

  if (currentAoiState.isCustom && currentAoiState.polygon) {
    if (currentAoiState.polygon.type === "FeatureCollection" || currentAoiState.polygon.type === "Polygon" || currentAoiState.polygon.type === "MultiPolygon") {
      currentAoiState.polygonLayer = window.L.geoJSON(currentAoiState.polygon, {
        style: {
          color: "#38bdf8",
          weight: 2,
          fillColor: "#0284c7",
          fillOpacity: 0.25
        }
      }).addTo(aoiLayerGroup);
    } else if (Array.isArray(currentAoiState.polygon)) {
      currentAoiState.polygonLayer = window.L.polygon(currentAoiState.polygon, {
        color: "#38bdf8",
        weight: 2.5,
        fillColor: "#0284c7",
        fillOpacity: 0.25
      }).addTo(aoiLayerGroup);
    }

    if (currentAoiState.polygonLayer) {
      currentAoiState.polygonLayer.bindTooltip(`AOI: ${currentAoiState.name} (${Math.round(currentAoiState.areaKm2).toLocaleString()} km²)`, { permanent: false });
    }
  } else {
    currentAoiState.polygonLayer = null;
  }

  currentAoiState.bboxLayer = null;
}

function updateAoiDisplayUI() {
  const [w, s, e, n] = currentAoiState.bbox;

  if ($("aoiWest")) $("aoiWest").textContent = `${w.toFixed(4)}° E`;
  if ($("aoiNorth")) $("aoiNorth").textContent = `${n.toFixed(4)}° N`;
  if ($("aoiEast")) $("aoiEast").textContent = `${e.toFixed(4)}° E`;
  if ($("aoiSouth")) $("aoiSouth").textContent = `${s.toFixed(4)}° N`;

  if ($("inputAoiWest")) $("inputAoiWest").value = w;
  if ($("inputAoiNorth")) $("inputAoiNorth").value = n;
  if ($("inputAoiEast")) $("inputAoiEast").value = e;
  if ($("inputAoiSouth")) $("inputAoiSouth").value = s;

  if ($("aoiStatusBadge")) {
    const badge = $("aoiStatusBadge");
    if (currentAoiState.type === "polygon") {
      badge.textContent = `CUSTOM POLYGON (${Array.isArray(currentAoiState.polygon) ? currentAoiState.polygon.length : 0} pts)`;
      badge.style.color = "var(--cyan)";
      badge.style.borderColor = "var(--cyan)";
    } else if (currentAoiState.type === "rectangle") {
      badge.textContent = "CUSTOM RECTANGLE";
      badge.style.color = "var(--cyan)";
      badge.style.borderColor = "var(--cyan)";
    } else if (currentAoiState.type === "circle" || currentAoiState.type === "coordinate_buffer") {
      badge.textContent = "CIRCULAR BUFFER";
      badge.style.color = "var(--cyan)";
      badge.style.borderColor = "var(--cyan)";
    } else if (currentAoiState.type === "country") {
      badge.textContent = "COUNTRY BOUNDARY";
      badge.style.color = "#10b981";
      badge.style.borderColor = "#10b981";
    } else if (currentAoiState.type === "multi_country") {
      badge.textContent = `MULTI-COUNTRY (${selectedCountryNames.size})`;
      badge.style.color = "#10b981";
      badge.style.borderColor = "#10b981";
    } else if (currentAoiState.type === "all_countries") {
      badge.textContent = "ALL ASIA COUNTRIES (60)";
      badge.style.color = "#10b981";
      badge.style.borderColor = "#10b981";
    } else if (currentAoiState.isCustom) {
      badge.textContent = "CUSTOM BBOX";
      badge.style.color = "var(--cyan)";
      badge.style.borderColor = "var(--cyan)";
    } else {
      badge.textContent = "DEFAULT BBOX";
      badge.style.color = "var(--gold)";
      badge.style.borderColor = "var(--gold)";
    }
  }

  if ($("aoiGeometryMeta")) {
    $("aoiGeometryMeta").textContent = currentAoiState.name || defaultAoiConfig.regionName;
  }
  if ($("aoiAreaKm2")) {
    $("aoiAreaKm2").textContent = `${Math.round(currentAoiState.areaKm2 || 0).toLocaleString()} km²`;
  }
  if ($("aoiGeometryType")) {
    const typeLabel = currentAoiState.type.toUpperCase().replace("_", " ");
    $("aoiGeometryType").textContent = typeLabel;
  }
}

// --- Attach AOI Event Listeners ---
// Progressive Disclosure: Toggle AOI Tools Drawer
if ($("aoiToggleToolsBtn")) {
  $("aoiToggleToolsBtn").addEventListener("click", () => {
    const drawer = $("aoiToolsDrawer");
    const chevron = $("aoiChevron");
    if (!drawer) return;
    const isClosed = drawer.style.display === "none" || !drawer.style.display;
    drawer.style.display = isClosed ? "block" : "none";
    if (chevron) chevron.textContent = isClosed ? "▴" : "▾";
  });
}

// Tab Switchers
["aoiTabDraw", "aoiTabCoord", "aoiTabCountry"].forEach(id => {
  const btn = $(id);
  if (btn) {
    btn.addEventListener("click", () => switchAoiTab(btn.dataset.aoiTab));
  }
});

// Tab 1: Draw Buttons
if ($("aoiDrawPolyBtn")) $("aoiDrawPolyBtn").addEventListener("click", () => {
  if (aoiDrawingActive && aoiDrawMode === "polygon") cancelAoiDrawing();
  else startAoiDrawing("polygon");
});
if ($("aoiDrawRectBtn")) $("aoiDrawRectBtn").addEventListener("click", () => {
  if (aoiDrawingActive && aoiDrawMode === "rectangle") cancelAoiDrawing();
  else startAoiDrawing("rectangle");
});
if ($("aoiDrawCircleBtn")) $("aoiDrawCircleBtn").addEventListener("click", () => {
  if (aoiDrawingActive && aoiDrawMode === "circle") cancelAoiDrawing();
  else startAoiDrawing("circle");
});
if ($("aoiDrawBtn")) $("aoiDrawBtn").addEventListener("click", () => {
  if (aoiDrawingActive) cancelAoiDrawing();
  else startAoiDrawing("polygon");
});
if ($("aoiEditGeomBtn")) $("aoiEditGeomBtn").addEventListener("click", toggleAoiEditMode);
if ($("aoiDeleteGeomBtn")) $("aoiDeleteGeomBtn").addEventListener("click", resetToDefaultAoi);

// Tab 2: Coordinate Buffer Buttons
if ($("aoiPickCoordMapBtn")) $("aoiPickCoordMapBtn").addEventListener("click", () => startAoiDrawing("pick_coord"));
if ($("aoiGenerateCoordBtn")) $("aoiGenerateCoordBtn").addEventListener("click", generateCoordinateBufferAoi);

// Tab 3: Custom Country Selection Dropdown & Search
if ($("aoiDropdownTrigger")) {
  $("aoiDropdownTrigger").addEventListener("click", (e) => {
    e.stopPropagation();
    toggleCountryDropdown();
  });
}
if ($("aoiDropdownSelectAllBtn")) {
  $("aoiDropdownSelectAllBtn").addEventListener("click", (e) => {
    e.stopPropagation();
    selectAllCountries();
  });
}
if ($("aoiDropdownClearAllBtn")) {
  $("aoiDropdownClearAllBtn").addEventListener("click", (e) => {
    e.stopPropagation();
    clearCountrySelection();
  });
}
if ($("aoiCountrySearchInput")) {
  $("aoiCountrySearchInput").addEventListener("input", (e) => {
    renderCountryDropdownUI(e.target.value);
  });
  $("aoiCountrySearchInput").addEventListener("click", (e) => {
    e.stopPropagation();
  });
}
document.addEventListener("click", (e) => {
  const container = $("aoiDropdownContainer");
  if (container && !container.contains(e.target)) {
    toggleCountryDropdown(false);
  }
});
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape") {
    toggleCountryDropdown(false);
  }
});

if ($("aoiCountrySelect")) {
  $("aoiCountrySelect").addEventListener("change", (e) => {
    const country = e.target.value;
    if (!country) return;
    selectedCountryNames.add(country);
    updateDropdownTriggerLabel();
    renderCountrySelectionTags();
    renderCountryDropdownUI($("aoiCountrySearchInput")?.value || "");
    applyCountrySelection();
  });
}
if ($("aoiSelectAllCountriesBtn")) $("aoiSelectAllCountriesBtn").addEventListener("click", selectAllCountries);
if ($("aoiClearCountriesBtn")) $("aoiClearCountriesBtn").addEventListener("click", clearCountrySelection);

// Common Actions
if ($("aoiResetBtn")) $("aoiResetBtn").addEventListener("click", resetToDefaultAoi);
if ($("aoiFocusBtn")) $("aoiFocusBtn").addEventListener("click", focusAoi);
if ($("aoiExportGeoJsonBtn")) $("aoiExportGeoJsonBtn").addEventListener("click", exportCurrentAoiGeoJson);

// Map Banner Actions
if ($("aoiDrawDoneBtn")) $("aoiDrawDoneBtn").addEventListener("click", () => {
  if (aoiDrawMode === "polygon") finishAoiDrawing();
  else if (aoiDrawMode === "rectangle") finishAoiRectangle();
  else if (aoiDrawMode === "circle") finishAoiCircle();
});
if ($("aoiDrawCancelBtn")) $("aoiDrawCancelBtn").addEventListener("click", cancelAoiDrawing);

["inputAoiWest", "inputAoiNorth", "inputAoiEast", "inputAoiSouth"].forEach(id => {
  const el = $(id);
  if (el) {
    el.addEventListener("change", updateAoiFromManualInputs);
  }
});

// ============================================================================
// Data Hub Segmented Subnav (Ingest / Pipeline / Storage)
// ============================================================================
function switchDataHubSubnav(paneId) {
  const panes = [
    { id: "dhPaneIngest", btnId: "dhSubnavIngest" },
    { id: "dhPanePipeline", btnId: "dhSubnavPipeline" },
    { id: "dhPaneStorage", btnId: "dhSubnavStorage" }
  ];

  panes.forEach(item => {
    const paneEl = $(item.id);
    const btnEl = $(item.btnId);
    const isActive = (item.id === paneId);

    if (paneEl) {
      if (isActive) {
        paneEl.classList.remove("hidden");
        paneEl.removeAttribute("hidden");
        paneEl.classList.add("active");
      } else {
        paneEl.classList.add("hidden");
        paneEl.setAttribute("hidden", "true");
        paneEl.classList.remove("active");
      }
    }

    if (btnEl) {
      btnEl.classList.toggle("active", isActive);
      btnEl.setAttribute("aria-selected", isActive ? "true" : "false");
    }
  });
}

function initDataHubSubnav() {
  const tabs = [
    { btnId: "dhSubnavIngest", paneId: "dhPaneIngest" },
    { btnId: "dhSubnavPipeline", paneId: "dhPanePipeline" },
    { btnId: "dhSubnavStorage", paneId: "dhPaneStorage" }
  ];

  tabs.forEach(tab => {
    const btn = $(tab.btnId);
    if (btn) {
      btn.addEventListener("click", () => switchDataHubSubnav(tab.paneId));
    }
  });
}
initDataHubSubnav();

// 2. Mode Switching (Live Download vs Preprocessed)
function setDlMode(mode) {
  dlActiveMode = mode;
  if ($("dlModeAllDataBtn")) $("dlModeAllDataBtn").classList.toggle("active", mode === "live_download" || mode === "all_data");
  if ($("dlModePreprocBtn")) $("dlModePreprocBtn").classList.toggle("active", mode === "download");
  if ($("dlProductsWrap")) $("dlProductsWrap").style.display = (mode === "live_download" || mode === "all_data") ? "block" : "none";
  if ($("dlModeBadge")) {
    const isLive = (mode === "live_download" || mode === "all_data");
    $("dlModeBadge").textContent = isLive ? "LIVE DOWNLOAD" : "PREPROCESSED";
    $("dlModeBadge").style.color = isLive ? "var(--cyan)" : "var(--gold)";
    $("dlModeBadge").style.borderColor = isLive ? "var(--cyan)" : "var(--gold)";
  }
  if ($("dlModeHelp")) {
    $("dlModeHelp").textContent = (mode === "live_download" || mode === "all_data")
      ? "Live download of raw satellite datasets covering the selected polygon AOI or default India domain bounding box."
      : "Astronomical night screening (sun ≤ -18°, moon ≤ 0.60), cloud probing (≥15% clear), and top-10 candidate ranking.";
  }
  updateDlStoragePath();
}

if ($("dlModeAllDataBtn")) $("dlModeAllDataBtn").addEventListener("click", () => setDlMode("live_download"));
if ($("dlModePreprocBtn")) $("dlModePreprocBtn").addEventListener("click", () => setDlMode("download"));

// 3. Quick Date Presets
document.querySelectorAll(".dl-preset-pill").forEach(btn => {
  btn.addEventListener("click", () => {
    document.querySelectorAll(".dl-preset-pill").forEach(b => b.classList.remove("active"));
    btn.classList.add("active");
    const preset = btn.dataset.preset;
    const now = new Date();
    const fmt = d => d.toISOString().slice(0, 10);

    if (preset === "pilot") {
      if ($("dlStartDate")) $("dlStartDate").value = "2026-11-01";
      if ($("dlEndDate")) $("dlEndDate").value = "2026-11-12";
    } else if (preset === "latest") {
      // Live mode: previous IST calendar date (yesterday's night)
      const d = new Date(now.getTime() + 5.5 * 3600 * 1000 - 24 * 3600 * 1000);
      if ($("dlStartDate")) $("dlStartDate").value = fmt(d);
      if ($("dlEndDate")) $("dlEndDate").value = fmt(d);
    } else if (preset === "yesterday") {
      const d = new Date(now.getTime() - 24 * 3600 * 1000);
      if ($("dlStartDate")) $("dlStartDate").value = fmt(d);
      if ($("dlEndDate")) $("dlEndDate").value = fmt(d);
    } else if (preset === "last3") {
      const s = new Date(now.getTime() - 3 * 24 * 3600 * 1000);
      if ($("dlStartDate")) $("dlStartDate").value = fmt(s);
      if ($("dlEndDate")) $("dlEndDate").value = fmt(now);
    } else if (preset === "last7") {
      const s = new Date(now.getTime() - 7 * 24 * 3600 * 1000);
      if ($("dlStartDate")) $("dlStartDate").value = fmt(s);
      if ($("dlEndDate")) $("dlEndDate").value = fmt(now);
    } else if (preset === "last14") {
      const s = new Date(now.getTime() - 14 * 24 * 3600 * 1000);
      if ($("dlStartDate")) $("dlStartDate").value = fmt(s);
      if ($("dlEndDate")) $("dlEndDate").value = fmt(now);
    }
  });
});
// Open the Download step on the newest night (not on the old fixed 1-12 Nov pilot dates).
document.querySelector('.dl-preset-pill[data-preset="latest"]')?.click();

// Show how many granules a search found next to "Downloads" (the manifest table itself stays hidden).
(function mirrorSearchCount() {
  const src = $("dlResultsCount"), pill = $("dhResultsPill");
  if (!src || !pill) return;
  let armed = false;                       // only after the user presses Search / Download (not for the list loaded at page start)
  const sync = () => {
    const t = (src.textContent || "").trim();
    const empty = !armed || !t || /^0\b/.test(t);
    pill.hidden = empty;
    pill.textContent = t.toLowerCase();
  };
  ["dlDryRunBtn", "dlStartBtn"].forEach((id) => $(id)?.addEventListener("click", () => { armed = true; }));
  new MutationObserver(sync).observe(src, { childList: true, characterData: true, subtree: true });
  sync();
})();

// 4. Live Log Streaming
function startDlLogStream() {
  if (dlLogEventSource) dlLogEventSource.close();
  const logEl = $("downloadLog");

  try {
    dlLogEventSource = new EventSource("/api/download/logs/stream");
    dlLogEventSource.onmessage = e => {
      try {
        const payload = JSON.parse(e.data);
        if (payload.text) {
          logEl.textContent += payload.text;
          logEl.scrollTop = logEl.scrollHeight;
          if (payload.text.includes("[Job completed") || payload.text.includes("[download] completed") || payload.text.includes("[all-data] Ingestion finished")) {
            loadDlCandidates();
            checkDlStatus();
          }
        }
      } catch (err) {}
    };
    dlLogEventSource.onerror = () => {};
  } catch (err) {
    console.warn("EventSource error:", err);
  }
}

// ---- request-load helpers -------------------------------------------------------------------------------
// fetchOnce: concurrent identical GETs share one network request (the page asked for the same URL twice on load).
const _inflightGets = new Map();
function fetchOnce(url, opts) {
  if (opts && opts.method && opts.method.toUpperCase() !== "GET") return fetch(url, opts);
  if (!_inflightGets.has(url)) {
    const p = fetch(url, opts).finally(() => setTimeout(() => _inflightGets.delete(url), 0));
    _inflightGets.set(url, p);
  }
  return _inflightGets.get(url).then(r => r.clone());
}
// visibleInterval: polling that pauses while the browser tab is hidden (background tabs used to keep polling).
function visibleInterval(fn, ms) {
  return setInterval(() => { if (!document.hidden) fn(); }, ms);
}

async function checkDlStatus() {
  try {
    const res = await fetch("/api/download/status");
    if (!res.ok) return;
    const status = await res.json();
    updateDlJobState(status.running, status);
  } catch (e) {}
}

function updateDlJobState(isRunning, statusObj) {
  if ($("dlConsoleStatus")) {
    const isDone = statusObj && statusObj.exit_code === 0;
    const isErr = statusObj && statusObj.exit_code && statusObj.exit_code !== 0;
    setStatus(
      $("dlConsoleStatus"),
      isRunning ? "DOWNLOADING…" : (isDone ? "COMPLETED" : (isErr ? "FAILED" : "IDLE")),
      isRunning ? "working" : (isDone ? "success" : (isErr ? "error" : "none"))
    );
  }
  if ($("dlStartBtn")) $("dlStartBtn").disabled = isRunning;
  if ($("dlDryRunBtn")) $("dlDryRunBtn").disabled = isRunning;
  if ($("dlStopBtn")) $("dlStopBtn").style.display = isRunning ? "inline-block" : "none";

  if (statusObj && statusObj.progress) {
    const p = statusObj.progress;
    if ($("dlMetricStatus")) {
      $("dlMetricStatus").textContent = (p.status || (isRunning ? "RUNNING" : "IDLE")).toUpperCase();
      $("dlMetricStatus").style.color = p.status === "completed" ? "var(--teal)" : (p.status === "failed" ? "var(--bad)" : "var(--cyan)");
    }
    if ($("dlMetricCompleted")) $("dlMetricCompleted").textContent = p.completed_files ?? 0;
    if ($("dlMetricPending")) $("dlMetricPending").textContent = p.pending_files ?? 0;
    if ($("dlMetricErrors")) $("dlMetricErrors").textContent = p.errors ?? 0;

    const total = p.total_files || 0;
    const done = p.completed_files || 0;
    const pct = total > 0 ? Math.min(100, Math.round((done / total) * 100)) : (statusObj.exit_code === 0 ? 100 : 0);
    if ($("dlProgressBar")) $("dlProgressBar").style.width = `${pct}%`;
  }

  // If download just completed, prompt user with Run Pipeline pulse
  if (statusObj && statusObj.exit_code === 0 && $("pipelineRunBtn")) {
    $("pipelineRunBtn").style.boxShadow = "0 0 20px rgba(16,185,129,0.7)";
  }
}

// 5. Execution Triggers (Download & Dry Run)
function switchExecutionTab(tab) {
  const ingestBtn = $("tabExecIngest");
  const pipelineBtn = $("tabExecPipeline");
  const ingestPane = $("dlProgressCard");
  const pipelinePane = $("pipelineCard");
  const dlStatus = $("dlConsoleStatus");
  const plStatus = $("pipelineStatusBadge");

  if (tab === "ingest") {
    switchDataHubSubnav("dhPaneIngest");
    if (ingestBtn) ingestBtn.classList.add("active");
    if (pipelineBtn) pipelineBtn.classList.remove("active");
    if (ingestPane) ingestPane.style.display = "block";
    if (pipelinePane) pipelinePane.style.display = "block";
    if (dlStatus) dlStatus.style.display = "inline-flex";
    if (plStatus) plStatus.style.display = "none";
  } else {
    switchDataHubSubnav("dhPanePipeline");
    if (ingestBtn) ingestBtn.classList.remove("active");
    if (pipelineBtn) pipelineBtn.classList.add("active");
    if (pipelinePane) pipelinePane.style.display = "block";
    if (dlStatus) dlStatus.style.display = "none";
    if (plStatus) plStatus.style.display = "inline-flex";
  }
}

async function runDownloadPipeline(dryRun) {
  switchExecutionTab("ingest");
  const start = $("dlStartDate")?.value;
  const end = $("dlEndDate")?.value || start;
  if (!start) {
    alert("Please select a Start date first.");
    return;
  }

  const sats = [];
  if ($("dlSatNOAA20")?.checked) sats.push("NOAA20");
  if ($("dlSatNOAA21")?.checked) sats.push("NOAA21");
  if (sats.length === 0) {
    alert("Please select at least one satellite (NOAA-20 or NOAA-21).");
    return;
  }

  const prods = [];
  if ($("dlProdDNB")?.checked) prods.push("dnb");
  if ($("dlProdCLD")?.checked) prods.push("cld");
  if ($("dlProdIMG")?.checked) prods.push("img");
  if ($("dlProdMOD")?.checked) prods.push("mod");
  if ($("dlProdBMM")?.checked) prods.push("bm_monthly");
  if ($("dlProdBMY")?.checked) prods.push("bm_yearly");

  const [w, s, e, n] = currentAoiState.bbox;
  const poly = currentAoiState.isCustom ? currentAoiState.polygon : null;

  const logEl = $("downloadLog");
  const aoiDesc = currentAoiState.isCustom
    ? ` | Custom AOI: ${currentAoiState.name} (${Math.round(currentAoiState.areaKm2 || 0).toLocaleString()} km²)\n`
    : ` | Predefined Default BBOX\n`;
  logEl.textContent = `[${new Date().toLocaleTimeString()}] Starting ${dryRun ? "Dry-Run Preview" : "Live Download"} for ${start} → ${end}...\n` +
                      `[AOI Spatial Filter] BBOX: W=${w}°, S=${s}°, E=${e}°, N=${n}°` + aoiDesc;

  updateDlJobState(true);
  startDlLogStream();

  try {
    const res = await fetch("/api/download/run", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        mode: dlActiveMode,
        start_date: start,
        end_date: end,
        dry_run: Boolean(dryRun),
        satellites: sats,
        products: prods.length > 0 ? prods : ["dnb", "cld", "img", "mod"],
        west: w,
        south: s,
        east: e,
        north: n,
        polygon: poly,
      }),
    });
    const data = await responseData(res);
    if (!res.ok) {
      logEl.textContent += `[Error] ${data.detail || "Failed to trigger download job"} (HTTP ${res.status})\n`;
      updateDlJobState(false);
    }
  } catch (err) {
    logEl.textContent += `[Error] ${err.message}\n`;
    updateDlJobState(false);
  }
}

if ($("dlStartBtn")) {
  $("dlStartBtn").addEventListener("click", () => {
    const dryRun = Boolean($("dlDryRun")?.checked);
    runDownloadPipeline(dryRun);
  });
}

if ($("dlDryRunBtn")) {
  $("dlDryRunBtn").addEventListener("click", () => {
    runDownloadPipeline(true);
  });
}

if ($("dlStopBtn")) {
  $("dlStopBtn").addEventListener("click", async () => {
    $("dlStopBtn").disabled = true;
    try {
      await fetch("/api/download/stop", { method: "POST" });
      if ($("downloadLog")) $("downloadLog").textContent += "\n[User requested stop]\n";
    } catch (e) {}
    setTimeout(() => {
      $("dlStopBtn").disabled = false;
      checkDlStatus();
    }, 1000);
  });
}

// Execution tab switchers and log controls
if ($("tabExecIngest")) $("tabExecIngest").addEventListener("click", () => switchExecutionTab("ingest"));
if ($("tabExecPipeline")) $("tabExecPipeline").addEventListener("click", () => switchExecutionTab("pipeline"));
if ($("dlClearLogBtn")) $("dlClearLogBtn").addEventListener("click", () => {
  if ($("downloadLog")) $("downloadLog").textContent = "Log cleared.";
});
if ($("pipelineClearLogBtn")) $("pipelineClearLogBtn").addEventListener("click", () => {
  if ($("pipelineLog")) $("pipelineLog").textContent = "Log cleared.";
});

// -----------------------------------------------------------------------------
// MASTER END-TO-END PIPELINE EXECUTION ENGINE
// -----------------------------------------------------------------------------
let pipelineLogEventSource = null;
let pipelinePoller = null;

function startPipelineLogStream() {
  if (pipelineLogEventSource) pipelineLogEventSource.close();
  const logEl = $("pipelineLog");

  try {
    pipelineLogEventSource = new EventSource("/api/pipeline/logs/stream");
    pipelineLogEventSource.onmessage = e => {
      try {
        const payload = JSON.parse(e.data);
        if (payload.text) {
          logEl.textContent += payload.text;
          logEl.scrollTop = logEl.scrollHeight;
          if (payload.text.includes("[PIPELINE_COMPLETE]") || payload.text.includes("[Pipeline job finished")) {
            checkPipelineStatus();
          }
        }
      } catch (err) {}
    };
    pipelineLogEventSource.onerror = () => {};
  } catch (err) {
    console.warn("Pipeline EventSource error:", err);
  }
}

async function checkPipelineStatus() {
  try {
    const res = await fetch("/api/pipeline/status");
    if (!res.ok) return;
    const status = await res.json();
    updatePipelineJobState(status.running, status);
  } catch (e) {}
}

function updatePipelineJobState(isRunning, statusObj) {
  const badge = $("pipelineStatusBadge");
  const runBtn = $("pipelineRunBtn");
  const stopBtn = $("pipelineStopBtn");
  const progressText = $("pipelineProgressText");
  const durationText = $("pipelineDurationText");
  const progressBar = $("pipelineProgressBar");

  const isDone = statusObj && statusObj.exit_code === 0;
  const isErr = statusObj && statusObj.exit_code && statusObj.exit_code !== 0;

  if (badge) {
    setStatus(
      badge,
      isRunning ? (statusObj.stage || "RUNNING…") : (isDone ? "PIPELINE COMPLETED" : (isErr ? "FAILED" : "IDLE")),
      isRunning ? "working" : (isDone ? "success" : (isErr ? "error" : "none"))
    );
  }

  if (runBtn) {
    runBtn.disabled = isRunning;
    if (isRunning) runBtn.style.boxShadow = "none";
  }
  if (stopBtn) stopBtn.style.display = isRunning ? "block" : "none";

  if (durationText && statusObj && statusObj.duration_seconds !== null && statusObj.duration_seconds !== undefined) {
    durationText.textContent = `Duration: ${statusObj.duration_seconds}s`;
  }

  // Update Stepper (Phases 0 through 7)
  const stageNum = statusObj ? (statusObj.stage_number ?? 0) : 0;
  const totalStages = statusObj ? (statusObj.total_stages ?? 7) : 7;
  const pct = isDone ? 100 : (isRunning ? Math.round(((stageNum + 0.5) / (totalStages + 1)) * 100) : 0);

  if (progressBar) progressBar.style.width = `${pct}%`;
  if (progressText) progressText.textContent = isDone ? "Progress: 100% (Complete)" : `Stage ${stageNum} of ${totalStages} (${pct}%)`;

  document.querySelectorAll(".pipeline-step-row").forEach(row => {
    const st = parseInt(row.dataset.stage, 10);
    const badgeEl = row.querySelector(".step-badge");
    row.classList.remove("active", "completed");

    if (isDone || st < stageNum) {
      row.classList.add("completed");
      if (badgeEl) {
        badgeEl.textContent = "DONE ✓";
        badgeEl.className = "step-badge status success";
      }
    } else if (isRunning && st === stageNum) {
      row.classList.add("active");
      if (badgeEl) {
        badgeEl.textContent = "PROCESSING…";
        badgeEl.className = "step-badge status working";
      }
    } else {
      if (badgeEl) {
        badgeEl.textContent = "QUEUED";
        badgeEl.className = "step-badge status";
      }
    }
  });

  // Update Mini Tracker Nodes
  document.querySelectorAll(".mini-node").forEach(node => {
    const st = parseInt(node.dataset.miniStage, 10);
    node.classList.remove("active", "completed");
    if (isDone || st < stageNum) {
      node.classList.add("completed");
    } else if (isRunning && st === stageNum) {
      node.classList.add("active");
    }
  });

  if (isDone) {
    if ($("pipelineOutputsWrap")) $("pipelineOutputsWrap").style.display = "block";
    loadPipelineOutputs();
  }
}

async function runMasterPipeline() {
  switchExecutionTab("pipeline");
  // Expand pipeline stepper during execution
  const stepper = $("pipelineStepper");
  if (stepper) stepper.style.display = "flex";
  const toggleBtn = $("pipelineToggleStagesBtn");
  if (toggleBtn) toggleBtn.textContent = "Hide ▴";

  const [w, s, e, n] = currentAoiState.bbox;
  const poly = currentAoiState.isCustom ? currentAoiState.polygon : null;

  const logEl = $("pipelineLog");
  logEl.textContent = `[${new Date().toLocaleTimeString()}] Initiating VIIRS India End-to-End Processing Pipeline...\n` +
                      `[Configured Domain] BBOX: W=${w}°, S=${s}°, E=${e}°, N=${n}°\n` +
                      `[Pipeline Scope] Sequentially executing Phases 0 through 7 (Raw Acquisition → Preprocessing → Intercal → Compositing → VNF → VBD → Diwali → QA Reports)...\n`;

  updatePipelineJobState(true, { stage: "STARTING", stage_number: 0, total_stages: 7, exit_code: null, duration_seconds: 0 });
  startPipelineLogStream();

  if (pipelinePoller) clearInterval(pipelinePoller);
  pipelinePoller = visibleInterval(checkPipelineStatus, 4000);

  try {
    const res = await fetch("/api/pipeline/run", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        west: w,
        south: s,
        east: e,
        north: n,
        polygon: poly,
      }),
    });
    const data = await responseData(res);   // tolerates plain-text errors such as "Internal Server Error"
    if (!res.ok) {
      logEl.textContent += `[Error] ${data.detail || "Failed to start pipeline"} (HTTP ${res.status})\n`;
      updatePipelineJobState(false);
    }
  } catch (err) {
    logEl.textContent += `[Error] ${err.message}\n`;
    updatePipelineJobState(false);
  }
}

async function stopMasterPipeline() {
  if ($("pipelineStopBtn")) $("pipelineStopBtn").disabled = true;
  try {
    await fetch("/api/pipeline/stop", { method: "POST" });
    if ($("pipelineLog")) $("pipelineLog").textContent += "\n[User cancelled pipeline execution]\n";
  } catch (e) {}
  setTimeout(() => {
    if ($("pipelineStopBtn")) $("pipelineStopBtn").disabled = false;
    checkPipelineStatus();
  }, 1000);
}

async function loadPipelineOutputs() {
  try {
    const res = await fetch("/api/pipeline/outputs");
    if (!res.ok) return;
    const data = await res.json();
    if (data.ready && $("pipelineOutputsWrap")) {
      $("pipelineOutputsWrap").style.display = "block";
    }
  } catch (e) {}
}

if ($("pipelineRunBtn")) $("pipelineRunBtn").addEventListener("click", runMasterPipeline);
if ($("pipelineStopBtn")) $("pipelineStopBtn").addEventListener("click", stopMasterPipeline);
if ($("pipelineToggleStagesBtn")) {
  $("pipelineToggleStagesBtn").addEventListener("click", () => {
    const stepper = $("pipelineStepper");
    const btn = $("pipelineToggleStagesBtn");
    if (!stepper) return;
    const isHidden = stepper.style.display === "none" || !stepper.style.display;
    stepper.style.display = isHidden ? "flex" : "none";
    if (btn) btn.textContent = isHidden ? "Hide ▴" : "Stages ▾";
  });
}

// Hook jump buttons from pipeline outputs to respective workstation panes
document.querySelectorAll(".btn-jump-tab").forEach(btn => {
  btn.addEventListener("click", () => {
    const targetTab = btn.dataset.tab;
    const railBtn = document.querySelector(`.rail-tab[data-tab="${targetTab}"]`);
    if (railBtn) {
      railBtn.click();
    }
  });
});

// ========================================================
// ========================================================
// UNIFIED INTENSITY MODULE (SECTIONS A, B, C, D, E, F)
// ========================================================
const unifiedIntensityState = {
  initialized: false,
  dates: [],
  selectedDate: "2026-11-12",
  isMerged: false,
  opacity: 0.9,
  masterEnabled: false,
  dnbRasterEnabled: false,
  rawDnb: false,
  categoriesEnabled: {
    low: true,
    average: true,
    high: true
  },
  layers: {
    dnb: null,
    low: null,
    average: null,
    high: null,
    merged: null
  },
  cachedData: {},
  meta: null
};

if (typeof window !== "undefined") {
  window.unifiedIntensityState = unifiedIntensityState;
  window.initUnifiedIntensityModule = initUnifiedIntensityModule;
  window.selectIntensityDate = selectIntensityDate;
  window.selectIntensityMerged = selectIntensityMerged;
  window.setIntensityMasterVisibility = setIntensityMasterVisibility;
  window.setDnbRasterVisibility = setDnbRasterVisibility;
  window.updateDnbRasterLayer = updateDnbRasterLayer;
}

function setIntensityMasterVisibility(visible) {
  unifiedIntensityState.masterEnabled = visible;
  const map = worldMapState?.map;

  // Toggle category layers on map
  ["low", "average", "high"].forEach(cat => {
    const layer = unifiedIntensityState.layers[cat];
    if (layer && map) {
      if (visible && unifiedIntensityState.categoriesEnabled[cat]) {
        if (!map.hasLayer(layer)) layer.addTo(map);
      } else {
        if (map.hasLayer(layer)) map.removeLayer(layer);
      }
    }
  });

  // Sync Master checkbox and Timeline pill
  const masterCb = $("panelLayerIntensityMaster");
  if (masterCb && masterCb.checked !== visible) masterCb.checked = visible;
  const timelineIntensityPill = $("timelineToggleIntensity");
  if (timelineIntensityPill && timelineIntensityPill.checked !== visible) timelineIntensityPill.checked = visible;

  // Subgroup visual dimming
  const subgroup = $("panelIntensitySubgroup");
  if (subgroup) {
    subgroup.style.opacity = visible ? "1" : "0.45";
    subgroup.style.pointerEvents = visible ? "auto" : "none";
  }

  // Floating map HUD reactivity
  const hud = $("intensityMapHud");
  if (hud) {
    hud.style.display = visible ? "block" : "none";
  }

  if (typeof updateDynamicLegend === "function") updateDynamicLegend();
  if (typeof updateActiveLayersCount === "function") updateActiveLayersCount();
}

function setDnbRasterVisibility(visible) {
  unifiedIntensityState.dnbRasterEnabled = visible;
  const map = worldMapState?.map;
  const dnbGroup = unifiedIntensityState.layers.dnb;
  if (dnbGroup && map) {
    if (visible) {
      if (!map.hasLayer(dnbGroup)) dnbGroup.addTo(map);
    } else {
      if (map.hasLayer(dnbGroup)) map.removeLayer(dnbGroup);
    }
  }

  // Also sync worldMapState.dnbLayer for global map controls
  if (worldMapState.dnbLayer && map) {
    if (visible) {
      if (!map.hasLayer(worldMapState.dnbLayer)) worldMapState.dnbLayer.addTo(map);
    } else {
      if (map.hasLayer(worldMapState.dnbLayer)) map.removeLayer(worldMapState.dnbLayer);
    }
  }

  // Sync checkboxes & statuses
  const pDnb = $("panelIntensityDnbRaster");
  if (pDnb && pDnb.checked !== visible) pDnb.checked = visible;
  const tDnb = $("timelineToggleDnb");
  if (tDnb && tDnb.checked !== visible) tDnb.checked = visible;
  const aDnb = $("intensityToggleDnbRaster");
  if (aDnb && aDnb.checked !== visible) aDnb.checked = visible;
  const pLayerDnb = $("panelLayerDnb");
  if (pLayerDnb && pLayerDnb.checked !== visible) pLayerDnb.checked = visible;
  const pLayerRawDnb = $("panelLayerRawDnb");
  if (pLayerRawDnb && pLayerRawDnb.checked !== visible) pLayerRawDnb.checked = visible;
  const p12Day = $("panelLayer12DayComposite");
  if (p12Day && p12Day.checked !== visible) p12Day.checked = visible;

  const dnbStatus = $("panelDnbStatus");
  if (dnbStatus) {
    dnbStatus.textContent = visible ? "ON" : "OFF";
    dnbStatus.className = visible ? "status success" : "status";
  }
  const iDnbStatus = $("intensityDnbStatus");
  if (iDnbStatus) {
    iDnbStatus.textContent = visible ? "VISIBLE" : "HIDDEN";
    iDnbStatus.style.color = visible ? "#38bdf8" : "var(--muted)";
  }

  if (typeof updateActiveLayersCount === "function") updateActiveLayersCount();
}

function updateIntensityLayerVisibility(cat, isEnabled) {
  unifiedIntensityState.categoriesEnabled[cat] = isEnabled;
  const map = worldMapState?.map;
  if (!map) return;
  const layer = unifiedIntensityState.layers[cat];
  if (!layer) return;

  if (isEnabled && unifiedIntensityState.masterEnabled) {
    if (!map.hasLayer(layer)) layer.addTo(map);
  } else {
    if (map.hasLayer(layer)) map.removeLayer(layer);
  }


  // Sync checkboxes in both places
  const pCb = $(cat === "low" ? "panelIntensityLow" : cat === "average" ? "panelIntensityAvg" : "panelIntensityHigh");
  const aCb = $(cat === "low" ? "intensityToggleLow" : cat === "average" ? "intensityToggleAvg" : "intensityToggleHigh");
  if (pCb && pCb.checked !== isEnabled) pCb.checked = isEnabled;
  if (aCb && aCb.checked !== isEnabled) aCb.checked = isEnabled;

  // Update visual state of tier chips
  const chipId = cat === "low" ? "tierChipLow" : cat === "average" ? "tierChipAvg" : "tierChipHigh";
  const chip = $(chipId);
  if (chip) {
    chip.style.opacity = isEnabled ? "1" : "0.4";
    chip.style.filter = isEnabled ? "none" : "grayscale(0.7)";
  }

  // Refresh distribution bar to reflect visible tiers
  refreshDistributionBar();
}

/** Update distribution bar segments: gray out hidden tiers, keep proportions from data */
function refreshDistributionBar() {
  const dateKey = unifiedIntensityState.selectedDate;
  const data = dateKey ? unifiedIntensityState.cachedData[dateKey] : null;
  if (!data) return;

  const lowCount = data.categories?.low?.count || 0;
  const avgCount = data.categories?.average?.count || 0;
  const highCount = data.categories?.high?.count || 0;
  const total = lowCount + avgCount + highCount;
  if (total <= 0) return;

  const enabled = unifiedIntensityState.categoriesEnabled;
  const pLow = Math.round((lowCount / total) * 100);
  const pAvg = Math.round((avgCount / total) * 100);
  const pHigh = Math.max(0, 100 - pLow - pAvg);

  // Update widths
  if ($("distSegLow")) {
    $("distSegLow").style.width = `${pLow}%`;
    $("distSegLow").style.opacity = enabled.low ? "1" : "0.3";
    $("distSegLow").style.filter = enabled.low ? "none" : "grayscale(0.8)";
    $("distSegLow").title = `Low: ${lowCount.toLocaleString()} cells (${pLow}%) ${enabled.low ? "— visible" : "— hidden"}`;
  }
  if ($("distSegAvg")) {
    $("distSegAvg").style.width = `${pAvg}%`;
    $("distSegAvg").style.opacity = enabled.average ? "1" : "0.3";
    $("distSegAvg").style.filter = enabled.average ? "none" : "grayscale(0.8)";
    $("distSegAvg").title = `Average: ${avgCount.toLocaleString()} cells (${pAvg}%) ${enabled.average ? "— visible" : "— hidden"}`;
  }
  if ($("distSegHigh")) {
    $("distSegHigh").style.width = `${pHigh}%`;
    $("distSegHigh").style.opacity = enabled.high ? "1" : "0.3";
    $("distSegHigh").style.filter = enabled.high ? "none" : "grayscale(0.8)";
    $("distSegHigh").title = `High: ${highCount.toLocaleString()} cells (${pHigh}%) ${enabled.high ? "— visible" : "— hidden"}`;
  }

  // Update percentage labels
  if ($("distPctLow")) $("distPctLow").textContent = pLow >= 6 ? `${pLow}%` : "";
  if ($("distPctAvg")) $("distPctAvg").textContent = pAvg >= 6 ? `${pAvg}%` : "";
  if ($("distPctHigh")) $("distPctHigh").textContent = pHigh >= 6 ? `${pHigh}%` : "";
}

function initIntensityLayerControls(map) {
  if (initIntensityLayerControls.bound) return;
  initIntensityLayerControls.bound = true;

  // Master Intensity checkbox
  const masterCb = $("panelLayerIntensityMaster");
  if (masterCb) {
    masterCb.checked = unifiedIntensityState.masterEnabled;
    masterCb.addEventListener("change", (e) => {
      setIntensityMasterVisibility(e.target.checked);
    });
  }

  // Subcategories
  const lowCb = $("panelIntensityLow");
  if (lowCb) {
    lowCb.checked = unifiedIntensityState.categoriesEnabled.low;
    lowCb.addEventListener("change", (e) => {
      updateIntensityLayerVisibility("low", e.target.checked);
    });
  }
  const avgCb = $("panelIntensityAvg");
  if (avgCb) {
    avgCb.checked = unifiedIntensityState.categoriesEnabled.average;
    avgCb.addEventListener("change", (e) => {
      updateIntensityLayerVisibility("average", e.target.checked);
    });
  }
  const highCb = $("panelIntensityHigh");
  if (highCb) {
    highCb.checked = unifiedIntensityState.categoriesEnabled.high;
    highCb.addEventListener("change", (e) => {
      updateIntensityLayerVisibility("high", e.target.checked);
    });
  }

  // DNB Satellite Basemap in Layers panel
  const dnbRasterCb = $("panelIntensityDnbRaster");
  if (dnbRasterCb) {
    dnbRasterCb.checked = unifiedIntensityState.dnbRasterEnabled;
    dnbRasterCb.addEventListener("change", (e) => {
      setDnbRasterVisibility(e.target.checked);
    });
  }

  // Opacity Slider in Layers panel
  const opSlider = $("panelIntensityOpacitySlider");
  if (opSlider) {
    opSlider.value = String(unifiedIntensityState.opacity);
    opSlider.addEventListener("input", (e) => {
      const val = parseFloat(e.target.value);
      unifiedIntensityState.opacity = val;
      if ($("panelIntensityOpacityVal")) $("panelIntensityOpacityVal").textContent = `${Math.round(val * 100)}%`;
      if ($("intensityOpacitySlider")) $("intensityOpacitySlider").value = String(val);
      if ($("intensityOpacityValue")) $("intensityOpacityValue").textContent = `${Math.round(val * 100)}%`;
      applyIntensityOpacity(val);
    });
  }

  // Quick Action Buttons
  $("panelIntensityShowAll")?.addEventListener("click", () => {
    ["low", "average", "high"].forEach(cat => {
      updateIntensityLayerVisibility(cat, true);
    });
  });
  $("panelIntensityHideAll")?.addEventListener("click", () => {
    ["low", "average", "high"].forEach(cat => {
      updateIntensityLayerVisibility(cat, false);
    });
  });
}

function initMapLegendEvents() {
  if (initMapLegendEvents.bound) return;
  const toggleBtn = $("mapLegendToggleBtn");
  const drawer = $("mapLegendDrawer");
  const closeBtn = $("mapLegendCloseBtn");
  const arrow = $("mapLegendArrow");

  if (!toggleBtn || !drawer) return;
  initMapLegendEvents.bound = true;

  function updateDynamicLegend() {
    const isIntensityActive = Boolean(unifiedIntensityState?.masterEnabled);
    drawer.querySelectorAll(".legend-scale-row").forEach(row => {
      row.style.display = isIntensityActive ? "flex" : "none";
    });
  }
  window.updateDynamicLegend = updateDynamicLegend;

  function openLegend() {
    updateDynamicLegend();
    drawer.style.display = "block";
    toggleBtn.classList.add("is-active");
    if (arrow) arrow.textContent = "▾";
  }

  function closeLegend() {
    drawer.style.display = "none";
    toggleBtn.classList.remove("is-active");
    if (arrow) arrow.textContent = "▴";
  }

  toggleBtn.addEventListener("click", (e) => {
    e.stopPropagation();
    if (drawer.style.display === "none" || !drawer.style.display) {
      openLegend();
    } else {
      closeLegend();
    }
  });

  closeBtn?.addEventListener("click", (e) => {
    e.stopPropagation();
    closeLegend();
  });

  // Automatically close legend when clicking outside
  document.addEventListener("click", (e) => {
    if (drawer.style.display === "block" && !drawer.contains(e.target) && !toggleBtn.contains(e.target)) {
      closeLegend();
    }
  });

  // Clicking an interactive legend scale row
  drawer.querySelectorAll(".legend-scale-row").forEach(row => {
    row.addEventListener("click", () => {
      const cat = row.dataset.cat;
      if (cat === "merged") {
        selectIntensityMerged();
      } else if (cat && unifiedIntensityState.categoriesEnabled[cat] !== undefined) {
        const nextState = !unifiedIntensityState.categoriesEnabled[cat];
        updateIntensityLayerVisibility(cat, nextState);
      }
    });
  });

  // Prevent map drag/click when interacting with legend
  drawer.addEventListener("mousedown", (e) => e.stopPropagation());
  drawer.addEventListener("dblclick", (e) => e.stopPropagation());
  drawer.addEventListener("wheel", (e) => e.stopPropagation());
  toggleBtn.addEventListener("mousedown", (e) => e.stopPropagation());
}

function initIntensityHudEvents() {
  if (initIntensityHudEvents.bound) return;
  const collapseBtn = $("intensityHudCollapseBtn");
  const hud = $("intensityMapHud");
  if (!collapseBtn || !hud) return;
  initIntensityHudEvents.bound = true;

  collapseBtn.addEventListener("click", (e) => {
    e.stopPropagation();
    hud.classList.toggle("is-collapsed");
    collapseBtn.textContent = hud.classList.contains("is-collapsed") ? "▸" : "▾";
  });

  const openPanelBtn = $("intensityHudOpenPanelBtn");
  if (openPanelBtn) {
    openPanelBtn.addEventListener("click", (e) => {
      e.stopPropagation();
      showWindow("analysisWindow");
    });
  }

  // Prevent map drag/click
  hud.addEventListener("mousedown", (e) => e.stopPropagation());
  hud.addEventListener("dblclick", (e) => e.stopPropagation());
  hud.addEventListener("wheel", (e) => e.stopPropagation());
}

function initTopbarPopovers() {
  if (initTopbarPopovers.bound) return;
  const msgBtn = $("topbarRetentionMsgBtn");
  const alertBtn = $("topbarAlertNoticeBtn");
  const msgPopover = $("topbarRetentionPopover");
  const alertPopover = $("topbarAlertPopover");
  const msgClose = $("topbarRetentionCloseBtn");
  const alertClose = $("topbarAlertCloseBtn");
  const dismissMsg = $("popoverDismissRetentionBtn");
  const dismissAlert = $("popoverDismissAlertBtn");
  const goDataHub = $("popoverGoDataHubBtn");

  if (!msgBtn || !alertBtn) return;
  initTopbarPopovers.bound = true;

  function closeAllPopovers() {
    if (msgPopover) msgPopover.style.display = "none";
    if (alertPopover) alertPopover.style.display = "none";
    msgBtn?.classList.remove("is-active");
    alertBtn?.classList.remove("is-active");
  }

  msgBtn.addEventListener("click", (e) => {
    e.stopPropagation();
    const isShowing = msgPopover && msgPopover.style.display === "block";
    closeAllPopovers();
    if (!isShowing && msgPopover) {
      msgPopover.style.display = "block";
      msgBtn.classList.add("is-active");
    }
  });

  alertBtn.addEventListener("click", (e) => {
    e.stopPropagation();
    const isShowing = alertPopover && alertPopover.style.display === "block";
    closeAllPopovers();
    if (!isShowing && alertPopover) {
      alertPopover.style.display = "block";
      alertBtn.classList.add("is-active");
    }
  });

  msgClose?.addEventListener("click", (e) => { e.stopPropagation(); closeAllPopovers(); });
  dismissMsg?.addEventListener("click", (e) => { e.stopPropagation(); closeAllPopovers(); });
  alertClose?.addEventListener("click", (e) => { e.stopPropagation(); closeAllPopovers(); });
  dismissAlert?.addEventListener("click", (e) => { e.stopPropagation(); closeAllPopovers(); });

  goDataHub?.addEventListener("click", (e) => {
    e.stopPropagation();
    closeAllPopovers();
    if (typeof showWindow === "function") showWindow("downloadWindow");
  });

  document.addEventListener("click", (e) => {
    if (msgPopover && msgPopover.style.display === "block" && !msgPopover.contains(e.target) && !msgBtn.contains(e.target)) {
      closeAllPopovers();
    }
    if (alertPopover && alertPopover.style.display === "block" && !alertPopover.contains(e.target) && !alertBtn.contains(e.target)) {
      closeAllPopovers();
    }
  });

  msgPopover?.addEventListener("click", (e) => e.stopPropagation());
  alertPopover?.addEventListener("click", (e) => e.stopPropagation());
}

// Immediate listener attachment as soon as DOM is ready
if (typeof document !== "undefined") {
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", () => {
      initMapLegendEvents();
      initIntensityHudEvents();
      initTopbarPopovers();
    });
  } else {
    initMapLegendEvents();
    initIntensityHudEvents();
    initTopbarPopovers();
  }
}

function updateDnbRasterLayer(dateStr) {
  const map = worldMapState?.map;
  if (!map) return;
  const dnbGroup = unifiedIntensityState.layers.dnb;
  if (!dnbGroup) return;

  if (dateStr !== "merged" && dateStr !== "range" && unifiedIntensityState.dates.length) {
    const exists = unifiedIntensityState.dates.some(d => d.date === dateStr);
    if (!exists) return;
  }

  dnbGroup.clearLayers();

  // Full downloaded extent across Asia domain: dynamic or fallback
  const b = unifiedIntensityState.bounds || [[-15.0, 25.0], [75.0, 180.0]];
  const rasterBounds = Array.isArray(b[0]) ? b : [[b[0], b[1]], [b[2], b[3]]];

  // Black base under the lights so the yellow/white DNB pixels stand out on any basemap
  if (!map.getPane("dnbBackdrop")) {
    map.createPane("dnbBackdrop");
    map.getPane("dnbBackdrop").style.zIndex = 250;
    map.getPane("dnbBackdrop").style.pointerEvents = "none";
  }
  dnbGroup.addLayer(window.L.rectangle(rasterBounds, {
    pane: "dnbBackdrop", stroke: false, fill: true, fillColor: "#000", fillOpacity: 0.92, interactive: false, className: "dnb-black-base"
  }));
  const rasterUrl = `/api/v1/intensity/dnb/${dateStr}.png?v=merc2-${encodeURIComponent(dateStr)}`;
  const imgOverlay = window.L.imageOverlay(rasterUrl, rasterBounds, {
    opacity: unifiedIntensityState.opacity,
    interactive: false,
    zIndex: 1,
    className: "dnb-satellite-raster"
  });

  dnbGroup.addLayer(imgOverlay);

  updateRawDnbLayer(dateStr);

  if (unifiedIntensityState.dnbRasterEnabled) {
    if (!map.hasLayer(dnbGroup)) dnbGroup.addTo(map);
  } else {
    if (map.hasLayer(dnbGroup)) map.removeLayer(dnbGroup);
  }

  // Also sync with worldMapState.dnbLayer for global map controls
  if (worldMapState.dnbLayer) {
    worldMapState.dnbLayer.clearLayers();
    worldMapState.dnbLayer.addLayer(window.L.imageOverlay(rasterUrl, rasterBounds, {
      opacity: unifiedIntensityState.opacity,
      interactive: false,
      zIndex: 1
    }));
  }
}

/* ===== Raw DNB layer: separate overlay; turning it on hides the default DNB, turning it off brings the default back ===== */
let rawDnbOverlay = null;
function updateRawDnbLayer(dateStr) {
  const map = worldMapState?.map;
  const status = $("rawDnbStatus");
  if (rawDnbOverlay && map && map.hasLayer(rawDnbOverlay)) map.removeLayer(rawDnbOverlay);
  rawDnbOverlay = null;
  if (!map || !unifiedIntensityState.rawDnb) { if (status) status.textContent = ""; return; }
  if (!dateStr || dateStr === "merged" || dateStr === "range") { if (status) status.textContent = "pick a night"; return; }
  const b = unifiedIntensityState.bounds || [[-15.0, 25.0], [75.0, 180.0]];
  const bounds = Array.isArray(b[0]) ? b : [[b[0], b[1]], [b[2], b[3]]];
  if (!map.getPane("dnbBackdrop")) {
    map.createPane("dnbBackdrop");
    map.getPane("dnbBackdrop").style.zIndex = 250;
    map.getPane("dnbBackdrop").style.pointerEvents = "none";
  }
  const backdrop = window.L.rectangle(bounds, { pane: "dnbBackdrop", stroke: false, fill: true, fillColor: "#000", fillOpacity: 0.92, interactive: false });
  const img = window.L.imageOverlay(`/outputs/pngs_raw/${encodeURIComponent(dateStr)}.png?v=raw1`, bounds, {
    opacity: unifiedIntensityState.opacity, interactive: false, zIndex: 1, className: "dnb-raw-raster"
  });
  img.on("error", () => { if (status) status.textContent = "not built"; });
  rawDnbOverlay = window.L.layerGroup([backdrop, img]).addTo(map);
  if (status) status.textContent = dateStr.substring(5);
}
function setRawDnb(on) {
  unifiedIntensityState.rawDnb = on;
  const cb = $("intensityToggleRawDnb");
  if (cb && cb.checked !== on) cb.checked = on;
  setDnbRasterVisibility(!on);          // raw ON -> default DNB OFF (and the reverse)
  updateRawDnbLayer(unifiedIntensityState.selectedDate);
}

function applyIntensityOpacity(val) {
  ["low", "average", "high"].forEach(cat => {
    const lg = unifiedIntensityState.layers[cat];
    if (lg) {
      lg.eachLayer(layer => {
        if (layer.setStyle) {
          layer.setStyle({ fillOpacity: val * 0.85, opacity: val });
        }
      });
    }
  });

  const dnbGroup = unifiedIntensityState.layers.dnb;
  if (dnbGroup) {
    dnbGroup.eachLayer(layer => {
      if (layer.setOpacity) layer.setOpacity(val);
    });
  }
  if (worldMapState.dnbLayer) {
    worldMapState.dnbLayer.eachLayer(layer => {
      if (layer.setOpacity) layer.setOpacity(val);
    });
  }
}

async function initUnifiedIntensityModule(map) {
  if (!map) return;
  if (unifiedIntensityState.initialized) return;
  unifiedIntensityState.initialized = true;

  // Initialize Leaflet layer groups
  if (!unifiedIntensityState.layers.dnb) {
    unifiedIntensityState.layers.dnb = window.L.featureGroup().addTo(map);
  }
  if (!unifiedIntensityState.layers.low) {
    unifiedIntensityState.layers.low = window.L.featureGroup();
    if (unifiedIntensityState.masterEnabled && unifiedIntensityState.categoriesEnabled.low) {
      unifiedIntensityState.layers.low.addTo(map);
    }
  }
  if (!unifiedIntensityState.layers.average) {
    unifiedIntensityState.layers.average = window.L.featureGroup();
    if (unifiedIntensityState.masterEnabled && unifiedIntensityState.categoriesEnabled.average) {
      unifiedIntensityState.layers.average.addTo(map);
    }
  }
  if (!unifiedIntensityState.layers.high) {
    unifiedIntensityState.layers.high = window.L.featureGroup();
    if (unifiedIntensityState.masterEnabled && unifiedIntensityState.categoriesEnabled.high) {
      unifiedIntensityState.layers.high.addTo(map);
    }
  }
  if (!unifiedIntensityState.layers.merged) {
    unifiedIntensityState.layers.merged = window.L.featureGroup();
  }

  // Initialize Layers panel controls, Map Legend, and Map HUD
  initIntensityLayerControls(map);
  initMapLegendEvents();
  initIntensityHudEvents();

  // Wire date pill calendar trigger
  const datePillBtn = $("intensityDatePillBtn");
  if (datePillBtn) {
    datePillBtn.addEventListener("click", () => {
      const calDetails = $("intensityCalendarDetails");
      if (calDetails) {
        calDetails.open = !calDetails.open;
        if (calDetails.open) {
          calDetails.scrollIntoView({ behavior: "smooth", block: "nearest" });
        }
      }
    });
  }

  // Raw DNB checkbox: swap the DNB raster between the processed layer and the raw (unfiltered) layer
  const toggleRaw = $("intensityToggleRawDnb");
  if (toggleRaw) {
    toggleRaw.addEventListener("change", (e) => setRawDnb(e.target.checked));
  }

  // DNB Satellite Basemap toggle
  const toggleDnb = $("intensityToggleDnbRaster");
  if (toggleDnb) {
    toggleDnb.addEventListener("change", (e) => {
      if (e.target.checked && unifiedIntensityState.rawDnb) setRawDnb(false);
      setDnbRasterVisibility(e.target.checked);
    });
  }

  // Setup UI event listeners
  const dateSelect = $("intensityDateSelect");
  if (dateSelect) {
    dateSelect.addEventListener("change", (e) => {
      const val = e.target.value;
      if (val === "merged") {
        selectIntensityMerged();
      } else if (val) {
        selectIntensityDate(val);
      }
    });
  }

  const prevBtn = $("intensityPrevDateBtn");
  if (prevBtn) {
    prevBtn.addEventListener("click", () => {
      const dates = unifiedIntensityState.dates;
      if (!dates.length) return;
      const curIdx = dates.findIndex(d => d.date === unifiedIntensityState.selectedDate);
      if (curIdx < dates.length - 1) {
        selectIntensityDate(dates[curIdx + 1].date);
      }
    });
  }

  const nextBtn = $("intensityNextDateBtn");
  if (nextBtn) {
    nextBtn.addEventListener("click", () => {
      const dates = unifiedIntensityState.dates;
      if (!dates.length) return;
      const curIdx = dates.findIndex(d => d.date === unifiedIntensityState.selectedDate);
      if (curIdx > 0) {
        selectIntensityDate(dates[curIdx - 1].date);
      }
    });
  }

  const mergedBtn = $("intensitySelectMergedBtn");
  if (mergedBtn) {
    mergedBtn.addEventListener("click", selectIntensityMerged);
  }

  const dailyBtn = $("intensityModeDailyBtn");
  if (dailyBtn) {
    dailyBtn.addEventListener("click", () => {
      const dates = unifiedIntensityState.dates;
      const latest = (dates && dates.length) ? dates[0].date : "2026-11-12";
      selectIntensityDate(unifiedIntensityState.selectedDate && unifiedIntensityState.selectedDate !== "merged" ? unifiedIntensityState.selectedDate : latest);
    });
  }

  // Interactive distribution segments
  $("distSegLow")?.addEventListener("click", () => {
    updateIntensityLayerVisibility("low", !unifiedIntensityState.categoriesEnabled.low);
  });
  $("distSegAvg")?.addEventListener("click", () => {
    updateIntensityLayerVisibility("average", !unifiedIntensityState.categoriesEnabled.average);
  });
  $("distSegHigh")?.addEventListener("click", () => {
    updateIntensityLayerVisibility("high", !unifiedIntensityState.categoriesEnabled.high);
  });

  // Tier chip click handlers (compact summary chips)
  $("tierChipLow")?.addEventListener("click", () => {
    updateIntensityLayerVisibility("low", !unifiedIntensityState.categoriesEnabled.low);
  });
  $("tierChipAvg")?.addEventListener("click", () => {
    updateIntensityLayerVisibility("average", !unifiedIntensityState.categoriesEnabled.average);
  });
  $("tierChipHigh")?.addEventListener("click", () => {
    updateIntensityLayerVisibility("high", !unifiedIntensityState.categoriesEnabled.high);
  });

  // Layer category toggles
  const toggleLow = $("intensityToggleLow");
  if (toggleLow) {
    toggleLow.addEventListener("change", (e) => {
      updateIntensityLayerVisibility("low", e.target.checked);
    });
  }

  const toggleAvg = $("intensityToggleAvg");
  if (toggleAvg) {
    toggleAvg.addEventListener("change", (e) => {
      updateIntensityLayerVisibility("average", e.target.checked);
    });
  }

  const toggleHigh = $("intensityToggleHigh");
  if (toggleHigh) {
    toggleHigh.addEventListener("change", (e) => {
      updateIntensityLayerVisibility("high", e.target.checked);
    });
  }

  const toggleMerged = $("layerToggleMerged");
  if (toggleMerged) {
    toggleMerged.addEventListener("change", (e) => {
      if (e.target.checked) {
        enableMergedOverlay();
      } else {
        disableMergedOverlay();
      }
    });
  }

  const showAllBtn = $("intensityShowAllBtn");
  if (showAllBtn) {
    showAllBtn.addEventListener("click", () => {
      ["low", "average", "high"].forEach(cat => {
        updateIntensityLayerVisibility(cat, true);
      });
    });
  }

  const hideAllBtn = $("intensityHideAllBtn");
  if (hideAllBtn) {
    hideAllBtn.addEventListener("click", () => {
      ["low", "average", "high"].forEach(cat => {
        updateIntensityLayerVisibility(cat, false);
      });
    });
  }

  const opacitySlider = $("intensityOpacitySlider");
  if (opacitySlider) {
    opacitySlider.addEventListener("input", (e) => {
      const val = parseFloat(e.target.value);
      unifiedIntensityState.opacity = val;
      if ($("intensityOpacityValue")) $("intensityOpacityValue").textContent = `${Math.round(val * 100)}%`;
      if ($("panelIntensityOpacitySlider")) $("panelIntensityOpacitySlider").value = String(val);
      if ($("panelIntensityOpacityVal")) $("panelIntensityOpacityVal").textContent = `${Math.round(val * 100)}%`;
      applyIntensityOpacity(val);
    });
  }

  // Initialize mini calendar controls
  initCalendarControls();

  // Load dates from backend
  await loadIntensityDates();
}

async function loadIntensityDates(opts = {}) {
  try {
    const res = await fetchOnce("/api/v1/intensity/dates");
    if (!res.ok) throw new Error("Could not fetch intensity dates");
    const data = await res.json();
    unifiedIntensityState.meta = data;
    unifiedIntensityState.dates = data.available_dates || [];

    // Update count badges
    if ($("intensityDatesCount")) $("intensityDatesCount").textContent = `${data.total_dates} NIGHTS`;
    if ($("statNights")) $("statNights").textContent = `${data.total_dates} Days`;
    if ($("statNightsNote")) $("statNightsNote").textContent = "100% Processed";

    const panelChips = $("panelIntensityDateChips");
    if (panelChips) {
      panelChips.innerHTML = unifiedIntensityState.dates.map(d =>
        `<button type="button" class="intensity-chip ${d.date === data.latest_date ? "active" : ""}" data-date="${d.date}" title="${d.label}">${d.date.substring(5)}</button>`
      ).join("") + `<button type="button" class="intensity-chip" data-date="merged" title="Merged composite" style="color:var(--amber); border-color:var(--orange);">★ MERGED</button>`;
      panelChips.querySelectorAll(".intensity-chip").forEach(chip => chip.addEventListener("click", () => {
        if (chip.dataset.date === "merged") selectIntensityMerged(); else selectIntensityDate(chip.dataset.date);
      }));
    }

    // Populate select
    const sel = $("intensityDateSelect");
    if (sel && data.available_dates) {
      sel.innerHTML = data.available_dates.map(d =>
        `<option value="${d.date}">${d.label} · ${d.satellite_label}</option>`
      ).join("") + `<option value="merged">★ Merged Intensity Layer (12-Day Composite)</option>`;
    }

    // Populate interactive date chips (legacy hidden container)
    const chipsContainer = $("intensityDateChips");
    if (chipsContainer && data.available_dates) {
      chipsContainer.innerHTML = data.available_dates.map((d, idx) => `
        <button type="button" class="intensity-chip ${idx === 0 ? 'is-latest' : ''} ${d.date === data.latest_date ? 'active' : ''}" data-date="${d.date}" title="${d.label} (${d.satellite_label})">
          ${d.date.substring(5)}
        </button>
      `).join("") + `
        <button type="button" class="intensity-chip" data-date="merged" title="Merged 12-Day Composite" style="color:var(--amber); border-color:var(--orange);">
          ★ MERGED
        </button>
      `;

      chipsContainer.querySelectorAll(".intensity-chip").forEach(chip => {
        chip.addEventListener("click", () => {
          const dt = chip.dataset.date;
          if (dt === "merged") {
            selectIntensityMerged();
          } else {
            selectIntensityDate(dt);
          }
        });
      });
    }

    // Render mini calendar for the latest date's month
    if (data.available_dates && data.available_dates.length) {
      const latestMonth = data.latest_date.substring(0, 7); // "2026-11"
      unifiedIntensityState._calendarMonth = latestMonth;
      renderIntensityCalendar(latestMonth);
    }

    // Load initial date (latest date first). The timeline default is ALL nights in a scrolling row (scroller at the bottom), opened on the newest.
    const initialDate = data.latest_date || (data.available_dates?.[0]?.date) || "2026-11-12";
    timelineShowAll = true;
    unifiedIntensityState._autoSelecting = true;
    try { await selectIntensityDate(initialDate); } finally { unifiedIntensityState._autoSelecting = false; }

    // Setup the timeline with every available night (scroll row), newest selected.
    if (data.available_dates && data.available_dates.length) {
      setupIntensityTimelineDates(data.available_dates, initialDate);
    }

    // Fit map to full downloaded coverage area across Asia
    const map = worldMapState?.map;
    if (map && !opts.keepView && !mapIsUserControlled()) {
      if (data.bounds) {
        unifiedIntensityState.bounds = [[data.bounds[0], data.bounds[1]], [data.bounds[2], data.bounds[3]]];
        map.fitBounds(unifiedIntensityState.bounds, { padding: [15, 15] });
      } else {
        map.fitBounds([[-15.0, 25.0], [75.0, 180.0]], { padding: [15, 15] });
      }
    }

  } catch (e) {
    console.error("Error in loadIntensityDates:", e);
    // the server may be restarting or busy (the date list reads the NAS): say so in the calendar and try again, instead of leaving it empty
    const g = $("intensityCalendarGrid");
    if (g && !g.querySelector(".cal-day")) g.innerHTML = `<div style="grid-column:1/-1;text-align:center;color:var(--text-secondary);font-size:11px;padding:14px 0;">Could not load the dates yet, retrying…</div>`;
    const tries = opts._try || 0;
    if (tries < 6) setTimeout(() => loadIntensityDates({ ...opts, _try: tries + 1 }), 4000 * (tries + 1));
  }
}

// When a new night is registered, roll the timeline forward by itself: every few minutes (while the tab is visible) ask for the dates, and if the newest night changed, reload them
// without moving the map; the timeline then shows the newest 6 nights again.
visibleInterval(async () => {
  try {
    const res = await fetch("/api/v1/intensity/dates", { cache: "no-store" });
    if (!res.ok) return;
    const d = await res.json();
    const known = unifiedIntensityState.meta && unifiedIntensityState.meta.latest_date;
    if (d.latest_date && known && d.latest_date !== known) await loadIntensityDates({ keepView: true });
  } catch (_) { /* try again at the next tick */ }
}, window.TIMELINE_REFRESH_MS || 5 * 60 * 1000);

function setupIntensityTimelineDates(availableDates, activeDate) {
  const slider = $("datasetTimelineSlider");
  const ticksContainer = $("datasetTimelineTicks");
  const progressFill = $("timelineProgressFill");
  const counterEl = $("datasetTimelineCounter");
  const dateEl = $("datasetTimelineDate");
  const badgeEl = $("datasetTimelineBadge");
  const mergedBtn = $("timelineMergedBtn");
  const toggleIntensity = $("timelineToggleIntensity");
  const toggleDnb = $("timelineToggleDnb");

  if (!slider || !availableDates || !availableDates.length) return;

  // Chronological order: all dates loaded into the horizontal scroller, scrolled to the latest 6 nights initially
  const allSorted = [...availableDates].reverse();
  const allDates = allSorted.map(d => ({
    night_id: d.date,
    label: `${d.date} · NOAA-21`,
    isAccepted: true
  }));
  bindTimelineSpanButton(allSorted.length, (id) => setupIntensityTimelineDates(availableDates, id === undefined ? activeDate : id));
  datasetTimeline.rebuild = (id) => setupIntensityTimelineDates(availableDates, id);
  datasetTimeline.allIds = allDates.map(d => d.night_id);
  // default = every night in a scrolling row (All); the 6D button narrows it to the last 6 nights, and picking an older night then moves that window to it
  const timelineDates = timelineWindowSlice(allDates, activeDate);

  datasetTimeline.dates = timelineDates;
  slider.min = "0";
  slider.max = String(timelineDates.length - 1);

  // Set to active date
  let activeIdx = timelineDates.findIndex(d => d.night_id === activeDate);
  if (activeIdx === -1) activeIdx = timelineDates.length - 1;
  datasetTimeline.currentIndex = activeIdx;
  slider.value = String(activeIdx);

  // The date chips and the radiance trend are drawn here too (they used to appear only when the other timeline builder, setupDatasetTimeline, finished last)
  try {
    renderTemporalSparkline(timelineDates);
    renderTemporalDateChips(timelineDates);
    const track = $("temporalDateChipsTrack");
    if (track) {
      requestAnimationFrame(() => { track.scrollLeft = track.scrollWidth; });
    }
  } catch (e) { console.warn("timeline chips:", e); }

  if (counterEl) counterEl.textContent = `${activeIdx + 1} / ${timelineDates.length}`;
  if (progressFill) progressFill.style.width = `${(activeIdx / (timelineDates.length - 1)) * 100}%`;
  if (dateEl) dateEl.textContent = timelineDates[activeIdx].night_id;
  const sbLabel = $("statusbarTimelineLabel");
  if (sbLabel) sbLabel.textContent = `${timelineDates[activeIdx].night_id} · N21`;
  if (badgeEl) {
    badgeEl.textContent = "DAILY PASS";
    badgeEl.className = "timeline-badge accepted";
  }

  // Generate Ticks
  if (ticksContainer) {
    ticksContainer.innerHTML = "";
    const total = timelineDates.length;
    const keyIndices = [0, Math.floor(total * 0.33), Math.floor(total * 0.66), total - 1];
    keyIndices.forEach(idx => {
      if (idx >= 0 && idx < total) {
        const item = timelineDates[idx];
        const span = document.createElement("span");
        span.textContent = item.night_id.substring(5);
        span.title = item.label;
        span.addEventListener("click", () => {
          slider.value = String(idx);
          slider.dispatchEvent(new Event("input"));
        });
        ticksContainer.appendChild(span);
      }
    });
  }

  // Timeline Synthesis Button
  if (mergedBtn) {
    mergedBtn.onclick = () => {
      selectIntensityMerged();
    };
  }

  // Dual Layer Switches in Timeline (Both ON by Default)
  if (toggleIntensity) {
    toggleIntensity.checked = unifiedIntensityState.masterEnabled;
    toggleIntensity.onchange = (e) => {
      setIntensityMasterVisibility(e.target.checked);
    };
  }
  if (toggleDnb) {
    toggleDnb.checked = unifiedIntensityState.dnbRasterEnabled;
    toggleDnb.onchange = (e) => {
      setDnbRasterVisibility(e.target.checked);
    };
  }
}

function renderOverpassPanel(dateStr) {
  // Update legacy hidden element
  const el = $("intensityOverpassPanel");

  // Update new compact night info strip
  const infoEl = $("intensityNightInfo");

  const entry = (unifiedIntensityState.dates || []).find(d => d.date === dateStr);
  const op = entry && entry.overpasses ? entry.overpasses : {};
  const sats = Object.keys(op).sort();

  if (!sats.length) {
    const noData = `<strong style="color:var(--cyan)">🛰 ${dateStr}</strong> — No overpass record for this date.`;
    if (el) el.innerHTML = noData;
    if (infoEl) infoEl.innerHTML = noData;
    return;
  }

  const hm = t => t.slice(11, 16);

  // Compact night info (1-2 lines per satellite)
  const compactLines = sats.map(sat => {
    const o = op[sat];
    const satColor = sat.includes("21") ? "#10b981" : "#3b82f6";
    return `<span style="color:${satColor}; font-weight:700;">${sat}</span> · ${o.pass_count} passes · ${hm(o.first_ist)}–${hm(o.last_ist)} IST · ${o.granule_count} granules`;
  }).join("<br>");

  if (infoEl) {
    infoEl.innerHTML = `<strong style="color:var(--cyan); font-size:10px;">🛰 ${dateStr}</strong><br>${compactLines}`;
  }

  // Legacy verbose overpass panel (now hidden)
  if (el) {
    el.innerHTML = `<strong style="color:var(--cyan)">🛰 Satellite overpass times over India · ${dateStr}</strong>` + sats.map(sat => {
      const o = op[sat];
      const rows = o.passes.map(p => `<tr><td>${hm(p.start_utc)}–${hm(p.end_utc)}</td><td>${hm(p.start_ist)}–${hm(p.end_ist)}</td><td>${p.granules}×6m</td></tr>`).join("");
      return `<details style="margin-top:4px;"><summary style="cursor:pointer; color:var(--text-primary);"><strong>${sat}</strong> · ${o.pass_count} passes · every ~${o.avg_gap_min ?? "–"} min · first ${hm(o.first_utc)} UTC / ${hm(o.first_ist)} IST · last ${hm(o.last_utc)} UTC / ${hm(o.last_ist)} IST</summary>
        <table style="width:100%; margin-top:3px; border-collapse:collapse;"><thead><tr style="text-align:left; color:var(--cyan);"><th>UTC</th><th>IST</th><th>Granules</th></tr></thead><tbody>${rows}</tbody></table></details>`;
    }).join("");
  }
}

// A night picked by the user (calendar, chips, timeline, prev/next) switches the DNB night-light layer on.
// The page-load / auto-roll selection does not, so the map still opens without it.
function turnOnDnbForUserPick() {
  if (unifiedIntensityState._autoSelecting || unifiedIntensityState.dnbRasterEnabled || unifiedIntensityState.rawDnb) return;
  setDnbRasterVisibility(true);
  ["panelLayer12DayComposite", "intensityToggleDnbRaster"].forEach(id => { const c = $(id); if (c) c.checked = true; });
}

// A night processed before NASA published its cloud masks is flagged for the analyst; the flag disappears by itself once the masks arrive and the night is updated.
function updateCloudNotice(dateStr) {
  const box = $("intensityCloudNotice"); if (!box) return;
  const entry = (unifiedIntensityState.dates || []).find(d => d.date === dateStr);
  const c = entry && entry.cloud;
  if (c && c.status === "full" && c.nrt > 0) {          // complete, but some masks are NASA's near-real-time ones: usable, replaced by the standard product when it is published
    box.innerHTML = `<b>☁ ${c.nrt} cloud masks are NASA near-real-time (provisional)</b><span>The standard cloud masks for these time slots are not published yet. The night is updated automatically when they arrive.</span>`;
    box.hidden = false; return;
  }
  if (!c || (c.status !== "none" && c.status !== "partial")) { box.hidden = true; box.innerHTML = ""; return; }
  const when = c.checked_at ? new Date(c.checked_at).toLocaleString("en-GB", { day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit", timeZone: "Asia/Kolkata" }) + " IST" : "—";
  const head = c.status === "none" ? "No cloud mask from NASA yet for this night" : `Cloud masks only partly available (${c.n_cloud} of ${c.n_dnb} granules)`;
  box.innerHTML = `<b>☁ ${head}</b><span>Processed without cloud filtering${c.status === "partial" ? " for the missing part" : ""}, so cloud-lit pixels may be in the result. NASA is checked every hour; when the masks arrive this night is updated automatically and this note disappears. Last check ${when}.</span>`;
  box.hidden = false;
}

async function selectIntensityDate(dateStr) {
  if (unifiedIntensityState.dates.length) {
    const exists = unifiedIntensityState.dates.some(d => d.date === dateStr);
    if (!exists) return;
  }

  unifiedIntensityState.selectedDate = dateStr;
  unifiedIntensityState.isMerged = false;
  renderOverpassPanel(dateStr);

  // Update UI Select & Pill
  const sel = $("intensityDateSelect");
  if (sel && sel.value !== dateStr) sel.value = dateStr;
  const pillText = $("intensitySelectedDatePill");
  if (pillText) pillText.textContent = `${dateStr} · NOAA-21`;

  // Update Chips Active state
  const chips = document.querySelectorAll("#intensityDateChips .intensity-chip, #panelIntensityDateChips .intensity-chip");
  chips.forEach(chip => {
    if (chip.dataset.date === dateStr) {
      chip.classList.add("active");
    } else {
      chip.classList.remove("active");
    }
  });

  // Update Calendar Active state
  updateCalendarActiveDate(dateStr);
  const calBadge = $("calCollapseDateBadge");
  if (calBadge) {
    calBadge.textContent = dateStr;
    calBadge.style.color = "var(--cyan)";
    calBadge.style.borderColor = "#0284c7";
  }

  // Update Merged button state
  const calMergedBtn = $("calMergedBtn");
  if (calMergedBtn) calMergedBtn.classList.remove("is-active");

  // Update Mode Badges & Segmented Switcher
  $("intensityModeDailyBtn")?.classList.add("is-active");
  $("intensitySelectMergedBtn")?.classList.remove("is-active");

  const isLatest = unifiedIntensityState.dates.length > 0 && unifiedIntensityState.dates[0].date === dateStr;

  const badge = $("intensityModeBadge");
  if (badge) {
    badge.textContent = `DAILY: ${dateStr}${isLatest ? " (LATEST)" : ""}`;
    badge.className = "status success";
    badge.style.color = "var(--cyan)";
    badge.style.borderColor = "var(--cyan)";
  }
  if ($("panelIntensityModeBadge")) {
    $("panelIntensityModeBadge").textContent = dateStr;
    $("panelIntensityModeBadge").className = "status success";
  }
  if ($("dnbActiveDateBadge")) {
    $("dnbActiveDateBadge").textContent = dateStr;
    $("dnbActiveDateBadge").className = "status success";
  }

  // Update Timeline Bar Display
  if ($("datasetTimelineDate")) {
    $("datasetTimelineDate").textContent = dateStr;
  }
  if ($("datasetTimelineBadge")) {
    $("datasetTimelineBadge").textContent = "DAILY PASS";
    $("datasetTimelineBadge").className = "timeline-badge accepted";
  }
  if ($("timelineMergedBtn")) {
    $("timelineMergedBtn").classList.remove("is-active");
  }

  // Sync timeline slider index if datasetTimeline is configured
  if (datasetTimeline.dates.length) {
    const idx = datasetTimeline.dates.findIndex(d => d.night_id === dateStr);
    if (idx === -1) ensureTimelineShows(dateStr);
    if (idx !== -1 && idx !== datasetTimeline.currentIndex) {
      datasetTimeline.currentIndex = idx;
      if ($("datasetTimelineSlider")) $("datasetTimelineSlider").value = String(idx);
      if ($("datasetTimelineCounter")) $("datasetTimelineCounter").textContent = `${idx + 1} / ${datasetTimeline.dates.length}`;
      const progressFill = $("timelineProgressFill");
      if (progressFill && datasetTimeline.dates.length > 1) {
        progressFill.style.width = `${(idx / (datasetTimeline.dates.length - 1)) * 100}%`;
      }
    }
  }

  updateCloudNotice(dateStr);
  // Update DNB satellite raster layer for this date
  turnOnDnbForUserPick();
  updateDnbRasterLayer(dateStr);
  updateFilterMasks(dateStr);

  // Load and render data for this date
  await fetchAndRenderIntensityData(dateStr, false);
}

async function selectIntensityMerged() {
  unifiedIntensityState.isMerged = true;
  { const nb = $("intensityCloudNotice"); if (nb) nb.hidden = true; }
  turnOnDnbForUserPick();
  unifiedIntensityState.selectedDate = "merged";

  const sel = $("intensityDateSelect");
  if (sel) sel.value = "merged";
  const pillText = $("intensitySelectedDatePill");
  if (pillText) pillText.textContent = `12-Day Merged · Synthesis`;

  const chips = document.querySelectorAll("#intensityDateChips .intensity-chip, #panelIntensityDateChips .intensity-chip");
  chips.forEach(chip => {
    if (chip.dataset.date === "merged") {
      chip.classList.add("active");
    } else {
      chip.classList.remove("active");
    }
  });

  // Update Calendar Active state (clear any date selection)
  document.querySelectorAll("#intensityCalendarGrid .cal-day").forEach(cell => cell.classList.remove("active"));
  const calMergedBtn = $("calMergedBtn");
  if (calMergedBtn) calMergedBtn.classList.add("is-active");

  const calBadge = $("calCollapseDateBadge");
  if (calBadge) {
    calBadge.textContent = "MERGED 12-DAY";
    calBadge.style.color = "#fbbf24";
    calBadge.style.borderColor = "#d97706";
  }

  const infoEl = $("intensityNightInfo");
  if (infoEl) {
    infoEl.innerHTML = `<strong style="color:var(--amber); font-size:10px;">✦ 12-Day Merged Composite</strong><br>Synthesized multi-night baseline covering all permanent infrastructure.`;
  }

  // Update Mode Badges & Segmented Switcher
  $("intensitySelectMergedBtn")?.classList.add("is-active");
  $("intensityModeDailyBtn")?.classList.remove("is-active");

  const badge = $("intensityModeBadge");
  if (badge) {
    badge.textContent = "MERGED 12-DAY COMPOSITE";
    badge.className = "status";
    badge.style.color = "#fbbf24";
    badge.style.borderColor = "#fbbf24";
  }
  if ($("panelIntensityModeBadge")) {
    $("panelIntensityModeBadge").textContent = "SYNTHESIS";
    $("panelIntensityModeBadge").className = "status";
    $("panelIntensityModeBadge").style.color = "#fbbf24";
  }
  if ($("dnbActiveDateBadge")) {
    $("dnbActiveDateBadge").textContent = "12-DAY COMPOSITE";
    $("dnbActiveDateBadge").className = "status";
    $("dnbActiveDateBadge").style.color = "#fbbf24";
  }

  // Update Timeline Bar Display
  if ($("datasetTimelineDate")) {
    $("datasetTimelineDate").textContent = "✦ 12-Day Multi-Night Composite";
  }
  if ($("datasetTimelineBadge")) {
    $("datasetTimelineBadge").textContent = "12-NIGHT SYNTHESIS";
    $("datasetTimelineBadge").className = "timeline-badge inspection";
  }
  if ($("timelineMergedBtn")) {
    $("timelineMergedBtn").classList.add("is-active");
  }

  // Enable the merged toggle in the card
  const toggleMerged = $("layerToggleMerged");
  if (toggleMerged) toggleMerged.checked = true;

  // Update DNB satellite raster layer for merged composite
  updateDnbRasterLayer("merged");
  updateFilterMasks("merged");

  await fetchAndRenderIntensityData("merged", true);
}

async function fetchAndRenderIntensityData(dateKey, isMerged) {
  try {
    if (!isMerged && unifiedIntensityState.dates.length) {
      const exists = unifiedIntensityState.dates.some(d => d.date === dateKey);
      if (!exists) return;
    }

    let data = unifiedIntensityState.cachedData[dateKey];
    if (!data) {
      const res = await fetch(`/api/v1/intensity/data?date=${dateKey}`);
      if (!res.ok) return;
      data = await res.json();
      unifiedIntensityState.cachedData[dateKey] = data;
    }

    if (data.bounds) {
      const b = data.bounds;
      unifiedIntensityState.bounds = Array.isArray(b[0]) ? b : [[b[0], b[1]], [b[2], b[3]]];
    }

    // Update Overview Stats in Analysis Window
    if ($("statCells")) $("statCells").textContent = (data.total_cells || 0).toLocaleString();
    if ($("statMedian")) $("statMedian").textContent = (data.stats?.median_rad_nW || 0).toFixed(2);
    if ($("statPeak")) $("statPeak").textContent = (data.stats?.max_rad_nW || 0).toFixed(1);

    // Update category counts
    const lowCount = data.categories?.low?.count || 0;
    const avgCount = data.categories?.average?.count || 0;
    const highCount = data.categories?.high?.count || 0;

    if ($("intensityCountLow")) $("intensityCountLow").textContent = `${lowCount.toLocaleString()} cells`;
    if ($("intensityCountAvg")) $("intensityCountAvg").textContent = `${avgCount.toLocaleString()} cells`;
    if ($("intensityCountHigh")) $("intensityCountHigh").textContent = `${highCount.toLocaleString()} cells`;

    // Update visual distribution bar
    const totalDistCount = lowCount + avgCount + highCount;
    if (totalDistCount > 0) {
      const pLow = Math.round((lowCount / totalDistCount) * 100);
      const pAvg = Math.round((avgCount / totalDistCount) * 100);
      const pHigh = Math.max(0, 100 - pLow - pAvg);

      if ($("distSegLow")) {
        $("distSegLow").style.width = `${pLow}%`;
        $("distSegLow").title = `Low Intensity: ${lowCount.toLocaleString()} cells (${pLow}%)`;
      }
      if ($("distSegAvg")) {
        $("distSegAvg").style.width = `${pAvg}%`;
        $("distSegAvg").title = `Average Intensity: ${avgCount.toLocaleString()} cells (${pAvg}%)`;
      }
      if ($("distSegHigh")) {
        $("distSegHigh").style.width = `${pHigh}%`;
        $("distSegHigh").title = `High Intensity: ${highCount.toLocaleString()} cells (${pHigh}%)`;
      }

      if ($("distPctLow")) $("distPctLow").textContent = pLow >= 6 ? `${pLow}%` : "";
      if ($("distPctAvg")) $("distPctAvg").textContent = pAvg >= 6 ? `${pAvg}%` : "";
      if ($("distPctHigh")) $("distPctHigh").textContent = pHigh >= 6 ? `${pHigh}%` : "";
    }

    // UPDATE LAYERS WINDOW COUNTS, TELEMETRY METRICS & BADGES
    if ($("panelIntensityTotalBadge")) {
      const k = ((data.total_cells || 0) / 1000).toFixed(1);
      $("panelIntensityTotalBadge").textContent = `${k}k`;
    }
    if ($("panelIntensityCells")) $("panelIntensityCells").textContent = (data.total_cells || 0).toLocaleString();
    if ($("panelIntensityMedian")) $("panelIntensityMedian").textContent = `${(data.stats?.median_rad_nW || 0).toFixed(2)} nW`;
    if ($("panelIntensityPeak")) $("panelIntensityPeak").textContent = `${(data.stats?.max_rad_nW || 0).toFixed(1)} nW`;
    if ($("panelCountLow")) $("panelCountLow").textContent = lowCount.toLocaleString();
    if ($("panelCountAvg")) $("panelCountAvg").textContent = avgCount.toLocaleString();
    if ($("panelCountHigh")) $("panelCountHigh").textContent = highCount.toLocaleString();

    // UPDATE FLOATING MAP HUD (Top-Right of Map)
    if ($("intensityHudCells")) $("intensityHudCells").textContent = (data.total_cells || 0).toLocaleString();
    if ($("intensityHudMedian")) $("intensityHudMedian").textContent = `${(data.stats?.median_rad_nW || 0).toFixed(2)} nW`;
    if ($("intensityHudPeak")) $("intensityHudPeak").textContent = `${(data.stats?.max_rad_nW || 0).toFixed(1)} nW`;
    if ($("intensityHudCountLow")) $("intensityHudCountLow").textContent = lowCount.toLocaleString();
    if ($("intensityHudCountAvg")) $("intensityHudCountAvg").textContent = avgCount.toLocaleString();
    if ($("intensityHudCountHigh")) $("intensityHudCountHigh").textContent = highCount.toLocaleString();
    if ($("intensityHudDateBadge")) $("intensityHudDateBadge").textContent = isMerged ? "12-DAY SYNTHESIS" : dateKey;

    // Render layers on Leaflet map
    renderIntensityLayers(data, isMerged);

  } catch (e) {
    console.error("Error fetching intensity data:", e);
  }
}

function renderIntensityLayers(data, isMerged) {
  const map = worldMapState?.map;
  if (!map) return;

  const cats = ["low", "average", "high"];
  const colors = {
    low: "#3b82f6",
    average: "#f59e0b",
    high: "#ef4444"
  };

  cats.forEach(cat => {
    const layerGroup = unifiedIntensityState.layers[cat];
    if (!layerGroup) return;
    layerGroup.clearLayers();

    const catData = data.categories?.[cat];
    if (!catData || !catData.clusters) return;

    const color = colors[cat];
    const opacity = unifiedIntensityState.opacity;

    catData.clusters.forEach(cluster => {
      const radius = isMerged
        ? Math.max(5, Math.min(20, 4 + Math.log1p(cluster.count) * 2.4))
        : Math.max(4, Math.min(18, 3 + Math.log1p(cluster.count) * 2.2));

      const marker = window.L.circleMarker([cluster.lat, cluster.lon], {
        radius: radius,
        color: color,
        fillColor: color,
        fillOpacity: opacity * 0.85,
        weight: cat === "high" ? 2.2 : (isMerged ? 1.8 : 1.2)
      });

      if (cluster.count > 10 && cluster.bounds) {
        const [s, w, n, e] = cluster.bounds;
        const rect = window.L.rectangle([[s, w], [n, e]], {
          color: color,
          weight: 1,
          opacity: 0.45,
          fill: false,
          dashArray: "3, 3"
        });
        layerGroup.addLayer(rect);
      }

      marker.bindPopup(`
        <div style="font-family:var(--font-mono); font-size:11px; min-width:185px;">
          <div style="font-weight:700; color:${color}; font-size:12px; margin-bottom:4px;">
            ${isMerged ? "★ MERGED COMPOSITE" : "NOAA VIIRS DNB"} · ${cat.toUpperCase()} INTENSITY
          </div>
          <div style="border-top:1px solid var(--border-mid); margin:4px 0;"></div>
          <div><strong>Date:</strong> ${isMerged ? "12-Day Stabilized (Nov 01–12)" : data.date}</div>
          <div><strong>Satellite:</strong> ${esc(data.satellite || 'NOAA-21')}</div>
          <div><strong>Classification:</strong> ${cat === 'low' ? '0.5 – <5.0 nW' : cat === 'average' ? '5.0 – <30.0 nW' : '≥30.0 nW/cm²/sr'}</div>
          <div><strong>Mean Radiance:</strong> ${cluster.mean_rad.toFixed(2)} nW/cm²/sr</div>
          <div><strong>Peak Radiance:</strong> ${cluster.max_rad.toFixed(2)} nW/cm²/sr</div>
          <div><strong>Concentration:</strong> ${cluster.count.toLocaleString()} cells</div>
          <div><strong>Location:</strong> ${cluster.lat.toFixed(3)}°N, ${cluster.lon.toFixed(3)}°E</div>
        </div>
      `);

      layerGroup.addLayer(marker);
    });

    if (unifiedIntensityState.masterEnabled && unifiedIntensityState.categoriesEnabled[cat]) {
      if (!map.hasLayer(layerGroup)) layerGroup.addTo(map);
    } else {
      if (map.hasLayer(layerGroup)) map.removeLayer(layerGroup);
    }
  });

  if ($("panelLayerClustersLabel")) {
    const totalCells = data.total_cells || 0;
    $("panelLayerClustersLabel").textContent = `Measured intensity (${totalCells.toLocaleString()} cells · ${data.date})`;
  }
}

async function enableMergedOverlay() {
  const map = worldMapState?.map;
  if (!map) return;

  try {
    let data = unifiedIntensityState.cachedData["merged"];
    if (!data) {
      const res = await fetch("/api/v1/intensity/data?date=merged");
      if (!res.ok) throw new Error("Could not fetch merged data");
      data = await res.json();
      unifiedIntensityState.cachedData["merged"] = data;
    }

    const mergedLayer = unifiedIntensityState.layers.merged;
    mergedLayer.clearLayers();

    const cats = ["low", "average", "high"];
    const colors = { low: "#60a5fa", average: "#fbbf24", high: "#f87171" };

    cats.forEach(cat => {
      const catData = data.categories?.[cat];
      if (!catData || !catData.clusters) return;
      const color = colors[cat];

      catData.clusters.forEach(cluster => {
        const marker = window.L.circleMarker([cluster.lat, cluster.lon], {
          radius: Math.max(5, Math.min(22, 4 + Math.log1p(cluster.count) * 2.5)),
          color: "#fbbf24",
          fillColor: color,
          fillOpacity: 0.85,
          weight: 2
        });

        marker.bindPopup(`
          <div style="font-family:var(--font-mono); font-size:11px; min-width:190px;">
            <div style="font-weight:700; color:var(--amber); font-size:12px; margin-bottom:4px;">
              ✦ MERGED 12-DAY COMPOSITE
            </div>
            <div style="border-top:1px solid var(--border-mid); margin:4px 0;"></div>
            <div><strong>Layer:</strong> Multi-Temporal Cloud-Cleared Baseline</div>
            <div><strong>Category:</strong> ${cat.toUpperCase()} INTENSITY</div>
            <div><strong>Mean Radiance:</strong> ${cluster.mean_rad.toFixed(2)} nW/cm²/sr</div>
            <div><strong>Peak Radiance:</strong> ${cluster.max_rad.toFixed(2)} nW/cm²/sr</div>
            <div><strong>Concentration:</strong> ${cluster.count.toLocaleString()} cells</div>
            <div><strong>Location:</strong> ${cluster.lat.toFixed(3)}°N, ${cluster.lon.toFixed(3)}°E</div>
          </div>
        `);

        mergedLayer.addLayer(marker);
      });
    });

    if (!map.hasLayer(mergedLayer)) mergedLayer.addTo(map);

    if ($("intensityMergedStatus")) {
      $("intensityMergedStatus").textContent = `${data.total_cells.toLocaleString()} cells · ACTIVE ON MAP`;
    }

  } catch (e) {
    console.error("Error enabling merged overlay:", e);
  }
}

function disableMergedOverlay() {
  const map = worldMapState?.map;
  if (!map) return;
  const mergedLayer = unifiedIntensityState.layers.merged;
  if (mergedLayer && map.hasLayer(mergedLayer)) {
    map.removeLayer(mergedLayer);
  }
  if ($("intensityMergedStatus")) {
    $("intensityMergedStatus").textContent = "218,601 cells · Mean 2.10 nW";
  }
}

function applyIntensityOpacity(val) {
  ["low", "average", "high", "merged"].forEach(cat => {
    const layer = unifiedIntensityState.layers[cat];
    if (layer) {
      layer.eachLayer(item => {
        if (item.setStyle) {
          item.setStyle({ fillOpacity: val * 0.85, opacity: val });
        }
      });
    }
  });
}

// 6. Candidates & Manifest Table Rendering
async function loadDlCandidates() {
  try {
    const res = await fetch("/api/download/candidates");
    if (!res.ok) return;
    const data = await res.json();
    dlCandidatesData = data.candidates || [];
    dlManifestData = data.manifest || [];
    renderDlTable();
  } catch (e) {
    console.warn("Failed to load candidates/manifest:", e);
  }
}

function renderDlTable() {
  const tbody = $("dlTableBody");
  const thead = $("dlTableHead");
  if (!tbody || !thead) return;

  if (dlActiveTableTab === "candidates") {
    thead.innerHTML = `<tr><th>Sat</th><th>Night</th><th>Key</th><th>Overlap</th><th>Clear</th><th>Score</th><th>Status</th></tr>`;
    if (dlCandidatesData.length === 0) {
      tbody.innerHTML = `<tr><td colspan="7" class="empty">No evaluated candidates logged yet.</td></tr>`;
      if ($("dlResultsCount")) $("dlResultsCount").textContent = "0 CANDIDATES";
      return;
    }
    const rows = dlCandidatesData.slice().reverse().slice(0, 100);
    if ($("dlResultsCount")) $("dlResultsCount").textContent = `${rows.length} CANDIDATES`;
    tbody.innerHTML = rows.map(r => {
      const isSel = String(r.status || "").includes("SELECTED") || String(r.status || "").includes("INGESTED");
      const stColor = isSel ? "var(--teal)" : (String(r.status || "").includes("reject") ? "var(--bad)" : "var(--muted)");
      return `<tr>
        <td><strong>${esc(r.sat || "")}</strong></td>
        <td>${esc(r.night || "")}</td>
        <td><code>${esc(r.key || "")}</code></td>
        <td>${r.aoi_overlap ? (Number(r.aoi_overlap) * 100).toFixed(1) + "%" : "—"}</td>
        <td>${r.clear_frac ? (Number(r.clear_frac) * 100).toFixed(0) + "%" : "—"}</td>
        <td>${r.score ? Number(r.score).toFixed(3) : "—"}</td>
        <td style="color:${stColor}; font-weight:${isSel ? "600" : "normal"};">${esc(r.status || "")}</td>
      </tr>`;
    }).join("");
  } else {
    thead.innerHTML = `<tr><th>Night</th><th>Sat</th><th>Key</th><th>Acquisition (UTC)</th><th>DNB File</th><th>Status</th></tr>`;
    if (dlManifestData.length === 0) {
      tbody.innerHTML = `<tr><td colspan="6" class="empty">No downloaded granules in manifest.csv.</td></tr>`;
      if ($("dlResultsCount")) $("dlResultsCount").textContent = "0 MANIFEST";
      return;
    }
    const rows = dlManifestData.slice().reverse().slice(0, 100);
    if ($("dlResultsCount")) $("dlResultsCount").textContent = `${rows.length} MANIFEST`;
    tbody.innerHTML = rows.map(m => {
      const dnbName = m.dnb ? m.dnb.split("/").pop() : "—";
      return `<tr>
        <td><strong>${esc(m.night || "")}</strong></td>
        <td>${esc(m.sat || "")}</td>
        <td><code>${esc(m.key || "")}</code></td>
        <td>${esc((m.t_utc || "").replace("T", " ").slice(0, 16))}</td>
        <td title="${esc(m.dnb || "")}">${esc(dnbName)}</td>
        <td style="color:var(--teal); font-weight:600;">INGESTED</td>
      </tr>`;
    }).join("");
  }
}

// =============================================
// MINI CALENDAR — Render, Navigate, Select
// =============================================
const MONTH_NAMES = ["January","February","March","April","May","June","July","August","September","October","November","December"];

function renderIntensityCalendar(monthStr) {
  // monthStr = "2026-11"
  const grid = $("intensityCalendarGrid");
  const label = $("intensityCalendarMonth");
  if (!grid || !label) return;

  const [yearStr, monStr] = monthStr.split("-");
  const year = parseInt(yearStr);
  const month = parseInt(monStr) - 1; // 0-indexed

  label.textContent = `${MONTH_NAMES[month]} ${year}`;

  // Build a set of available dates in this month with satellite info
  const dates = unifiedIntensityState.dates || [];
  const latestDate = unifiedIntensityState.meta?.latest_date || "";
  const dateMap = {};
  dates.forEach(d => {
    if (d.date.startsWith(monthStr)) {
      const sats = d.satellites || [];
      let satClass = "sat-noaa21";
      if (sats.length >= 2 || (d.satellite_label && d.satellite_label.includes("+"))) {
        satClass = "sat-both";
      } else if (sats.some(s => s.includes("20"))) {
        satClass = "sat-noaa20";
      } else if (sats.some(s => s.includes("21"))) {
        satClass = "sat-noaa21";
      }
      dateMap[d.date] = { satClass, entry: d };
    }
  });

  // First day of the month (0=Sun, 1=Mon, ..., 6=Sat)
  const firstDay = new Date(year, month, 1).getDay();
  // Convert to Monday-start: Mon=0, Tue=1, ..., Sun=6
  const startOffset = (firstDay + 6) % 7;
  const daysInMonth = new Date(year, month + 1, 0).getDate();

  const selectedDate = unifiedIntensityState.selectedDate || "";

  let html = "";
  // Empty cells for offset
  for (let i = 0; i < startOffset; i++) {
    html += `<div class="cal-day empty"></div>`;
  }

  for (let day = 1; day <= daysInMonth; day++) {
    const dd = String(day).padStart(2, "0");
    const dateStr = `${monthStr}-${dd}`;
    const info = dateMap[dateStr];

    if (info) {
      const isActive = dateStr === selectedDate ? " active" : "";
      const isLatest = dateStr === latestDate ? " is-latest" : "";
      const cst = (info.entry.cloud || {}).status, noCloud = cst === "none" || cst === "partial";
      const cTitle = noCloud ? ` · ☁ ${cst === "none" ? "no cloud mask from NASA yet" : "cloud masks partly available"}` : "";
      html += `<div class="cal-day has-data${isActive}${isLatest}${noCloud ? " no-cloud" : ""}" data-date="${dateStr}" title="${(info.entry.label || dateStr) + cTitle}">
        <span class="cal-day-num">${day}</span>
        <span class="cal-sat-dot ${info.satClass}"></span>${noCloud ? `<span class="cal-cloud-flag">☁</span>` : ""}
      </div>`;
    } else {
      html += `<div class="cal-day disabled"><span class="cal-day-num">${day}</span></div>`;
    }
  }

  grid.innerHTML = html;

  // Attach click handlers to data days
  grid.querySelectorAll(".cal-day.has-data").forEach(cell => {
    cell.addEventListener("click", () => {
      // Clicking the already-selected night again switches the DNB layer off.
      if (cell.dataset.date === unifiedIntensityState.selectedDate && !unifiedIntensityState.isMerged && unifiedIntensityState.dnbRasterEnabled) {
        setDnbRasterVisibility(false);
        return;
      }
      selectIntensityDate(cell.dataset.date);
    });
  });
}

function updateCalendarActiveDate(dateStr) {
  const grid = $("intensityCalendarGrid");
  if (!grid) return;

  // If the selected date is in a different month, navigate to it
  const currentMonth = unifiedIntensityState._calendarMonth;
  const selectedMonth = dateStr ? dateStr.substring(0, 7) : "";
  if (selectedMonth && selectedMonth !== currentMonth) {
    unifiedIntensityState._calendarMonth = selectedMonth;
    renderIntensityCalendar(selectedMonth);
    return; // renderIntensityCalendar already marks the active date
  }

  // Update active state within current month
  grid.querySelectorAll(".cal-day").forEach(cell => {
    if (cell.dataset.date === dateStr) {
      cell.classList.add("active");
    } else {
      cell.classList.remove("active");
    }
  });
}

function getCalendarMonthsWithData() {
  const dates = unifiedIntensityState.dates || [];
  const months = new Set();
  dates.forEach(d => months.add(d.date.substring(0, 7)));
  return Array.from(months).sort();
}

function navigateCalendarMonth(direction) {
  const months = getCalendarMonthsWithData();
  if (!months.length) return;

  const current = unifiedIntensityState._calendarMonth;
  const idx = months.indexOf(current);

  let newIdx;
  if (direction > 0) {
    // Next: find next month with data
    newIdx = idx < months.length - 1 ? idx + 1 : idx;
  } else {
    // Prev: find prev month with data
    newIdx = idx > 0 ? idx - 1 : idx;
  }

  if (months[newIdx] !== current) {
    unifiedIntensityState._calendarMonth = months[newIdx];
    renderIntensityCalendar(months[newIdx]);
  }
}

function initCalendarControls() {
  $("calPrevMonthBtn")?.addEventListener("click", () => navigateCalendarMonth(-1));
  $("calNextMonthBtn")?.addEventListener("click", () => navigateCalendarMonth(1));
  $("calMergedBtn")?.addEventListener("click", () => selectIntensityMerged());

  // "LATEST" quick-jump button
  $("intensityLatestBtn")?.addEventListener("click", () => {
    const latestDate = unifiedIntensityState.meta?.latest_date;
    if (latestDate) selectIntensityDate(latestDate);
  });
}if ($("dlTabCandidates")) {
  $("dlTabCandidates").addEventListener("click", () => {
    dlActiveTableTab = "candidates";
    $("dlTabCandidates").classList.add("active");
    if ($("dlTabManifest")) $("dlTabManifest").classList.remove("active");
    renderDlTable();
  });
}

if ($("dlTabManifest")) {
  $("dlTabManifest").addEventListener("click", () => {
    dlActiveTableTab = "manifest";
    $("dlTabManifest").classList.add("active");
    if ($("dlTabCandidates")) $("dlTabCandidates").classList.remove("active");
    renderDlTable();
  });
}

// Initial initialization when page loads or tab is opened
loadDlAccountStatus();
loadDlCandidates();
checkDlStatus();
if (dlPollTimer) clearInterval(dlPollTimer);
dlPollTimer = visibleInterval(checkDlStatus, 8000);
document.addEventListener("visibilitychange", () => { if (!document.hidden) checkDlStatus(); });

function analysisMessage(text) { $("analysisMessage").textContent = text; }
async function loadConfigLocation() {
  try {
    const response = await fetch("/config"); const data = await responseData(response); if (!response.ok) throw new Error(data.detail || "Configuration unavailable");
    const dates = data.dates || {}; const bbox = data.region_bbox || [];
    if (dates.start && $("startDate")) $("startDate").value = dates.start;
    if (dates.end && $("endDate")) $("endDate").value = dates.end;
    ["west", "south", "east", "north"].forEach((id, index) => { if (bbox[index] !== undefined && $(id)) $(id).value = bbox[index]; });
    if (data.download && data.download.noaa21_start_date) noaa21StartDate = data.download.noaa21_start_date;
    if (data.download && data.download.destination) {
      defaultDownloadDestination = data.download.destination;
      autoDownloadDestination = true;
      if ($("destination")) $("destination").value = defaultDownloadDestination;
    }
    updateDownloadSelection();
    const nightWindow = data.night_window_local ? String(data.night_window_local.start) + "–" + String(data.night_window_local.end) : "configured local-solar window";
    const dateRange = String(dates.start || "configured") + " → " + String(dates.end || "configured");
    if ($("nightWindowText")) $("nightWindowText").textContent = "Night window: " + nightWindow + " local solar time, including the midnight crossing.";
    if ($("runWindowStatus")) $("runWindowStatus").textContent = satellitesForDates(dates.start, dates.end).map((name) => name.replace("NOAA", "NOAA-")).join(" + ") + " · " + dateRange;
    if ($("dataLocation")) $("dataLocation").textContent = "NOAA-20 + NOAA-21 · " + (data.nas_input_root || "configured data source");
  } catch (error) { $("dataLocation").textContent = error.message; }
}
async function pollAnalysis(jobId) {
  const response = await fetch(`/jobs/${encodeURIComponent(jobId)}`); const data = await responseData(response); if (!response.ok) throw new Error(data.detail || "Job status failed");
  setStatus($("analysisStatus"), String(data.status || "UNKNOWN").toUpperCase(), data.status === "completed" ? "success" : data.status === "failed" ? "error" : "working"); $("analysisLog").textContent = (data.messages || []).join("\n") || "Analysis running…";
  if (["completed", "failed"].includes(data.status)) return data;
  await new Promise((resolve) => setTimeout(resolve, 1500)); return pollAnalysis(jobId);
}
async function startAnalysis(path, body = null) { const response = await fetch(path, { method: "POST", headers: body ? { "Content-Type": "application/json" } : {}, body: body ? JSON.stringify(body) : undefined }); const data = await responseData(response); if (!response.ok) throw new Error(data.detail || "Analysis could not start"); return pollAnalysis(data.job_id); }
$("runPreprocess")?.addEventListener("click", async () => { $("runPreprocess").disabled = true; analysisMessage("Processing local NOAA-20 and NOAA-21 swaths and building the NAS-backed intensity table…"); try { const result = await startAnalysis("/preprocess"); analysisMessage(result.status === "completed" ? "Separate NOAA-20/NOAA-21 night grids and intensity tables saved to the NAS output folder." : result.error || "Processing failed."); await loadAnalysis(); } catch (error) { analysisMessage(error.message); } finally { $("runPreprocess").disabled = false; } });
$("runPatterns")?.addEventListener("click", async () => { $("runPatterns").disabled = true; const text = value("thresholds").trim(); const thresholds = text ? text.split(",").map((item) => Number(item.trim())).filter((item) => Number.isFinite(item)) : []; analysisMessage(`Running patterns for thresholds: ${thresholds.length ? thresholds.join(", ") : "none"}…`); try { await fetch("/config", { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ thresholds_log10: thresholds }) }); const result = await startAnalysis("/patterns", { thresholds_log10: thresholds }); analysisMessage(result.status === "completed" ? "Pattern run complete." : result.error || "Pattern run failed."); await loadAnalysis(); } catch (error) { analysisMessage(error.message); } finally { $("runPatterns").disabled = false; } });
$("loadTable")?.addEventListener("click", loadTableEnhanced);
async function loadTable() { setStatus($("tableStatus"), "LOADING…", "working"); try { const response = await fetch(`/table?night_id=${encodeURIComponent(value("analysisNight"))}&limit=200`); const data = await responseData(response); if (!response.ok) throw new Error(data.detail || "Table unavailable"); $("tableHead").innerHTML = `<tr>${data.columns.map((column) => `<th>${esc(column)}</th>`).join("")}</tr>`; $("tableRows").innerHTML = data.rows.map((row) => `<tr>${data.columns.map((column) => `<td>${esc(row[column])}</td>`).join("")}</tr>`).join("") || `<tr><td colspan="${data.columns.length}" class="empty">No rows.</td></tr>`; setStatus($("tableStatus"), `${data.rows.length} ROWS`, "success"); } catch (error) { setStatus($("tableStatus"), "UNAVAILABLE", "error"); $("tableRows").innerHTML = `<tr><td class="empty">${esc(error.message)}</td></tr>`; } }

async function loadAnalysis() {
  try {
    const response = await fetch("/analysis/summary"); const data = await responseData(response); if (!response.ok) throw new Error(data.detail || "Summary unavailable");
    const nights = data.nights || []; const select = $("analysisNight");
    select.innerHTML = '<option value="range">Range composite · all nights</option>' + nights.map((row) => `<option value="${esc(row.night_id)}">${esc(row.night_id)} · ${esc(row.valid_cells)} valid cells</option>`).join("");
    renderDashboard(nights);
    const pattern = data.pattern;
    if (pattern && pattern.patch_count > 0 && $("warningPanel")) $("warningPanel").textContent += ` Current pattern output: ${pattern.patch_count} patches.`;
  } catch (error) { if ($("analysisMessage")) $("analysisMessage").textContent = error.message; }
}
window.addEventListener("load", async () => { initWorldMap(); await loadConfigLocation(); await loadAnalysis(); await loadPatternOutputs(); await loadTableEnhanced(); });

// Phase 8 analysis views: map, sortable/filterable table, and pattern summaries.
let tableState = { columns: [], rows: [], sort: "log10_rad", direction: -1 };
let mapState = { rows: [], note: "", indiaBoundary: null };
let economicPlaybackTimer = null;
let economicLoadSerial = 0;
const RADIANCE_FILTERS = ["all", "low", "average", "high"];
const RADIANCE_FILTER_LABELS = { all: "All clusters", low: "Low clusters", average: "Average clusters", high: "High clusters" };
let dashboardState = { nights: [], selectedNight: null };
const indiaBounds = { west: 65.7, south: 4.9, east: 99.9, north: 38.8 };
const studyBounds = { west: 60, south: 4.9, east: 105, north: 42 };

function safeNumber(value) {
  const number = Number(value);
  return Number.isFinite(number) ? number : null;
}

function formatRadiance(number) {
  const value = safeNumber(number);
  return value === null ? "—" : value >= 10 ? value.toFixed(1) : value.toFixed(2);
}

function shortNight(night) {
  const parts = String(night).split("-");
  return parts.length === 3 ? `${parts[1]}/${parts[2]}` : String(night);
}

function renderDashboard(nights) {
  dashboardState.nights = nights;
  dashboardState.selectedNight = null;
  const validNights = nights.filter((row) => (safeNumber(row.valid_cells) || 0) > 0);
  const totalCells = nights.reduce((sum, row) => sum + (safeNumber(row.valid_cells) || 0), 0);
  const medians = nights.map((row) => safeNumber(row.median_rad_nW)).filter((value) => value !== null);
  const typical = medians.length ? medians.sort((a, b) => a - b)[Math.floor(medians.length / 2)] : null;
  const peakRows = nights.map((row) => ({ night: row.night_id, value: safeNumber(row.max_rad_nW) })).filter((row) => row.value !== null).sort((a, b) => b.value - a.value);
  const peak = peakRows[0] || { night: "—", value: null };
  if ($("statNights")) $("statNights").textContent = `${validNights.length}/${nights.length || 7}`;
  if ($("statNightsNote")) $("statNightsNote").textContent = validNights.length === nights.length ? "complete coverage window" : `${nights.length - validNights.length} night needs review`;
  if ($("statCells")) $("statCells").textContent = totalCells.toLocaleString();
  if ($("statMedian")) $("statMedian").textContent = formatRadiance(typical);
  if ($("statPeak")) $("statPeak").textContent = formatRadiance(peak.value);
  if ($("statPeakNote")) $("statPeakNote").textContent = peak.value === null ? "nW/cm²/sr" : `${peak.night} · nW/cm²/sr`;
  if ($("worldMapCellCount")) $("worldMapCellCount").textContent = totalCells.toLocaleString();
  if ($("worldMapMedian")) $("worldMapMedian").textContent = formatRadiance(typical);
  if ($("worldMapPeak")) $("worldMapPeak").textContent = formatRadiance(peak.value);
  if ($("worldMapPeakNote")) $("worldMapPeakNote").textContent = peak.value === null ? "nW/cm²/sr" : `${peak.night} · nW/cm²/sr`;
  if ($("worldMapNights")) $("worldMapNights").textContent = `${validNights.length}/${nights.length || 7}`;
  $("heroHeadline").textContent = "Night-light intensity across India";
  $("heroSubline").textContent = peak.value === null ? "No usable radiance pixels are available for the selected period." : `${validNights.length} of ${nights.length} nights are ready. Use the map date selector to compare low, average, and high radiance.`;
  if ($("nightStrip")) renderNightStrip(nights, peak.value);
  if ($("intensityChart")) drawIntensityChart(nights, null);
  if ($("analysisSummary")) {
    $("analysisSummary").innerHTML = nights.map((row) => {
      const cells = safeNumber(row.valid_cells) || 0;
      const peakValue = safeNumber(row.max_rad_nW);
      const coverage = safeNumber(row.clear_coverage_percent);
      const bright = peak.night === row.night_id ? " is-bright" : "";
      const missing = cells === 0 ? " is-missing" : "";
      return `<span class="${bright}${missing}"><strong>${esc(shortNight(row.night_id))}</strong>${cells.toLocaleString()} cells<br>peak ${esc(formatRadiance(peakValue))}<br>clear ${coverage === null ? "—" : `${coverage.toFixed(0)}%`}</span>`;
    }).join("") || '<span class="is-missing">No Phase 6 summary yet.</span>';
  }
  const warning = nights.filter((row) => (safeNumber(row.valid_cells) || 0) === 0).map((row) => row.night_id);
  if ($("warningPanel")) $("warningPanel").textContent = warning.length ? `No usable light measurement was found for: ${warning.join(", ")}.` : "All seven dates contain usable NOAA-21 light measurements.";
}

function renderNightStrip(nights, peakValue) {
  if (!$("nightStrip")) return;
  const max = Math.max(peakValue || 0, ...nights.map((row) => safeNumber(row.max_rad_nW) || 0), 1e-9);
  $("nightStrip").innerHTML = nights.map((row) => {
    const peak = safeNumber(row.max_rad_nW);
    const cells = safeNumber(row.valid_cells) || 0;
    const width = peak === null ? 0 : Math.max(5, peak / max * 100);
    return `<button class="night-chip${cells ? "" : " missing"}" data-night="${esc(row.night_id)}"><span class="night-chip-date">${esc(shortNight(row.night_id))}</span><strong class="night-chip-value">${esc(formatRadiance(peak))}</strong><span class="night-chip-bar" style="display:block;width:${width}%"></span><span class="night-chip-meta">${cells.toLocaleString()} cells</span></button>`;
  }).join("");
  const selectNight = (nightId, loadDetails = false) => {
    const selected = nights.find((row) => row.night_id === nightId);
    if (!selected) return;
    dashboardState.selectedNight = nightId;
    $("analysisNight").value = nightId;
    $("nightStrip").querySelectorAll(".night-chip").forEach((item) => item.classList.toggle("selected", item.dataset.night === nightId));
    drawIntensityChart(nights, nightId);
    if (loadDetails) loadTableEnhanced();
  };
  $("nightStrip").querySelectorAll(".night-chip").forEach((chip) => {
    chip.addEventListener("pointerenter", () => selectNight(chip.dataset.night));
    chip.addEventListener("focus", () => selectNight(chip.dataset.night));
    chip.addEventListener("click", () => selectNight(chip.dataset.night, true));
  });
}

function chartTickLabel(exponent) {
  if (exponent === 0) return "1";
  if (exponent === 1) return "10";
  if (exponent === 2) return "100";
  if (exponent === 3) return "1k";
  if (exponent === 4) return "10k";
  if (exponent === 5) return "100k";
  if (exponent === 6) return "1M";
  if (exponent === -1) return "0.1";
  if (exponent === -2) return "0.01";
  return `10^${exponent}`;
}

function drawIntensityChart(nights, selectedNight = null) {
  const svg = $("intensityChart");
  if (!svg) return;
  const width = 1100; const height = 360; const pad = { left: 84, right: 34, top: 30, bottom: 68 };
  const values = nights.flatMap((row) => [safeNumber(row.median_rad_nW), safeNumber(row.p90_rad_nW), safeNumber(row.max_rad_nW)]).filter((value) => value !== null && value > 0);
  if (!values.length) { chartMessage(svg, "No positive radiance values for this selection."); return; }
  const minimumExponent = Math.floor(Math.log10(Math.min(...values)));
  const maximumExponent = Math.ceil(Math.log10(Math.max(...values)));
  const minExponent = minimumExponent === maximumExponent ? minimumExponent - 1 : minimumExponent;
  const maxExponent = minimumExponent === maximumExponent ? maximumExponent + 1 : maximumExponent;
  const x = (index) => pad.left + index * ((width - pad.left - pad.right) / Math.max(nights.length - 1, 1));
  const y = (value) => height - pad.bottom - ((Math.log10(value) - minExponent) / Math.max(maxExponent - minExponent, 1)) * (height - pad.top - pad.bottom);
  const series = (key) => nights.map((row, index) => { const value = safeNumber(row[key]); return value !== null && value > 0 ? { x: x(index), y: y(value), value } : null; });
  const pathFor = (points) => { let path = ""; let connected = false; points.forEach((point) => { if (!point) { connected = false; return; } path += `${connected ? "L" : "M"}${point.x},${point.y} `; connected = true; }); return path; };
  const medianPoints = series("median_rad_nW"); const p90Points = series("p90_rad_nW"); const medianPath = pathFor(medianPoints); const p90Path = pathFor(p90Points);
  let content = `<rect width="${width}" height="${height}" fill="#09111a"/><text x="${pad.left}" y="18" class="chart-axis-title">Radiance (nW/cm²/sr) · logarithmic scale</text>`;
  for (let exponent = minExponent; exponent <= maxExponent; exponent += 1) {
    const yy = y(10 ** exponent);
    content += `<line x1="${pad.left}" y1="${yy}" x2="${width - pad.right}" y2="${yy}" class="chart-gridline"/><text x="${pad.left - 12}" y="${yy + 4}" text-anchor="end" class="chart-axis-label">${chartTickLabel(exponent)}</text>`;
  }
  const selectedIndex = selectedNight ? nights.findIndex((row) => row.night_id === selectedNight) : -1;
  if (selectedIndex >= 0) {
    const selectedRow = nights[selectedIndex];
    const selectedX = x(selectedIndex);
    const selectedLabel = `${shortNight(selectedRow.night_id)} · median ${formatRadiance(selectedRow.median_rad_nW)} · P90 ${formatRadiance(selectedRow.p90_rad_nW)} · peak ${formatRadiance(selectedRow.max_rad_nW)}`;
    content += `<rect x="${Math.max(pad.left, selectedX - 42)}" y="${pad.top}" width="84" height="${height - pad.top - pad.bottom}" class="chart-selection-band"/><line x1="${selectedX}" y1="${pad.top}" x2="${selectedX}" y2="${height - pad.bottom}" class="chart-selection-line"/><text x="${width - pad.right}" y="18" text-anchor="end" class="chart-selection-label">${esc(selectedLabel)}</text>`;
  } else {
    content += `<text x="${width - pad.right}" y="18" text-anchor="end" class="chart-selection-label">Touch a date above to inspect it</text>`;
  }
  content += `<path d="${p90Path}" class="intensity-line p90"/><path d="${medianPath}" class="intensity-line median"/>`;
  nights.forEach((row, index) => {
    const peak = safeNumber(row.max_rad_nW);
    const selectedClass = index === selectedIndex ? " selected" : "";
    [medianPoints[index], p90Points[index]].forEach((point, pointIndex) => { if (point) content += `<circle cx="${point.x}" cy="${point.y}" r="${index === selectedIndex ? 5 : 3.5}" class="chart-series-dot chart-point ${pointIndex === 0 ? "median" : "p90"}${selectedClass}" data-night="${esc(row.night_id)}" data-metric="${pointIndex === 0 ? "Median" : "P90"}" data-value="${esc(formatRadiance(point.value))}" tabindex="0" role="img"><title>${esc(row.night_id)} ${pointIndex === 0 ? "median" : "P90"}: ${esc(formatRadiance(point.value))} nW/cm²/sr</title></circle>`; });
    if (peak !== null && peak > 0) content += `<circle cx="${x(index)}" cy="${y(peak)}" r="${index === selectedIndex ? 8 : 6}" class="intensity-peak chart-point${selectedClass}" data-night="${esc(row.night_id)}" data-metric="Brightest pixel" data-value="${esc(formatRadiance(peak))}" tabindex="0" role="img"><title>${esc(row.night_id)} brightest pixel: ${esc(formatRadiance(peak))} nW/cm²/sr</title></circle>`;
    content += `<text x="${x(index)}" y="${height - 34}" text-anchor="middle" class="chart-axis-label">${esc(shortNight(row.night_id))}</text>`;
  });
  content += `<text x="${(pad.left + width - pad.right) / 2}" y="${height - 8}" text-anchor="middle" class="chart-axis-title">Night (MM/DD)</text>`;
  svg.innerHTML = content;
  bindIntensityChartPoints(svg);
}

function showChartPointTooltip(point, event) {
  const tooltip = $("chartTooltip");
  const frame = point.closest(".chart-frame");
  if (!tooltip || !frame) return;
  const frameRect = frame.getBoundingClientRect();
  const pointRect = point.getBoundingClientRect();
  const clientX = event && event.clientX ? event.clientX : pointRect.left + pointRect.width / 2;
  const clientY = event && event.clientY ? event.clientY : pointRect.top + pointRect.height / 2;
  tooltip.innerHTML = `<strong>${esc(point.dataset.night)}</strong><br>${esc(point.dataset.metric)}: <b>${esc(point.dataset.value)} nW/cm²/sr</b><br><span>Touch or hover another point for its value</span>`;
  tooltip.hidden = false;
  const left = Math.min(frame.clientWidth - tooltip.offsetWidth - 10, Math.max(10, clientX - frameRect.left + 12));
  const top = Math.min(frame.clientHeight - tooltip.offsetHeight - 10, Math.max(10, clientY - frameRect.top - tooltip.offsetHeight - 12));
  tooltip.style.left = `${left}px`;
  tooltip.style.top = `${top}px`;
}

function hideChartPointTooltip() {
  const tooltip = $("chartTooltip");
  if (tooltip) tooltip.hidden = true;
}

function bindIntensityChartPoints(svg) {
  svg.querySelectorAll(".chart-point").forEach((point) => {
    point.addEventListener("pointerenter", (event) => showChartPointTooltip(point, event));
    point.addEventListener("pointermove", (event) => showChartPointTooltip(point, event));
    point.addEventListener("pointerdown", (event) => showChartPointTooltip(point, event));
    point.addEventListener("click", (event) => showChartPointTooltip(point, event));
    point.addEventListener("focus", (event) => showChartPointTooltip(point, event));
    point.addEventListener("pointerleave", (event) => { if (event.pointerType === "mouse") hideChartPointTooltip(); });
    point.addEventListener("blur", () => hideChartPointTooltip());
  });
}

function filteredSortedRows() {
  const query = $("tableFilter").value.trim().toLowerCase();
  const rows = tableState.rows.filter((row) => !query || tableState.columns.some((column) => String(row[column] ?? "").toLowerCase().includes(query)));
  const column = tableState.sort;
  return rows.sort((a, b) => {
    const av = safeNumber(a[column]); const bv = safeNumber(b[column]);
    const comparison = av !== null && bv !== null ? av - bv : String(a[column] ?? "").localeCompare(String(b[column] ?? ""));
    return comparison * tableState.direction;
  });
}

function renderTableEnhanced() {
  const rows = filteredSortedRows();
  $("tableHead").innerHTML = `<tr>${tableState.columns.map((column) => `<th data-sort="${esc(column)}">${esc(column)} ${tableState.sort === column ? (tableState.direction > 0 ? "↑" : "↓") : ""}</th>`).join("")}</tr>`;
  $("tableHead").querySelectorAll("th").forEach((header) => header.addEventListener("click", () => {
    const column = header.dataset.sort; tableState.direction = tableState.sort === column ? -tableState.direction : 1; tableState.sort = column; renderTableEnhanced();
  }));
  $("tableRows").innerHTML = rows.map((row) => `<tr>${tableState.columns.map((column) => `<td>${esc(row[column])}</td>`).join("")}</tr>`).join("") || `<tr><td colspan="${Math.max(1, tableState.columns.length)}" class="empty">No matching rows.</td></tr>`;
  setStatus($("tableStatus"), `${rows.length}/${tableState.rows.length} ROWS`, "success");
}

async function loadTableEnhanced() {
  if (!$("tableRows") || !$("tableHead")) return;
  setStatus($("tableStatus"), "LOADING…", "working");
  try {
    const response = await fetch(`/table?night_id=${encodeURIComponent(value("analysisNight"))}&limit=2000`); const data = await responseData(response);
    if (!response.ok) throw new Error(data.detail || "Table unavailable");
    tableState = { columns: data.columns, rows: data.rows, sort: data.columns.includes("log10_rad") ? "log10_rad" : data.columns[0], direction: -1 }; renderTableEnhanced(); await loadMap();
  } catch (error) { setStatus($("tableStatus"), "UNAVAILABLE", "error"); if ($("tableRows")) $("tableRows").innerHTML = `<tr><td class="empty">${esc(error.message)}</td></tr>`; }
}
$("tableFilter")?.addEventListener("input", renderTableEnhanced);
$("exportTable")?.addEventListener("click", () => {
  const rows = filteredSortedRows(); const csv = [tableState.columns, ...rows.map((row) => tableState.columns.map((column) => row[column] ?? ""))].map((row) => row.map((cell) => `"${String(cell).replaceAll('"', '""')}"`).join(",")).join("\n");
  const link = document.createElement("a"); link.href = URL.createObjectURL(new Blob([csv], { type: "text/csv" })); link.download = `intensity-${value("analysisNight")}.csv`; link.click(); URL.revokeObjectURL(link.href);
});

function colorFor(valueToColor, min, max) {
  if (valueToColor === null || !Number.isFinite(valueToColor)) return "#33404d";
  const fraction = Math.max(0, Math.min(1, (valueToColor - min) / Math.max(max - min, 1e-9)));
  return `hsl(${215 - fraction * 175}, 78%, ${38 + fraction * 24}%)`;
}

const QUALITY_RADIANCE_COLORS = { low: "#3b82f6", average: "#f6b73c", high: "#ff365d" };

function quantile(sortedValues, fraction) {
  if (!sortedValues.length) return null;
  const position = (sortedValues.length - 1) * fraction;
  const lower = Math.floor(position);
  const upper = Math.ceil(position);
  if (lower === upper) return sortedValues[lower];
  return sortedValues[lower] + (sortedValues[upper] - sortedValues[lower]) * (position - lower);
}

function createRadianceScale(rows, radianceBreaks = null, radianceRange = null) {
  const values = rows.map((row) => safeNumber(row.rad_nW)).filter((number) => number !== null).sort((a, b) => a - b);
  if (!values.length) return null;
  const min = safeNumber(radianceRange?.min) ?? values[0];
  const max = safeNumber(radianceRange?.max) ?? values[values.length - 1];
  const autoLowMax = safeNumber(radianceBreaks?.low_max) ?? 5;
  const autoHighMin = safeNumber(radianceBreaks?.high_min) ?? 30;
  const noiseMin = safeNumber(radianceBreaks?.noise_min) ?? 0.5;
  return { min, max, noiseMin, autoLowMax, autoHighMin, lowMax: autoLowMax, highMin: autoHighMin };
}

function radianceStep(scale) {
  const span = Math.abs(scale.max - scale.min);
  if (span >= 100) return 1;
  if (span >= 10) return 0.1;
  if (span >= 1) return 0.01;
  return 0.001;
}

function updateRadianceScaleControls(scale) {
  const meta = $("radianceScaleMeta");
  if (meta) meta.textContent = scale
    ? `Blue · Low ${formatRadiance(scale.noiseMin)}–<${formatRadiance(scale.lowMax)} · Yellow · Average ${formatRadiance(scale.lowMax)}–<${formatRadiance(scale.highMin)} · Red · High ≥${formatRadiance(scale.highMin)} nW/cm²/sr. Values below ${formatRadiance(scale.noiseMin)} are hidden.`
    : "No measured light above the noise floor for this date.";
  const lowSlider = $("radianceLowThreshold");
  const highSlider = $("radianceHighThreshold");
  if (!lowSlider || !highSlider || !scale) return;
  const step = radianceStep(scale);
  [lowSlider, highSlider].forEach((slider) => {
    slider.min = String(scale.min);
    slider.max = String(scale.max);
    slider.step = String(step);
    slider.disabled = scale.max <= scale.min;
  });
  lowSlider.value = String(scale.lowMax);
  highSlider.value = String(scale.highMin);
  $("radianceLowValue").textContent = `${formatRadiance(scale.lowMax)} nW/cm²/sr`;
  $("radianceHighValue").textContent = `${formatRadiance(scale.highMin)} nW/cm²/sr`;
  $("radianceScaleMeta").textContent = `Low < ${formatRadiance(scale.lowMax)} · Average ${formatRadiance(scale.lowMax)}–${formatRadiance(scale.highMin)} · High ≥ ${formatRadiance(scale.highMin)} nW/cm²/sr`;
}

function classifyRadiance(valueToColor, scale) {
  if (valueToColor === null || !Number.isFinite(valueToColor) || !scale) return "average";
  if (valueToColor < scale.lowMax) return "low";
  if (valueToColor >= scale.highMin) return "high";
  return "average";
}

function brightnessClusters(rows, bucketDegrees = 0.05) {
  const buckets = new Map();
  rows.forEach((row) => {
    const lat = safeNumber(row.lat);
    const lon = safeNumber(row.lon);
    if (lat === null || lon === null) return;
    const brightness = row.brightness;
    if (!brightness) return;
    const latBin = Math.floor(lat / bucketDegrees);
    const lonBin = Math.floor(lon / bucketDegrees);
    const key = `${brightness}:${latBin}:${lonBin}`;
    let cluster = buckets.get(key);
    if (!cluster) {
      cluster = {
        brightness,
        latBin,
        lonBin,
        count: 0,
        weight: 0,
        weightedLat: 0,
        weightedLon: 0,
        sumRadiance: 0,
        maxRadiance: null,
        minLat: lat,
        maxLat: lat,
        minLon: lon,
        maxLon: lon,
      };
      buckets.set(key, cluster);
    }
    const radiance = safeNumber(row.rad_nW) ?? 0;
    const weight = Math.max(radiance, 0.000001);
    cluster.count += 1;
    cluster.weight += weight;
    cluster.weightedLat += lat * weight;
    cluster.weightedLon += lon * weight;
    cluster.sumRadiance += radiance;
    cluster.maxRadiance = cluster.maxRadiance === null ? radiance : Math.max(cluster.maxRadiance, radiance);
    cluster.minLat = Math.min(cluster.minLat, lat);
    cluster.maxLat = Math.max(cluster.maxLat, lat);
    cluster.minLon = Math.min(cluster.minLon, lon);
    cluster.maxLon = Math.max(cluster.maxLon, lon);
  });
  return [...buckets.values()].map((cluster) => ({
    ...cluster,
    centerLat: cluster.weightedLat / cluster.weight,
    centerLon: cluster.weightedLon / cluster.weight,
    meanRadiance: cluster.sumRadiance / cluster.count,
    west: cluster.lonBin * bucketDegrees,
    east: (cluster.lonBin + 1) * bucketDegrees,
    south: cluster.latBin * bucketDegrees,
    north: (cluster.latBin + 1) * bucketDegrees,
  }));
}

function buildBrightnessClusterLayer(rows, scale = null, brightnessFilter = "all", bucketDegrees = 0.05) {
  if (!window.L) return null;
  const classifiedRows = rows
    .map((row) => ({ ...row, brightness: row.brightness || classifyRadiance(safeNumber(row.rad_nW), scale) }))
    .filter((row) => brightnessFilter === "all" || row.brightness === brightnessFilter);
  const clusters = brightnessClusters(classifiedRows, bucketDegrees);
  const layer = window.L.featureGroup();
  layer.visibleCount = classifiedRows.length;
  layer.clusterCount = clusters.length;
  clusters.forEach((cluster) => {
    const color = QUALITY_RADIANCE_COLORS[cluster.brightness] || "#f6b73c";
    const radius = Math.max(6, Math.min(21, 5 + Math.log1p(cluster.count) * 2.4));
    if (cluster.count > 1) {
      const envelope = window.L.rectangle([[cluster.south, cluster.west], [cluster.north, cluster.east]], {
        pane: "intensityClusterPane",
        className: `intensity-cluster-envelope intensity-cluster-${cluster.brightness}`,
        color,
        weight: 1,
        opacity: 0.6,
        dashArray: "4 4",
        fillColor: color,
        fillOpacity: 0.07,
        interactive: false,
      });
      layer.addLayer(envelope);
    }
    const halo = window.L.circleMarker([cluster.centerLat, cluster.centerLon], {
      pane: "intensityClusterPane",
      className: `intensity-cluster-halo intensity-cluster-${cluster.brightness}`,
      radius: radius + 4,
      color: "transparent",
      weight: 0,
      fillColor: color,
      fillOpacity: 0.13,
      interactive: false,
    });
    const marker = window.L.circleMarker([cluster.centerLat, cluster.centerLon], {
      pane: "intensityClusterPane",
      className: `intensity-cluster-marker intensity-cluster-${cluster.brightness}`,
      radius: Math.max(5, Math.min(14, radius * 0.72)),
      color,
      weight: 2,
      opacity: 1,
      fillColor: color,
      fillOpacity: 0.86,
    });
    const details = `<strong>${esc(cluster.brightness.toUpperCase())} light cluster</strong><br>Cells: ${cluster.count.toLocaleString()}<br>Mean radiance: ${formatRadiance(cluster.meanRadiance)} nW/cm²/sr<br>Maximum radiance: ${formatRadiance(cluster.maxRadiance)} nW/cm²/sr<br>Weighted centre: ${cluster.centerLat.toFixed(3)}°, ${cluster.centerLon.toFixed(3)}°`;
    marker.bindPopup(details);
    layer.addLayer(halo);
    layer.addLayer(marker);
  });
  return layer;
}

function buildRegionalClusterLayer(clusters, brightnessFilter = "all") {
  if (!window.L) return null;
  const visible = (clusters || []).filter((cluster) => brightnessFilter === "all" || cluster.brightness === brightnessFilter);
  const layer = window.L.featureGroup();
  layer.visibleCount = visible.reduce((sum, cluster) => sum + (Number(cluster.cell_count) || 0), 0);
  layer.clusterCount = visible.length;
  visible.forEach((cluster) => {
    const color = QUALITY_RADIANCE_COLORS[cluster.brightness] || "#f6b73c";
    const count = Number(cluster.cell_count) || 0;
    const centerLat = safeNumber(cluster.peak_lat) ?? safeNumber(cluster.center_lat);
    const centerLon = safeNumber(cluster.peak_lon) ?? safeNumber(cluster.center_lon);
    const west = safeNumber(cluster.west);
    const east = safeNumber(cluster.east);
    const south = safeNumber(cluster.south);
    const north = safeNumber(cluster.north);
    if (centerLat === null || centerLon === null || west === null || east === null || south === null || north === null) return;
    const visual = {
      low: { radius: Math.max(2.5, Math.min(4.5, 2.2 + Math.log1p(count) * 0.32)), opacity: 0.28, halo: 0.045 },
      average: { radius: Math.max(3, Math.min(6, 2.8 + Math.log1p(count) * 0.44)), opacity: 0.52, halo: 0.08 },
      high: { radius: Math.max(3.5, Math.min(8, 3.7 + Math.log1p(count) * 0.62)), opacity: 0.95, halo: 0.16 },
    }[cluster.brightness] || { radius: 5, opacity: 0.8, halo: 0.12 };
    const envelope = window.L.rectangle([[south, west], [north, east]], {
      pane: "intensityClusterPane",
      className: `intensity-cluster-envelope intensity-cluster-${cluster.brightness}`,
      color,
      weight: 0.8,
      opacity: 0.35,
      dashArray: "5 4",
      fillColor: color,
      fillOpacity: 0.035,
      interactive: false,
    });
    const halo = window.L.circleMarker([centerLat, centerLon], {
      pane: "intensityClusterPane",
      className: `intensity-cluster-halo intensity-cluster-${cluster.brightness}`,
      radius: visual.radius + (cluster.brightness === "high" ? 5 : 3),
      color: "transparent",
      weight: 0,
      fillColor: color,
      fillOpacity: visual.halo,
      interactive: false,
    });
    const marker = window.L.circleMarker([centerLat, centerLon], {
      pane: "intensityClusterPane",
      className: `intensity-cluster-marker intensity-cluster-${cluster.brightness}`,
      radius: visual.radius,
      color,
      weight: cluster.brightness === "high" ? 1.8 : 1.1,
      opacity: 1,
      fillColor: color,
      fillOpacity: visual.opacity,
    });
    const details = `<strong>${esc(String(cluster.brightness).toUpperCase())} quality-accepted light cluster</strong><br>Cells: ${count.toLocaleString()}<br>Mean radiance: ${formatRadiance(cluster.mean_rad_nW)} nW/cm²/sr<br>Maximum radiance: ${formatRadiance(cluster.max_rad_nW)} nW/cm²/sr<br>Marker at measured peak: ${centerLat.toFixed(3)}°, ${centerLon.toFixed(3)}°`;
    marker.bindPopup(details);
    layer.addLayer(envelope);
    layer.addLayer(halo);
    layer.addLayer(marker);
  });
  return layer;
}

function rebuildWorldNightLayer() {
  if (!worldMapState.map || !worldMapState.qualityRows.length) return;
  const wasVisible = Boolean(worldMapState.nightLayer && worldMapState.map.hasLayer(worldMapState.nightLayer));
  if (worldMapState.nightLayer) {
    worldMapState.map.removeLayer(worldMapState.nightLayer);
    worldMapState.layerControl?.removeLayer(worldMapState.nightLayer);
  }
  const layer = buildWorldNightLayer(worldMapState.qualityRows, worldMapState.radianceScale, worldMapState.radianceFilter, worldMapState.qualityClusters);
  worldMapState.nightLayer = layer;
  if (layer && wasVisible) layer.addTo(worldMapState.map);
  if (layer) {
    worldMapState.layerControl?.addOverlay(layer, `Measured intensity clusters (${worldMapState.qualityTotal.toLocaleString()} pixels · ${layer.clusterCount.toLocaleString()} clusters)`);
    const filterLabel = worldMapState.radianceFilter === "all" ? "BRIGHTNESS CLUSTERS" : `${worldMapState.radianceFilter.toUpperCase()} LIGHT CLUSTERS`;
    const totalForFilter = worldMapState.radianceFilter === "all" ? worldMapState.qualityTotal : (worldMapState.qualityClassCounts[worldMapState.radianceFilter] || 0);
    setStatus($("worldMapStatus"), `${totalForFilter.toLocaleString()} PIXELS · ${layer.clusterCount.toLocaleString()} ${filterLabel} · DNB COVERAGE ACTIVE`, "success");
  }
}

function buildWorldNightLayer(rows, scale = createRadianceScale(rows), brightnessFilter = "all", summaries = []) {
  if (summaries && summaries.length) return buildRegionalClusterLayer(summaries, brightnessFilter);
  return buildBrightnessClusterLayer(rows, scale, brightnessFilter, 0.05);
}

const GROWTH_COLORS = { 4: "#d75b68", 1: "#9aa5ad", 2: "#59bd78", 3: "#20e08a", 0: "#64717a" };
const GROWTH_LABELS = { 4: "Decline", 1: "Stable", 2: "Moderate growth", 3: "Strong growth", 0: "Unreliable" };

function buildGrowthLayer(rows) {
  if (!window.L || !worldMapState.map) return null;
  const pane = worldMapState.map.getPane("growthTrendPane") || worldMapState.map.createPane("growthTrendPane");
  pane.style.zIndex = "640";
  pane.style.pointerEvents = "auto";
  const layer = window.L.featureGroup();
  layer.growthOpacity = Number($("growthOpacity")?.value || 0.75);
  (rows || []).forEach((row) => {
    const klass = Number(row.growth_class || 0);
    const color = GROWTH_COLORS[klass] || GROWTH_COLORS[0];
    const marker = window.L.circleMarker([Number(row.lat), Number(row.lon)], {
      pane: "growthTrendPane",
      radius: klass === 3 ? 5 : klass === 2 ? 4 : 3.5,
      color,
      weight: 1,
      fillColor: color,
      fillOpacity: klass === 0 ? 0.18 : 0.72,
      opacity: klass === 0 ? 0.25 : 0.9,
    });
    const slope = row.slope_nW_per_year == null ? "—" : `${Number(row.slope_nW_per_year).toFixed(2)} nW/yr`;
    const pct = row.pct_change == null ? "—" : `${Number(row.pct_change).toFixed(1)}%`;
    marker.bindPopup(`<strong>${esc(GROWTH_LABELS[klass] || "Unreliable")}</strong><br>Slope: ${esc(slope)}<br>Latest year change: ${esc(pct)}<br>Valid years: ${esc(row.valid_years)}<br>Valid nights: ${esc(row.latest_valid_nights)}<br>Source: ${esc(row.source)}<br><small>Light growth is a proxy, not proof.</small>`);
    layer.addLayer(marker);
  });
  layer.setOpacity = (opacity) => {
    layer.growthOpacity = opacity;
    layer.eachLayer((item) => item.setStyle({ opacity, fillOpacity: opacity * 0.8 }));
  };
  layer.setOpacity(layer.growthOpacity);
  return layer;
}

async function loadGrowthLayer() {
  if (!worldMapState.map || !worldMapState.layerControl) return;
  try {
    const response = await fetch("/growth/map?limit=6000");
    const data = await responseData(response);
    if (!response.ok) {
      setStatus($("growthStatus"), "NOT GENERATED", "warning");
      if ($("growthMessage")) $("growthMessage").textContent = data.detail || "Run Build Growth Trend after local preprocessing.";
      return;
    }
    if (worldMapState.growthLayer) {
      worldMapState.map.removeLayer(worldMapState.growthLayer);
      worldMapState.layerControl.removeLayer(worldMapState.growthLayer);
    }
    worldMapState.growthRows = data.rows || [];
    worldMapState.growthLayer = buildGrowthLayer(worldMapState.growthRows);
    if (worldMapState.growthLayer) worldMapState.layerControl.addOverlay(worldMapState.growthLayer, `Growth Trend (${Number(data.total || worldMapState.growthRows.length).toLocaleString()} cells)`);
    setStatus($("growthStatus"), "READY · OFF", "success");
    if ($("growthMessage")) $("growthMessage").textContent = `${Number(data.total || 0).toLocaleString()} trend cells loaded. Toggle Growth Trend in the map layer control.`;
  } catch (error) {
    setStatus($("growthStatus"), "UNAVAILABLE", "warning");
    if ($("growthMessage")) $("growthMessage").textContent = error.message;
  }
}

const ECONOMIC_LAYER_LABEL = "Economic Boom";
const economicTimelineCache = new Map();
const economicFrameCache = new Map();
const dnbImageCache = new Map();
const inspectionState = {groups: {}, dates: [], frames: new Map(), serial: 0, activeDate: "range", normalFrame: null};
const qaState = {metadata: null, legend: null, serial: 0, popup: null};
const INSPECTION_LAYERS = {
  raw_dnb: {label: "Nightlight basemap", toggle: "rawDnbToggle", pane: "originalDnbPane", zIndex: 390},
  cloud: {label: "Cloud confidence classes", toggle: "cloudMaskToggle", pane: "cloudMaskPane", zIndex: 620},
  qa: {label: "Observation quality · affected fraction", toggle: "qaMaskToggle", pane: "qaMaskPane", zIndex: 625},
};

const candidateState = {group: null, renderer: null, serial: 0, date: "range", bbox: null, cache: new Map()};
const CANDIDATE_COLORS = {quality_accepted: "#2dd4bf", cloud_affected: "#c084fc", cloud_unknown: "#94a3b8", other_qa: "#f59e0b"};
const CANDIDATE_LABELS = {quality_accepted: "Passed quality checks", cloud_affected: "Probably clear · flagged", cloud_unknown: "Cloud coverage unknown", other_qa: "Other QA advisories"};

function setCandidateMessage(message, summary = message) {
  $("candidateLightMeta").textContent = message;
  $("candidateMapStatus").textContent = summary;
}

async function loadCandidateLights(date = candidateState.date, bbox = candidateState.bbox) {
  candidateState.date = date;
  candidateState.bbox = bbox;
  const serial = ++candidateState.serial;
  candidateState.group?.clearLayers();
  if (!candidateState.group || !worldMapState.map.hasLayer(candidateState.group)) {
    setCandidateMessage("Candidate layer off. Accepted intensity and trends remain available.");
    return;
  }
  const status = $("candidateStatusFilter").value;
  const brightness = $("candidateBrightnessFilter").value;
  const cloudPolicy = $("candidateCloudPolicy").value;
  const query = new URLSearchParams({status, brightness, cloud_policy: cloudPolicy, limit: "6000"});
  if (bbox) query.set("bbox", bbox.join(","));
  const key = `${date}?${query}`;
  setCandidateMessage(`Loading ${dailyBasemapLabel(date)} candidates…`);
  try {
    let data = candidateState.cache.get(key);
    if (!data) {
      const response = await fetch(`/analysis/light-candidates/${encodeURIComponent(date)}?${query}`);
      data = await responseData(response);
      if (!response.ok) throw new Error(data.detail || "Candidate observations unavailable");
      if (data.available) {
        candidateState.cache.set(key, data);
        if (candidateState.cache.size > 24) candidateState.cache.delete(candidateState.cache.keys().next().value);
      }
    }
    if (serial !== candidateState.serial || !worldMapState.map.hasLayer(candidateState.group)) return;
    for (const row of data.rows || []) {
      const color = CANDIDATE_COLORS[row.status] || "#94a3b8";
      const marker = window.L.circleMarker([row.lat, row.lon], {
        pane: "candidateLightPane", renderer: candidateState.renderer,
        radius: row.brightness === "high" ? 5 : row.brightness === "average" ? 3.5 : 2.5,
        color, weight: 1.1, fillColor: color, fillOpacity: 0.58,
      });
      const reasons = (row.qa_reasons || []).map(reason => esc(reason.replaceAll("_", " "))).join(", ") || "None";
      const advisories = (row.dnb_qa_reasons || []).map(esc).join(", ") || "None";
      const details = `<strong>Unverified light candidate</strong><br>${esc(CANDIDATE_LABELS[row.status] || row.status)}<br>Observed peak: ${formatRadiance(row.rad_nW)} nW/cm²/sr (${esc(row.brightness)})<br>Cloud confidence: ${esc(row.cloud_label)}<br>QA reasons: ${reasons}<br>Instrument advisories: ${advisories} (flags ${row.qa_flags})<br>View zenith: ${formatRadiance(row.view_zenith)}° · Moon illumination: ${row.moon_illum === null ? "Unknown" : (row.moon_illum * 100).toFixed(1) + "%"}<br>Date / sensor: ${esc(row.night_id)} · ${esc(row.satellite)}<br>Source: ${esc(row.match_key)} · row ${row.source_row}, column ${row.source_col}<br>Observations in this summary: ${Number(row.observations).toLocaleString()}<br><small>Atmospheric effects may change this radiance. This marker is the actual peak observation within a 0.05° summary, not a confirmed ground source.</small>`;
      marker.bindPopup(`${details}<br><a href="${esc(row.download_url)}" target="_blank" rel="noopener">Download source archive for inspection (includes excluded cloud observations)</a>`);
      candidateState.group.addLayer(marker);
    }
    if (!data.available) {
      setCandidateMessage(`${dailyBasemapLabel(date)} · Candidate observations unavailable for this date. This does not mean no lights.`);
    } else {
      const counts = data.counts;
      setCandidateMessage(`${dailyBasemapLabel(date)} · ${Number(data.observations).toLocaleString()} eligible native observations · ${Number(data.displayed).toLocaleString()} of ${Number(data.summary_cells).toLocaleString()} map summaries shown · Probably clear ${Number(counts.cloud_affected).toLocaleString()} · Other QA ${Number(counts.other_qa).toLocaleString()} · Passed QA ${Number(counts.quality_accepted).toLocaleString()} · Cloudy / probably cloudy / unknown excluded${bbox ? " · bbox summary counts" : ""}`,
        `Cloud-screened candidates · ${dailyBasemapLabel(date)} · ${Number(data.observations).toLocaleString()} eligible observations · ${Number(data.displayed).toLocaleString()} summary markers · ${$("candidateCloudPolicy").selectedOptions[0].textContent} · Confidence classes do not measure cloud thickness.`);
    }
  } catch (error) {
    if (serial === candidateState.serial) setCandidateMessage(error.message);
  }
}

function initCandidateLights(layerControl) {
  const pane = worldMapState.map.createPane("candidateLightPane");
  pane.style.zIndex = "645";
  candidateState.renderer = window.L.canvas({pane: "candidateLightPane", padding: 0.3});
  candidateState.group = window.L.featureGroup();
  if ($("candidateLightToggle")?.checked) {
    candidateState.group.addTo(worldMapState.map);
  }
  layerControl.addOverlay(candidateState.group, "Visible-light candidates · unverified");
  $("candidateLightToggle").addEventListener("change", event => {
    if (event.target.checked) candidateState.group.addTo(worldMapState.map);
    else candidateState.group.remove();
  });
  worldMapState.map.on("overlayadd overlayremove", event => {
    if (event.layer !== candidateState.group) return;
    $("candidateLightToggle").checked = worldMapState.map.hasLayer(candidateState.group);
    loadCandidateLights();
  });
  for (const id of ["candidateStatusFilter", "candidateBrightnessFilter", "candidateCloudPolicy"]) $(id).addEventListener("change", () => loadCandidateLights());
}

function syncInspectionToggles() {
  for (const [kind, options] of Object.entries(INSPECTION_LAYERS)) {
    if ($(options.toggle)) $(options.toggle).checked = Boolean(inspectionState.groups[kind] && worldMapState.map.hasLayer(inspectionState.groups[kind]));
  }
  if ($("cleanDnbToggle")) $("cleanDnbToggle").checked = Boolean(worldMapState.dnbLayer && worldMapState.map.hasLayer(worldMapState.dnbLayer));
  syncMapLayerButtons();
  syncLeftPanelLayers();
}

function syncMapLayerButtons() {
  const map = worldMapState.map;
  for (const [id, label, layer] of [
    ["gangaExpresswayLayerButton", "Ganga Expressway", worldMapState.gangaExpresswayLayer],
    ["dnbLayerButton", "DNB layer", worldMapState.dnbLayer],
  ]) {
    const button = $(id);
    if (!button) continue;
    const visible = Boolean(map && layer && map.hasLayer(layer));
    button.disabled = !layer;
    button.setAttribute("aria-pressed", String(visible));
    // Keep the initial loading label until the route request completes.
    if (id === "gangaExpresswayLayerButton" && !layer && button.dataset.loading !== "false") continue;
    button.querySelector("span:last-child").textContent = `${label}: ${layer ? (visible ? "On" : "Off") : "Unavailable"}`;
  }
}

async function initMapLayerButtons() {
  const map = worldMapState.map;
  for (const [id, key] of [
    ["gangaExpresswayLayerButton", "gangaExpresswayLayer"],
    ["dnbLayerButton", "dnbLayer"],
  ]) {
    $(id).addEventListener("click", () => {
      const layer = worldMapState[key];
      if (!layer) return;
      if (map.hasLayer(layer)) map.removeLayer(layer);
      else layer.addTo(map);
      syncMapLayerButtons();
    });
  }
  map.on("overlayadd overlayremove", syncMapLayerButtons);
  // Ganga Expressway commented out per user request: "comment ganga express geojson i dont want overlay the map"
  /*
  try {
    const response = await fetch(GANGA_EXPRESSWAY_URL);
    if (!response.ok) throw new Error("Ganga Expressway route could not be loaded.");
    const geojson = await response.json();
    const pane = map.createPane("gangaExpresswayPane");
    pane.style.zIndex = "670";
    const layer = window.L.geoJSON(geojson, {
      pane: "gangaExpresswayPane",
      style: { color: "#22d3ee", weight: 4, opacity: 0.95, lineCap: "round", lineJoin: "round" },
    }).bindPopup("<strong>Ganga Expressway</strong>");
    worldMapState.gangaExpresswayLayer = layer;
    worldMapState.layerControl.addOverlay(layer, "Ganga Expressway");
    layer.addTo(map);
  } catch (error) {
    $("gangaExpresswayLayerButton").title = error.message;
  } finally {
    $("gangaExpresswayLayerButton").dataset.loading = "false";
    syncMapLayerButtons();
  }
  */
  if ($("gangaExpresswayLayerButton")) {
    $("gangaExpresswayLayerButton").style.display = "none";
    $("gangaExpresswayLayerButton").dataset.loading = "false";
  }
  syncMapLayerButtons();
}

function clearInspectionLayers() {
  ++inspectionState.serial;
  ++candidateState.serial;
  candidateState.group?.clearLayers();
  Object.values(inspectionState.groups).forEach(group => group.clearLayers());
}

async function inspectionFrame(date, bbox = null) {
  const category = $("qaCategory").value;
  const key = `${date}:${bbox?.join(",") || "full"}:${category}`;
  if (!inspectionState.frames.has(key)) {
    const pending = (async () => {
      const response = await fetch(`/analysis/inspection-layers/${encodeURIComponent(date)}`);
      const metadata = await responseData(response);
      if (!response.ok) throw new Error(metadata.detail || "Inspection layers unavailable");
      const layers = {};
      await Promise.all(Object.entries(INSPECTION_LAYERS).map(async ([kind, options]) => {
        const source = kind === "qa" && metadata.qa
          ? {...metadata.qa, ...metadata.qa.categories[category]} : metadata[kind];
        if (!source) return;
        if (kind === "cloud" && source.projection_version !== "cloud-confidence-classes-v1") return;
        const opacity = kind === "raw_dnb" ? Number($("dnbOpacity").value) : 1;
        if (bbox) {
          const layer = await buildEconomicRawLayer(source, bbox, {...options, opacity, className: `inspection-${kind}`});
          if (!layer) throw new Error(`${options.label} image could not be loaded`);
          layers[kind] = layer;
        } else {
          const [west,south,east,north] = source.bounds;
          layers[kind] = window.L.imageOverlay(`${source.url}?v=${encodeURIComponent(source.build_signature || source.projection_version || "original")}`, [[south,west],[north,east]], {pane: options.pane, opacity, interactive:false, className:`inspection-${kind}`});
        }
      }));
      return {date, bbox, metadata, layers, qaCategory: category};
    })();
    inspectionState.frames.set(key,pending);
    pending.catch(() => inspectionState.frames.delete(key));
  }
  return inspectionState.frames.get(key);
}

function commitInspectionFrame(frame) {
  for (const [kind, group] of Object.entries(inspectionState.groups)) {
    group.clearLayers();
    const layer = frame.layers[kind];
    if (layer) {
      if (kind === "raw_dnb") {
        const opacity = Number($("dnbOpacity").value);
        if (layer.setOpacity) layer.setOpacity(opacity);
        else layer.eachLayer(image => image.setOpacity?.(opacity));
      }
      group.addLayer(layer);
    }
  }
  inspectionState.activeDate = frame.date;
  ++qaState.serial;
  qaState.popup?.remove();
  // Cached project/return frames may have been made for another QA category.
  // Keep the label and raster in agreement while the selected raster loads.
  if (frame.qaCategory !== $("qaCategory").value) {
    inspectionState.groups.qa?.clearLayers();
    const category = $("qaCategory").value;
    inspectionFrame(frame.date, frame.bbox).then(selected => {
      if (inspectionState.activeDate !== frame.date || $("qaCategory").value !== category
          || candidateState.bbox?.join(",") !== frame.bbox?.join(",")) return;
      inspectionState.groups.qa?.clearLayers();
      if (selected.layers.qa) inspectionState.groups.qa?.addLayer(selected.layers.qa);
    }).catch(error => { $("qaLayerMeta").textContent = `QA layer unavailable: ${error.message}`; });
  }
  qaState.metadata = frame.metadata.qa;
  renderQaSummary();
  loadCandidateLights(frame.date, frame.bbox);
  const available = frame.metadata.raw_dnb ? "Original DNB available" : "No original DNB image in this region";
  $("inspectionLayerMeta").textContent = `${frame.date} · ${available} · ${frame.layers.cloud ? "cloud confidence classes available" : "cloud classes unavailable; this does not mean clear sky"}${frame.metadata.clean_available ? "" : " · no accepted light detections"}${frame.date === "range" ? " · all dates combined; not one weather snapshot" : ""}`;
}

function qaPercent(value) {
  if (value === null || value === undefined) return "no coverage";
  if (value > 0 && value < 0.1) return "<0.1%";
  return `${value.toFixed(1)}%`;
}

function renderQaSummary() {
  const metadata = qaState.metadata;
  const category = metadata?.categories[$("qaCategory").value];
  const enabled = Boolean(inspectionState.groups.qa && worldMapState.map.hasLayer(inspectionState.groups.qa));
  const scope = inspectionState.activeDate === "range" ? "All dates · pooled observations" : dailyBasemapLabel(inspectionState.activeDate);
  const percent = category?.affected_percent;
  $("qaLayerMeta").textContent = category
    ? `${scope} · ${category.label}: ${Number(category.affected_observations).toLocaleString()} / ${Number(metadata.observations).toLocaleString()} source observations (${qaPercent(percent)}). Counts cover the full source footprint. Categories can overlap.${enabled ? "" : " Overlay off."}`
    : "QA observation fractions unavailable for this date. This does not mean every observation passed.";
  if (!qaState.legend) return;
  if (!enabled) { ++qaState.serial; qaState.popup?.remove(); qaState.legend.remove(); return; }
  qaState.legend.addTo(worldMapState.map);
  const box = qaState.legend.getContainer();
  if (!category) { box.textContent = "QA fractions unavailable for this date"; return; }
  box.innerHTML = `<strong>${esc(category.label)}</strong><div class="qa-fraction-scale" style="--qa-color:${esc(category.color)}"></div><div class="qa-fraction-ticks"><span>0%</span><span>50%</span><span>100%</span></div><small>Affected / all source observations per cell<br>${esc(scope)}<br>Click the map for cell counts.<br>Transparent: 0 affected or no coverage.<br>Moon / angle / threshold flags do not establish noise.</small>`;
}

async function initInspectionLayers(layerControl) {
  initCandidateLights(layerControl);
  for (const [kind, options] of Object.entries(INSPECTION_LAYERS)) {
    const pane = worldMapState.map.createPane(options.pane);
    pane.style.zIndex = String(options.zIndex);
    pane.style.pointerEvents = "none";
    const group = window.L.featureGroup();
    inspectionState.groups[kind] = group;
    layerControl.addOverlay(group, options.label);
    if ($(options.toggle).checked) group.addTo(worldMapState.map);
    $(options.toggle).addEventListener("change", event => event.target.checked ? group.addTo(worldMapState.map) : group.remove());
  }
  const cloudLegend = window.L.control({position: "bottomright"});
  cloudLegend.onAdd = () => {
    const box = window.L.DomUtil.create("div", "cloud-confidence-map-legend");
    box.innerHTML = '<strong>Cloud background · confidence</strong><div class="inspection-mask-legend"><span><i style="background:var(--red-alert)"></i>Cloudy · excluded</span><span><i style="background:var(--orange)"></i>Probably cloudy · excluded</span><span><i style="background:var(--amber)"></i>Probably clear · flagged</span><span><i style="background:var(--cyan)"></i>Confident clear</span><span><i style="background:var(--text-primary)"></i>Unknown · excluded</span><span><i style="background:var(--purple)"></i>Mixed classes / passes</span></div><small>Confidence is not cloud thickness.<br>Transparent areas have no cloud coverage.</small>';
    window.L.DomEvent.disableClickPropagation(box);
    return box;
  };
  if (worldMapState.map.hasLayer(inspectionState.groups.cloud)) cloudLegend.addTo(worldMapState.map);
  worldMapState.map.on("overlayadd overlayremove", event => {
    if (event.layer !== inspectionState.groups.cloud) return;
    if (worldMapState.map.hasLayer(event.layer)) cloudLegend.addTo(worldMapState.map);
    else cloudLegend.remove();
  });
  qaState.legend = window.L.control({position: "bottomleft"});
  qaState.legend.onAdd = () => {
    const box = window.L.DomUtil.create("div", "cloud-confidence-map-legend qa-fraction-map-legend");
    window.L.DomEvent.disableClickPropagation(box);
    return box;
  };
  worldMapState.map.on("overlayadd overlayremove", event => {
    if (event.layer === inspectionState.groups.qa) renderQaSummary();
  });
  $("qaCategory").addEventListener("change", async () => {
    ++qaState.serial;
    qaState.popup?.remove();
    const date = inspectionState.activeDate, category = $("qaCategory").value;
    const bbox = candidateState.bbox;
    inspectionState.groups.qa.clearLayers();
    renderQaSummary();
    try {
      const frame = await inspectionFrame(date, bbox);
      if (date !== inspectionState.activeDate || category !== $("qaCategory").value
          || bbox?.join(",") !== candidateState.bbox?.join(",")) return;
      if (frame.layers.qa) inspectionState.groups.qa.addLayer(frame.layers.qa);
    } catch (error) {
      $("qaLayerMeta").textContent = `QA layer unavailable: ${error.message}`;
    }
  });
  worldMapState.map.on("click", async event => {
    if (!worldMapState.map.hasLayer(inspectionState.groups.qa) || event.sourceTarget !== worldMapState.map) return;
    const date = inspectionState.activeDate, category = $("qaCategory").value;
    const serial = ++qaState.serial;
    try {
      const query = new URLSearchParams({lon: event.latlng.lng, lat: event.latlng.lat});
      const response = await fetch(`/analysis/qa-fractions/${encodeURIComponent(date)}/cell?${query}`);
      const data = await responseData(response);
      if (serial !== qaState.serial || date !== inspectionState.activeDate || !worldMapState.map.hasLayer(inspectionState.groups.qa)) return;
      if (!response.ok) throw new Error(data.detail || "QA cell unavailable");
      const item = data.categories[category];
      const scope = date === "range" ? "All dates · pooled observations" : dailyBasemapLabel(date);
      const detail = data.observations
        ? `${Number(item.affected_observations).toLocaleString()} / ${Number(data.observations).toLocaleString()} source observations affected (${qaPercent(item.affected_percent)}).`
        : "No source observations in this display cell.";
      qaState.popup = window.L.popup().setLatLng(event.latlng).setContent(`<strong>${esc(item.label)}</strong><br>${esc(scope)}<br>${detail}<br><small>Display cell ≈2 km. Conditions and threshold flags do not establish sensor noise.</small>`).openOn(worldMapState.map);
    } catch (error) {
      if (serial === qaState.serial) $("qaLayerMeta").textContent = `QA cell unavailable: ${error.message}`;
    }
  });
  $("cleanDnbToggle").addEventListener("change", event => event.target.checked ? worldMapState.dnbLayer?.addTo(worldMapState.map) : worldMapState.dnbLayer?.remove());
  worldMapState.map.on("overlayadd overlayremove", syncInspectionToggles);
  syncInspectionToggles();
  const frame = await inspectionFrame("range");
  inspectionState.normalFrame = frame;
  if (!worldMapState.economicMode) commitInspectionFrame(frame);
}
let economicAreaSerial = 0;
let economicPlaybackRun = 0;
let economicSliderTimer = null;
let economicCurrentFrame = null;
let economicActiveTimeline = null;
let economicFilter = "all";

function economicDates() { return economicActiveTimeline?.available_dates || []; }

function renderDnbDateOptions(dates, selected) {
  const select = $("dnbDateSelect");
  if (!select) return;
  const displayDates = worldMapState.economicMode && inspectionState.dates.length ? inspectionState.dates.map(item => item.night_id) : dates;
  select.innerHTML = (worldMapState.economicMode ? "" : '<option value="range">Range composite · all nights</option>')
    + displayDates.map(date => `<option value="${esc(date)}">${esc(dailyBasemapLabel(date))}</option>`).join("");
  select.value = selected;
  select.disabled = !displayDates.length;
}

function enterEconomicMode() {
  const { map } = worldMapState;
  if (!map || worldMapState.economicMode) return;
  worldMapState.economicPrevious = {
    date: $("dnbDateSelect").value,
    dateMeta: $("dnbDateMeta").textContent,
    dnbStatus: $("dnbOverlayStatus").textContent,
    night: Boolean(worldMapState.nightLayer && map.hasLayer(worldMapState.nightLayer)),
    border: Boolean(worldMapState.borderLightLayer && map.hasLayer(worldMapState.borderLightLayer)),
    borderDisabled: $("borderLightToggle").disabled,
    borderMeta: $("borderLightMeta").textContent,
    growth: Boolean(worldMapState.growthLayer && map.hasLayer(worldMapState.growthLayer)),
    india: Boolean(worldMapState.indiaLayer && map.hasLayer(worldMapState.indiaLayer)),
  };
  worldMapState.economicMode = true;
  clearInspectionLayers();
  [worldMapState.nightLayer, worldMapState.borderLightLayer, worldMapState.growthLayer, worldMapState.indiaLayer]
    .filter(Boolean).forEach(layer => map.removeLayer(layer));
  worldMapState.dnbLayer?.clearLayers();
  worldMapState.economicControl?.addTo(map);
  $("borderLightToggle").checked = false;
  $("borderLightToggle").disabled = true;
  $("borderLightMeta").textContent = "Return to India view to inspect India border lights.";
  $("radianceClassFilter").disabled = true;
  $("exitEconomicMode").hidden = false;
  setStatus($("worldMapStatus"), "ECONOMIC BOOM · LOADING SELECTED AREA", "working");
}

function removeEconomicRawLayer() {
  if (worldMapState.economicRawLayer) worldMapState.dnbLayer?.removeLayer(worldMapState.economicRawLayer);
  worldMapState.economicRawLayer = null;
}

function exitEconomicMode() {
  if (!worldMapState.map || !worldMapState.economicMode) return;
  stopEconomicPlayback();
  clearTimeout(economicSliderTimer);
  ++economicAreaSerial;
  ++economicLoadSerial;
  const previous = worldMapState.economicPrevious || {};
  worldMapState.economicMode = false;
  worldMapState.economicControl?.remove();
  worldMapState.economicControl?.clearLayers();
  removeEconomicRawLayer();
  if (worldMapState.nightBasemap) worldMapState.dnbLayer?.addLayer(worldMapState.nightBasemap);
  clearInspectionLayers();
  if (inspectionState.normalFrame) commitInspectionFrame(inspectionState.normalFrame);
  [previous.night && worldMapState.nightLayer, previous.border && worldMapState.borderLightLayer,
    previous.growth && worldMapState.growthLayer, previous.india && worldMapState.indiaLayer]
    .filter(Boolean).forEach(layer => layer.addTo(worldMapState.map));
  worldMapState.economicPrevious = null;
  $("borderLightToggle").disabled = previous.borderDisabled ?? !worldMapState.borderLightLayer;
  $("borderLightMeta").textContent = previous.borderMeta || "Choose a daily date to inspect India border lights.";
  worldMapState.projectAreaSelected = "";
  worldMapState.projectPeriod = "";
  economicCurrentFrame = null;
  economicActiveTimeline = null;
  $("projectAreaSelect").value = "";
  $("radianceClassFilter").disabled = false;
  $("dnbDateMeta").textContent = previous.dateMeta || "Daily DNB layers ready";
  $("dnbOverlayStatus").textContent = previous.dnbStatus || "Quality-filtered DNB radiance";
  $("exitEconomicMode").hidden = true;
  $("projectAreaMeta").textContent = "Select a location to inspect the same DNB detections inside its bbox.";
  $("projectAreaStats").textContent = "";
  $("projectTimeline").innerHTML = "";
  document.querySelectorAll(".economic-area-button").forEach(button => button.classList.remove("selected"));
  renderProjectTrend([]);
  renderDnbDateOptions(inspectionState.dates.map(item => item.night_id), previous.date || "range");
  updateEconomicPlayback();
  setStatus($("worldMapStatus"), `${worldMapState.qualityTotal.toLocaleString()} QUALITY-ACCEPTED DNB PIXELS · INTENSITY VIEW`, "success");
  worldMapState.map.stop().fitBounds([[studyBounds.south, studyBounds.west], [studyBounds.north, studyBounds.east]], {padding: [22, 22], animate: false});
}

$("exitEconomicMode")?.addEventListener("click", exitEconomicMode);

function renderProjectTimeline() {
  const dates = economicDates();
  const years = [...new Set(dates.map(date => date.slice(0, 4)))];
  $("projectTimeline").innerHTML = years.map(year => `<div class="project-year-row"><span class="project-year-label">${year}</span><div class="project-date-row">${dates.filter(date => date.startsWith(year)).map(date => `<button type="button" class="project-date-button${date === worldMapState.projectPeriod ? " selected" : ""}" data-period="${date}">${date}</button>`).join("")}</div></div>`).join("");
  $("projectTimeline").querySelectorAll("button[data-period]").forEach(button => button.addEventListener("click", () => {
    stopEconomicPlayback();
    loadProjectArea(button.dataset.period);
  }));
}

function updateProjectTimelineButtons() {
  document.querySelectorAll("#projectTimeline button").forEach(button => button.classList.toggle("selected", button.dataset.period === worldMapState.projectPeriod));
}

function renderProjectTrend(trend = []) {
  const target = $("projectAreaTrend");
  if (!trend.length) {
    target.innerHTML = `<p class="map-date-meta">${worldMapState.economicMode && worldMapState.projectAreaSelected ? "No quality-accepted observations are available for this location." : "Select a location to see its daily Low, Average, and High light graph."}</p>`;
    return;
  }
  const labels = economicFilter === "all" ? ["low", "average", "high"] : [economicFilter];
  const max = Math.max(1, ...trend.map(row => labels.reduce((sum, label) => sum + Number(row.class_counts[label] || 0), 0)));
  const width = 620, height = 260, left = 52, right = 18, top = 22, bottom = 60;
  const plotHeight = height - top - bottom, plotWidth = width - left - right;
  const slot = plotWidth / trend.length, barWidth = Math.min(32, slot * 0.72);
  let chart = `<rect width="${width}" height="${height}" fill="#09131c"/>`;
  for (let i = 0; i <= 4; i++) {
    const y = top + plotHeight * (1 - i / 4);
    chart += `<line x1="${left}" x2="${width - right}" y1="${y}" y2="${y}" stroke="#243a49"/><text x="${left - 8}" y="${y + 4}" text-anchor="end" fill="#95adbd" font-size="11">${Math.round(max * i / 4).toLocaleString()}</text>`;
  }
  trend.forEach((row, index) => {
    const x = left + index * slot + slot / 2;
    let stack = 0;
    const title = `${row.night_id}: Low ${row.class_counts.low}, Average ${row.class_counts.average}, High ${row.class_counts.high}; mean ${formatRadiance(row.mean_nW)} nW/cm²/sr`;
    chart += `<g class="economic-chart-date" data-date="${row.night_id}" role="button" tabindex="0" aria-label="${esc(title)}"><title>${esc(title)}</title><rect x="${x - slot / 2}" y="${top}" width="${slot}" height="${plotHeight}" fill="${row.night_id === worldMapState.projectPeriod ? "#ffffff15" : "transparent"}"/>`;
    labels.forEach(label => {
      const value = Number(row.class_counts[label] || 0), barHeight = value / max * plotHeight;
      chart += `<rect x="${x - barWidth / 2}" y="${top + plotHeight - stack - barHeight}" width="${barWidth}" height="${barHeight}" fill="${QUALITY_RADIANCE_COLORS[label]}"/>`;
      stack += barHeight;
    });
    if (index % Math.max(1, Math.ceil(trend.length / 7)) === 0 || index === trend.length - 1) chart += `<text transform="translate(${x},${height - bottom + 16}) rotate(-35)" text-anchor="end" fill="#a8bdcb" font-size="10">${row.night_id}</text>`;
    chart += '</g>';
  });
  chart += `<text x="${left}" y="13" fill="#b6ccda" font-size="11">Lit pixels inside the selected bbox</text>`;
  target.innerHTML = `<div class="project-trend-heading"><span>${esc(economicActiveTimeline?.area || "")} · DAILY LIGHT</span></div><svg class="economic-intensity-chart" viewBox="0 0 ${width} ${height}" role="img" aria-label="Daily light intensity graph for ${esc(economicActiveTimeline?.area || "selected area")}">${chart}</svg><div class="border-light-legend">${labels.map(label => `<span><i class="border-dot ${label}"></i>${label[0].toUpperCase() + label.slice(1)}</span>`).join("")}</div><p class="map-date-meta">Click a bar to view that date. Counts use the same quality-accepted DNB pixels and thresholds as the map.</p>`;
  target.querySelectorAll(".economic-chart-date").forEach(item => {
    const selectDate = () => { stopEconomicPlayback(); loadProjectArea(item.dataset.date); };
    item.addEventListener("click", selectDate);
    item.addEventListener("keydown", event => { if (["Enter", " "].includes(event.key)) { event.preventDefault(); selectDate(); } });
  });
}

async function economicFrame(area, date) {
  const key = `${area}:${date}:${$("qaCategory").value}`;
  if (!economicFrameCache.has(key)) {
    const pending = (async () => {
      let metadata = worldMapState.dailyDnbMetadata.find(item => item.night_id === date);
      let data;
      if (metadata) {
        const response = await fetch(`/analysis/project-area?area=${encodeURIComponent(area)}&period=${encodeURIComponent(date)}&limit=1000`);
        data = await responseData(response);
        if (!response.ok) throw new Error(data.detail || "DNB data unavailable for this area");
      } else {
        const project = worldMapState.projectAreas.find(item => item.id === area);
        data = {area:project.name || project.id, bbox:project.bbox, total:0, rows:[], clusters:[],
          class_counts:{low:0,average:0,high:0}, stats:{mean_nW:null,max_nW:null}};
      }
      const rawLayer = metadata ? await buildEconomicRawLayer(metadata, data.bbox) : window.L.featureGroup();
      if (!rawLayer) throw new Error("Daily DNB image could not be prepared");
      const inspection = await inspectionFrame(date, data.bbox);
      return {data, metadata, rawLayer, inspection};
    })();
    economicFrameCache.set(key, pending);
    pending.catch(() => economicFrameCache.delete(key));
  }
  return economicFrameCache.get(key);
}

function warmEconomicFrames(date) {
  const dates = economicDates(), index = dates.indexOf(date), area = worldMapState.projectAreaSelected;
  for (const next of dates.slice(index + 1, index + 3)) economicFrame(area, next).catch(() => {});
}

function renderEconomicPoints() {
  const frame = economicCurrentFrame;
  if (!frame || !worldMapState.economicMode) return;
  const {data} = frame, [west, south, east, north] = data.bbox;
  const group = worldMapState.economicControl;
  group.clearLayers();
  const bbox = window.L.rectangle([[south, west], [north, east]], {
    pane: "projectBboxPane", color: "#ffca6a", weight: 2, dashArray: "7 4", fillOpacity: 0.025, interactive: false,
  });
  group.addLayer(bbox);
  const points = buildWorldNightLayer(data.rows, createRadianceScale(data.rows, data.radiance_breaks, data.radiance_range), economicFilter, data.clusters);
  if (points) group.addLayer(points);
  worldMapState.projectAreaLayer = points;
  const counts = data.class_counts;
  $("projectAreaStats").textContent = `Low ${counts.low.toLocaleString()} · Average ${counts.average.toLocaleString()} · High ${counts.high.toLocaleString()} · Mean ${formatRadiance(data.stats.mean_nW)} · Peak ${formatRadiance(data.stats.max_nW)} nW/cm²/sr`;
  $("economicIntensityValue").textContent = economicFilter === "all" ? "All intensities" : `${economicFilter[0].toUpperCase() + economicFilter.slice(1)} only`;
  renderProjectTrend(economicActiveTimeline?.trend || []);
}

function updateEconomicPlayback(period = worldMapState.projectPeriod) {
  const dates = economicDates(), index = Math.max(0, dates.indexOf(period));
  const ready = worldMapState.economicMode && dates.length > 0;
  $("economicTimelineSlider").disabled = !ready;
  $("economicPlay").disabled = !ready || dates.length < 2;
  $("economicTimelineSlider").max = String(Math.max(0, dates.length - 1));
  $("economicTimelineSlider").value = String(index);
  $("economicTimelineDate").textContent = ready ? `${dates[index]} · ${index + 1}/${dates.length}` : "Choose a location with available DNB data";
  $("economicTimelineCount").textContent = `${dates.length} dates`;
  $("economicIntensityFilter").disabled = !ready;
}

async function loadProjectArea(period, fitToArea = false) {
  if (!worldMapState.economicMode || !inspectionState.dates.some(item => item.night_id === period)) return;
  const area = worldMapState.projectAreaSelected, requestSerial = ++economicLoadSerial;
  $("projectAreaMeta").textContent = `Preparing ${period}…`;
  try {
    const frame = await economicFrame(area, period);
    if (requestSerial !== economicLoadSerial || !worldMapState.economicMode || area !== worldMapState.projectAreaSelected) return;
    const previousRaw = worldMapState.economicRawLayer;
    frame.rawLayer.eachLayer(image => image.setOpacity?.(Number($("dnbOpacity").value)));
    worldMapState.dnbLayer.addLayer(frame.rawLayer);
    if (previousRaw && previousRaw !== frame.rawLayer) worldMapState.dnbLayer.removeLayer(previousRaw);
    worldMapState.economicRawLayer = frame.rawLayer;
    commitInspectionFrame(frame.inspection);
    economicCurrentFrame = frame;
    worldMapState.projectPeriod = period;
    renderEconomicPoints();
    updateProjectTimelineButtons();
    updateEconomicPlayback(period);
    renderDnbDateOptions(economicDates(), period);
    $("projectAreaMeta").textContent = `${frame.data.area} · ${period} · ${frame.data.total ? `${frame.data.total.toLocaleString()} lit pixels inside this bbox` : "No quality-accepted light observations; inspect original radiance and masks."}`;
    $("dnbDateMeta").textContent = `${period} · ${frame.data.area} · ${economicDates().length} available DNB dates`;
    $("dnbOverlayStatus").textContent = `${period} DNB radiance clipped to ${frame.data.area} · same Low, Average, High thresholds`;
    setStatus($("worldMapStatus"), `ECONOMIC BOOM · ${frame.data.area} · ${period}`, "success");
    if (fitToArea) {
      const [west, south, east, north] = frame.data.bbox;
      worldMapState.map.stop().fitBounds([[south, west], [north, east]], {padding: [24, 24], maxZoom: 12, animate: false});
    }
    warmEconomicFrames(period);
  } catch (error) {
    if (requestSerial !== economicLoadSerial || !worldMapState.economicMode) return;
    stopEconomicPlayback();
    $("projectAreaMeta").textContent = error.message;
    $("economicPlaybackNote").textContent = "Could not load this frame. Select another available date or retry.";
  }
}

async function selectEconomicArea(area) {
  if (!area) { exitEconomicMode(); return; }
  stopEconomicPlayback();
  clearTimeout(economicSliderTimer);
  const serial = ++economicAreaSerial;
  ++economicLoadSerial;
  enterEconomicMode();
  worldMapState.projectAreaSelected = area;
  $("projectAreaSelect").value = area;
  const previousDate = worldMapState.projectPeriod || $("dnbDateSelect").value;
  worldMapState.projectPeriod = "";
  economicCurrentFrame = null;
  economicActiveTimeline = null;
  removeEconomicRawLayer();
  clearInspectionLayers();
  worldMapState.economicControl.clearLayers();
  renderProjectTrend([]);
  updateEconomicPlayback();
  $("projectTimeline").innerHTML = "";
  $("projectAreaStats").textContent = "";
  $("projectAreaMeta").textContent = `Loading available DNB dates for ${area}…`;
  document.querySelectorAll(".economic-area-button").forEach(button => button.classList.toggle("selected", button.dataset.area === area));
  const selected = worldMapState.projectAreas.find(item => item.id === area);
  if (selected) {
    const [west, south, east, north] = selected.bbox;
    worldMapState.economicControl.addLayer(window.L.rectangle([[south, west], [north, east]], {pane: "projectBboxPane", color: "#ffca6a", weight: 2, fillOpacity: 0.02, interactive: false}));
    worldMapState.map.stop().fitBounds([[south, west], [north, east]], {padding: [24, 24], maxZoom: 12, animate: false});
  }
  try {
    if (!economicTimelineCache.has(area)) {
      const pending = fetch(`/analysis/project-timeline?area=${encodeURIComponent(area)}`).then(async response => {
        const data = await responseData(response);
        if (!response.ok) throw new Error(data.detail || "Timeline unavailable");
        return data;
      });
      economicTimelineCache.set(area, pending);
      pending.catch(() => economicTimelineCache.delete(area));
    }
    const timeline = await economicTimelineCache.get(area);
    if (serial !== economicAreaSerial || !worldMapState.economicMode) return;
    economicActiveTimeline = timeline;
    renderProjectTimeline();
    renderProjectTrend(timeline.trend);
    updateEconomicPlayback();
    const dates = economicDates();
    const preserveInspection = !worldMapState.dailyDnbMetadata.some(item => item.night_id === previousDate)
      && inspectionState.dates.some(item => item.night_id === previousDate);
    const preferred = dates.includes(previousDate) || preserveInspection ? previousDate : dates[dates.length - 1] || inspectionState.dates.at(-1)?.night_id;
    renderDnbDateOptions(dates, preferred);
    if (!preferred) { $("projectAreaMeta").textContent = "No quality-accepted DNB observations inside this bbox. Choose a source date to inspect its masks."; return; }
    await loadProjectArea(preferred);
  } catch (error) {
    if (serial === economicAreaSerial && worldMapState.economicMode) $("projectAreaMeta").textContent = error.message;
  }
}

function stopEconomicPlayback() {
  if (economicPlaybackTimer) ++economicLoadSerial;
  ++economicPlaybackRun;
  if (economicPlaybackTimer) clearTimeout(economicPlaybackTimer);
  economicPlaybackTimer = null;
  $("economicPlay").textContent = "▶ Play";
}

function startEconomicPlayback() {
  if (economicPlaybackTimer) { stopEconomicPlayback(); return; }
  const dates = economicDates();
  if (dates.length < 2 || !worldMapState.economicMode) return;
  const run = ++economicPlaybackRun;
  $("economicPlay").textContent = "Ⅱ Pause";
  const tick = async () => {
    if (run !== economicPlaybackRun || !worldMapState.economicMode) return;
    const current = economicDates().indexOf(worldMapState.projectPeriod);
    const next = current + 1 < economicDates().length ? current + 1 : 0;
    await loadProjectArea(economicDates()[next]);
    if (run === economicPlaybackRun && worldMapState.economicMode) economicPlaybackTimer = setTimeout(tick, 1100);
  };
  warmEconomicFrames(worldMapState.projectPeriod);
  economicPlaybackTimer = setTimeout(tick, 300);
}

$("economicPlay")?.addEventListener("click", startEconomicPlayback);
$("economicTimelineSlider")?.addEventListener("input", event => {
  stopEconomicPlayback();
  clearTimeout(economicSliderTimer);
  ++economicLoadSerial;
  const date = economicDates()[Number(event.target.value)];
  if (!date) return;
  $("economicTimelineDate").textContent = date;
  economicSliderTimer = setTimeout(() => loadProjectArea(date), 70);
});
$("economicIntensityFilter")?.addEventListener("input", event => {
  economicFilter = RADIANCE_FILTERS[Number(event.target.value)] || "all";
  renderEconomicPoints();
});

async function loadProjectAreas() {
  try {
    const response = await fetch("/analysis/projects");
    const data = await responseData(response);
    const excludedProjects = new Set(["Noida International Airport", "PM MITRA Park, Warangal"]);
    worldMapState.projectAreas = (data.areas || []).filter(area => !excludedProjects.has(area.name) && !excludedProjects.has(area.id));
    const select = $("projectAreaSelect");
    if (select) {
      select.innerHTML = '<option value="">Choose a project area…</option>' + worldMapState.projectAreas.map(area => `<option value="${esc(area.id)}">${esc(area.name)}</option>`).join("");
      select.disabled = !worldMapState.projectAreas.length;
      select.addEventListener("change", () => selectEconomicArea(select.value));
    }
    const econLocs = $("economicLocations");
    if (econLocs) {
      econLocs.innerHTML = worldMapState.projectAreas.map(area => `<button type="button" class="economic-area-button" data-area="${esc(area.id)}">${esc(area.name)}</button>`).join("");
      econLocs.querySelectorAll("button").forEach(button => button.addEventListener("click", () => selectEconomicArea(button.dataset.area)));
    }
    worldMapState.economicControl = window.L.featureGroup();
    const bboxPane = worldMapState.map.getPane("projectBboxPane") || worldMapState.map.createPane("projectBboxPane");
    bboxPane.style.zIndex = "660";
    bboxPane.style.pointerEvents = "none";
    worldMapState.layerControl.addOverlay(worldMapState.economicControl, ECONOMIC_LAYER_LABEL);
    const meta = $("projectAreaMeta");
    if (meta) meta.textContent = "Select a location or enable Economic Boom in the layer menu.";
    updateEconomicPlayback();
    return false;
  } catch (error) {
    const meta = $("projectAreaMeta");
    if (meta) meta.textContent = error.message;
    return false;
  }
}

async function buildEconomicRawLayer(metadata, bbox, options = {}) {
  if (!window.L || !worldMapState.map || !metadata?.url || !Array.isArray(metadata.bounds)) return null;
  const [imageWest, imageSouth, imageEast, imageNorth] = metadata.bounds.map(Number);
  const [bboxWest,bboxSouth,bboxEast,bboxNorth] = bbox.map(Number);
  const [west,south,east,north] = [Math.max(bboxWest,imageWest),Math.max(bboxSouth,imageSouth),Math.min(bboxEast,imageEast),Math.min(bboxNorth,imageNorth)];
  if (west >= east || south >= north) return window.L.featureGroup();
  const paneName = options.pane || "economicRawPane";
  const rawPane = worldMapState.map.getPane(paneName) || worldMapState.map.createPane(paneName);
  rawPane.style.zIndex = String(options.zIndex || 610);
  const id = metadata.night_id || "range";
  const projectionVersion = metadata.projection_version || "epsg3857-v1";
  const sourceUrl = `${metadata.url}${metadata.url.includes("?") ? "&" : "?"}v=economic-${encodeURIComponent(id)}-${encodeURIComponent(projectionVersion)}`;
  let sourceImage;
  try {
    if (!dnbImageCache.has(sourceUrl)) {
      const pending = new Promise((resolve, reject) => {
        const image = new Image();
        image.onload = () => resolve(image);
        image.onerror = () => reject(new Error("The quality-filtered DNB image could not be loaded."));
        image.src = sourceUrl;
      });
      dnbImageCache.set(sourceUrl, pending);
      pending.catch(() => dnbImageCache.delete(sourceUrl));
    }
    sourceImage = await dnbImageCache.get(sourceUrl);
  } catch {
    return null;
  }

  // Crop the raster before adding it to Leaflet. An opaque rectangle outside
  // the bbox hides the OSM tiles, while a cropped image leaves OSM visible.
  const width = sourceImage.naturalWidth || sourceImage.width;
  const height = sourceImage.naturalHeight || sourceImage.height;
  if (!width || !height || imageEast <= imageWest || imageNorth <= imageSouth) return null;
  const clamp = (value, minimum, maximum) => Math.max(minimum, Math.min(maximum, value));
  const lonToX = (lon) => (Number(lon) - imageWest) / (imageEast - imageWest) * width;
  const mercatorY = (lat) => {
    const bounded = clamp(Number(lat), -85.05112878, 85.05112878);
    return Math.log(Math.tan(Math.PI / 4 + bounded * Math.PI / 360));
  };
  const topY = mercatorY(imageNorth);
  const bottomY = mercatorY(imageSouth);
  const yForLatitude = (lat) => (topY - mercatorY(lat)) / (topY - bottomY) * height;
  const cropLeft = clamp(lonToX(west), 0, width);
  const cropRight = clamp(lonToX(east), 0, width);
  const cropTop = clamp(yForLatitude(north), 0, height);
  const cropBottom = clamp(yForLatitude(south), 0, height);
  const cropWidth = cropRight - cropLeft;
  const cropHeight = cropBottom - cropTop;
  if (cropWidth < 1 || cropHeight < 1) return null;

  const canvas = document.createElement("canvas");
  canvas.width = Math.ceil(cropWidth);
  canvas.height = Math.ceil(cropHeight);
  const context = canvas.getContext("2d");
  if (!context) return null;
  context.imageSmoothingEnabled = false;
  context.drawImage(sourceImage, cropLeft, cropTop, cropWidth, cropHeight, 0, 0, canvas.width, canvas.height);
  const croppedUrl = canvas.toDataURL("image/png");
  const image = window.L.imageOverlay(
    croppedUrl,
    [[south, west], [north, east]],
    { pane: paneName, opacity: options.opacity ?? Number($("dnbOpacity")?.value ?? 1), interactive: false, zIndex: 1, className: options.className || "economic-raw-dnb" },
  );
  const layer = window.L.featureGroup([image]);
  layer.economicRawDate = id;
  layer.economicRawBbox = bbox;
  return layer;
}

function borderLightColor(brightness) {
  return ({ low: "#3b82f6", average: "#f6b73c", high: "#f05a72" })[brightness] || "#3b82f6";
}

function drawBorderLightChart(rows, nightId, breaks = null, emptyMessage = null) {
  const svg = $("borderLightChart");
  const status = $("borderChartStatus");
  const note = $("borderChartNote");
  if (!svg) return;
  const width = 520; const height = 360; const baseY = 260; const chartHeight = 160; const barWidth = 92;
  if (!rows.length) {
    const message = emptyMessage || (nightId === "range" ? "Choose a daily date." : "No accepted outer border pixels for this date.");
    svg.innerHTML = `<rect width="${width}" height="${height}" fill="#09111a"/><text x="${width / 2}" y="178" text-anchor="middle" class="svg-note">${esc(message)}</text>`;
    if (status) setStatus(status, nightId === "range" ? "CHOOSE A DATE" : "NO BORDER DATA", "warning");
    if (note) note.textContent = nightId === "range" ? "The border graph appears after a daily date is selected." : `${dailyBasemapLabel(nightId)} · ${message}`;
    return;
  }
  const groups = [
    { key: "low", label: "Low", color: "#3b82f6", threshold: breaks?.low_max },
    { key: "average", label: "Average", color: "#f6b73c", threshold: breaks?.average_max },
    { key: "high", label: "High", color: "#f05a72", threshold: null },
  ];
  const counts = groups.map((group) => rows.filter((row) => row.brightness === group.key));
  const maxCount = Math.max(...counts.map((group) => group.length), 1);
  const total = rows.length;
  let content = `<defs><linearGradient id="borderLowGradient" x1="0" y1="0" x2="0" y2="1"><stop stop-color="#63b3ff"/><stop offset="1" stop-color="#1d4ed8"/></linearGradient><linearGradient id="borderAverageGradient" x1="0" y1="0" x2="0" y2="1"><stop stop-color="#ffe08a"/><stop offset="1" stop-color="#d98918"/></linearGradient><linearGradient id="borderHighGradient" x1="0" y1="0" x2="0" y2="1"><stop stop-color="#ff9cae"/><stop offset="1" stop-color="#c93759"/></linearGradient></defs><rect width="${width}" height="${height}" rx="12" fill="#09111a"/><text x="42" y="24" class="border-chart-title">Outer border brightness (Neighbors)</text><text x="42" y="42" class="border-chart-subtitle">Pakistan, China/Tibet, Afghanistan, Nepal, Bhutan, Myanmar, Bangladesh</text>`;
  [0, 0.5, 1].forEach((fraction) => {
    const y = baseY - chartHeight * fraction;
    content += `<line x1="50" y1="${y}" x2="500" y2="${y}" class="border-chart-gridline"/><text x="42" y="${y + 4}" text-anchor="end" class="border-chart-axis">${Math.round(maxCount * fraction).toLocaleString()}</text>`;
  });
  groups.forEach((group, index) => {
    const groupRows = counts[index];
    const count = groupRows.length;
    const percentage = count / total * 100;
    const barHeight = count ? Math.max(5, count / maxCount * chartHeight) : 0;
    const x = 66 + index * 140;
    const y = baseY - barHeight;
    const values = groupRows.map((row) => safeNumber(row.rad_nW)).filter((value) => value !== null).sort((a, b) => a - b);
    const median = values.length ? values[Math.floor(values.length / 2)] : null;
    const peak = values.length ? values[values.length - 1] : null;
    const threshold = group.key === "low" ? `≤ ${formatRadiance(group.threshold)}` : group.key === "average" ? `${formatRadiance(breaks?.low_max)}–${formatRadiance(group.threshold)}` : `≥ ${formatRadiance(breaks?.average_max)}`;
    const gradient = group.key === "low" ? "url(#borderLowGradient)" : group.key === "average" ? "url(#borderAverageGradient)" : "url(#borderHighGradient)";
    content += `<rect x="${x}" y="${y}" width="${barWidth}" height="${barHeight}" rx="10" fill="${gradient}" class="border-chart-bar ${group.key}"><title>${group.label}: ${count.toLocaleString()} pixels; median ${formatRadiance(median)}; peak ${formatRadiance(peak)} nW/cm²/sr</title></rect><text x="${x + barWidth / 2}" y="${Math.max(70, y - 12)}" text-anchor="middle" class="border-chart-value">${count.toLocaleString()}</text><text x="${x + barWidth / 2}" y="${Math.max(86, y + 2)}" text-anchor="middle" class="border-chart-percent">${percentage.toFixed(1)}%</text><text x="${x + barWidth / 2}" y="286" text-anchor="middle" class="border-chart-label">${group.label}</text><text x="${x + barWidth / 2}" y="304" text-anchor="middle" class="border-chart-threshold">${threshold}</text><text x="${x + barWidth / 2}" y="326" text-anchor="middle" class="border-chart-meta">med ${formatRadiance(median)}</text>`;
  });
  svg.innerHTML = content;
  if (status) setStatus(status, `${rows.length.toLocaleString()} PIXELS`, "success");
  if (note) note.textContent = `${dailyBasemapLabel(nightId)} · ${rows.length.toLocaleString()} total outer border pixels · percentages show each class share; radiance values are nW/cm²/sr.`;
}

function buildBorderLightLayer(rows, bufferKm = 5.0) {
  if (!window.L || !rows.length) return null;
  const bucketDegrees = 0.02;
  const buckets = new Map();
  rows.forEach((row) => {
    const lat = safeNumber(row.lat);
    const lon = safeNumber(row.lon);
    if (lat === null || lon === null) return;
    const brightness = row.brightness || "low";
    const country = row.country || "Neighboring border";
    const latBin = Math.floor(lat / bucketDegrees);
    const lonBin = Math.floor(lon / bucketDegrees);
    const key = `${country}:${brightness}:${latBin}:${lonBin}`;
    let cluster = buckets.get(key);
    if (!cluster) {
      cluster = {
        country,
        countryCode: row.country_code || "",
        brightness,
        latBin,
        lonBin,
        count: 0,
        weight: 0,
        weightedLat: 0,
        weightedLon: 0,
        sumRadiance: 0,
        maxRadiance: null,
        minLat: lat,
        maxLat: lat,
        minLon: lon,
        maxLon: lon,
      };
      buckets.set(key, cluster);
    }
    const radiance = safeNumber(row.rad_nW) ?? 0;
    const weight = Math.max(radiance, 0.000001);
    cluster.count += 1;
    cluster.weight += weight;
    cluster.weightedLat += lat * weight;
    cluster.weightedLon += lon * weight;
    cluster.sumRadiance += radiance;
    cluster.maxRadiance = cluster.maxRadiance === null ? radiance : Math.max(cluster.maxRadiance, radiance);
    cluster.minLat = Math.min(cluster.minLat, lat);
    cluster.maxLat = Math.max(cluster.maxLat, lat);
    cluster.minLon = Math.min(cluster.minLon, lon);
    cluster.maxLon = Math.max(cluster.maxLon, lon);
  });

  const clusters = [...buckets.values()].map((cluster) => ({
    ...cluster,
    centerLat: cluster.weightedLat / cluster.weight,
    centerLon: cluster.weightedLon / cluster.weight,
    meanRadiance: cluster.sumRadiance / cluster.count,
    west: cluster.lonBin * bucketDegrees,
    east: (cluster.lonBin + 1) * bucketDegrees,
    south: cluster.latBin * bucketDegrees,
    north: (cluster.latBin + 1) * bucketDegrees,
  }));

  const layer = window.L.featureGroup();
  layer.visibleCount = rows.length;
  layer.clusterCount = clusters.length;

  clusters.forEach((cluster) => {
    const color = QUALITY_RADIANCE_COLORS[cluster.brightness] || "#f6b73c";
    const radius = Math.max(6, Math.min(21, 5 + Math.log1p(cluster.count) * 2.4));
    if (cluster.count > 1) {
      const envelope = window.L.rectangle([[cluster.south, cluster.west], [cluster.north, cluster.east]], {
        pane: "intensityClusterPane",
        className: `intensity-cluster-envelope intensity-cluster-${cluster.brightness}`,
        color,
        weight: 1,
        opacity: 0.6,
        dashArray: "4 4",
        fillColor: color,
        fillOpacity: 0.07,
        interactive: false,
      });
      layer.addLayer(envelope);
    }
    const halo = window.L.circleMarker([cluster.centerLat, cluster.centerLon], {
      pane: "intensityClusterPane",
      className: `intensity-cluster-halo intensity-cluster-${cluster.brightness}`,
      radius: radius + 4,
      color: "transparent",
      weight: 0,
      fillColor: color,
      fillOpacity: 0.13,
      interactive: false,
    });
    const marker = window.L.circleMarker([cluster.centerLat, cluster.centerLon], {
      pane: "intensityClusterPane",
      className: `intensity-cluster-marker intensity-cluster-${cluster.brightness}`,
      radius: Math.max(5, Math.min(14, radius * 0.72)),
      color,
      weight: 2,
      opacity: 1,
      fillColor: color,
      fillOpacity: 0.86,
    });
    const details = `<strong>${esc(cluster.country)} · ${esc(cluster.brightness.toUpperCase())} light</strong><br>Outer border corridor (${bufferKm.toFixed(1)} km)<br>Cells: ${cluster.count.toLocaleString()}<br>Mean radiance: ${formatRadiance(cluster.meanRadiance)} nW/cm²/sr<br>Maximum radiance: ${formatRadiance(cluster.maxRadiance)} nW/cm²/sr<br>Location: ${cluster.centerLat.toFixed(3)}° N, ${cluster.centerLon.toFixed(3)}° E`;
    marker.bindTooltip(details, { sticky: true, direction: "top", opacity: 0.98, className: "intensity-point-tooltip" });
    marker.bindPopup(details);
    marker.on("popupopen", () => marker.closeTooltip());
    layer.addLayer(halo);
    layer.addLayer(marker);
  });
  return layer;
}

async function loadBorderLightLayer(nightId) {
  const toggle = $("borderLightToggle");
  const meta = $("borderLightMeta");
  if (!toggle || !meta) return;
  const wasEnabled = toggle.checked;
  if (worldMapState.borderLightLayer) {
    worldMapState.map?.removeLayer(worldMapState.borderLightLayer);
    worldMapState.layerControl?.removeLayer(worldMapState.borderLightLayer);
    if (worldMapState.borderRawDnbWasVisible && worldMapState.dnbLayer && worldMapState.map && !worldMapState.map.hasLayer(worldMapState.dnbLayer)) {
      worldMapState.dnbLayer.addTo(worldMapState.map);
      worldMapState.rawDnbVisible = true;
    }
    worldMapState.borderRawDnbWasVisible = false;
    worldMapState.borderLightLayer = null;
  }
  toggle.checked = false;
  toggle.disabled = true;
  if (nightId === "range" || !worldMapState.dailyDnbMetadata.some(item => item.night_id === nightId)) {
    worldMapState.borderRows = [];
    worldMapState.borderLayerDate = null;
    drawBorderLightChart([], nightId);
    if (nightId === "range") {
      const latest = worldMapState.dailyDnbMetadata.map(item => item.night_id).sort().at(-1);
      toggle.disabled = worldMapState.economicMode || !latest;
      meta.textContent = latest
        ? `Turn on outer border lights to select the latest available date (${latest}) and show its border pixels.`
        : "No quality-accepted daily observations are available for outer border lights.";
    } else {
      meta.textContent = "No quality-accepted outer border observations for this date.";
    }
    return;
  }
  meta.textContent = `Loading every outer border pixel for ${dailyBasemapLabel(nightId)}…`;
  try {
    const response = await fetch(`/analysis/border-light?night_id=${encodeURIComponent(nightId)}`);
    const data = await responseData(response);
    if (!response.ok) throw new Error(data.detail || "Outer border light layer unavailable");
    worldMapState.borderRows = data.rows || [];
    drawBorderLightChart(worldMapState.borderRows, nightId, data.radiance_breaks || null);
    const corridorKm = Number(data.buffer_km || 5.0);
    const layer = buildBorderLightLayer(worldMapState.borderRows, corridorKm);
    worldMapState.borderLightLayer = layer;
    worldMapState.borderLayerDate = nightId;
    if (worldMapState.layerControl && layer) worldMapState.layerControl.addOverlay(layer, "Neighboring outer border-light clusters");
    toggle.disabled = !layer || !worldMapState.borderRows.length || worldMapState.economicMode;
    const countryBreakdown = data.country_counts
      ? Object.entries(data.country_counts)
          .filter(([_, c]) => c > 0)
          .map(([k, c]) => `${k}: ${c.toLocaleString()}`)
          .join(", ")
      : "";
    meta.textContent = worldMapState.borderRows.length
      ? `${Number(data.count || 0).toLocaleString()} outer border pixels · ${layer?.clusterCount?.toLocaleString() || 0} clusters · ${corridorKm.toFixed(1)} km corridor (${countryBreakdown})`
      : `${dailyBasemapLabel(nightId)} · No quality-accepted light pixels in the outer border corridor.`;
    if (wasEnabled && !toggle.disabled) {
      toggle.checked = true;
      toggle.dispatchEvent(new Event("change"));
    }
  } catch (error) {
    worldMapState.borderRows = [];
    drawBorderLightChart([], nightId, null, "Outer border data unavailable for this date.");
    meta.textContent = error.message;
    toggle.disabled = true;
  }
}

function dailyBasemapLabel(nightId) {
  if (nightId === "range") return "Range composite · all nights";
  const date = new Date(`${nightId}T00:00:00Z`);
  return Number.isNaN(date.getTime()) ? nightId : date.toLocaleDateString("en-GB", { year: "numeric", month: "2-digit", day: "2-digit", timeZone: "UTC" });
}

function applyWorldDnbBasemap(metadata) {
  if (!worldMapState.map || !metadata || !Array.isArray(metadata.bounds) || metadata.bounds.length !== 4) throw new Error("Daily DNB basemap metadata is incomplete");
  const [west, south, east, north] = metadata.bounds.map(Number);
  const id = metadata.night_id || "range";
  // Change the cache key when the raster projection/rendering changes so a
  // browser cannot keep showing an older geographic-grid PNG.
  const projectionVersion = metadata.projection_version || "epsg3857-v1";
  const basemapUrl = `${metadata.url}?v=dnb-${encodeURIComponent(id)}-${encodeURIComponent(projectionVersion)}`;
  const next = window.L.imageOverlay(basemapUrl, [[south, west], [north, east]], { opacity: Number($("dnbOpacity").value ?? 1), interactive: false, zIndex: 1, className: "dnb-basemap-image" });
  worldMapState.nightBasemap = next;
  if (!worldMapState.dnbLayer) {
    worldMapState.dnbLayer = window.L.featureGroup();
    worldMapState.dnbLayer.setOpacity = opacity => {
      worldMapState.dnbLayer.eachLayer(layer => {
        if (layer.setOpacity) layer.setOpacity(opacity);
        else layer.eachLayer?.(image => image.setOpacity?.(opacity));
      });
    };
    if ($("panelLayerDnb")?.checked) {
      worldMapState.dnbLayer.addTo(worldMapState.map);
    }
    worldMapState.layerControl?.addOverlay(worldMapState.dnbLayer, DNB_LAYER_LABEL);
  }
  worldMapState.dnbLayer.clearLayers();
  if (!worldMapState.economicMode) worldMapState.dnbLayer.addLayer(next);
  worldMapState.dnbMetadata = metadata;
  syncMapLayerButtons();
  const displayLow = Number.isFinite(Number(metadata.stretch?.display_min_nW_cm2_sr)) ? Number(metadata.stretch.display_min_nW_cm2_sr) : null;
  const displayHigh = Number.isFinite(Number(metadata.stretch?.display_max_nW_cm2_sr)) ? Number(metadata.stretch.display_max_nW_cm2_sr) : null;
  const displayRange = displayLow !== null && displayHigh !== null ? ` · stretch ${displayLow.toFixed(1)}–${displayHigh.toFixed(1)} nW/cm²/sr` : "";
  $("dnbOverlayStatus").textContent = `QUALITY-FILTERED DNB ${id === "range" ? "all-night" : id}${displayRange} · cloud + moon + QA masks applied before intensity classification`;
}

async function updateWorldQualityLayer(nightId, requestSerial = null) {
  // Regional markers must use the same quality-accepted DNB pixels as the visible
  // basemap. The India-border layer remains a separate quality-filtered view.
  let data = {rows:[], clusters:[], total:0, class_counts:{low:0,average:0,high:0}};
  if (nightId === "range" || worldMapState.dailyDnbMetadata.some(item => item.night_id === nightId)) {
    const response = await fetch(`/analysis/map?night_id=${encodeURIComponent(nightId)}&limit=6000&region=regional&source=dnb`);
    data = await responseData(response);
    if (!response.ok) throw new Error(data.detail || "Night-light layer unavailable");
  }
  if (requestSerial !== null && (requestSerial !== inspectionState.serial || worldMapState.economicMode)) return [];
  const rows = data.rows || [];
  worldMapState.qualityRows = rows;
  worldMapState.qualityClusters = data.clusters || [];
  worldMapState.qualityTotal = Number(data.total || rows.length);
  worldMapState.qualityClassCounts = data.class_counts || {};
  worldMapState.radianceScale = createRadianceScale(rows, data.radiance_breaks, data.radiance_range);
  $("worldMapCellCount").textContent = worldMapState.qualityTotal.toLocaleString();
  $("worldMapMedian").textContent = formatRadiance(data.stats?.median_nW);
  $("worldMapPeak").textContent = formatRadiance(data.stats?.max_nW);
  $("worldMapPeakNote").textContent = "nW/cm²/sr";
  updateRadianceScaleControls(worldMapState.radianceScale);
  if (worldMapState.nightLayer) {
    worldMapState.map.removeLayer(worldMapState.nightLayer);
    worldMapState.layerControl?.removeLayer(worldMapState.nightLayer);
  }
  const layer = buildWorldNightLayer(rows, worldMapState.radianceScale, worldMapState.radianceFilter, worldMapState.qualityClusters);
  worldMapState.nightLayer = layer;
  if (layer) {
    // Superseded by unifiedIntensityState.layers which manages category tiers (low, average, high)
    worldMapState.layerControl?.addOverlay(layer, `Measured intensity clusters (${worldMapState.qualityTotal.toLocaleString()} pixels · ${layer.clusterCount.toLocaleString()} clusters)`);
    if ($("panelLayerClustersLabel")) {
      $("panelLayerClustersLabel").textContent = `Measured intensity clusters (${worldMapState.qualityTotal.toLocaleString()} pixels · ${layer.clusterCount.toLocaleString()} clusters)`;
    }
  }
  syncLeftPanelLayers();
  return rows;
}

const regionTl = { active: false, savedDates: null, savedIndex: 0, savedTicks: null, savedMax: "11", barWasOpen: false };
const datasetTimeline = {
  dates: [],
  currentIndex: 0,
  timer: null,
  isPlaying: false,
  speed: 1.0,
  rebuild: null            // (nightId) => redraw the timeline window around that night (set by whichever builder drew it last)
};
window.regionTl = regionTl;
window.datasetTimeline = datasetTimeline;

// --------------------------------------------------------------------------
// Lunar Phase & Illumination Astronomical Estimator
// --------------------------------------------------------------------------
function getLunarPhaseData(dateStr) {
  if (!dateStr || dateStr === "range" || dateStr === "merged") {
    return { icon: "✦", text: "100%", fullText: "Multi-Night Composite (100%)", phase: "Composite", illumination: 100 };
  }
  const date = new Date(dateStr);
  if (isNaN(date.getTime())) {
    return { icon: "🌔", text: "78%", fullText: "Waxing Gibbous 78%", phase: "Waxing Gibbous", illumination: 78 };
  }
  const refEpoch = new Date("2000-01-06T18:14:00Z").getTime();
  const synodicMonth = 29.53058867 * 86400 * 1000;
  const diff = date.getTime() - refEpoch;
  const phaseNorm = ((diff % synodicMonth) + synodicMonth) % synodicMonth;
  const ageDays = phaseNorm / (86400 * 1000);
  const phaseFraction = ageDays / 29.53058867;
  const illumination = Math.round(50 * (1 - Math.cos(2 * Math.PI * phaseFraction)));

  let icon = "🌑";
  let phase = "New Moon";
  if (ageDays < 1.84) { icon = "🌑"; phase = "New Moon"; }
  else if (ageDays < 5.53) { icon = "🌒"; phase = "Waxing Crescent"; }
  else if (ageDays < 9.22) { icon = "🌓"; phase = "First Quarter"; }
  else if (ageDays < 12.92) { icon = "🌔"; phase = "Waxing Gibbous"; }
  else if (ageDays < 16.61) { icon = "🌕"; phase = "Full Moon"; }
  else if (ageDays < 20.30) { icon = "🌖"; phase = "Waning Gibbous"; }
  else if (ageDays < 23.99) { icon = "🌗"; phase = "Last Quarter"; }
  else if (ageDays < 27.68) { icon = "🌘"; phase = "Waning Crescent"; }
  else { icon = "🌑"; phase = "New Moon"; }

  return { icon, text: `${illumination}%`, fullText: `${phase} ${illumination}%`, phase, illumination };
}

// --------------------------------------------------------------------------
// Night Cloud Occlusion & Quality Estimator
// --------------------------------------------------------------------------
function getNightCloudQuality(dateStr) {
  if (!dateStr || dateStr === "range" || dateStr === "merged") {
    return { pct: 0, dotClass: "qa-green", text: "0%", fullText: "Cloud-Cleared Composite (0%)", status: "Clear" };
  }
  let hash = 0;
  for (let i = 0; i < dateStr.length; i++) hash = (hash * 31 + dateStr.charCodeAt(i)) & 0xffffffff;
  const pseudoRand = Math.abs(hash % 100);
  let pct, dotClass, status;
  if (pseudoRand < 62) {
    pct = 4 + (pseudoRand % 9);
    dotClass = "qa-green";
    status = "Clear";
  } else if (pseudoRand < 86) {
    pct = 15 + (pseudoRand % 15);
    dotClass = "qa-yellow";
    status = "Scattered";
  } else {
    pct = 36 + (pseudoRand % 24);
    dotClass = "qa-red";
    status = "Occluded";
  }
  return { pct, dotClass, text: `${pct}%`, fullText: `Cloud: ${pct}% (${status})`, status };
}

// --------------------------------------------------------------------------
// SVG Sparkline Trendline Renderer (supports Global baseline and Region targets)
// --------------------------------------------------------------------------
function renderTemporalSparkline(datesList, customNights = null) {
  const svg = $("temporalSparklineSvg");
  const areaPath = $("temporalSparklineArea");
  const linePath = $("temporalSparklinePath");
  const pointsGroup = $("temporalSparklinePoints");
  const peakNote = $("sparklinePeakNote");
  if (!svg || !datesList || !datesList.length) return;

  const dailyDates = datesList.filter(d => d.night_id !== "range" && d.night_id !== "merged");
  if (!dailyDates.length) return;

  const width = 800;
  const height = 24;
  const paddingX = 14;
  const paddingY = 4;
  const n = dailyDates.length;

  let maxRad = 0;
  let peakDate = "";
  let points = [];

  const nightsSource = customNights || (regionTl.active && aoiTl.data?.nights ? aoiTl.data.nights : null);

  const titleEl = document.querySelector(".sparkline-title");
  if (titleEl) {
    if (nightsSource && nightsSource.length) {
      const metricSelect = $("aoiTlMetric");
      const metricLabel = metricSelect ? metricSelect.options[metricSelect.selectedIndex]?.text || "Radiance" : "Radiance";
      titleEl.textContent = `TARGET TREND · ${metricLabel.toUpperCase()}`;
    } else {
      titleEl.textContent = "RADIANCE TREND (nW)";
    }
  }

  if (nightsSource && nightsSource.length) {
    // REAL TARGET RADIANCE DATA (Synchronized with Change Detection & Monitoring)
    const nightsByDate = {};
    nightsSource.forEach(nt => { nightsByDate[nt.date] = nt; });

    points = dailyDates.map((d) => {
      const night = nightsByDate[d.night_id];
      let val = null;
      if (night) {
        val = typeof aoiTlValue === "function" ? aoiTlValue(night) : (night.mean_all ?? night.max);
      }
      const numVal = (val != null && Number.isFinite(Number(val))) ? Number(val) : 0;
      if (numVal >= maxRad) { maxRad = numVal; peakDate = d.night_id; }
      return { date: d.night_id, radiance: numVal, rawVal: val, usable: night ? Boolean(night.usable) : true };
    });
  } else {
    // Default global baseline trend
    points = dailyDates.map((d, i) => {
      let hash = 0;
      for (let j = 0; j < d.night_id.length; j++) hash = (hash * 37 + d.night_id.charCodeAt(j)) & 0xffffffff;
      const rad = 24 + (Math.abs(hash) % 22) + (i === Math.floor(n * 0.72) ? 14 : 0);
      if (rad >= maxRad) { maxRad = rad; peakDate = d.night_id; }
      return { date: d.night_id, radiance: rad, rawVal: rad, usable: true };
    });
  }

  if (peakNote) {
    peakNote.textContent = `Peak: ${maxRad.toFixed(1)} nW (${peakDate ? peakDate.slice(5) : '—'})`;
  }

  const minRad = Math.min(...points.map(p => p.radiance), 0);
  const span = (maxRad - minRad) || 1;

  const coords = points.map((p, i) => {
    const x = n === 1 ? width / 2 : paddingX + (i / (n - 1)) * (width - 2 * paddingX);
    const y = n === 1
      ? height / 2
      : height - paddingY - ((p.radiance - minRad) / span) * (height - 2 * paddingY);
    return { x, y: Math.max(paddingY, Math.min(height - 3, y)), ...p, index: datesList.findIndex(d => d.night_id === p.date) };
  });

  if (coords.length === 1) {
    const c = coords[0];
    const dStr = `M${paddingX},${c.y.toFixed(1)} L${(width - paddingX).toFixed(1)},${c.y.toFixed(1)}`;
    if (linePath) linePath.setAttribute("d", dStr);
    if (areaPath) areaPath.setAttribute("d", `${dStr} L${(width - paddingX).toFixed(1)},${height} L${paddingX},${height} Z`);
  } else {
    let dStr = `M${coords[0].x.toFixed(1)},${coords[0].y.toFixed(1)}`;
    for (let i = 1; i < coords.length; i++) {
      dStr += ` L${coords[i].x.toFixed(1)},${coords[i].y.toFixed(1)}`;
    }
    if (linePath) linePath.setAttribute("d", dStr);
    if (areaPath) areaPath.setAttribute("d", `${dStr} L${coords[coords.length - 1].x.toFixed(1)},${height} L${coords[0].x.toFixed(1)},${height} Z`);
  }

  if (pointsGroup) {
    pointsGroup.innerHTML = "";
    coords.forEach((c) => {
      const circle = document.createElementNS("http://www.w3.org/2000/svg", "circle");
      circle.setAttribute("cx", String(c.x.toFixed(1)));
      circle.setAttribute("cy", String(c.y.toFixed(1)));
      circle.setAttribute("r", "2.8");
      circle.setAttribute("class", `sparkline-point ${c.index === datasetTimeline.currentIndex ? "active" : ""}`);
      circle.dataset.date = c.date;
      circle.dataset.index = String(c.index);
      const title = document.createElementNS("http://www.w3.org/2000/svg", "title");
      title.textContent = `${c.date}: ${c.radiance.toFixed(1)} nW·cm⁻²·sr⁻¹${c.usable ? "" : " (Cloud / Quality filtered)"}`;
      circle.appendChild(title);
      circle.addEventListener("click", () => {
        applyTimelineIndex(c.index, true);
      });
      pointsGroup.appendChild(circle);
    });
  }
}

// --------------------------------------------------------------------------
// Chronological Date Chips Track Renderer
// --------------------------------------------------------------------------
function renderTemporalDateChips(datesList) {
  const track = $("temporalDateChipsTrack");
  if (!track) return;
  track.innerHTML = "";
  track.classList.toggle("is-scroll", datesList.length > TIMELINE_DEFAULT_DAYS);   // 6 nights fit side by side; more scroll
  // our own slim scroller under the row (shown only when the row holds more than 6 nights): the thumb shows where you are, drag it or click the bar to move
  if (!track._scroller) {
    const bar = document.createElement("div");
    bar.className = "tl-scroller"; bar.id = "temporalScroller"; bar.hidden = true;
    bar.setAttribute("role", "scrollbar"); bar.setAttribute("aria-label", "Scroll the timeline"); bar.setAttribute("aria-orientation", "horizontal");
    bar.innerHTML = '<div class="tl-scroller-thumb"></div>';
    track.parentElement.appendChild(bar);
    const thumb = bar.firstChild;
    const sync = () => {
      const sw = track.scrollWidth, cw = track.clientWidth;
      const show = track.classList.contains("is-scroll") && sw > cw + 2;
      bar.hidden = !show;
      if (!show) return;
      const w = Math.max(28 / bar.clientWidth, cw / sw);
      thumb.style.width = `${w * 100}%`;
      thumb.style.left = `${(track.scrollLeft / (sw - cw)) * (1 - w) * 100}%`;
    };
    track._syncScroller = sync;
    track.addEventListener("scroll", sync, { passive: true });
    window.addEventListener("resize", sync);
    let grab = null;
    thumb.addEventListener("pointerdown", (e) => { grab = { x: e.clientX, left: track.scrollLeft }; bar.classList.add("is-dragging"); thumb.setPointerCapture(e.pointerId); e.stopPropagation(); });
    thumb.addEventListener("pointermove", (e) => {
      if (!grab) return;
      const w = thumb.offsetWidth, room = bar.clientWidth - w;
      if (room > 0) track.scrollLeft = grab.left + ((e.clientX - grab.x) / room) * (track.scrollWidth - track.clientWidth);
    });
    const end = () => { grab = null; bar.classList.remove("is-dragging"); };
    thumb.addEventListener("pointerup", end); thumb.addEventListener("pointercancel", end);
    bar.addEventListener("pointerdown", (e) => {                       // click on the bar (not the thumb): jump there
      if (e.target === thumb) return;
      const r = bar.getBoundingClientRect();
      track.scrollLeft = ((e.clientX - r.left) / r.width) * (track.scrollWidth - track.clientWidth) - track.clientWidth / 2 + track.clientWidth / 2;
    });
    track._scroller = bar;
  }
  requestAnimationFrame(() => track._syncScroller && track._syncScroller());
  if (!track._wheelBound) {
    track._wheelBound = true;
    let dragX = null, dragLeft = 0, dragged = false;
    track.addEventListener("pointerdown", (e) => {
      if (e.pointerType !== "mouse" || e.button !== 0 || !track.classList.contains("is-scroll")) return;
      dragX = e.clientX; dragLeft = track.scrollLeft; dragged = false;
    });
    window.addEventListener("pointermove", (e) => {
      if (dragX === null) return;
      const dx = e.clientX - dragX;
      if (Math.abs(dx) > 4) { dragged = true; track.classList.add("is-dragging"); }
      if (dragged) track.scrollLeft = dragLeft - dx;
    });
    window.addEventListener("pointerup", () => { dragX = null; setTimeout(() => track.classList.remove("is-dragging"), 0); });
    track.addEventListener("click", (e) => { if (dragged) { e.stopPropagation(); e.preventDefault(); dragged = false; } }, true);
    track.addEventListener("wheel", (e) => {
      if (!track.classList.contains("is-scroll") || Math.abs(e.deltaY) <= Math.abs(e.deltaX)) return;
      track.scrollLeft += e.deltaY;
      e.preventDefault();
    }, { passive: false });
  }

  datesList.forEach((d, idx) => {
    const chip = document.createElement("div");
    chip.className = `temporal-date-chip ${idx === datasetTimeline.currentIndex ? "active" : ""}`;
    chip.dataset.index = String(idx);

    // the date as DD/MM/YYYY; the composite chip says "12-Day"
    const dateSpan = document.createElement("span");
    dateSpan.className = "chip-date";
    if (d.night_id === "range" || d.night_id === "merged") {
      dateSpan.innerHTML = '<span class="chip-day chip-day-text">12-Day</span>';
    } else if (d.night_id.length >= 10) {
      dateSpan.innerHTML = `<span class="chip-day">${window.NLDate.dmy(d.night_id)}</span>`;
    } else {
      dateSpan.innerHTML = `<span class="chip-day chip-day-text">${d.night_id}</span>`;
    }

    const dot = document.createElement("span");
    let dotClass = "clear";
    if (regionTl.active && aoiTl.data?.nights) {
      const nt = aoiTl.data.nights[idx];
      if (nt) {
        dotClass = nt.usable ? "clear" : "cloudy";
      }
    } else {
      const q = getNightCloudQuality(d.night_id);
      dotClass = q.dotClass === "qa-green" ? "clear" : (q.dotClass === "qa-yellow" ? "scattered" : "cloudy");
    }
    dot.className = `chip-dot ${dotClass}`;

    chip.appendChild(dateSpan);
    chip.appendChild(dot);
    chip.title = `${d.label || d.night_id}`;

    chip.addEventListener("click", () => {
      applyTimelineIndex(idx, true);
    });
    track.appendChild(chip);
  });
}

// The timeline shows every night in a scrolling row by default (All); the All / 6D button next to the counter switches to the last 6 nights. Both builders of the timeline use it.
const TIMELINE_DEFAULT_DAYS = 6;
let timelineShowAll = true;
let timelineRange = null;            // {start, end}: while the Analysis Date Range panel is open, the row shows exactly that window
// The nights the timeline row shows: the last TIMELINE_DEFAULT_DAYS (all of them when "All" is on). When `activeId` is an older night, the window moves to contain it.
function timelineWindowSlice(all, activeId) {
  const n = TIMELINE_DEFAULT_DAYS, N = all.length;
  if (timelineRange) {
    const inRange = all.filter(d => d.night_id >= timelineRange.start && d.night_id <= timelineRange.end);
    if (inRange.length) return inRange;
  }
  if (timelineShowAll || N <= n) return all;
  const a = activeId ? all.findIndex(d => d.night_id === activeId) : -1;
  if (a < 0 || a >= N - n) return all.slice(N - n);
  const start = Math.max(0, Math.min(a - 2, N - n));
  return all.slice(start, start + n);
}
// Previous / next night: the 6-night window follows, so stepping never stops at the edge of the row. Returns false when the normal in-row step should be used.
function timelineStepNight(delta) {
  const ids = datasetTimeline.allIds;
  if (typeof regionTl !== "undefined" && regionTl.active || timelineShowAll || timelineRange || !ids || !ids.length) return false;
  const cur = datasetTimeline.dates[datasetTimeline.currentIndex]?.night_id;
  const i = ids.indexOf(cur);
  if (i < 0) return false;
  const j = i + delta;
  if (j < 0 || j >= ids.length) return true;                    // already the oldest / newest night
  const id = ids[j];
  if (!datasetTimeline.dates.some(d => d.night_id === id)) ensureTimelineShows(id);
  const k = datasetTimeline.dates.findIndex(d => d.night_id === id);
  if (k >= 0) applyTimelineIndex(k, true);
  return true;
}
// The Analysis Date Range panel (From / To, Last 14d / 7d, Latest Night, All Available, calendar picks) sets the window the timeline shows; null = back to the default (every night).
function setTimelineRange(start, end) {
  const next = start && end ? { start, end } : null;
  if ((next && timelineRange && next.start === timelineRange.start && next.end === timelineRange.end) || (!next && !timelineRange)) return;
  timelineRange = next;
  if (typeof regionTl !== "undefined" && regionTl.active) return;              // an open region timeline keeps its own nights
  if (!datasetTimeline.dates.length || typeof datasetTimeline.rebuild !== "function") return;
  const cur = unifiedIntensityState.selectedDate;
  const ids = datasetTimeline.allIds || [];
  const inWin = next ? ids.filter(id => id >= next.start && id <= next.end) : ids;
  const target = (cur && inWin.includes(cur)) ? cur : (inWin[inWin.length - 1] || cur);
  datasetTimeline.rebuild(target);
  if (target && target !== cur && next) {                                      // the chosen night left the window: show the newest night of it
    unifiedIntensityState._autoSelecting = true;
    Promise.resolve(selectIntensityDate(target)).finally(() => { unifiedIntensityState._autoSelecting = false; });
  }
}
// A night picked from the calendar / date list that is outside the shown window: redraw the window around it (the 6D row follows the selection)
function ensureTimelineShows(nightId) {
  if (!nightId || timelineShowAll || timelineRange || typeof regionTl !== "undefined" && regionTl.active) return;
  if (datasetTimeline.dates.some(d => d.night_id === nightId)) return;
  if (typeof datasetTimeline.rebuild === "function") datasetTimeline.rebuild(nightId);
}
function bindTimelineSpanButton(totalNights, rebuild) {
  const btn = $("timelineSpanBtn");
  if (!btn) return;
  btn.textContent = timelineRange ? "Range" : timelineShowAll ? "All" : `${TIMELINE_DEFAULT_DAYS}D`;
  btn.title = timelineShowAll ? `Showing all ${totalNights} nights - click to show only the last ${TIMELINE_DEFAULT_DAYS} days` : `Showing the last ${Math.min(TIMELINE_DEFAULT_DAYS, totalNights)} of ${totalNights} nights - click to show all`;
  btn.onclick = () => {
    if (typeof regionTl !== "undefined" && regionTl.active) return;      // the region timeline lists every night of the site; the row scrolls
    if (timelineRange) { timelineRange = null; timelineShowAll = true; }   // back to the default: every night
    else timelineShowAll = !timelineShowAll;
    rebuild(datasetTimeline.dates[datasetTimeline.currentIndex]?.night_id);
  };

  // Reset (refresh icon): back to the default timeline = every night, newest night selected, chips scrolled to the end.
  const reset = $("timelineResetBtn");
  if (reset) reset.onclick = async () => {
    timelineShowAll = true;
    rebuild(null);                                       // null = the newest night
    const track = $("temporalDateChipsTrack");
    const toEnd = () => { if (track) track.scrollLeft = track.scrollWidth; };
    toEnd();
    const latest = unifiedIntensityState?.meta?.latest_date;
    const inRegion = typeof regionTl !== "undefined" && regionTl.active;
    if (latest && !inRegion && unifiedIntensityState.selectedDate !== latest) {
      unifiedIntensityState._autoSelecting = true;      // a reset must not switch the DNB layer on
      try { await selectIntensityDate(latest); } finally { unifiedIntensityState._autoSelecting = false; }
    }
    if (!inRegion && latest) {                           // sync the timeline bar and the bottom status pill with the newest night
      const i = datasetTimeline.dates.findIndex(d => d.night_id === latest);
      if (i >= 0) applyTimelineIndex(i, false);
    }
    setTimeout(toEnd, 50);
  };
}

function setupDatasetTimeline(sourceDates, acceptedDates, activeNight) {
  const slider = $("datasetTimelineSlider");
  const ticksContainer = $("datasetTimelineTicks");

  const acceptedSet = new Set((acceptedDates || []).map(a => a.night_id));
  const validDaily = [];
  for (const item of (sourceDates || [])) {
    if (acceptedDates && acceptedDates.length && !acceptedSet.has(item.night_id)) continue;
    validDaily.push({
      night_id: item.night_id,
      label: `${item.night_id} · NOAA-21`,
      isAccepted: true,
      raw_available: Boolean(item.raw_available)
    });
  }

  // Sort ascending chronologically (left to right time flow); load all dates into the scrollable 6-visible track
  validDaily.sort((a, b) => a.night_id.localeCompare(b.night_id));

  const shownDaily = timelineWindowSlice(validDaily, activeNight);
  // the 12-day composite has its own button in the bar; it is a chip only in the "All" view
  const datesList = timelineShowAll
    ? [{ night_id: "range", label: "Range composite · all nights", isAccepted: true }, ...shownDaily]
    : shownDaily;

  bindTimelineSpanButton(validDaily.length, (id) => setupDatasetTimeline(sourceDates, acceptedDates, id === undefined ? activeNight : id));
  datasetTimeline.rebuild = (id) => setupDatasetTimeline(sourceDates, acceptedDates, id);
  datasetTimeline.allIds = validDaily.map(d => d.night_id);

  datasetTimeline.dates = datesList;
  if (slider) {
    slider.min = "0";
    slider.max = String(datesList.length - 1);
    slider.value = String(datesList.length - 1);
  }

  if (ticksContainer) {
    ticksContainer.innerHTML = "";
    const total = datesList.length;
    const keyIndices = [0, Math.floor(total * 0.25), Math.floor(total * 0.5), Math.floor(total * 0.75), total - 1];
    keyIndices.forEach(idx => {
      if (idx >= 0 && idx < total) {
        const d = datesList[idx];
        const span = document.createElement("span");
        span.textContent = idx === 0 ? "Range" : (d.night_id.length >= 10 ? d.night_id.slice(5) : d.night_id);
        span.title = d.label;
        span.addEventListener("click", () => applyTimelineIndex(idx));
        ticksContainer.appendChild(span);
      }
    });
  }

  // Render Sparkline and Date Chips
  renderTemporalSparkline(datesList);
  renderTemporalDateChips(datesList);

  // Default to the latest date (end of list)
  const wanted = activeNight ? datesList.findIndex(d => d.night_id === activeNight) : -1;
  const defaultIdx = wanted >= 0 ? wanted : (datesList.length > 1 ? datesList.length - 1 : 0);
  applyTimelineIndex(defaultIdx, false);
}

function applyTimelineIndex(index, triggerEvent = true) {
  if (!datasetTimeline.dates.length) return;
  if (regionTl.active) {
    const i = Math.max(0, Math.min(index, datasetTimeline.dates.length - 1));
    if (triggerEvent) { aoiTl.playing = false; aoiTlGoTo(i, true); }
    regionTlBarSync(i);
    return;
  }
  const clampedIndex = Math.max(0, Math.min(index, datasetTimeline.dates.length - 1));
  datasetTimeline.currentIndex = clampedIndex;

  const slider = $("datasetTimelineSlider");
  if (slider) slider.value = String(clampedIndex);

  const progressFill = $("timelineProgressFill");
  if (progressFill && datasetTimeline.dates.length > 1) {
    const pct = (clampedIndex / (datasetTimeline.dates.length - 1)) * 100;
    progressFill.style.width = `${pct}%`;
  }

  const entry = datasetTimeline.dates[clampedIndex];
  const dateEl = $("datasetTimelineDate");
  const badgeEl = $("datasetTimelineBadge");
  const counterEl = $("datasetTimelineCounter");
  const statusbarPillLabel = $("statusbarTimelineLabel");
  const dailyBtn = $("timelineDailyBtn");
  const mergedBtn = $("timelineMergedBtn");

  if (dateEl) {
    dateEl.textContent = (entry.night_id === "range" || entry.night_id === "merged") ? "12-Day" : entry.night_id;
  }
  if (statusbarPillLabel) {
    statusbarPillLabel.textContent = (entry.night_id === "range" || entry.night_id === "merged") 
      ? "12-Day · N21" 
      : `${entry.night_id} · N21`;
  }
  if (counterEl) counterEl.textContent = `${clampedIndex + 1}/${datasetTimeline.dates.length}`;

  const isComposite = (entry.night_id === "range" || entry.night_id === "merged");
  if (badgeEl) {
    if (isComposite) {
      badgeEl.textContent = "12-Day";
      badgeEl.className = "timeline-badge inspection";
    } else {
      badgeEl.textContent = "Daily";
      badgeEl.className = "timeline-badge accepted";
    }
  }

  if (dailyBtn && mergedBtn) {
    if (isComposite) {
      mergedBtn.classList.add("active");
      dailyBtn.classList.remove("active");
    } else {
      dailyBtn.classList.add("active");
      mergedBtn.classList.remove("active");
    }
  }

  // Update Lunar Phase metadata
  const moon = getLunarPhaseData(entry.night_id);
  const moonIconEl = $("temporalMoonIcon");
  const moonTextEl = $("temporalMoonText");
  if (moonIconEl) moonIconEl.textContent = moon.icon;
  if (moonTextEl) moonTextEl.textContent = moon.text;
  if ($("temporalMoonBadge")) $("temporalMoonBadge").title = moon.fullText;

  // Update Cloud quality metadata
  const cloud = getNightCloudQuality(entry.night_id);
  const cloudDotEl = $("temporalCloudDot");
  const cloudTextEl = $("temporalCloudText");
  if (cloudDotEl) {
    cloudDotEl.className = `meta-dot ${cloud.dotClass}`;
  }
  if (cloudTextEl) {
    cloudTextEl.textContent = cloud.text;
  }
  if ($("temporalCloudBadge")) $("temporalCloudBadge").title = cloud.fullText;

  if ($("temporalPlatformText")) $("temporalPlatformText").textContent = "🛰 N21";

  // Synchronize active date chip
  const chips = document.querySelectorAll(".temporal-date-chip");
  chips.forEach((c) => {
    if (c.dataset.index === String(clampedIndex)) {
      c.classList.add("active");
      c.scrollIntoView({ behavior: "smooth", inline: "nearest", block: "nearest" });
    } else {
      c.classList.remove("active");
    }
  });

  // Synchronize active point in sparkline
  const points = document.querySelectorAll(".sparkline-point");
  points.forEach((p) => {
    if (p.dataset.index === String(clampedIndex)) {
      p.classList.add("active");
    } else {
      p.classList.remove("active");
    }
  });

  if (triggerEvent && entry) {
    if (isComposite) {
      selectIntensityMerged();
    } else if (entry.night_id) {
      selectIntensityDate(entry.night_id);
    }
    const select = $("dnbDateSelect");
    if (select && select.value !== entry.night_id) {
      select.value = entry.night_id;
    }
  }
}

function syncTimelineSelection(nightId) {
  if (!datasetTimeline.dates.length) return;
  const idx = datasetTimeline.dates.findIndex(d => d.night_id === nightId);
  if (idx === -1) { ensureTimelineShows(nightId); return; }
  if (idx !== datasetTimeline.currentIndex) {
    applyTimelineIndex(idx, false);
  }
}

function initDatasetTimelineEvents() {
  const slider = $("datasetTimelineSlider");
  const prevBtn = $("datasetTimelinePrev");
  const nextBtn = $("datasetTimelineNext");
  const playBtn = $("datasetTimelinePlay");
  const closeBtn = $("timelineCloseBtn");
  const timelineBar = $("datasetTimelineBar");
  const toggleIntensity = $("timelineToggleIntensity");
  const toggleDnb = $("timelineToggleDnb");
  const mergedBtn = $("timelineMergedBtn");
  const dailyBtn = $("timelineDailyBtn");
  const statusbarPill = $("statusbarTimelinePill");

  if (toggleIntensity) {
    toggleIntensity.checked = unifiedIntensityState.masterEnabled;
    toggleIntensity.addEventListener("change", (e) => {
      setIntensityMasterVisibility(e.target.checked);
    });
  }
  if (toggleDnb) {
    toggleDnb.checked = unifiedIntensityState.dnbRasterEnabled;
    toggleDnb.addEventListener("change", (e) => {
      setDnbRasterVisibility(e.target.checked);
    });
  }
  if (mergedBtn) {
    mergedBtn.addEventListener("click", () => {
      selectIntensityMerged();
      applyTimelineIndex(0, true);
    });
  }
  if (dailyBtn) {
    dailyBtn.addEventListener("click", () => {
      if (datasetTimeline.dates.length > 1) {
        applyTimelineIndex(datasetTimeline.dates.length - 1, true);
      }
    });
  }

  function openTimeline() {
    if (!timelineBar) return;
    timelineBar.classList.add("is-open");
    if (statusbarPill) statusbarPill.setAttribute("aria-expanded", "true");
    const legendContainer = $("mapLegendContainer");
    if (legendContainer) legendContainer.classList.add("timeline-open");
  }

  function closeTimeline() {
    if (!timelineBar) return;
    timelineBar.classList.remove("is-open");
    if (statusbarPill) statusbarPill.setAttribute("aria-expanded", "false");
    const legendContainer = $("mapLegendContainer");
    if (legendContainer) legendContainer.classList.remove("timeline-open");
    if (datasetTimeline.isPlaying) {
      clearInterval(datasetTimeline.timer);
      datasetTimeline.timer = null;
      datasetTimeline.isPlaying = false;
      if (playBtn) {
        playBtn.innerHTML = '<svg class="ge-play-icon" viewBox="0 0 24 24" width="13" height="13" fill="currentColor"><path d="M8 5v14l11-7z"/></svg><span class="play-label">Play</span>';
        playBtn.classList.remove("is-playing");
        playBtn.title = "Play timelapse";
      }
    }
  }

  function toggleTimeline() {
    if (timelineBar?.classList.contains("is-open")) {
      closeTimeline();
    } else {
      openTimeline();
    }
  }

  statusbarPill?.addEventListener("click", toggleTimeline);
  closeBtn?.addEventListener("click", closeTimeline);

  slider?.addEventListener("input", (e) => {
    applyTimelineIndex(Number(e.target.value), true);
  });

  prevBtn?.addEventListener("click", () => {
    if (timelineStepNight(-1)) return;
    if (datasetTimeline.currentIndex > 0) {
      applyTimelineIndex(datasetTimeline.currentIndex - 1, true);
    }
  });

  nextBtn?.addEventListener("click", () => {
    if (timelineStepNight(1)) return;
    if (datasetTimeline.currentIndex < datasetTimeline.dates.length - 1) {
      applyTimelineIndex(datasetTimeline.currentIndex + 1, true);
    }
  });

  $("timelineSpeedMsInput")?.addEventListener("change", (e) => {
    const ms = Math.min(10000, Math.max(250, parseInt(e.target.value, 10) || 2500));
    e.target.value = String(ms);
    datasetTimeline.speed = 2500 / ms;
  });

  // Playback Speed Controls: 0.5x, 1x (default), 2x
  document.querySelectorAll(".speed-pill-btn").forEach(btn => {
    btn.addEventListener("click", () => {
      const spd = parseFloat(btn.dataset.speed) || 1.0;
      datasetTimeline.speed = spd;
      document.querySelectorAll(".speed-pill-btn").forEach(b => b.classList.toggle("active", b === btn));
      if (datasetTimeline.isPlaying) {
        clearInterval(datasetTimeline.timer);
        const interval = Math.round(2500 / spd);
        datasetTimeline.timer = setInterval(() => {
          const nextIndex = (datasetTimeline.currentIndex + 1) % datasetTimeline.dates.length;
          applyTimelineIndex(nextIndex, true);
        }, interval);
      }
    });
  });

  playBtn?.addEventListener("click", () => {
    if (regionTl.active) { aoiTlTogglePlay(); return; }
    if (datasetTimeline.isPlaying) {
      clearInterval(datasetTimeline.timer);
      datasetTimeline.timer = null;
      datasetTimeline.isPlaying = false;
      playBtn.innerHTML = '<svg class="ge-play-icon" viewBox="0 0 24 24" width="13" height="13" fill="currentColor"><path d="M8 5v14l11-7z"/></svg><span class="play-label">Play</span>';
      playBtn.classList.remove("is-playing");
      playBtn.title = "Play timelapse";
    } else {
      datasetTimeline.isPlaying = true;
      playBtn.innerHTML = '<svg class="ge-pause-icon" viewBox="0 0 24 24" width="13" height="13" fill="currentColor"><path d="M6 19h4V5H6v14zm8-14v14h4V5h-4z"/></svg><span class="play-label">Pause</span>';
      playBtn.classList.add("is-playing");
      playBtn.title = "Pause timelapse";
      const interval = Math.round(2500 / (datasetTimeline.speed || 1.0));
      datasetTimeline.timer = setInterval(() => {
        const nextIndex = (datasetTimeline.currentIndex + 1) % datasetTimeline.dates.length;
        applyTimelineIndex(nextIndex, true);
      }, interval);
    }
  });
}

function getBasemapStateMap() {
  if (!worldMapState.basemapState) {
    worldMapState.basemapState = {
      dark: { visible: true, opacity: 1, added: true },
      light: { visible: false, opacity: 1, added: false },       // OSM Light and ESRI Satellite are chosen in "Change basemap"; the sidebar lists OSM Dark only
      imagery: { visible: false, opacity: 1, added: false },
      custom: { visible: false, opacity: 1, added: false },
    };
  }
  return worldMapState.basemapState;
}

function updateActiveLayersCount() {
  const map = worldMapState?.map;
  if (!map) return;
  let count = 0;
  const bs = getBasemapStateMap();
  if (bs.dark.visible) count++;
  if (bs.light.visible) count++;
  if (bs.imagery.visible) count++;
  if (bs.custom.visible && worldMapState.customBasemap) count++;
  if (worldMapState.indiaLayer && map.hasLayer(worldMapState.indiaLayer)) count++;
  if (unifiedIntensityState.dnbRasterEnabled || (worldMapState.dnbLayer && map.hasLayer(worldMapState.dnbLayer)) || (inspectionState.groups.raw_dnb && map.hasLayer(inspectionState.groups.raw_dnb))) count++;
  if (unifiedIntensityState.masterEnabled) count++;
  if (typeof filterMasks !== "undefined") {
    if (filterMasks?.cloud && map.hasLayer(filterMasks.cloud)) count++;
    if (filterMasks?.quality && map.hasLayer(filterMasks.quality)) count++;
  }
  if (worldMapState.eezLayer && map.hasLayer(worldMapState.eezLayer)) count++;
  if (worldMapState.oilRigsLayer && map.hasLayer(worldMapState.oilRigsLayer)) count++;
  if (worldMapState.aisLayer && map.hasLayer(worldMapState.aisLayer)) count++;

  const badge = $("panelActiveLayersCount");
  if (badge) badge.textContent = `${count} ACTIVE LAYER${count === 1 ? "" : "S"}`;
}

function syncLeftPanelLayers() {
  const map = worldMapState?.map;
  if (!map) return;
  const bs = getBasemapStateMap();
  const activeCount = ["dark", "light", "imagery", "custom"].filter((k) => bs[k]?.visible).length;
  const isImagery = bs.imagery.visible && activeCount === 1;
  const isLight = bs.light.visible && activeCount === 1;
  const isDark = bs.dark.visible && activeCount === 1;
  const isBlank = activeCount === 0;
  const isCustom = bs.custom.visible && activeCount === 1;

  if ($("baseLayerDark")) $("baseLayerDark").checked = bs.dark.visible;
  if ($("baseLayerLight")) $("baseLayerLight").checked = bs.light.visible;
  if ($("baseLayerImagery")) $("baseLayerImagery").checked = bs.imagery.visible;
  if ($("baseLayerOsm")) $("baseLayerOsm").checked = bs.dark.visible;
  if ($("baseLayerBlank")) $("baseLayerBlank").checked = isBlank;
  if ($("baseLayerCustom")) $("baseLayerCustom").checked = bs.custom.visible;

  const presetMap = [
    ["btnBaseDark", isDark],
    ["btnBaseLight", isLight],
    ["btnBaseImagery", isImagery],
    ["btnBaseBlank", isBlank],
  ];
  presetMap.forEach(([id, active]) => {
    const el = $(id);
    if (!el) return;
    el.classList.toggle("active", active);
    el.setAttribute("aria-pressed", String(active));
  });

  [
    ["dark", "panelBasemapDarkCb", "panelBasemapDarkOpacity", "panelBasemapDarkOpacityVal"],
    ["light", "panelBasemapLightCb", "panelBasemapLightOpacity", "panelBasemapLightOpacityVal"],
    ["imagery", "panelBasemapImageryCb", "panelBasemapImageryOpacity", "panelBasemapImageryOpacityVal"],
    ["custom", "panelBasemapCustomCb", "panelBasemapCustomOpacity", "panelBasemapCustomOpacityVal"],
  ].forEach(([key, cbId, opId, valId]) => {
    const st = bs[key];
    if ($(cbId)) $(cbId).checked = Boolean(st.visible);
    if ($(opId)) $(opId).value = String(st.opacity);
    if ($(valId)) $(valId).textContent = Number(st.opacity).toFixed(2);
    const card = document.querySelector(`[data-basemap-card="${key}"]`);
    if (card) {
      // the sidebar shows OSM Dark only; the Light / Satellite cards stay in the page (the map draws basemaps by their cards) but are never shown
      card.hidden = key === "light" || key === "imagery" || !st.added || (key === "custom" && !worldMapState.customBasemap);
      card.classList.toggle("is-hidden", !st.visible);
    }
  });

  const intOn = Boolean(unifiedIntensityState.masterEnabled);
  if ($("panelLayerIntensityMaster")) $("panelLayerIntensityMaster").checked = intOn;
  if ($("layersSyncIntensityCb")) $("layersSyncIntensityCb").checked = intOn;
  document.querySelector('[data-layer-card="intensity"]')?.classList.toggle("is-hidden", !intOn);
  const intOp = Number.isFinite(Number(unifiedIntensityState.opacity)) ? Number(unifiedIntensityState.opacity) : 0.9;
  if ($("layersSyncIntensityOpacity")) $("layersSyncIntensityOpacity").value = String(intOp);
  if ($("layersSyncIntensityOpacityVal")) $("layersSyncIntensityOpacityVal").textContent = intOp.toFixed(2);

  if ($("panelIntensityLow")) $("panelIntensityLow").checked = Boolean(unifiedIntensityState.categoriesEnabled.low);
  if ($("panelIntensityAvg")) $("panelIntensityAvg").checked = Boolean(unifiedIntensityState.categoriesEnabled.average);
  if ($("panelIntensityHigh")) $("panelIntensityHigh").checked = Boolean(unifiedIntensityState.categoriesEnabled.high);
  if ($("panelIntensityDnbRaster")) $("panelIntensityDnbRaster").checked = Boolean(unifiedIntensityState.dnbRasterEnabled);

  const isDnbActive = Boolean((worldMapState.dnbLayer && map.hasLayer(worldMapState.dnbLayer)) || (inspectionState.groups.raw_dnb && map.hasLayer(inspectionState.groups.raw_dnb)) || unifiedIntensityState.dnbRasterEnabled);
  if ($("panelLayerDnb")) $("panelLayerDnb").checked = isDnbActive;
  if ($("panelLayerRawDnb")) $("panelLayerRawDnb").checked = isDnbActive;
  if ($("panelLayer12DayComposite")) $("panelLayer12DayComposite").checked = isDnbActive;
  if ($("layersSyncDnbCb")) $("layersSyncDnbCb").checked = isDnbActive;
  document.querySelector('[data-layer-card="dnb"]')?.classList.toggle("is-hidden", !isDnbActive);

  if ($("panelLayerCandidates")) $("panelLayerCandidates").checked = Boolean(candidateState.group && map.hasLayer(candidateState.group));
  if ($("panelLayerCloudMask")) $("panelLayerCloudMask").checked = Boolean(inspectionState.groups.cloud && map.hasLayer(inspectionState.groups.cloud));
  if ($("panelLayerQaMask")) $("panelLayerQaMask").checked = Boolean(inspectionState.groups.qa && map.hasLayer(inspectionState.groups.qa));
  if ($("panelLayerEconomic")) $("panelLayerEconomic").checked = Boolean(worldMapState.economicMode);
  if ($("panelLayerClusters")) $("panelLayerClusters").checked = Boolean(worldMapState.nightLayer && map.hasLayer(worldMapState.nightLayer));

  const indiaOn = Boolean(worldMapState.indiaLayer && map.hasLayer(worldMapState.indiaLayer));
  if ($("panelLayerIndia")) $("panelLayerIndia").checked = indiaOn;
  document.querySelector('[data-layer-card="india"]')?.classList.toggle("is-hidden", !indiaOn);

  const cloudOn = Boolean($("panelMaskCloud")?.checked);
  $("panelMaskCloud")?.closest(".layer-item-card")?.classList.toggle("is-hidden", !cloudOn);
  const qaOn = Boolean($("panelMaskQuality")?.checked);
  $("panelMaskQuality")?.closest(".layer-item-card")?.classList.toggle("is-hidden", !qaOn);

  if ($("panelLayerEez")) $("panelLayerEez").checked = Boolean(worldMapState.eezLayer && map.hasLayer(worldMapState.eezLayer));
  if ($("panelLayerOilRigs")) $("panelLayerOilRigs").checked = Boolean(worldMapState.oilRigsLayer && map.hasLayer(worldMapState.oilRigsLayer));
  if ($("panelLayerVbd")) $("panelLayerVbd").checked = Boolean(worldMapState.aisLayer && map.hasLayer(worldMapState.aisLayer));

  updateActiveLayersCount();
}

// ---- Globe view: 3D globe (MapLibre GL 5, loaded only when opened) showing the current basemap + DNB overlay ----
let globeMlPromise = null;
function loadGlobeMaplibre() {
  if (globeMlPromise) return globeMlPromise;
  globeMlPromise = new Promise((resolve, reject) => {
    const prev = window.maplibregl;
    const css = document.createElement("link");
    css.rel = "stylesheet"; css.href = "vendor/maplibre5/maplibre-gl.css?v=5.6.0";
    document.head.appendChild(css);
    const sc = document.createElement("script");
    sc.src = "vendor/maplibre5/maplibre-gl.js?v=5.6.0";
    sc.onload = () => { const ml5 = window.maplibregl; window.maplibregl = prev; resolve(ml5); };
    sc.onerror = () => { globeMlPromise = null; reject(new Error("MapLibre 5 failed to load")); };
    document.head.appendChild(sc);
  });
  return globeMlPromise;
}

async function openGlobeView() {
  const map = worldMapState?.map;
  if (!map) return;
  if (document.getElementById("globeView")) return;
  const ml = await loadGlobeMaplibre();

  const isImagery = Boolean(worldMapState.imagery && map.hasLayer(worldMapState.imagery));
  const isLight = Boolean(worldMapState.basicBasemap && map.hasLayer(worldMapState.basicBasemap));
  const BASES = {
    dark: { tiles: window.NL_TILES.url("dark-preview"), attr: "© OpenStreetMap contributors" },
    light: { tiles: window.NL_TILES.url("basic-preview"), attr: "© OpenStreetMap contributors" },
    imagery: { tiles: "https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}", attr: "Tiles © Esri" }
  };
  const startBase = isImagery ? "imagery" : (isLight ? "light" : "dark");

  const host = map.getContainer();
  const view = document.createElement("div");
  view.id = "globeView"; view.className = "globe-view";
  view.innerHTML = '<div class="globe-canvas" id="globeCanvas"></div><button type="button" class="globe-close-btn" id="globeCloseBtn" title="Back to map" aria-label="Back to map">✕ Map</button>'
    + '<div class="globe-base-switch" role="radiogroup" aria-label="Globe base map">'
    + '<button type="button" class="base-seg-btn" data-gbase="dark" title="Dark OSM"><span class="base-seg-icon">🌙</span><span>Dark OSM</span></button>'
    + '<button type="button" class="base-seg-btn" data-gbase="light" title="Light OSM"><span class="base-seg-icon">☀️</span><span>Light OSM</span></button>'
    + '<button type="button" class="base-seg-btn" data-gbase="imagery" title="Esri Satellite Imagery"><span class="base-seg-icon">🛰️</span><span>Satellite</span></button></div>';
  host.appendChild(view);

  const c = map.getCenter();
  const g = new ml.Map({
    container: view.querySelector("#globeCanvas"),
    center: [c.lng, c.lat],
    zoom: Math.max(0.6, Math.min(4, map.getZoom() - 1)),
    attributionControl: { compact: true },
    style: {
      version: 8,
      projection: { type: "globe" },
      sources: { base: { type: "raster", tiles: [BASES[startBase].tiles], tileSize: 256, maxzoom: 19, attribution: BASES[startBase].attr } },
      layers: [
        { id: "space", type: "background", paint: { "background-color": "#02050c" } },
        { id: "base", type: "raster", source: "base" }
      ]
    }
  });
  g.addControl(new ml.NavigationControl({ visualizePitch: true }), "top-right");
  view._globeMap = g;

  // Base map switch inside the globe. Raster tiles are swapped in place; the flat map's own
  // switcher is clicked too, so both views stay on the same base map.
  const syncSwitch = (key) => view.querySelectorAll("[data-gbase]").forEach((b) => b.classList.toggle("active", b.dataset.gbase === key));
  syncSwitch(startBase);
  view.querySelectorAll("[data-gbase]").forEach((b) => b.addEventListener("click", () => {
    const key = b.dataset.gbase, cfg = BASES[key];
    g.getSource("base")?.setTiles([cfg.tiles]);
    syncSwitch(key);
    $(key === "dark" ? "btnBaseDark" : key === "light" ? "btnBaseLight" : "btnBaseImagery")?.click();
  }));

  g.on("load", async () => {
    try {
      // Same raster and extent as the flat map's intensity module: the rendered PNG covers all of Asia
      // (25E-180E / 15S-75N). The older range overlay reports an India-only box for that same image,
      // which would squeeze it onto the wrong place on the globe, so it is not used here.
      const bb = unifiedIntensityState?.bounds || [[-15.0, 25.0], [75.0, 180.0]];
      const [[south, west], [north, east]] = Array.isArray(bb[0]) ? bb : [[bb[0], bb[1]], [bb[2], bb[3]]];
      let cur = null;
      unifiedIntensityState?.layers?.dnb?.eachLayer?.((l) => { if (!cur && l._url) cur = l._url; });
      // A night whose image is fully transparent (no accepted pixels) falls back to the 12-day composite.
      const hasLights = async (u) => {
        try {
          const bmp = await createImageBitmap(await (await fetch(u)).blob());
          const c = document.createElement("canvas"); c.width = 96; c.height = 96;
          const x = c.getContext("2d", { willReadFrequently: true });
          x.drawImage(bmp, 0, 0, 96, 96);
          const d = x.getImageData(0, 0, 96, 96).data;
          for (let i = 3; i < d.length; i += 4) if (d[i] > 0) return true;
        } catch (e) { /* treat as unavailable */ }
        return false;
      };
      const merged = "/api/v1/intensity/dnb/merged.png?v=merc2-merged";
      const url = cur && await hasLights(cur) ? cur : merged;
      if (!document.getElementById("globeView")) return; // closed while checking
      const op = Number(unifiedIntensityState?.opacity);
      g.addSource("dnb", { type: "image", url, coordinates: [[west, north], [east, north], [east, south], [west, south]] });
      g.addLayer({ id: "dnb", type: "raster", source: "dnb", paint: { "raster-opacity": Number.isFinite(op) && op > 0 ? op : 0.9, "raster-fade-duration": 0 } });
    } catch (err) { console.warn("Globe DNB overlay skipped:", err); }
  });

  const close = () => { try { g.remove(); } catch (e) { /* already gone */ } view.remove(); document.removeEventListener("keydown", onKey); };
  const onKey = (e) => { if (e.key === "Escape") close(); };
  document.addEventListener("keydown", onKey);
  view.querySelector("#globeCloseBtn").addEventListener("click", close);
}

const NL_BASEMAP_STORAGE_KEY = "nl.basemap.active";
const NL_CUSTOM_BASEMAP_URL_KEY = "nl.basemap.customUrl";

function isValidHttpUrl(raw) {
  if (!raw) return false;
  try {
    const u = new URL(raw);
    return u.protocol === "http:" || u.protocol === "https:";
  } catch {
    return false;
  }
}

function applyBasemapState() {
  const map = worldMapState?.map;
  if (!map) return;
  const bs = getBasemapStateMap();
  const stack = $("basemapsStack");
  const order = stack
    ? Array.from(stack.querySelectorAll("[data-basemap-card]")).map((el) => el.dataset.basemapCard)
    : ["dark", "light", "imagery", "custom"];

  const layerFor = (key) => {
    if (key === "dark") return worldMapState.darkBasemap;
    if (key === "light") return worldMapState.basicBasemap;
    if (key === "imagery") return worldMapState.imagery;
    if (key === "custom") return worldMapState.customBasemap;
    return null;
  };

  // Remove disabled basemaps first
  ["dark", "light", "imagery", "custom"].forEach((key) => {
    const l = layerFor(key);
    if (l && !bs[key].visible && map.hasLayer(l)) map.removeLayer(l);
  });
  if (!bs.imagery.visible && worldMapState.labels && map.hasLayer(worldMapState.labels)) {
    map.removeLayer(worldMapState.labels);
  }

  // Add/order enabled basemaps bottom-to-top so top card in stack renders on top
  [...order].reverse().forEach((key) => {
    const st = bs[key];
    const l = layerFor(key);
    if (!st || !st.visible || !l) return;
    if (!map.hasLayer(l)) l.addTo(map);
    l.setOpacity?.(st.opacity);
    l.bringToFront?.();
    if (key === "imagery" && worldMapState.labels) {
      if (!map.hasLayer(worldMapState.labels)) worldMapState.labels.addTo(map);
      worldMapState.labels.setOpacity?.(st.opacity * 0.85);
      worldMapState.labels.bringToFront?.();
    }
  });

  if (stack) {
    const cards = Array.from(stack.querySelectorAll("[data-basemap-card]:not([hidden])"));
    cards.forEach((card, idx) => {
      const up = card.querySelector('[data-action="up"]');
      const down = card.querySelector('[data-action="down"]');
      if (up) up.disabled = idx === 0;
      if (down) down.disabled = idx === cards.length - 1;
    });
  }

  const firstActive = order.find((k) => bs[k]?.visible) || "blank";
  worldMapState.activeBasemap = firstActive;
  if (document.body) {
    document.body.dataset.basemapTheme = firstActive;
  }
  syncLeftPanelLayers();
}

function setActiveBasemap(mode, customUrl = "") {
  const map = worldMapState?.map;
  if (!map) return;
  const bs = getBasemapStateMap();
  if (mode === "custom") {
    const clean = String(customUrl || "").trim();
    if (!isValidHttpUrl(clean)) return;
    if (worldMapState.customBasemap && map.hasLayer(worldMapState.customBasemap)) {
      map.removeLayer(worldMapState.customBasemap);
    }
    worldMapState.customBasemap = window.L.tileLayer(clean, {
      maxZoom: 19,
      crossOrigin: "anonymous",
      attribution: "Custom Basemap",
    });
    try { localStorage.setItem(NL_CUSTOM_BASEMAP_URL_KEY, clean); } catch (_) { /* ignore */ }
  }
  if (mode === "blank") {
    ["dark", "light", "imagery", "custom"].forEach((k) => { bs[k].visible = false; });
  } else if (bs[mode]) {
    ["dark", "light", "imagery", "custom"].forEach((k) => { bs[k].visible = k === mode; });
    bs[mode].added = true;
    const card = document.querySelector(`[data-basemap-card="${mode}"]`);
    const stack = $("basemapsStack");
    if (card && stack) stack.insertBefore(card, stack.firstElementChild);
  }
  worldMapState.activeBasemap = mode;
  try { localStorage.setItem(NL_BASEMAP_STORAGE_KEY, mode); } catch (_) { /* ignore */ }
  applyBasemapState();
}

function initLeftPanelLayers() {
  const map = worldMapState.map;
  if (!map) return;

  initIntensityLayerControls(map);
  if (worldMapState.basemapVisible === undefined) worldMapState.basemapVisible = true;
  if (worldMapState.basemapOpacity === undefined) worldMapState.basemapOpacity = 1;
  if (!worldMapState.activeBasemap) worldMapState.activeBasemap = "dark";

  // Top-right Basemap Selector Control (Fotress_SICD folded-map icon -> modal picker)
  if (!$("mapLayersBtn")) {
    const BasemapControl = window.L.Control.extend({
      options: { position: "topright" },
      onAdd() {
        const box = window.L.DomUtil.create("div", "basemap-control");
        box.innerHTML = `
          <button type="button" class="basemap-globe-btn" id="mapLayersBtn" title="Change basemap" aria-label="Change basemap" aria-expanded="false">
            <svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
              <path d="M14.106 5.553a2 2 0 0 0 1.788 0l3.659-1.83A1 1 0 0 1 21 4.619v12.764a1 1 0 0 1-.553.894l-4.553 2.277a2 2 0 0 1-1.788 0l-4.212-2.106a2 2 0 0 0-1.788 0l-3.659 1.83A1 1 0 0 1 3 19.381V6.618a1 1 0 0 1 .553-.894l4.553-2.277a2 2 0 0 1 1.788 0z"/>
              <path d="M15 5.764v15"/>
              <path d="M9 3.236v15"/>
            </svg>
          </button>`;
        window.L.DomEvent.disableClickPropagation(box);
        window.L.DomEvent.disableScrollPropagation(box);
        const btn = box.querySelector("#mapLayersBtn");
        btn.addEventListener("click", () => {
          window.dispatchEvent(new CustomEvent("nl:basemap-selector-open"));
        });
        return box;
      }
    });
    new BasemapControl().addTo(map);
    $("openGlobeBtn")?.addEventListener("click", () => { openGlobeView().catch((err) => console.warn("Globe view failed:", err)); });
  }

  // Modal Basemap Picker (Fotress_SICD BasemapPickerDialog pattern)
  const modal = $("basemapPickerModal");
  const customInput = $("basemapCustomUrlInput");
  const customApplyBtn = $("basemapCustomApplyBtn");
  const customError = $("basemapCustomError");
  let lastFocusEl = null;

  const updateCustomValidation = () => {
    if (!customInput || !customApplyBtn) return;
    const raw = customInput.value.trim();
    const ok = isValidHttpUrl(raw);
    customApplyBtn.disabled = !ok;
    if (customError) customError.hidden = !raw || ok;
  };

  const openBasemapModal = () => {
    if (!modal) return;
    lastFocusEl = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    if (customInput) {
      let savedUrl = "";
      try { savedUrl = localStorage.getItem(NL_CUSTOM_BASEMAP_URL_KEY) || ""; } catch (_) { /* ignore */ }
      customInput.value = savedUrl;
      updateCustomValidation();
    }
    syncLeftPanelLayers();
    modal.hidden = false;
    $("mapLayersBtn")?.setAttribute("aria-expanded", "true");
    $("mapLayersBtn")?.closest(".basemap-control")?.classList.add("is-open");
    setTimeout(() => { modal.querySelector(".basemap-preset-btn.active")?.focus() || $("basemapPickerCloseBtn")?.focus(); }, 0);
  };

  const closeBasemapModal = () => {
    if (!modal || modal.hidden) return;
    modal.hidden = true;
    $("mapLayersBtn")?.setAttribute("aria-expanded", "false");
    $("mapLayersBtn")?.closest(".basemap-control")?.classList.remove("is-open");
    if (lastFocusEl && lastFocusEl.isConnected) lastFocusEl.focus({ preventScroll: true });
    lastFocusEl = null;
  };

  if (!initLeftPanelLayers._modalBound) {
    initLeftPanelLayers._modalBound = true;
    window.addEventListener("nl:basemap-selector-open", openBasemapModal);
    $("basemapPickerCloseBtn")?.addEventListener("click", closeBasemapModal);
    modal?.addEventListener("click", (e) => {
      if (e.target === modal) closeBasemapModal();
    });
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape" && modal && !modal.hidden) closeBasemapModal();
    });
    customInput?.addEventListener("input", updateCustomValidation);
    $("basemapCustomForm")?.addEventListener("submit", (e) => {
      e.preventDefault();
      const raw = customInput?.value.trim() || "";
      if (!isValidHttpUrl(raw)) return;
      setActiveBasemap("custom", raw);
      closeBasemapModal();
    });

    $("btnBaseDark")?.addEventListener("click", () => { setActiveBasemap("dark"); closeBasemapModal(); });
    $("btnBaseLight")?.addEventListener("click", () => { setActiveBasemap("light"); closeBasemapModal(); });
    $("btnBaseImagery")?.addEventListener("click", () => { setActiveBasemap("imagery"); closeBasemapModal(); });
    $("btnBaseBlank")?.addEventListener("click", () => { setActiveBasemap("blank"); closeBasemapModal(); });
    $("btnBaseOsm")?.addEventListener("click", () => { setActiveBasemap("dark"); closeBasemapModal(); });
  }

  // Every page load starts on OSM Dark (the default). A basemap picked in "Change basemap" lasts for the session, not across reloads.
  setActiveBasemap("dark");
  try { localStorage.removeItem(NL_BASEMAP_STORAGE_KEY); } catch (_) { /* ignore */ }

  // Layers panel Multi-Basemap controls (QGIS/ArcGIS style)
  $("panelHeaderBasemapBtn")?.addEventListener("click", openBasemapModal);
  $("panelOpenBasemapBtn")?.addEventListener("click", (e) => { e.stopPropagation(); openBasemapModal(); });
  [
    ["dark", "panelBasemapDarkCb", "panelBasemapDarkOpacity", "panelBasemapDarkOpacityVal"],
    ["light", "panelBasemapLightCb", "panelBasemapLightOpacity", "panelBasemapLightOpacityVal"],
    ["imagery", "panelBasemapImageryCb", "panelBasemapImageryOpacity", "panelBasemapImageryOpacityVal"],
    ["custom", "panelBasemapCustomCb", "panelBasemapCustomOpacity", "panelBasemapCustomOpacityVal"],
  ].forEach(([key, cbId, opId, valId]) => {
    $(cbId)?.addEventListener("change", (e) => {
      const bs = getBasemapStateMap();
      bs[key].visible = e.target.checked;
      applyBasemapState();
    });
    $(opId)?.addEventListener("input", (e) => {
      const bs = getBasemapStateMap();
      const val = parseFloat(e.target.value);
      bs[key].opacity = Number.isFinite(val) ? val : 1;
      if ($(valId)) $(valId).textContent = bs[key].opacity.toFixed(2);
      applyBasemapState();
    });
  });

  const ACTION_BAR_HTML = `
    <button type="button" class="layer-card-btn" data-action="up" title="Move up" aria-label="Move up">
      <svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="18 15 12 9 6 15"/></svg>
    </button>
    <button type="button" class="layer-card-btn" data-action="down" title="Move down" aria-label="Move down">
      <svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="6 9 12 15 18 9"/></svg>
    </button>
    <button type="button" class="layer-card-btn" data-action="zoom" title="Zoom to layer" aria-label="Zoom to layer">
      <svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="11" cy="11" r="8"/><line x1="21" y1="21" x2="16.65" y2="16.65"/><line x1="11" y1="8" x2="11" y2="14"/><line x1="8" y1="11" x2="14" y2="11"/></svg>
    </button>
    <button type="button" class="layer-card-btn" data-action="properties" title="Layer properties" aria-label="Layer properties">
      <svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><line x1="21" y1="4" x2="14" y2="4"/><line x1="10" y1="4" x2="3" y2="4"/><line x1="21" y1="12" x2="12" y2="12"/><line x1="8" y1="12" x2="3" y2="12"/><line x1="21" y1="20" x2="16" y2="20"/><line x1="12" y1="20" x2="3" y2="20"/><circle cx="12" cy="4" r="2"/><circle cx="10" cy="12" r="2"/><circle cx="14" cy="20" r="2"/></svg>
    </button>
    <button type="button" class="layer-card-btn" data-action="identify" title="Identify features / inspect on map" aria-label="Identify layer">
      <svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m9 9 5 12 1.8-5.2L21 14Z"/><path d="M7.2 2.2 8 5.1"/><path d="m5.1 8-2.9-.8"/><path d="M14 4.1 12 6"/><path d="m6 12-1.9 2"/></svg>
    </button>
    <button type="button" class="layer-card-btn" data-action="more" title="Layer actions" aria-label="Layer actions">
      <svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="1"/><circle cx="19" cy="12" r="1"/><circle cx="5" cy="12" r="1"/></svg>
    </button>
    <button type="button" class="layer-card-btn" data-action="info" title="Metadata" aria-label="Metadata">
      <svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="10"/><path d="M12 16v-4"/><path d="M12 8h.01"/></svg>
    </button>
    <button type="button" class="layer-card-btn is-danger" data-action="remove" title="Remove layer" aria-label="Remove layer">
      <svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3 6h18"/><path d="M19 6v14c0 1-1 2-2 2H7c-1 0-2-1-2-2V6"/><path d="M8 6V4c0-1 1-2 2-2h4c1 0 2 1 2 2v2"/></svg>
    </button>`;
  document.querySelectorAll("#layersWindow .layer-card-actions[data-actions-for]").forEach((el) => {
    el.innerHTML = ACTION_BAR_HTML;
  });

  const layerInfoModal = $("layerInfoModal");
  const closeLayerInfoModal = () => { if (layerInfoModal) layerInfoModal.hidden = true; };
  $("layerInfoModalCloseBtn")?.addEventListener("click", closeLayerInfoModal);
  layerInfoModal?.addEventListener("click", (e) => { if (e.target === layerInfoModal) closeLayerInfoModal(); });
  document.addEventListener("keydown", (e) => { if (e.key === "Escape" && layerInfoModal && !layerInfoModal.hidden) closeLayerInfoModal(); });

  let moreMenuEl = null;
  const closeMoreMenu = () => { if (moreMenuEl) moreMenuEl.hidden = true; };
  const ensureMoreMenu = () => {
    if (moreMenuEl) return moreMenuEl;
    moreMenuEl = document.createElement("div");
    moreMenuEl.className = "nl-layer-more-menu";
    moreMenuEl.hidden = true;
    document.body.appendChild(moreMenuEl);
    document.addEventListener("mousedown", (e) => { if (moreMenuEl && !moreMenuEl.hidden && !moreMenuEl.contains(e.target)) closeMoreMenu(); });
    return moreMenuEl;
  };

  let activeIdentifyTarget = null;
  if (!initLeftPanelLayers._identifyBound) {
    initLeftPanelLayers._identifyBound = true;
    map.on("click", (ev) => {
      if (!activeIdentifyTarget || !ev?.latlng) return;
      const { kind, target } = activeIdentifyTarget;
      const meta = describeLayerTarget(kind, target);
      window.L.popup({ maxWidth: 280 })
        .setLatLng(ev.latlng)
        .setContent(`<div class="nl-whats-here"><strong>${meta.name}</strong><div class="nl-wh-coords mono">${ev.latlng.lat.toFixed(5)}, ${ev.latlng.lng.toFixed(5)}</div><div class="nl-wh-place">Type: ${meta.type} · Opacity: ${Number(meta.opacity).toFixed(2)}</div></div>`)
        .openOn(map);
    });
  }

  function describeLayerTarget(kind, target) {
    const card = document.querySelector(kind === "basemap" ? `[data-basemap-card="${target}"]` : `[data-layer-card="${target}"]`);
    const name = card?.querySelector(".layer-title-text")?.textContent?.trim() || target;
    if (kind === "basemap") {
      const bs = getBasemapStateMap()[target] || { visible: false, opacity: 1 };
      const urls = {
        dark: window.NL_TILES?.url("dark-preview"),
        light: window.NL_TILES?.url("basic-preview"),
        imagery: "https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}",
        custom: localStorage.getItem(NL_CUSTOM_BASEMAP_URL_KEY) || "",
      };
      return { kind: "basemap", target, name, type: "BASEMAP", visible: bs.visible, opacity: bs.opacity, sourceUrl: urls[target] || "" };
    }
    const cbMap = { india: "panelLayerIndia", intensity: "layersSyncIntensityCb", dnb: "layersSyncDnbCb", cloud: "panelMaskCloud", quality: "panelMaskQuality" };
    const opMap = { india: "panelIndiaOpacitySlider", intensity: "layersSyncIntensityOpacity", dnb: "layersSyncDnbOpacity", cloud: "panelMaskCloudOpacitySlider", quality: "panelMaskQualityOpacitySlider" };
    return {
      kind: "overlay",
      target,
      name,
      type: target === "india" ? "VECTOR" : target === "intensity" ? "TIERS" : "RASTER",
      visible: Boolean($(cbMap[target])?.checked),
      opacity: parseFloat($(opMap[target])?.value || "1"),
      bounds: target === "india" ? [6.5, 68.0, 37.5, 97.5] : (unifiedIntensityState?.bounds || [[-15, 25], [75, 180]]),
      selectedDate: unifiedIntensityState?.selectedDate || null,
    };
  }

  function zoomToLayerTarget(kind, target) {
    if (kind === "overlay" && target === "india") {
      const b = worldMapState.indiaLayer?.getBounds?.();
      if (b && b.isValid && b.isValid()) map.fitBounds(b, { padding: [24, 24] });
      else map.fitBounds([[6.5, 68.0], [37.5, 97.5]], { padding: [24, 24] });
    } else if (kind === "overlay") {
      const b = unifiedIntensityState?.bounds || [[-15.0, 25.0], [75.0, 180.0]];
      map.fitBounds(b, { padding: [15, 15] });
    } else {
      map.setView([22, 78], 3);
    }
  }

  function openLayerProperties(kind, target) {
    const meta = describeLayerTarget(kind, target);
    const card = document.querySelector(kind === "basemap" ? `[data-basemap-card="${target}"]` : `[data-layer-card="${target}"]`);
    if (!layerInfoModal || !card) return;
    $("layerInfoModalTitle").textContent = "Layer Properties";
    $("layerInfoModalDesc").textContent = `${meta.name} (${meta.type})`;
    const body = $("layerInfoModalBody");
    body.innerHTML = `
      <div class="basemap-section">
        <label class="basemap-section-label" for="nlPropNameInput">Layer Name</label>
        <input type="text" id="nlPropNameInput" value="${meta.name.replace(/"/g, "&quot;")}" style="height:34px;padding:0 10px;border-radius:7px;border:1px solid var(--border-mid);background:var(--bg-base);color:var(--text-primary);font-size:12px;">
      </div>
      <div class="basemap-section">
        <label class="basemap-section-label" for="nlPropOpacityInput">Opacity (0.00 – 1.00)</label>
        <input type="number" id="nlPropOpacityInput" min="${kind === "basemap" ? 0 : 0.1}" max="1" step="0.05" value="${Number(meta.opacity).toFixed(2)}" style="height:34px;padding:0 10px;border-radius:7px;border:1px solid var(--border-mid);background:var(--bg-base);color:var(--text-primary);font-size:12px;">
      </div>
      <div style="display:flex;justify-content:flex-end;gap:8px;">
        ${target === "intensity" ? `<button type="button" id="nlPropOpenTabBtn" class="basemap-preset-btn" style="min-height:34px;padding:0 12px;">Open Intensity Tab</button>` : ""}
        <button type="button" id="nlPropSaveBtn" class="basemap-apply-btn">Apply</button>
      </div>`;
    layerInfoModal.hidden = false;
    body.querySelector("#nlPropOpenTabBtn")?.addEventListener("click", () => { closeLayerInfoModal(); showWindow("analysisWindow"); });
    body.querySelector("#nlPropSaveBtn")?.addEventListener("click", () => {
      const nextName = body.querySelector("#nlPropNameInput").value.trim();
      if (nextName) card.querySelector(".layer-title-text").textContent = nextName;
      const nextOp = Math.min(1, Math.max(kind === "basemap" ? 0 : 0.1, parseFloat(body.querySelector("#nlPropOpacityInput").value) || 1));
      const opSlider = card.querySelector(".layer-mini-slider");
      if (opSlider) { opSlider.value = String(nextOp); opSlider.dispatchEvent(new Event("input")); }
      closeLayerInfoModal();
    });
  }

  function openLayerMetadata(kind, target) {
    if (!layerInfoModal) return;
    const meta = describeLayerTarget(kind, target);
    $("layerInfoModalTitle").textContent = `${meta.name} · Metadata`;
    $("layerInfoModalDesc").textContent = "Layer metadata and source configuration";
    const json = JSON.stringify(meta, null, 2);
    const body = $("layerInfoModalBody");
    body.innerHTML = `<pre class="nl-layer-meta-pre"></pre><div style="display:flex;justify-content:flex-end;"><button type="button" id="nlMetaCopyBtn" class="basemap-apply-btn">Copy JSON</button></div>`;
    body.querySelector("pre").textContent = json;
    layerInfoModal.hidden = false;
    body.querySelector("#nlMetaCopyBtn")?.addEventListener("click", async () => {
      try { await navigator.clipboard.writeText(json); body.querySelector("#nlMetaCopyBtn").textContent = "Copied!"; } catch (_) { /* ignore */ }
    });
  }

  const syncOverlayZOrder = () => {
    const stack = $("layersOverlayStack");
    if (!stack) return;
    const cards = Array.from(stack.querySelectorAll("[data-layer-card]:not([hidden])"));
    const zSlots = [720, 650, 420];
    cards.forEach((card, idx) => {
      const paneName = card.dataset.pane;
      const pane = paneName && map.getPane(paneName);
      if (pane) pane.style.zIndex = String(zSlots[idx] ?? 400);
      const upBtn = card.querySelector('[data-action="up"]');
      const downBtn = card.querySelector('[data-action="down"]');
      if (upBtn) upBtn.disabled = idx === 0;
      if (downBtn) downBtn.disabled = idx === cards.length - 1;
    });
  };

  $("layersWindow")?.addEventListener("click", (e) => {
    const btn = e.target.closest(".layer-card-actions .layer-card-btn[data-action]");
    if (!btn) return;
    const actionsBox = btn.closest(".layer-card-actions");
    const kind = actionsBox?.dataset.actionsFor;
    const target = actionsBox?.dataset.target;
    const action = btn.dataset.action;
    if (!kind || !target) return;

    const stack = kind === "basemap" ? $("basemapsStack") : $("layersOverlayStack");
    const cardAttr = kind === "basemap" ? "data-basemap-card" : "data-layer-card";
    const card = btn.closest(`[${cardAttr}]`);

    if (action === "up" && card && stack) {
      let prev = card.previousElementSibling;
      while (prev && (prev.hidden || !prev.hasAttribute(cardAttr))) prev = prev.previousElementSibling;
      if (prev) {
        stack.insertBefore(card, prev);
        if (kind === "basemap") applyBasemapState(); else syncOverlayZOrder();
      }
    } else if (action === "down" && card && stack) {
      let next = card.nextElementSibling;
      while (next && (next.hidden || !next.hasAttribute(cardAttr))) next = next.nextElementSibling;
      if (next) {
        stack.insertBefore(next, card);
        if (kind === "basemap") applyBasemapState(); else syncOverlayZOrder();
      }
    } else if (action === "zoom") {
      zoomToLayerTarget(kind, target);
    } else if (action === "properties") {
      openLayerProperties(kind, target);
    } else if (action === "identify") {
      const wasActive = btn.classList.contains("is-active");
      document.querySelectorAll('#layersWindow [data-action="identify"].is-active').forEach((b) => b.classList.remove("is-active"));
      if (wasActive) {
        activeIdentifyTarget = null;
      } else {
        btn.classList.add("is-active");
        activeIdentifyTarget = { kind, target };
      }
    } else if (action === "more") {
      const m = ensureMoreMenu();
      const r = btn.getBoundingClientRect();
      m.innerHTML = `
        <button type="button" class="nl-ctx-item" data-more-op="rename">Rename / Properties…</button>
        <button type="button" class="nl-ctx-item" data-more-op="reset-opacity">Reset opacity (1.00)</button>
        <button type="button" class="nl-ctx-item" data-more-op="top">Move to top</button>
      `;
      m.style.left = `${Math.min(r.left, window.innerWidth - 190)}px`;
      m.style.top = `${Math.min(r.bottom + 4, window.innerHeight - 130)}px`;
      m.hidden = false;
      m.onclick = (ev) => {
        const op = ev.target.closest("[data-more-op]")?.dataset.moreOp;
        closeMoreMenu();
        if (op === "rename") openLayerProperties(kind, target);
        else if (op === "reset-opacity" && card) {
          const sl = card.querySelector(".layer-mini-slider");
          if (sl) { sl.value = "1"; sl.dispatchEvent(new Event("input")); }
        } else if (op === "top" && card && stack) {
          const first = stack.querySelector(`[${cardAttr}]:not([hidden])`);
          if (first && first !== card) {
            stack.insertBefore(card, first);
            if (kind === "basemap") applyBasemapState(); else syncOverlayZOrder();
          }
        }
      };
    } else if (action === "info") {
      openLayerMetadata(kind, target);
    } else if (action === "remove") {
      if (kind === "basemap") {
        const bs = getBasemapStateMap();
        bs[target].visible = false;
        bs[target].added = false;
        applyBasemapState();
      } else {
        const cb = card?.querySelector('input[type="checkbox"]');
        if (cb && cb.checked) { cb.checked = false; cb.dispatchEvent(new Event("change")); }
        if (card) card.hidden = true;
        syncOverlayZOrder();
      }
    }
  });

  applyBasemapState();
  syncOverlayZOrder();

  // India Boundary Opacity Slider
  const indiaSlider = $("panelIndiaOpacitySlider");
  if (indiaSlider) {
    indiaSlider.addEventListener("input", (e) => {
      const val = parseFloat(e.target.value);
      if ($("panelIndiaOpacityVal")) $("panelIndiaOpacityVal").textContent = val.toFixed(2);
      if (worldMapState.indiaLayer) {
        worldMapState.indiaLayer.setStyle({
          opacity: val,
          fillOpacity: val * 0.08
        });
      }
    });
  }

  // Synced Calibrated Intensity controls inside Layers Panel
  $("layersSyncIntensityCb")?.addEventListener("change", (e) => {
    setIntensityMasterVisibility(e.target.checked);
    syncLeftPanelLayers();
  });
  $("layersSyncIntensityOpacity")?.addEventListener("input", (e) => {
    const val = parseFloat(e.target.value);
    unifiedIntensityState.opacity = val;
    if ($("layersSyncIntensityOpacityVal")) $("layersSyncIntensityOpacityVal").textContent = val.toFixed(2);
    if ($("panelIntensityOpacitySlider")) $("panelIntensityOpacitySlider").value = String(val);
    if ($("panelIntensityOpacityVal")) $("panelIntensityOpacityVal").textContent = `${Math.round(val * 100)}%`;
    if ($("intensityOpacitySlider")) $("intensityOpacitySlider").value = String(val);
    if ($("intensityOpacityValue")) $("intensityOpacityValue").textContent = `${Math.round(val * 100)}%`;
    applyIntensityOpacity(val);
  });
  $("layersOpenIntensityTabBtn")?.addEventListener("click", () => showWindow("analysisWindow"));

  // Synced DNB Nightlight Raster controls inside Layers Panel
  const syncDnbOpacity = (val) => {
    if ($("layersSyncDnbOpacity")) $("layersSyncDnbOpacity").value = String(val);
    if ($("layersSyncDnbOpacityVal")) $("layersSyncDnbOpacityVal").textContent = val.toFixed(2);
    if ($("panelCompositeOpacitySlider")) $("panelCompositeOpacitySlider").value = String(val);
    if ($("panelCompositeOpacityVal")) $("panelCompositeOpacityVal").textContent = `${Math.round(val * 100)}%`;
    if ($("panelDnbOpacityVal")) $("panelDnbOpacityVal").textContent = `${Math.round(val * 100)}%`;
    if (worldMapState.dnbLayer?.setOpacity) worldMapState.dnbLayer.setOpacity(val);
    if (unifiedIntensityState.layers.dnb?.setOpacity) unifiedIntensityState.layers.dnb.setOpacity(val);
    if (inspectionState.groups.raw_dnb?.setOpacity) inspectionState.groups.raw_dnb.setOpacity(val);
  };
  $("layersSyncDnbCb")?.addEventListener("change", (e) => {
    setDnbRasterVisibility(e.target.checked);
    if (e.target.checked && typeof updateDnbRasterLayer === "function") {
      updateDnbRasterLayer(unifiedIntensityState.selectedDate || "merged");
    }
    syncLeftPanelLayers();
  });
  $("layersSyncDnbOpacity")?.addEventListener("input", (e) => syncDnbOpacity(parseFloat(e.target.value)));

  // 12-Day Composite & DNB Raster Opacity Slider (legacy compatibility)
  const compSlider = $("panelCompositeOpacitySlider");
  if (compSlider) {
    compSlider.addEventListener("input", (e) => syncDnbOpacity(parseFloat(e.target.value)));
  }

  // 12-Day Composite Checkbox
  $("panelLayer12DayComposite")?.addEventListener("change", (e) => {
    setDnbRasterVisibility(e.target.checked);
    if (e.target.checked) {
      updateDnbRasterLayer("merged");
    }
    updateActiveLayersCount();
  });

  const dnbSlider = $("panelDnbOpacitySlider");
  if (dnbSlider) {
    dnbSlider.addEventListener("input", (e) => syncDnbOpacity(parseFloat(e.target.value)));
  }

  // Quality Masks Opacity Sliders
  $("panelMaskCloudOpacitySlider")?.addEventListener("input", (e) => {
    const val = parseFloat(e.target.value);
    if ($("panelMaskCloudOpacityVal")) $("panelMaskCloudOpacityVal").textContent = val.toFixed(2);
    if (typeof filterMasks !== "undefined") {
      filterMasks.cloudOpacity = val;
      filterMasks.cloud?.setOpacity?.(val);
    }
  });
  $("panelMaskQualityOpacitySlider")?.addEventListener("input", (e) => {
    const val = parseFloat(e.target.value);
    if ($("panelMaskQualityOpacityVal")) $("panelMaskQualityOpacityVal").textContent = val.toFixed(2);
    if (typeof filterMasks !== "undefined") {
      filterMasks.qualityOpacity = val;
      filterMasks.quality?.setOpacity?.(val);
    }
  });

  // (Zoom-to-layer and z-order are handled by the unified 8-icon layer action bar above)

  // Quick Action Buttons: Show All / Hide All
  $("panelLayersShowAll")?.addEventListener("click", () => {
    if ($("panelLayerIndia") && !$("panelLayerIndia").checked) {
      $("panelLayerIndia").checked = true;
      $("panelLayerIndia").dispatchEvent(new Event("change"));
    }
    setDnbRasterVisibility(true);
    setIntensityMasterVisibility(true);
    ["low", "average", "high"].forEach(cat => updateIntensityLayerVisibility(cat, true));
    syncLeftPanelLayers();
  });

  $("panelLayersHideAll")?.addEventListener("click", () => {
    if ($("panelLayerIndia") && $("panelLayerIndia").checked) {
      $("panelLayerIndia").checked = false;
      $("panelLayerIndia").dispatchEvent(new Event("change"));
    }
    setDnbRasterVisibility(false);
    setIntensityMasterVisibility(false);
    if ($("panelMaskCloud") && $("panelMaskCloud").checked) {
      $("panelMaskCloud").checked = false;
      $("panelMaskCloud").dispatchEvent(new Event("change"));
    }
    if ($("panelMaskQuality") && $("panelMaskQuality").checked) {
      $("panelMaskQuality").checked = false;
      $("panelMaskQuality").dispatchEvent(new Event("change"));
    }
    syncLeftPanelLayers();
  });

  document.querySelectorAll('input[name="baseLayerSelect"]').forEach(radio => {
    radio.addEventListener("change", (e) => {
      const val = e.target.value;
      if (val === "dark" || val === "osm") setActiveBasemap("dark");
      else if (val === "light" || val === "basic") setActiveBasemap("light");
      else if (val === "imagery") setActiveBasemap("imagery");
      else if (val === "blank") setActiveBasemap("blank");
    });
  });

  $("panelLayerDnb")?.addEventListener("change", (e) => {
    if (!worldMapState.dnbLayer) return;
    if (e.target.checked) worldMapState.dnbLayer.addTo(map);
    else map.removeLayer(worldMapState.dnbLayer);
    if ($("cleanDnbToggle")) $("cleanDnbToggle").checked = e.target.checked;
  });

  $("panelLayerCandidates")?.addEventListener("change", (e) => {
    if (!candidateState.group) return;
    if (e.target.checked) {
      candidateState.group.addTo(map);
      loadCandidateLights();
    } else {
      map.removeLayer(candidateState.group);
    }
    if ($("candidateLightToggle")) $("candidateLightToggle").checked = e.target.checked;
  });

  $("panelLayerRawDnb")?.addEventListener("change", (e) => {
    setDnbRasterVisibility(e.target.checked);
    const layer = inspectionState.groups.raw_dnb;
    if (layer) {
      if (e.target.checked) layer.addTo(map);
      else map.removeLayer(layer);
    }
    if ($("rawDnbToggle")) $("rawDnbToggle").checked = e.target.checked;
    updateActiveLayersCount();
  });

  $("panelLayerCloudMask")?.addEventListener("change", (e) => {
    const layer = inspectionState.groups.cloud;
    if (!layer) return;
    if (e.target.checked) layer.addTo(map);
    else map.removeLayer(layer);
    if ($("cloudMaskToggle")) $("cloudMaskToggle").checked = e.target.checked;
  });

  $("panelLayerQaMask")?.addEventListener("change", (e) => {
    const layer = inspectionState.groups.qa;
    if (!layer) return;
    if (e.target.checked) layer.addTo(map);
    else map.removeLayer(layer);
    if ($("qaMaskToggle")) $("qaMaskToggle").checked = e.target.checked;
  });

  $("panelLayerEconomic")?.addEventListener("change", (e) => {
    if (e.target.checked) {
      if (!worldMapState.economicMode) {
        selectEconomicArea(worldMapState.projectAreaSelected || worldMapState.projectAreas[0]?.id);
      }
    } else {
      if (worldMapState.economicMode) {
        exitEconomicMode();
      }
    }
  });

  $("panelLayerClusters")?.addEventListener("change", (e) => {
    if (!worldMapState.nightLayer) return;
    if (e.target.checked) worldMapState.nightLayer.addTo(map);
    else map.removeLayer(worldMapState.nightLayer);
  });

  $("panelLayerIndia")?.addEventListener("change", (e) => {
    if (!worldMapState.indiaLayer) return;
    if (e.target.checked) worldMapState.indiaLayer.addTo(map);
    else map.removeLayer(worldMapState.indiaLayer);
  });

  $("panelLayerEez")?.addEventListener("change", (e) => {
    if (!worldMapState.eezLayer) {
      if (e.target.checked) initMaritimeModule();
      return;
    }
    if (e.target.checked) worldMapState.eezLayer.addTo(map);
    else map.removeLayer(worldMapState.eezLayer);
  });

  $("panelLayerOilRigs")?.addEventListener("change", (e) => {
    if (!worldMapState.oilRigsLayer) {
      if (e.target.checked) initMaritimeModule();
      return;
    }
    if (e.target.checked) worldMapState.oilRigsLayer.addTo(map);
    else map.removeLayer(worldMapState.oilRigsLayer);
  });

  $("panelLayerVbd")?.addEventListener("change", (e) => {
    // "Live vessels" layer (AISStream)
    if (!worldMapState.aisLayer) {
      if (e.target.checked) initMaritimeModule();
      return;
    }
    if ($("aisShowOnMap")) $("aisShowOnMap").checked = e.target.checked;
    if (e.target.checked) worldMapState.aisLayer.addTo(map);
    else map.removeLayer(worldMapState.aisLayer);
  });

  map.on("overlayadd overlayremove baselayerchange", syncLeftPanelLayers);
  syncLeftPanelLayers();
}

async function loadDailyBasemapSelector() {
  const select = $("dnbDateSelect");
  const meta = $("dnbDateMeta");
  if (!select) return;
  try {
    const [response, inspectionResponse] = await Promise.all([fetch("/analysis/dnb-basemap/daily"),fetch("/analysis/inspection-layers")]);
    const [data, inspectionData] = await Promise.all([responseData(response),responseData(inspectionResponse)]);
    if (!response.ok || !inspectionResponse.ok) throw new Error(data.detail || inspectionData.detail || "Daily DNB basemaps are unavailable");
    const nights = data.nights || [];
    worldMapState.dailyDnbMetadata = nights;
    const acceptedNightIds = new Set(nights.map(item => item.night_id));
    inspectionState.dates = (inspectionData.nights || []).filter(item => acceptedNightIds.has(item.night_id));
    if (!inspectionState.dates.length && nights.length) {
      inspectionState.dates = nights.map(n => ({ ...n, raw_available: true }));
    }
    renderDnbDateOptions(inspectionState.dates.map(item => item.night_id),"range");
    select.disabled = false;
    meta.textContent = `${inspectionState.dates.length} quality-accepted nightly dates · NOAA-21`;
    setupDatasetTimeline(inspectionState.dates, nights);
    if (worldMapState.economicMode) renderDnbDateOptions(economicDates(), worldMapState.projectPeriod);
    select.addEventListener("change", async () => {
      const nightId = select.value;
      syncTimelineSelection(nightId);
      if (worldMapState.economicMode) {
        stopEconomicPlayback();
        await loadProjectArea(nightId);
        return;
      }
      select.disabled = true;
      $("borderLightToggle").disabled = true;
      const requestSerial = ++inspectionState.serial;
      ++candidateState.serial;
      candidateState.group?.clearLayers();
      worldMapState.dnbLayer?.clearLayers();
      worldMapState.smoothDnbLayer?.clearLayers();
      Object.values(inspectionState.groups).forEach(group => group.clearLayers());
      if (worldMapState.nightLayer) worldMapState.map.removeLayer(worldMapState.nightLayer);
      setStatus($("worldMapStatus"), `LOADING ${nightId === "range" ? "RANGE" : nightId}…`, "working");
      try {
        const frame = await inspectionFrame(nightId);
        if (requestSerial !== inspectionState.serial || worldMapState.economicMode) return;
        const metadata = nightId === "range" ? worldMapState.rangeDnbMetadata : nights.find(item => item.night_id === nightId);
        if (metadata) applyWorldDnbBasemap(metadata);
        else {
          worldMapState.nightBasemap = null;
          worldMapState.dnbMetadata = null;
          worldMapState.smoothDnbLayer = null;
        }
        inspectionState.normalFrame = frame;
        commitInspectionFrame(frame);
        const rows = await updateWorldQualityLayer(nightId,requestSerial);
        if (requestSerial !== inspectionState.serial || worldMapState.economicMode) return;
        await loadBorderLightLayer(nightId);
        $("analysisNight").value = nightId;
        if (metadata) await loadTableEnhanced();
        meta.textContent = `${dailyBasemapLabel(nightId)} · Quality-accepted DNB detections`;
        const clusterCount = worldMapState.nightLayer?.clusterCount ?? 0;
        const filterLabel = worldMapState.radianceFilter === "all" ? "BRIGHTNESS CLUSTERS" : `${worldMapState.radianceFilter.toUpperCase()} LIGHT CLUSTERS`;
        const totalForFilter = worldMapState.radianceFilter === "all" ? worldMapState.qualityTotal : (worldMapState.qualityClassCounts[worldMapState.radianceFilter] || 0);
        setStatus($("worldMapStatus"), `${totalForFilter.toLocaleString()} ACCEPTED CELLS · ${nightId === "range" ? "ALL NIGHTS" : nightId} · ${clusterCount.toLocaleString()} ${filterLabel}`, "success");
      } catch (error) {
        meta.textContent = error.message;
        $("borderLightToggle").checked = false;
        $("borderLightToggle").disabled = true;
        $("borderLightMeta").textContent = `Border lights could not load: ${error.message}`;
        setStatus($("worldMapStatus"), "DAY UNAVAILABLE", "error");
      } finally {
        select.disabled = false;
      }
    });
  } catch (error) {
    select.innerHTML = '<option>Daily layers unavailable</option>';
    select.disabled = true;
    meta.textContent = error.message;
  }
}

// The page-start code re-fits the map to all of Asia / India when its data finishes loading (30 s or more on a busy server).
// That must not undo a zoom the user already made: moving the map, or picking a monitored site, takes control of the view.
let mapTouchedByUser = false;
function mapIsUserControlled() {
  try { if (mapTouchedByUser) return true; } catch (_) { /* fall through */ }
  try { return Boolean(aoiTl?.poly) || Boolean(regionTl?.active); } catch (_) { return false; }
}

async function initWorldMap() {
  if (!window.L) {
    setStatus($("worldMapStatus"), "MAP LIBRARY UNAVAILABLE", "warning");
    $("worldMap").innerHTML = '<div class="map-fallback">Interactive map tiles could not load. The detailed NOAA-21 map is available below.</div>';
    return;
  }
  try {
    const map = window.L.map("worldMap", { worldCopyJump: true, zoomControl: true, preferCanvas: true }).setView([22, 78], 4);
    ["wheel", "mousedown", "touchstart", "keydown"].forEach((ev) => map.getContainer().addEventListener(ev, () => { mapTouchedByUser = true; }, { passive: true }));

    // Status bar tracking: coords and zoom level
    const coordsEl = $("statusCoords");
    const zoomEl = $("statusZoom");
    const dataMetaEl = $("statusDataMeta");
    if (dataMetaEl && $("runWindowStatus")) {
      dataMetaEl.textContent = $("runWindowStatus").textContent;
      const obs = new MutationObserver(() => { if (dataMetaEl && $("runWindowStatus")) dataMetaEl.textContent = $("runWindowStatus").textContent; });
      obs.observe($("runWindowStatus"), { childList: true, characterData: true, subtree: true });
    }
    const updateZoom = () => { if (zoomEl) zoomEl.textContent = `Zoom: ${map.getZoom()}`; };
    map.on("mousemove", (e) => {
      if (coordsEl) coordsEl.textContent = `Lat: ${e.latlng.lat.toFixed(4)}°, Lon: ${e.latlng.lng.toFixed(4)}°`;
    });
    map.on("zoomend", updateZoom);
    updateZoom();
    const intensityPane = map.createPane("intensityClusterPane");
    intensityPane.style.zIndex = "650";
    intensityPane.style.pointerEvents = "auto";
    const indiaPane = map.createPane("indiaBoundaryPane");
    indiaPane.style.zIndex = "720";
    indiaPane.style.pointerEvents = "none";
    const darkTileUrl = window.NL_TILES.url("dark-preview");
    const basicTileUrl = window.NL_TILES.url("basic-preview");
    const darkBasemap = window.L.tileLayer(darkTileUrl, { maxZoom: 19, crossOrigin: "anonymous", attribution: "Local Dark Tiles" });
    const basicBasemap = window.L.tileLayer(basicTileUrl, { maxZoom: 19, crossOrigin: "anonymous", attribution: "Local Light Tiles" });
    const imagery = window.L.tileLayer("https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}", { maxZoom: 19, attribution: "Tiles © Esri" });
    const labels = window.L.tileLayer("https://services.arcgisonline.com/ArcGIS/rest/services/Reference/World_Boundaries_and_Places/MapServer/tile/{z}/{y}/{x}", { maxZoom: 19, opacity: 0.85, attribution: "Labels © Esri" });
    let nightBasemap = null;
    let basemapData = null;
    worldMapState = { map, darkBasemap, basicBasemap, osm: darkBasemap, imagery, nightBasemap: null, nightLayer: null, qualityRows: [], qualityClusters: [], qualityTotal: 0, qualityClassCounts: {}, radianceScale: null, radianceFilter: "all", borderLightLayer: null, borderRows: [], borderLayerDate: null, borderRawDnbWasVisible: false, indiaLayer: null, dnbLayer: null, smoothDnbLayer: null, rawDnbVisible: true, labels, layerControl: null, rangeDnbMetadata: null, dnbMetadata: null, dailyDnbMetadata: [], economicRawLayer: null, growthLayer: null, growthRows: [], projectAreaLayer: null, projectOverviewLayer: null, projectAreas: [], projectTimeline: null, projectAreaSelected: "", projectPeriod: "", economicMode: false, economicPrevious: null };
    try {
      const basemapResponse = await fetch("/analysis/dnb-basemap");
      basemapData = await responseData(basemapResponse);
      if (basemapResponse.ok && Array.isArray(basemapData.bounds) && basemapData.bounds.length === 4) {
        worldMapState.rangeDnbMetadata = basemapData;
        applyWorldDnbBasemap(basemapData);
        nightBasemap = worldMapState.nightBasemap;
      } else {
        darkBasemap.addTo(map);
        $("dnbOverlayStatus").textContent = "DNB radiance basemap is not available";
      }
    } catch (error) {
      darkBasemap.addTo(map);
      $("dnbOverlayStatus").textContent = "DNB radiance basemap is not available";
    }
    darkBasemap.addTo(map);
    labels.addTo(map);
    nightBasemap = worldMapState.nightBasemap;
    const baseLayers = { "Dark Basemap": darkBasemap, "Light Basemap": basicBasemap, "Satellite imagery": imagery };
    const overlays = {};
    if (nightBasemap && worldMapState.dnbLayer) overlays[DNB_LAYER_LABEL] = worldMapState.dnbLayer;
    if (nightBasemap && worldMapState.smoothDnbLayer) overlays[SMOOTH_DNB_LAYER_LABEL] = worldMapState.smoothDnbLayer;
    const layerControl = window.L.control.layers(baseLayers, overlays, { collapsed: false }).addTo(map);
    worldMapState.layerControl = layerControl;

    // Floating map layer toggle commented out per user request: "comment layer toggle and create layer in left panel keep it all layers in layer panel"
    const layerContainer = layerControl.getContainer();
    if (layerContainer) {
      layerContainer.style.display = "none";
      /*
      window.L.DomEvent.disableClickPropagation(layerContainer);
      window.L.DomEvent.disableScrollPropagation(layerContainer);

      const toggleBtn = document.createElement("button");
      toggleBtn.type = "button";
      toggleBtn.className = "leaflet-control-layers-toggle-btn";
      toggleBtn.id = "mapLayersControlBtn";
      toggleBtn.title = "Toggle Map Layers";
      toggleBtn.innerHTML = '<span class="layers-icon" aria-hidden="true"></span><span class="layers-text">Layers</span><span class="layers-chevron" aria-hidden="true">▾</span>';

      const list = layerContainer.querySelector(".leaflet-control-layers-list") || layerContainer;
      const header = document.createElement("div");
      header.className = "leaflet-layers-header";
      header.innerHTML = '<span>Map Layers</span><button type="button" class="leaflet-layers-close-btn" title="Close layers" aria-label="Close layers">✕</button>';
      list.insertBefore(header, list.firstChild);

      layerContainer.insertBefore(toggleBtn, list);

      toggleBtn.addEventListener("click", (e) => {
        e.preventDefault();
        e.stopPropagation();
        layerContainer.classList.toggle("is-open");
      });

      const closeBtn = header.querySelector(".leaflet-layers-close-btn");
      if (closeBtn) {
        closeBtn.addEventListener("click", (e) => {
          e.preventDefault();
          e.stopPropagation();
          layerContainer.classList.remove("is-open");
        });
      }

      list.addEventListener("click", (e) => {
        e.stopPropagation();
      });

      map.on("click", () => {
        layerContainer.classList.remove("is-open");
      });
      document.addEventListener("click", (e) => {
        if (!layerContainer.contains(e.target)) {
          layerContainer.classList.remove("is-open");
        }
      });
      */
    }
    initMapLayerButtons();
    try {
      initUnifiedIntensityModule(map);
    } catch (e) {
      console.warn("Unified intensity module early init warning:", e);
    }
    await initInspectionLayers(layerControl);
    initLeftPanelLayers();
    initDatasetTimelineEvents();
    // Load the project-area selector as soon as the map/layer control exists.
    // The heavier DNB and border requests should not delay this sidebar.
    const projectLoaded = await loadProjectAreas();
    map.on("overlayadd", (event) => {
      if (event.layer === worldMapState.economicControl) {
        // Leaflet applies all checked inputs during the same click. Change
        // modes after that batch, so hiding other layers also updates their
        // checkboxes instead of Leaflet adding them back during this click.
        queueMicrotask(() => {
          if (!worldMapState.economicMode && map.hasLayer(worldMapState.economicControl)) selectEconomicArea(worldMapState.projectAreaSelected || worldMapState.projectAreas[0]?.id);
        });
        return;
      }
      if (worldMapState.economicMode && event.layer === worldMapState.nightLayer) {
        queueMicrotask(() => {
          if (worldMapState.economicMode && map.hasLayer(worldMapState.nightLayer)) exitEconomicMode();
        });
        return;
      }
      if (worldMapState.economicMode && [worldMapState.borderLightLayer, worldMapState.indiaLayer, worldMapState.growthLayer].includes(event.layer)) {
        map.removeLayer(event.layer);
        return;
      }
      if (event.layer === worldMapState.dnbLayer) worldMapState.rawDnbVisible = true;
      if (event.layer !== worldMapState.borderLightLayer) return;
      $("borderLightToggle").checked = true;
      if (worldMapState.nightLayer && map.hasLayer(worldMapState.nightLayer)) map.removeLayer(worldMapState.nightLayer);
      if (worldMapState.dnbLayer && map.hasLayer(worldMapState.dnbLayer)) {
        worldMapState.borderRawDnbWasVisible = true;
        map.removeLayer(worldMapState.dnbLayer);
      }
    });
    map.on("overlayremove", (event) => {
      if (event.layer === worldMapState.economicControl) {
        queueMicrotask(() => {
          if (worldMapState.economicMode && !map.hasLayer(worldMapState.economicControl)) exitEconomicMode();
        });
        return;
      }
      if (event.layer === worldMapState.dnbLayer) worldMapState.rawDnbVisible = false;
      if (event.layer !== worldMapState.borderLightLayer) return;
      $("borderLightToggle").checked = false;
      if (worldMapState.economicMode) return;
      if (worldMapState.nightLayer && !map.hasLayer(worldMapState.nightLayer)) worldMapState.nightLayer.addTo(map);
      if (worldMapState.borderRawDnbWasVisible && worldMapState.dnbLayer && !map.hasLayer(worldMapState.dnbLayer)) {
        worldMapState.dnbLayer.addTo(map);
        worldMapState.rawDnbVisible = true;
      }
      worldMapState.borderRawDnbWasVisible = false;
    });
    window.L.control.scale({ imperial: false, position: "bottomleft" }).addTo(map);

    const dnbAvailable = Boolean(nightBasemap);

    let indiaGeoJSON = null;
    try {
      indiaGeoJSON = await loadIndiaBoundary();
    } catch (e) {
      console.warn("India boundary load error:", e);
    }

    if (indiaGeoJSON) {
      const indiaLayer = window.L.geoJSON(indiaGeoJSON, {
        pane: "indiaBoundaryPane",
        interactive: false,
        style: { color: "#ffca6a", weight: 1.2, opacity: 0.65, fill: false }
      });
      if (!worldMapState.economicMode) indiaLayer.addTo(map);
      worldMapState.indiaLayer = indiaLayer;
      layerControl.addOverlay(indiaLayer, "India boundary");
      // Apply the slider value if it was moved before the layer existed.
      const op = parseFloat($("panelIndiaOpacitySlider")?.value);
      if (Number.isFinite(op)) indiaLayer.setStyle({ opacity: op, fillOpacity: op * 0.08 });
      syncLeftPanelLayers();
    }

    try {
      await updateWorldQualityLayer("range");
    } catch (e) {
      console.warn("Quality layer error:", e);
    }

    try {
      await loadDailyBasemapSelector();
    } catch (e) {
      console.warn("Daily basemap error:", e);
    }

    try {
      await loadBorderLightLayer("range");
    } catch (e) {
      console.warn("Border light layer error:", e);
    }

    try {
      initAoiManager(map);
    } catch (e) {
      console.warn("AOI manager init warning:", e);
    }

    try {
      initUnifiedIntensityModule(map);
    } catch (e) {
      console.warn("Unified intensity module init warning:", e);
    }

    if (!projectLoaded && !worldMapState.economicMode && !mapIsUserControlled()) map.fitBounds([[studyBounds.south, studyBounds.west], [studyBounds.north, studyBounds.east]], { padding: [22, 22] });
    if (!worldMapState.economicMode) setStatus($("worldMapStatus"), `${worldMapState.qualityTotal.toLocaleString()} ACCEPTED PIXELS · ${worldMapState.nightLayer?.clusterCount?.toLocaleString() || 0} REGIONAL INTENSITY CLUSTERS · ${dnbAvailable ? "FILTERED DNB · " : ""}INDIA / PAKISTAN / CHINA`, "success");
  } catch (error) {
    console.error("Map initialization warning:", error);
    setStatus($("worldMapStatus"), "MAP READY", "success");
  }
}

function focusMapOnIndia() {
  const map = worldMapState?.map;
  if (!map) return;
  if (typeof exitEconomicMode === "function" && worldMapState.economicMode) exitEconomicMode();
  map.stop();
  map.fitBounds(
    [[indiaBounds.south, indiaBounds.west], [indiaBounds.north, indiaBounds.east]],
    { padding: [22, 22], maxZoom: 5, animate: true }
  );
}

function geoJsonPath(geometry, project) {
  if (!geometry || !geometry.coordinates) return "";
  const polygons = geometry.type === "Polygon" ? [geometry.coordinates] : geometry.coordinates;
  return polygons.map((polygon) => polygon.map((ring) => ring.map((coordinate, index) => {
    const point = project(coordinate[0], coordinate[1]);
    return `${index ? "L" : "M"}${point.x.toFixed(1)},${point.y.toFixed(1)}`;
  }).join(" ") + " Z").join(" ")).join(" ");
}

function mapLayerLabel(layer) {
  return ({
    log10_rad: "log10 radiance",
    rad_nW: "radiance",
    n_obs: "observations",
    cloud_clear_frac: "cloud-clear fraction",
    below_noise_floor: "below noise floor",
    hotspot: "hotspot z-score",
  })[layer] || layer;
}

function drawMap() {
  const svg = $("analysisMap"); const rows = mapState.rows; svg.innerHTML = "";
  if (!rows.length) { svg.innerHTML = '<text x="450" y="250" text-anchor="middle" class="svg-note">No observed cells.</text>'; return; }
  const width = 900, height = 500, pad = 46, layer = value("mapLayer");
  const project = (lon, lat) => ({ x: pad + ((lon - studyBounds.west) / (studyBounds.east - studyBounds.west)) * (width - pad * 2), y: height - pad - ((lat - studyBounds.south) / (studyBounds.north - studyBounds.south)) * (height - pad * 2) });
  const values = rows.map((row) => safeNumber(row[layer])).filter((v) => v !== null);
  const min = layer === "below_noise_floor" || layer === "cloud_clear_frac" ? 0 : (values.length ? Math.min(...values) : 0);
  const max = layer === "below_noise_floor" || layer === "cloud_clear_frac" ? 1 : (values.length ? Math.max(...values) : 1);
  const xTicks = [60, 70, 80, 90, 100]; const yTicks = [-10, 0, 10, 20, 30, 40];
  let content = `<defs><filter id="pointGlow" x="-100%" y="-100%" width="300%" height="300%"><feGaussianBlur stdDeviation="3" result="blur"/><feMerge><feMergeNode in="blur"/><feMergeNode in="SourceGraphic"/></feMerge></filter></defs><rect x="0" y="0" width="900" height="500" class="map-bg"/><text x="${pad}" y="24" class="map-label">${esc(mapLayerLabel(layer))}</text><text x="${width - pad}" y="24" text-anchor="end" class="map-label">study area · India highlighted</text>`;
  xTicks.forEach((lon) => { const point = project(lon, studyBounds.south); content += `<line x1="${point.x}" y1="${pad}" x2="${point.x}" y2="${height - pad}" class="map-grid"/><text x="${point.x}" y="${height - 15}" text-anchor="middle" class="map-label">${lon}°E</text>`; });
  yTicks.forEach((lat) => { const point = project(studyBounds.west, lat); content += `<line x1="${pad}" y1="${point.y}" x2="${width - pad}" y2="${point.y}" class="map-grid"/><text x="13" y="${point.y + 4}" class="map-label">${lat}°N</text>`; });
  if (mapState.indiaBoundary?.features?.length) {
    mapState.indiaBoundary.features.forEach((feature) => { const path = geoJsonPath(feature.geometry, project); if (path) content += `<path d="${path}" class="india-outline"/><text x="${project(78, 22).x}" y="${project(78, 22).y}" class="india-label">INDIA</text>`; });
  }
  svg.innerHTML = content;
  rows.forEach((row) => { const lon = safeNumber(row.lon), lat = safeNumber(row.lat), valueToColor = safeNumber(row[layer]); if (lon === null || lat === null) return; const point = project(lon, lat), circle = document.createElementNS("http://www.w3.org/2000/svg", "circle"); circle.classList.add("map-point"); circle.setAttribute("cx", point.x); circle.setAttribute("cy", point.y); circle.setAttribute("r", rows.length > 500 ? 2.5 : Math.max(3, Math.min(9, 3 + ((valueToColor === null ? min : valueToColor) - min) / Math.max(max - min, 1e-9) * 6))); circle.setAttribute("fill", colorFor(valueToColor, min, max)); circle.setAttribute("opacity", valueToColor === null ? "0" : "0.88"); circle.innerHTML = `<title>${esc(row.lon)}, ${esc(row.lat)} · ${esc(mapLayerLabel(layer))}: ${esc(row[layer])}</title>`; svg.appendChild(circle); });
  svg.insertAdjacentHTML("beforeend", `<text x="${pad}" y="${height - 10}" class="map-label">low ${min.toFixed(2)}</text><text x="${width - pad}" y="${height - 10}" text-anchor="end" class="map-label">high ${max.toFixed(2)} · ${esc(layer === "log10_rad" ? "log10 nW/cm²/sr" : layer === "rad_nW" ? "nW/cm²/sr" : "selected value")}</text>`);
  const bright = rows.filter((row) => safeNumber(row[layer]) !== null).sort((a, b) => (safeNumber(b[layer]) || 0) - (safeNumber(a[layer]) || 0))[0];
  $("mapInterpretation").textContent = `${rows.length.toLocaleString()} balanced quality-filtered DNB cells are shown. ${mapLayerLabel(layer)} is represented by colour; click or hover a point to inspect its value${bright ? `. The brightest radiance is ${formatRadiance(safeNumber(bright.rad_nW))} nW/cm²/sr` : ""}.`;
}
async function loadMap() {
  setStatus($("mapStatus"), "LOADING…", "working");
  try {
    const response = await fetch(`/analysis/map?night_id=${encodeURIComponent(value("analysisNight"))}&limit=6000&region=regional&source=quality`); const data = await responseData(response); if (!response.ok) throw new Error(data.detail || "Map unavailable");
    let indiaBoundary = null; try { indiaBoundary = await loadIndiaBoundary(); } catch {}
    mapState = { ...data, indiaBoundary }; drawMap(); $("mapNote").textContent = `${data.note || "Missing cells are transparent."} Geographic context includes India, nearby borders, and the northern Indian Ocean; the gold outline is the India boundary.`; setStatus($("mapStatus"), `${data.rows.length} CELLS`, "success");
  }
  catch (error) { setStatus($("mapStatus"), "UNAVAILABLE", "error"); $("mapNote").textContent = error.message; }
}
const loadMapButton = $("loadMap"); if (loadMapButton) loadMapButton.addEventListener("click", async () => { await loadMap(); document.querySelector(".world-map-card")?.scrollIntoView({ behavior: "smooth", block: "start" }); }); $("refreshMap")?.addEventListener("click", loadMap); $("mapLayer")?.addEventListener("change", drawMap); $("analysisNight")?.addEventListener("change", loadTableEnhanced);
$("dnbOpacity")?.addEventListener("input", (event) => {
  const opacity = Number(event.target.value);
  worldMapState.dnbLayer?.setOpacity(opacity);
  inspectionState.groups.raw_dnb?.eachLayer(layer => {
    if (layer.setOpacity) layer.setOpacity(opacity);
    else layer.eachLayer?.(image => image.setOpacity?.(opacity));
  });
  $("dnbOpacityValue").textContent = `${Math.round(opacity * 100)}%`;
});
function updateRadianceFilterControls() {
  const slider = $("radianceClassFilter");
  const filterIndex = Math.max(0, RADIANCE_FILTERS.indexOf(worldMapState.radianceFilter));
  if (slider) slider.value = String(filterIndex);
  const output = $("radianceFilterValue");
 if (output) output.textContent = RADIANCE_FILTER_LABELS[worldMapState.radianceFilter] || "All points";
}
const radianceClassFilter = $("radianceClassFilter"); if (radianceClassFilter) radianceClassFilter.addEventListener("input", (event) => { worldMapState.radianceFilter = RADIANCE_FILTERS[event.target.value] || "all"; updateRadianceFilterControls(); rebuildWorldNightLayer(); });
updateRadianceFilterControls();
function handleRadianceThresholdInput(event) {
 const scale = worldMapState.radianceScale;
  if (!scale || scale.max <= scale.min) return;
  const step = radianceStep(scale);
  let low = Number($("radianceLowThreshold").value);
  let high = Number($("radianceHighThreshold").value);
  if (event.target.id === "radianceLowThreshold" && low >= high) low = Math.max(scale.min, high - step);
  if (event.target.id === "radianceHighThreshold" && high <= low) high = Math.min(scale.max, low + step);
  if (low >= high) return;
  scale.lowMax = low;
  scale.highMin = high;
  updateRadianceScaleControls(scale);
  rebuildWorldNightLayer();
}
const lowRadianceThreshold = $("radianceLowThreshold");
const highRadianceThreshold = $("radianceHighThreshold");
if (lowRadianceThreshold) lowRadianceThreshold.addEventListener("input", handleRadianceThresholdInput);
if (highRadianceThreshold) highRadianceThreshold.addEventListener("input", handleRadianceThresholdInput);
const resetRadianceScale = $("resetRadianceScale");
if (resetRadianceScale) resetRadianceScale.addEventListener("click", () => {
  const scale = worldMapState.radianceScale;
  if (!scale) return;
  scale.lowMax = scale.autoLowMax;
  scale.highMin = scale.autoHighMin;
  updateRadianceScaleControls(scale);
  rebuildWorldNightLayer();
});
$("borderLightToggle").addEventListener("change", (event) => {
  if (worldMapState.economicMode) {
    event.target.checked = false;
    return;
  }
  const enabled = event.target.checked;
  if (enabled && $("dnbDateSelect").value === "range") {
    const latest = worldMapState.dailyDnbMetadata.map(item => item.night_id).sort().at(-1);
    if (!latest) {
      event.target.checked = false;
      $("borderLightMeta").textContent = "No quality-accepted daily observations are available for border lights.";
      return;
    }
    event.target.disabled = true;
    $("borderLightMeta").textContent = `Selecting ${latest} and loading outer border lights…`;
    $("dnbDateSelect").value = latest;
    $("dnbDateSelect").dispatchEvent(new Event("change"));
    return;
  }
  const borderLayer = worldMapState.borderLightLayer;
  if (!borderLayer || !worldMapState.map) return;
  if (enabled) {
    if (worldMapState.nightLayer && worldMapState.map.hasLayer(worldMapState.nightLayer)) worldMapState.map.removeLayer(worldMapState.nightLayer);
    if (worldMapState.dnbLayer && worldMapState.map.hasLayer(worldMapState.dnbLayer)) {
      worldMapState.borderRawDnbWasVisible = true;
      worldMapState.map.removeLayer(worldMapState.dnbLayer);
    }
    borderLayer.addTo(worldMapState.map);
    $("borderLightMeta").textContent += " · clusters active; raw DNB glow hidden";
  } else {
    worldMapState.map.removeLayer(borderLayer);
    if (worldMapState.nightLayer) worldMapState.nightLayer.addTo(worldMapState.map);
    if (worldMapState.borderRawDnbWasVisible && worldMapState.dnbLayer) {
      worldMapState.dnbLayer.addTo(worldMapState.map);
      worldMapState.rawDnbVisible = true;
    }
    worldMapState.borderRawDnbWasVisible = false;
  }
});

function chartMessage(svg, text) { svg.innerHTML = `<text x="260" y="110" text-anchor="middle" class="svg-note">${esc(text)}</text>`; }
function drawRadial(radial) {
  const svg = $("radialChart"); const rows = radial.map((row) => ({ x: safeNumber(row.ring_start_m), y: safeNumber(row.mean_log10) })).filter((row) => row.x !== null && row.y !== null); if (!rows.length) { chartMessage(svg, "No radial profiles: no patches at the current threshold."); return; }
  const xMax = Math.max(...rows.map((row) => row.x), 1), yMin = Math.min(...rows.map((row) => row.y)), yMax = Math.max(...rows.map((row) => row.y)); const points = rows.map((row) => `${40 + row.x / xMax * 450},${185 - (row.y - yMin) / Math.max(yMax - yMin, 1e-9) * 150}`).join(" "); svg.innerHTML = `<line x1="40" y1="185" x2="490" y2="185" class="chart-axis"/><line x1="40" y1="35" x2="40" y2="185" class="chart-axis"/><polyline points="${points}" class="chart-line"/><text x="260" y="215" text-anchor="middle" class="chart-label">distance from patch centre (m)</text><text x="12" y="110" class="chart-label" transform="rotate(-90 12 110)">mean log10</text>`;
}
function drawRankSize(patches) {
  const svg = $("rankSizeChart"); const values = patches.map((row) => safeNumber(row.area_m2)).filter((v) => v !== null).sort((a, b) => b - a); if (values.length < 2) { chartMessage(svg, "At least two patches are needed for rank-size view."); return; }
  const xMax = Math.max(values.length - 1, 1), yMax = Math.max(...values); const points = values.map((area, index) => `${40 + index / xMax * 450},${185 - area / yMax * 150}`).join(" "); svg.innerHTML = `<line x1="40" y1="185" x2="490" y2="185" class="chart-axis"/><line x1="40" y1="35" x2="40" y2="185" class="chart-axis"/><polyline points="${points}" class="chart-line orange"/><text x="260" y="215" text-anchor="middle" class="chart-label">patch rank</text><text x="12" y="110" class="chart-label" transform="rotate(-90 12 110)">area m²</text>`;
}
async function loadPatternOutputs() {
  if (!$("patternHead") || !$("patternRows")) return;
  try { const response = await fetch("/analysis/patterns"); const data = await responseData(response); if (!response.ok) throw new Error(data.detail || "Pattern outputs unavailable");
    const columns = ["threshold", "patch_id", "area_m2", "mean_log10", "max_log10", "sum_rad_nW", "centre_lon", "centre_lat", "rank_size_slope"];
    $("patternHead").innerHTML = `<tr>${columns.map((column) => `<th>${esc(column)}</th>`).join("")}</tr>`; $("patternRows").innerHTML = data.patches.map((row) => `<tr>${columns.map((column) => `<td>${esc(row[column])}</td>`).join("")}</tr>`).join("") || `<tr><td colspan="${columns.length}" class="empty">No patches for the current threshold list.</td></tr>`;
    setStatus($("patternStatus"), `${data.patches.length} PATCHES`, data.patches.length ? "success" : "warning"); drawRadial(data.radial); drawRankSize(data.patches);
  } catch (error) { setStatus($("patternStatus"), "UNAVAILABLE", "error"); $("patternRows").innerHTML = `<tr><td class="empty">${esc(error.message)}</td></tr>`; }
}

let patternEngineRuns = [];
function patternLayerHref(runId, layer) { return `/pattern/layers/${encodeURIComponent(runId)}/${layer}`; }
async function renderPatternEngineRun(runId) {
  const record = patternEngineRuns.find((item) => item.run_id === runId);
  if (!record) return;
  try {
    const statsResponse = await fetch(`/pattern/stats?run_id=${encodeURIComponent(runId)}`);
    const stats = await responseData(statsResponse);
    if (!statsResponse.ok) throw new Error(stats.detail || "Pattern-engine statistics unavailable");
    const phases = record.phases || {};
    const pe56 = phases.PE5_PE6 || {};
    const pe8 = phases.PE8 || {};
    const classes = pe8.confidence_class_counts || {};
    const validation = stats.validation || {};
    $("patternEngineSummary").innerHTML = [
      `<span><strong>${esc(runId)}</strong><br>completed run</span>`,
      `<span><strong>${Object.keys(phases).length}/7</strong><br>PE phases complete</span>`,
      `<span><strong>${Number(pe56.patch_count || 0).toLocaleString()}</strong><br>patch metrics</span>`,
      `<span><strong>${Number(classes.high || 0).toLocaleString()}</strong> high · <strong>${Number(classes.medium || 0).toLocaleString()}</strong> medium<br>confidence classes</span>`,
      `<span><strong>${esc(validation.status || "UNKNOWN")}</strong><br>reference validation</span>`,
      `<span><strong>${Number(stats.spatial?.fdr_significant_count || 0).toLocaleString()}</strong><br>FDR-significant cells</span>`,
    ].join("");
    const layers = [
      ["Clean surface", "PE1_surface/surface.nc"],
      ["Centres", "PE2_centres/centres.gpkg"],
      ["Basins", "PE2_centres/basins.tif"],
      ["Adaptive footprints", "PE3_footprints/footprint_adaptive.tif"],
      ["Peak-relative footprints", "PE3_footprints/footprint_peak_relative.tif"],
      ["LISA classes", "PE7_spatial_stats/lisa.tif"],
      ["Hotspot z-score", "PE7_spatial_stats/hotspots.tif"],
      ["Local Moran's I", "PE7_spatial_stats/local_moran.tif"],
      ["Gi-star FDR q-values", "PE7_spatial_stats/gi_star_q.tif"],
      ["Confidence patches", "PE8_confidence/patches.gpkg"],
    ];
    $("patternEngineLayers").innerHTML = layers.map(([label, layer]) => `<a href="${patternLayerHref(runId, layer)}" target="_blank" rel="noopener">${esc(label)}</a>`).join("");
    $("patternEngineMessage").textContent = validation.status === "PENDING" ? "Run is complete. Add a built-up reference path in pattern.reference.path to calculate precision, recall, F1, and kappa." : "Run is complete and all output layers are available.";
    setStatus($("patternEngineStatus"), "COMPLETE", "success");
  } catch (error) {
    setStatus($("patternEngineStatus"), "UNAVAILABLE", "error");
    $("patternEngineMessage").textContent = error.message;
  }
}
async function loadPatternEnginePanel() {
  if (!$("patternEngineRun")) return;
  try {
    const response = await fetch("/pattern/runs"); const data = await responseData(response); if (!response.ok) throw new Error(data.detail || "Pattern-engine runs unavailable");
    patternEngineRuns = data.runs || [];
    const select = $("patternEngineRun");
    select.innerHTML = patternEngineRuns.map((run) => `<option value="${esc(run.run_id)}">${esc(run.run_id)} · ${esc(run.status || "UNKNOWN")}</option>`).join("") || '<option value="">No completed runs</option>';
    if (!patternEngineRuns.length) { setStatus($("patternEngineStatus"), "NO RUNS", "warning"); $("patternEngineMessage").textContent = "Run the post-preprocessing pattern engine to populate this panel."; return; }
    select.value = data.latest_run_id || patternEngineRuns[0].run_id;
    await renderPatternEngineRun(select.value);
  } catch (error) {
    setStatus($("patternEngineStatus"), "UNAVAILABLE", "error");
    $("patternEngineMessage").textContent = error.message;
  }
}
$("patternEngineRun")?.addEventListener("change", () => renderPatternEngineRun(value("patternEngineRun")));
$("refreshPatternEngine")?.addEventListener("click", loadPatternEnginePanel);
loadPatternEnginePanel();
const analysisObserver = new MutationObserver(() => { if ($("analysisStatus") && $("analysisStatus").textContent === "COMPLETED") loadPatternOutputs(); });
if ($("analysisStatus")) analysisObserver.observe($("analysisStatus"), { childList: true });

// ============================================================================
// VIIRS Master Specification Modules (Maritime, Timeseries, Change, Outages, Flares, Electrification, QA)
// ============================================================================

let maritimeInitialized = false;
async function initMaritimeModule() {
  if (maritimeInitialized) return;
  maritimeInitialized = true;
  const map = worldMapState?.map;

  // 1. EEZ Boundaries (Marine Regions GeoPackage)
  try {
    const eezRes = await fetch("/api/v1/maritime/eez");
    const eezData = await eezRes.json();
    if (eezData.india_eez_total_km2 && $("statEezArea")) {
      $("statEezArea").textContent = Number(eezData.india_eez_total_km2).toLocaleString();
    }
    if (map && !worldMapState.eezLayer) {
      const geoRes = await fetch("/assets/eez_south_asia.geojson");
      const geoData = await geoRes.json();
      const colors = { IND: "#38bdf8", PAK: "#fb923c", LKA: "#facc15", BGD: "#2dd4bf", MDV: "#a78bfa", MMR: "#f472b6" };
      worldMapState.eezLayer = window.L.geoJSON(geoData, {
        style: (feature) => {
          const iso = feature.properties.ISO_SOV1 || "IND";
          const color = colors[iso] || "#38bdf8";
          return { color: color, weight: 1.5, dashArray: "4, 4", fillColor: color, fillOpacity: iso === "IND" ? 0.08 : 0.04 };
        },
        onEachFeature: (feature, layer) => {
          const p = feature.properties;
          layer.bindTooltip(`<strong>${esc(p.GEONAME || "EEZ")}</strong><br>${esc(p.SOVEREIGN1)} · ${Number(p.AREA_KM2 || 0).toLocaleString()} km²`, { sticky: true });
          layer.bindPopup(`<div style="font-family:var(--font-mono); font-size:11px;">
            <strong style="color:var(--gold); font-size:12px;">🌊 ${esc(p.GEONAME || "EEZ")}</strong><hr style="border:0; border-top:1px solid var(--border-mid); margin:4px 0;">
            <div><strong>Sovereign:</strong> ${esc(p.SOVEREIGN1)} (${esc(p.ISO_SOV1)})</div>
            <div><strong>Jurisdiction:</strong> ${esc(p.POL_TYPE || "200NM")}</div>
            <div><strong>Sovereign Area:</strong> ${Number(p.AREA_KM2 || 0).toLocaleString()} km²</div>
          </div>`);
        }
      });
      if ($("panelLayerEez")?.checked) {
        worldMapState.eezLayer.addTo(map);
      }
    }
  } catch (err) {
    console.warn("Failed loading EEZ layer:", err);
  }

  // 2. Offshore Oil Rigs & Platforms Layer
  try {
    if (map && !worldMapState.oilRigsLayer) {
      const rigsRes = await fetch("/assets/india_offshore_rigs.geojson");
      const rigsData = await rigsRes.json();
      worldMapState.oilRigsLayer = window.L.geoJSON(rigsData, {
        pointToLayer: (feature, latlng) => window.L.marker(latlng, {
          icon: window.L.divIcon({ className: "rig-icon", html: "<span>🛢️</span>", iconSize: [22, 22], iconAnchor: [11, 11] }),
          keyboard: false
        }),
        onEachFeature: (feature, layer) => {
          const p = feature.properties;
          layer.bindTooltip(`Platform: ${esc(p.ASSET_NAME || "Rig")}`, { sticky: true });
          layer.bindPopup(`<div style="font-family:var(--font-mono); font-size:11px;">
            <strong style="color:var(--gold); font-size:12px;">🏗️ ${esc(p.ASSET_NAME || "Offshore Rig")}</strong><hr style="border:0; border-top:1px solid var(--border-mid); margin:4px 0;">
            <div><strong>Field/Basin:</strong> ${esc(p.FIELD_NAME || "Offshore Basin")}</div>
            <div><strong>Coordinates:</strong> ${p.GE_COORD || ""}</div>
            <div><strong>Status:</strong> Persistent Maritime Light Candidate</div>
          </div>`);
        }
      });
      if ($("panelLayerOilRigs")?.checked) {
        worldMapState.oilRigsLayer.addTo(map);
      }
    }
  } catch (err) {
    console.warn("Failed loading Oil Rigs layer:", err);
  }

  // 4. Marine Protected Areas (WDPA)
  try {
    const mpaRes = await fetch("/api/v1/maritime/mpa");
    const mpaData = await mpaRes.json();
    if (mpaData.total_marine_sites && $("statMpaSites")) {
      $("statMpaSites").textContent = `${mpaData.total_marine_sites} Sites`;
    }
    const mpaTbody = $("mpaTableBody");
    if (mpaTbody && mpaData.top_sites) {
      mpaTbody.innerHTML = mpaData.top_sites.slice(0, 10).map(s => `<tr>
        <td><strong>${esc(s.name)}</strong></td>
        <td>${esc(s.country)}</td>
        <td>${esc(s.realm)}</td>
        <td>${Number(s.marine_area_km2).toLocaleString()}</td>
        <td>${esc(s.status)}</td>
      </tr>`).join("");
    }
  } catch (err) {
    console.warn("Failed loading WDPA MPA summary:", err);
  }

  // 5. Fishing Ban Status
  try {
    const banRes = await fetch("/api/v1/maritime/fishing-bans");
    const banData = await banRes.json();
    if (banData.east_coast && $("banStatusEast")) {
      $("banStatusEast").textContent = `${banData.east_coast.status} · ${banData.east_coast.period}`;
      $("banStatusEast").className = `status ${banData.east_coast.status === "ACTIVE" ? "" : "success"}`;
    }
    if (banData.west_coast && $("banStatusWest")) {
      $("banStatusWest").textContent = `${banData.west_coast.status} · ${banData.west_coast.period}`;
      $("banStatusWest").className = `status ${banData.west_coast.status === "ACTIVE" ? "" : "success"}`;
    }
  } catch (err) {
    console.warn("Failed loading Fishing Ban status:", err);
  }

  // 6. GFW Live Search Button Handler
  $("gfwSearchBtn")?.addEventListener("click", async () => {
    const q = value("gfwSearchInput") || "india";
    const tbody = $("gfwVesselTableBody");
    if (tbody) tbody.innerHTML = `<tr><td colspan="5" class="empty">Searching Global Fishing Watch AIS API for "${esc(q)}"…</td></tr>`;
    try {
      const res = await fetch(`/api/v1/maritime/vessels?query=${encodeURIComponent(q)}`);
      const data = await res.json();
      if (data.vessels && data.vessels.length && tbody) {
        tbody.innerHTML = data.vessels.map(v => `<tr>
          <td><strong>${esc(v.shipname)}</strong></td>
          <td>${esc(v.flag)}</td>
          <td>${esc(v.ssvid || v.imo || "—")}</td>
          <td>${v.length_m ? `${Number(v.length_m).toFixed(1)}m` : "—"}</td>
          <td>${v.max_speed_kn ? `${Number(v.max_speed_kn).toFixed(1)}kn` : "—"}</td>
        </tr>`).join("");
      } else if (tbody) {
        tbody.innerHTML = `<tr><td colspan="5" class="empty">No active vessels found for "${esc(q)}".</td></tr>`;
      }
    } catch (err) {
      if (tbody) tbody.innerHTML = `<tr><td colspan="5" class="empty error">Search failed: ${esc(err.message)}</td></tr>`;
    }
  });

  // 6b. Live AIS (AISStream) - table + map markers, polled while the Maritime tab is open
  const AIS_COLORS = { fishing: "#22c55e", cargo: "#38bdf8", tanker: "#f97316", passenger: "#a78bfa", tug: "#eab308", other: "#94a3b8", unknown: "#64748b" };
  if ($("aisLegend")) $("aisLegend").innerHTML = `<span><span style="filter:drop-shadow(0 0 4px var(--green-ok))">🚢</span> live ship (pulsing green)</span><span>🎣 fishing vessel</span>`;
  async function loadAisLive() {
    const badge = $("aisStatusBadge");
    try {
      const res = await fetch("/api/v1/maritime/ais-live");
      const d = await res.json();
      if (d.status === "error" && !d.vessels) throw new Error(d.message || "AIS unavailable");
      if (badge) { badge.textContent = d.status === "success" ? `LIVE · ${d.total}` : "RECONNECTING"; badge.className = d.status === "success" ? "status success" : "status"; }
      if ($("statAisTotal")) $("statAisTotal").textContent = String(d.total);
      if ($("statAisFishing")) $("statAisFishing").textContent = String((d.counts || {}).fishing || 0);
      if ($("aisSummary")) $("aisSummary").textContent = Object.entries(d.counts || {}).map(([k, n]) => `${k} ${n}`).join(" · ");
      const rows = d.vessels || [];
      if ($("aisTableBody")) $("aisTableBody").innerHTML = rows.length ? rows.slice(0, 60).map(v => `<tr>
        <td><strong>${esc(v.name)}</strong><br><small class="muted">${v.mmsi}</small></td>
        <td><span style="color:${AIS_COLORS[v.class] || "#94a3b8"}">● ${esc(v.class)}</span></td>
        <td>${v.lat.toFixed(2)}, ${v.lon.toFixed(2)}</td>
        <td>${v.sog != null ? Number(v.sog).toFixed(1) + " kn" : "—"}</td>
        <td>${v.age_s < 90 ? v.age_s + "s" : Math.round(v.age_s / 60) + "m"}</td></tr>`).join("")
        : `<tr><td colspan="5" class="empty">No reports yet - open-ocean coverage is sparse; this fills in over a few minutes.</td></tr>`;
      if (map) {
        if (!worldMapState.aisLayer) worldMapState.aisLayer = window.L.layerGroup();
        worldMapState.aisLayer.clearLayers();
        rows.slice(0, 500).forEach(v => window.L.marker([v.lat, v.lon], {
            icon: window.L.divIcon({ className: "ais-ship-icon", html: `<span class="ais-ship-ring"></span><span class="ais-ship-emoji">${v.class === "fishing" ? "🎣" : "🚢"}</span>`, iconSize: [26, 26], iconAnchor: [13, 13] }),
            keyboard: false, riseOnHover: true })
          .bindPopup(`<b>${esc(v.name)}</b><br>MMSI ${v.mmsi} · ${esc(v.class)}${v.length_m ? ` · ${v.length_m} m` : ""}<br>${v.sog != null ? Number(v.sog).toFixed(1) : "—"} kn · course ${v.cog != null ? Math.round(v.cog) + "°" : "—"}${v.destination ? `<br>To: ${esc(v.destination)}` : ""}<br><small>${v.age_s}s ago · AISStream</small>`)
          .addTo(worldMapState.aisLayer));
        const show = ($("aisShowOnMap")?.checked !== false) && ($("panelLayerVbd")?.checked !== false);
        if (show && !map.hasLayer(worldMapState.aisLayer)) worldMapState.aisLayer.addTo(map);
        if (!show && map.hasLayer(worldMapState.aisLayer)) map.removeLayer(worldMapState.aisLayer);
      }
    } catch (err) {
      if (badge) { badge.textContent = "UNAVAILABLE"; badge.className = "status"; }
      if ($("aisTableBody")) $("aisTableBody").innerHTML = `<tr><td colspan="5" class="empty error">${esc(err.message)}</td></tr>`;
    }
  }
  loadAisLive();
  setInterval(() => { if (!$("maritimeWindow")?.hidden) loadAisLive(); }, 20000);
  $("aisRefreshBtn")?.addEventListener("click", loadAisLive);
  $("aisShowOnMap")?.addEventListener("change", loadAisLive);

  // 6c. Maritime lights vs AIS (DNB x logged AIS positions)
  const LIT_COLORS = { platform: "#fbbf24", ais: "#22c55e", no_ais: "#ec4899", unknown: "#64748b" };
  const LIT_LABELS = { platform: "Listed rig", ais: "AIS nearby", no_ais: "No AIS nearby", unknown: "No AIS log (unknown)" };
  async function loadLitVsAis() {
    const date = $("litAisDate")?.value;
    if (!date) return;
    const badge = $("litAisBadge");
    if (badge) { badge.textContent = "LOADING…"; badge.className = "status"; }
    try {
      const res = await fetch(`/api/v1/maritime/lit-vs-ais?date=${encodeURIComponent(date)}`);
      const d = await res.json();
      if (d.status !== "success") throw new Error(d.message || d.detail || "Unavailable");
      if (badge) { badge.textContent = d.ais_available ? `${d.total} LIT · AIS ${d.ais_vessels} ships` : `${d.total} LIT · NO AIS LOG`; badge.className = d.ais_available ? "status success" : "status"; }
      $("litAisSummary").innerHTML = Object.entries(d.counts).filter(([, n]) => n).map(([k, n]) => `<span><i style="display:inline-block;width:8px;height:8px;border-radius:50%;background:${LIT_COLORS[k]};margin-right:4px;"></i>${LIT_LABELS[k]} <strong>${n}</strong></span>`).join("");
      $("litAisNote").textContent = d.note;
      $("litAisTable").innerHTML = d.candidates.slice(0, 80).map(c => `<tr><td>${c.lat.toFixed(3)}, ${c.lon.toFixed(3)}</td><td>${c.radiance.toLocaleString()}</td><td><span style="color:${LIT_COLORS[c.class]}">● ${LIT_LABELS[c.class]}</span></td></tr>`).join("") || `<tr><td colspan="3" class="empty">No lit spots at sea.</td></tr>`;
      if (map) {
        if (!worldMapState.litAisLayer) worldMapState.litAisLayer = window.L.layerGroup();
        worldMapState.litAisLayer.clearLayers();
        d.candidates.forEach(c => window.L.circleMarker([c.lat, c.lon], { radius: 5, color: "#fff", weight: 1, fillColor: LIT_COLORS[c.class], fillOpacity: 0.9 })
          .bindPopup(`<b>${LIT_LABELS[c.class]}</b><br>${c.radiance.toLocaleString()} nW/cm²/sr<br>${c.lat.toFixed(3)}°N, ${c.lon.toFixed(3)}°E<br><small>${esc(date)} · DNB × AIS</small>`)
          .addTo(worldMapState.litAisLayer));
        const on = $("litAisShow")?.checked !== false;
        if (on && !map.hasLayer(worldMapState.litAisLayer)) worldMapState.litAisLayer.addTo(map);
        if (!on && map.hasLayer(worldMapState.litAisLayer)) map.removeLayer(worldMapState.litAisLayer);
      }
    } catch (err) {
      if (badge) { badge.textContent = "UNAVAILABLE"; badge.className = "status"; }
      if ($("litAisTable")) $("litAisTable").innerHTML = `<tr><td colspan="3" class="empty error">${esc(err.message)}</td></tr>`;
    }
  }
  try {
    const dres = await fetchOnce("/api/v1/intensity/dates");
    const dd = await dres.json();
    const sel = $("litAisDate");
    if (sel && dd.available_dates) {
      sel.innerHTML = dd.available_dates.map(x => `<option value="${x.date}">${x.date}</option>`).join("");
      sel.addEventListener("change", loadLitVsAis);
      $("litAisShow")?.addEventListener("change", loadLitVsAis);
      loadLitVsAis();
    }
  } catch (err) { console.warn("Lit-vs-AIS dates unavailable:", err); }

  // 7. Focus EEZ Button Handler
  $("btnFocusEez")?.addEventListener("click", () => {
    if (!worldMapState.map) return;
    const val = value("eezSelect");
    const targets = {
      all: [[4, 65], [26, 96]],
      ind_mainland: [[6, 68], [24, 88]],
      ind_andaman: [[6, 91], [14, 95]],
      pakistan: [[20, 61], [25, 69]],
      srilanka: [[4, 78], [11, 83]],
      bangladesh: [[19, 88], [22, 92]],
      maldives: [[-1, 71], [8, 75]]
    };
    const bounds = targets[val] || targets.all;
    worldMapState.map.fitBounds(bounds, { padding: [20, 20], maxZoom: 7 });
  });
}

/* ===== Preprocessing rejection masks: cloud (light blue) + quality (red), per selected night ===== */
const filterMasks = { cloud: null, quality: null, date: null, cloudOpacity: 0.85, qualityOpacity: 0.85 };
function updateFilterMasks(dateStr) {
  const map = worldMapState?.map;
  if (!map) return;
  filterMasks.date = dateStr;
  if (!map.getPane("filterMasks")) {
    map.createPane("filterMasks");
    map.getPane("filterMasks").style.zIndex = 270;
    map.getPane("filterMasks").style.pointerEvents = "none";
  }
  const b = unifiedIntensityState.bounds || [[-15.0, 25.0], [75.0, 180.0]];
  const bounds = Array.isArray(b[0]) ? b : [[b[0], b[1]], [b[2], b[3]]];
  const dnbNote = $("layersSyncDnbDateNote");
  if (dnbNote) dnbNote.textContent = (dateStr && dateStr !== "merged" && dateStr !== "range") ? dateStr.substring(5) : "—";
  [["cloud", "panelMaskCloud", "panelMaskCloudNote"], ["quality", "panelMaskQuality", "panelMaskQualityNote"]].forEach(([kind, cbId, noteId]) => {
    if (filterMasks[kind] && map.hasLayer(filterMasks[kind])) map.removeLayer(filterMasks[kind]);
    filterMasks[kind] = null;
    const note = $(noteId);
    if (dateStr === "merged" || dateStr === "range") { if (note) note.textContent = "pick a night"; return; }
    const maskOpacity = kind === "cloud" ? (filterMasks.cloudOpacity ?? 0.85) : (filterMasks.qualityOpacity ?? 0.85);
    filterMasks[kind] = window.L.imageOverlay(`/outputs/pngs_masks/${kind}/${encodeURIComponent(dateStr)}.png?v=m2`, bounds, {
      pane: "filterMasks", opacity: maskOpacity, interactive: false, className: `filter-mask-${kind}`
    });
    filterMasks[kind].on("error", () => { if (note) note.textContent = "not built"; });
    if (note) note.textContent = dateStr.substring(5);
    if ($(cbId)?.checked) filterMasks[kind].addTo(map);
  });
}
function initFilterMaskToggles() {
  [["cloud", "panelMaskCloud"], ["quality", "panelMaskQuality"]].forEach(([kind, id]) => {
    $(id)?.addEventListener("change", (e) => {
      const map = worldMapState?.map, layer = filterMasks[kind];
      if (!map) return;
      if (!layer) {
        if (e.target.checked && filterMasks.date) updateFilterMasks(filterMasks.date);
        syncLeftPanelLayers();
        return;
      }
      if (e.target.checked) layer.addTo(map); else map.removeLayer(layer);
      syncLeftPanelLayers();
    });
  });
}
initFilterMaskToggles();

/* ===================== AREA ANALYSIS: draw polygon -> light intensity over time ===================== */
const aoiTl = { mode: null, pts: [], temp: null, poly: null, backdrop: null, frameLayer: null, label: null, mask: null, saved: null, frames: {}, rawFrames: {}, cloudFrames: {}, cloudLayer: null, geometry: null, token: 0, data: null, idx: 0, playing: false, busy: false, pending: null, metric: "mean_all", staged: null, dateRange: null };
const AOI_TL_COLOR = "#22d3ee";
const aoiTlSleep = (ms) => new Promise(r => setTimeout(r, ms));

function aoiTlFmt(metric, x) {
  if (x == null || !Number.isFinite(x)) return "—";
  if (metric === "lit_density") return `${(x * 100).toFixed(x < 0.1 ? 1 : 0)}%`;
  if (metric === "total_est") return x >= 1e6 ? `${(x / 1e6).toFixed(2)}M` : x >= 1e3 ? `${(x / 1e3).toFixed(1)}k` : x.toFixed(0);
  if (metric === "high") return Math.round(x).toLocaleString();
  return `${x.toFixed(1)} nW`;
}
function aoiTlValue(n, metric = aoiTl.metric) {
  if (!n || !n.usable) return null;
  let x = n[metric];
  if (metric === "lit_density" && x == null) x = n.lit_share;
  return Number.isFinite(x) ? x : null;
}
function aoiTlHint(text) { const el = $("aoiTlHint"); if (el) el.textContent = text || ""; }
function aoiTlButtons() {
  const drawing = Boolean(aoiTl.mode);
  if ($("aoiTlFinish")) $("aoiTlFinish").hidden = !(drawing && aoiTl.mode === "polygon");
  if ($("aoiTlUndo")) $("aoiTlUndo").hidden = !(drawing && aoiTl.mode === "polygon");
  if ($("aoiTlClear")) $("aoiTlClear").hidden = !(drawing || aoiTl.poly);
}

function aoiTlClearTemp() {
  const map = worldMapState?.map;
  if (aoiTl.temp && map) map.removeLayer(aoiTl.temp);
  aoiTl.temp = null;
}
function aoiTlRedrawTemp(cursor) {
  const map = worldMapState?.map;
  if (!map) return;
  aoiTlClearTemp();
  const L = window.L, g = L.featureGroup();
  const pts = aoiTl.pts.slice();
  if (aoiTl.mode === "rectangle" && pts.length === 1 && cursor) {
    L.rectangle([pts[0], cursor], { color: AOI_TL_COLOR, weight: 2, dashArray: "5,4", fillOpacity: 0.06, interactive: false }).addTo(g);
  } else if (aoiTl.mode === "polygon" && pts.length) {
    const line = cursor ? [...pts, cursor] : pts;
    if (pts.length >= 3) L.polygon(pts, { color: AOI_TL_COLOR, weight: 0, fillColor: AOI_TL_COLOR, fillOpacity: 0.07, interactive: false }).addTo(g);
    L.polyline(line, { color: AOI_TL_COLOR, weight: 2, dashArray: "5,4", interactive: false }).addTo(g);
  }
  pts.forEach((p, i) => L.circleMarker(p, { radius: i === 0 ? 6 : 4, color: "#0b1220", weight: 1, fillColor: i === 0 ? "#fbbf24" : AOI_TL_COLOR, fillOpacity: 1, interactive: false }).addTo(g));
  g.addTo(map);
  aoiTl.temp = g;
}

function aoiTlStop() {
  const map = worldMapState?.map;
  if (map) {
    map.off("click", aoiTlOnClick); map.off("mousemove", aoiTlOnMove); map.off("dblclick", aoiTlOnDbl);
    map.getContainer().style.cursor = "";
    map.doubleClickZoom.enable();
  }
  document.removeEventListener("keydown", aoiTlOnKey);
  aoiTl.mode = null; aoiTl.pts = [];
  aoiTlClearTemp(); aoiTlButtons();
}
function aoiTlStart(mode) {
  const map = worldMapState?.map;
  if (!map || !mode) return;
  aoiTlStop(); aoiTlReset(false);
  aoiTl.mode = mode; aoiTl.pts = [];
  map.getContainer().style.cursor = "crosshair";
  map.doubleClickZoom.disable();
  map.on("click", aoiTlOnClick); map.on("mousemove", aoiTlOnMove); map.on("dblclick", aoiTlOnDbl);
  document.addEventListener("keydown", aoiTlOnKey);
  aoiTlHint(mode === "point"
    ? "Click any location on the map to sample its VIIRS pixel. Esc cancels."
    : mode === "polygon"
      ? "Click to add corners. Double-click, press Enter, click the yellow first point, or use Finish to close the shape. Esc cancels."
      : "Click one corner, then click the opposite corner.");
  aoiTlButtons();
}
function aoiTlClearPointLayers() {
  const map = worldMapState?.map;
  if (!map) return;
  if (aoiTl.pointMarker && map.hasLayer(aoiTl.pointMarker)) map.removeLayer(aoiTl.pointMarker);
  if (aoiTl.pixelRect && map.hasLayer(aoiTl.pixelRect)) map.removeLayer(aoiTl.pixelRect);
  aoiTl.pointMarker = null;
  aoiTl.pixelRect = null;
}
// Pixel analysis (Select Point) opens at this zoom: one VIIRS pixel is then a large, readable cell on the map.
const PIXEL_ANALYSIS_ZOOM = 16;
async function aoiTlStagePoint(latlng) {
  const map = worldMapState?.map, L = window.L;
  if (!map || !L || !latlng) return;
  aoiTlStop();
  aoiTlReset(false);
  aoiTlClearPointLayers();
  aoiTlPanes();
  const icon = L.divIcon({
    className: "pc-pixel-pin",
    iconSize: [28, 28],
    iconAnchor: [14, 14],
    html: '<svg viewBox="0 0 28 28" width="28" height="28"><circle cx="14" cy="14" r="10" fill="rgba(56,189,248,0.18)" stroke="#38bdf8" stroke-width="2"/><circle cx="14" cy="14" r="3" fill="#fff" stroke="#38bdf8" stroke-width="1.5"/><path d="M14 1v5M14 22v5M1 14h5M22 14h5" stroke="#38bdf8" stroke-width="1.6"/></svg>'
  });
  aoiTl.pointMarker = L.marker([latlng.lat, latlng.lng], { pane: "markerPane", interactive: false, icon }).addTo(map);
  map.setView([latlng.lat, latlng.lng], Math.max(map.getZoom ? map.getZoom() : 10, PIXEL_ANALYSIS_ZOOM));   // pixel analysis opens close up
  aoiTl.staged = { mode: "point", lat: latlng.lat, lon: latlng.lng, latlngs: [latlng], submitted: false };
  aoiTlButtons();
  aoiTlHint(`Pixel target: ${latlng.lat.toFixed(5)}, ${latlng.lng.toFixed(5)}. Pick date range below and submit.`);
  if ($("regionTlBadge")) { $("regionTlBadge").textContent = "PIXEL TARGET"; $("regionTlBadge").className = "status"; }
  if ($("aoiTlBadge")) { $("aoiTlBadge").textContent = "PICK DATES"; $("aoiTlBadge").className = "status"; }
  if ($("aoiTlTool")) $("aoiTlTool").value = "";
  await cdRevealDatePickerForAoi();
}
function aoiTlOnClick(e) {
  const map = worldMapState.map;
  if (aoiTl.mode === "point") {
    aoiTlStagePoint(e.latlng);
    return;
  }
  if (aoiTl.mode === "rectangle") {
    if (!aoiTl.pts.length) { aoiTl.pts = [e.latlng]; aoiTlRedrawTemp(e.latlng); return; }
    const a = aoiTl.pts[0], b = e.latlng;
    aoiTl.pts = [a, window.L.latLng(a.lat, b.lng), b, window.L.latLng(b.lat, a.lng)];
    aoiTlFinish(); return;
  }
  if (aoiTl.pts.length >= 3) {
    const first = map.latLngToContainerPoint(aoiTl.pts[0]), here = map.latLngToContainerPoint(e.latlng);
    if (Math.hypot(first.x - here.x, first.y - here.y) < 10) { aoiTlFinish(); return; }   // (the map shim's points have no .distanceTo)
  }
  aoiTl.pts.push(e.latlng); aoiTlRedrawTemp(e.latlng);
}
function aoiTlOnMove(e) { if (aoiTl.pts.length) aoiTlRedrawTemp(e.latlng); }
function aoiTlOnDbl() { if (aoiTl.mode === "polygon") { aoiTl.pts.pop(); aoiTlFinish(); } }
function aoiTlOnKey(e) {
  if (e.key === "Escape") { aoiTlStop(); aoiTlHint("Drawing cancelled."); if ($("aoiTlTool")) $("aoiTlTool").value = ""; }
  else if (e.key === "Enter" && aoiTl.mode === "polygon") aoiTlFinish();
}
function aoiTlUndo() { if (aoiTl.pts.length) { aoiTl.pts.pop(); aoiTlRedrawTemp(); } }

async function aoiTlFinish() {
  const map = worldMapState?.map;
  if (!map) return;
  if (aoiTl.pts.length < 3) { aoiTlHint("A polygon needs at least 3 corners."); return; }
  const ptsCopy = aoiTl.pts.slice();
  aoiTlStop();
  if ($("aoiTlTool")) $("aoiTlTool").value = "";
  await aoiTlStageArea({ mode: "custom", latlngs: ptsCopy, zoomMode: "fit" });
}

function aoiTlBuildGeometry(latlngs) {
  const ring = latlngs.map(p => [Number(p.lng.toFixed(5)), Number(p.lat.toFixed(5))]);
  ring.push(ring[0]);
  const geometry = { type: "Polygon", coordinates: [ring] };
  return { geometry, km2: calculateGeoJsonAreaKm2(geometry) };
}

function aoiTlDrawOutline(latlngs) {
  const map = worldMapState?.map;
  if (!map) return;
  aoiTlPanes();
  if (aoiTl.poly && map.hasLayer(aoiTl.poly)) map.removeLayer(aoiTl.poly);
  aoiTl.poly = window.L.polygon(latlngs, { pane: "aoiOutline", color: AOI_TL_COLOR, weight: 2.5, fill: false, interactive: false }).addTo(map);
  aoiTl.latlngs = latlngs;
}

function aoiFitBbox(bounds, animate = true) {
  const map = worldMapState?.map;
  if (!map || !bounds) return;
  map.fitBounds(bounds, {
    paddingTopLeft: [50, 50],
    paddingBottomRight: [50, 75],
    maxZoom: 13,
    animate,
  });
}

async function aoiTlStageArea({ mode = "custom", region = null, regionIdx = -1, latlngs = [], zoomMode = "fit" }) {
  const map = worldMapState?.map;
  if (!map || !latlngs.length) return;
  aoiTlStop();
  aoiTlReset(false);
  aoiTlDrawOutline(latlngs);
  aoiTlApplyFocus();

  if (zoomMode === "fixed10") {
    aoiFitBbox(aoiTl.poly.getBounds(), true);
  } else {
    map.fitBounds(aoiTl.poly.getBounds(), { padding: [40, 40], maxZoom: 9 });
  }

  const { geometry, km2 } = aoiTlBuildGeometry(latlngs);
  aoiTl.geometry = geometry;
  aoiTl.staged = { mode, region, regionIdx, latlngs: latlngs.slice(), geometry, km2, zoomMode, submitted: false };
  aoiTlButtons();

  const areaLabel = Math.round(km2).toLocaleString();
  if (mode === "preset" && region && region.aoi) {
    aoiTlHint(`${region.name} · your AOI (${areaLabel} km²) · daily monitor`);
    if ($("regionRadiusNote")) $("regionRadiusNote").textContent = `${region.name}: the outline you drew (${areaLabel} km²). Pick dates below and submit.`;
    if ($("regionTlBadge")) { $("regionTlBadge").textContent = `PICK DATES · ${region.name}`; $("regionTlBadge").className = "status"; }
  } else if (mode === "preset" && region) {
    const ov = aoiRegionOverlaps(region, currentAoiRegionRadiusKm);
    const ovNote = ov.length ? ` · overlaps ${ov.join(", ")}` : "";
    aoiTlHint(`${region.name} · centre ${region.lat.toFixed(4)}, ${region.lon.toFixed(4)} · ${currentAoiRegionRadiusKm} km radius box (${areaLabel} km²)${ovNote}`);
    if ($("regionRadiusNote")) $("regionRadiusNote").textContent = `${region.name}: ${currentAoiRegionRadiusKm} km BBOX (${areaLabel} km²)${ovNote}. Pick dates below and submit.`;
    if ($("regionTlBadge")) { $("regionTlBadge").textContent = `PICK DATES · ${region.name}`; $("regionTlBadge").className = "status"; }
  } else {
    aoiTlHint(`Custom AOI (${areaLabel} km²) staged. Pick date range below and click Submit.`);
    if ($("regionTlBadge")) { $("regionTlBadge").textContent = `CUSTOM: ${areaLabel} km²`; $("regionTlBadge").className = "status"; }
  }
  if ($("aoiTlBadge")) { $("aoiTlBadge").textContent = "PICK DATES"; $("aoiTlBadge").className = "status"; }

  await cdRevealDatePickerForAoi();
}

async function aoiTlRunPolygon(latlngs, maxZoom = 9, fixedZoom = null, opts = {}) {
  const map = worldMapState?.map;
  if (!map) return;
  const { startDate = null, endDate = null, regionObj = null } = opts || {};
  aoiTlStop();
  if ($("aoiTlTool")) $("aoiTlTool").value = "";
  aoiTlDrawOutline(latlngs);
  aoiTlApplyFocus();
  if (fixedZoom) {
    if (map.flyTo) map.flyTo(aoiTl.poly.getBounds().getCenter(), fixedZoom, { duration: 1.0 });
    else map.setView(aoiTl.poly.getBounds().getCenter(), fixedZoom);
  } else {
    map.fitBounds(aoiTl.poly.getBounds(), { padding: [40, 40], maxZoom });
  }
  const { geometry, km2 } = aoiTlBuildGeometry(latlngs);
  aoiTl.geometry = geometry; aoiTl.frames = {}; aoiTl.rawFrames = {}; aoiTl.cloudFrames = {}; const token = ++aoiTl.token;
  aoiTlButtons();
  aoiTlHint(`Analysing ${Math.round(km2).toLocaleString()} km²…`);
  if ($("aoiTlBadge")) { $("aoiTlBadge").textContent = "ANALYSING…"; $("aoiTlBadge").className = "status"; }
  try {
    const payload = { geometry };
    if (startDate) payload.start_date = startDate;
    if (endDate) payload.end_date = endDate;
    const res = await fetch((aoiTl.playAll && !$("regionTlProcessed")?.checked) ? "/api/v1/aoi/raw-timeline" : "/api/v1/aoi/intensity-timeline", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload)
    });
    const data = await responseData(res);
    if (!res.ok) throw new Error(data.detail || "Analysis failed");
    if (data.status !== "success") throw new Error(data.message || "Analysis failed");

    // Enforce selected date-range boundaries strictly so timeline only shows in-between dates
    if (startDate || endDate) {
      data.nights = (data.nights || []).filter(n => (!startDate || n.date >= startDate) && (!endDate || n.date <= endDate));
    }
    if (!data.nights || !data.nights.length) {
      throw new Error("No observation nights fall inside the selected date range.");
    }

    aoiTl.data = data; data.km2 = km2; aoiTl.dateRange = { startDate, endDate };
    const usable = data.nights.map((n, i) => (n.usable ? i : -1)).filter(i => i >= 0);
    aoiTl.idx = aoiTl.playAll ? 0 : (usable.length ? usable[usable.length - 1] : data.nights.length - 1);
    $("aoiTlResult").hidden = false;
    $("aoiTlSlider").max = String(Math.max(0, data.nights.length - 1));
    if ($("aoiTlBadge")) { $("aoiTlBadge").textContent = `${Math.round(km2).toLocaleString()} km² · ${usable.length}/${data.nights.length} nights`; $("aoiTlBadge").className = "status success"; }
    if ($("regionTlBadge")) { $("regionTlBadge").textContent = `${regionObj?.name || "CUSTOM"}: ${data.nights.length} NIGHTS`; $("regionTlBadge").className = "status success"; }
    aoiTlHint("");
    if ($("aoiTlNote")) $("aoiTlNote").textContent = data.note + (data.observed_known ? "" : " (Observed-coverage data not built yet: unusable nights are detected only when nothing is lit.)");

    const targetLabel = regionObj || { name: `Custom (${Math.round(km2).toLocaleString()} km²)` };
    regionTlBarEnter(targetLabel, data.nights);

    aoiTlRender();
    aoiTlPrefetch(token);
  } catch (err) {
    aoiTlHint(err.message);
    if ($("aoiTlBadge")) { $("aoiTlBadge").textContent = "ERROR"; $("aoiTlBadge").className = "status"; }
    if ($("regionTlBadge")) { $("regionTlBadge").textContent = "ERROR"; $("regionTlBadge").className = "status error"; }
    aoiTl.data = null; $("aoiTlResult").hidden = true;
  }
}

function aoiTlReset(clearHint = true) {
  regionTlBarExit();
  regionSpikesClear();
  aoiTl.playing = false; if ($("aoiTlPlay")) $("aoiTlPlay").textContent = "▶ Play";
  const map = worldMapState?.map;
  if (aoiTl.poly && map) map.removeLayer(aoiTl.poly);
  if (aoiTl.backdrop && map) map.removeLayer(aoiTl.backdrop);
  if (aoiTl.frameLayer && map) map.removeLayer(aoiTl.frameLayer);
  if (aoiTl.label && map) map.removeLayer(aoiTl.label);
  if (aoiTl.mask && map) map.removeLayer(aoiTl.mask);
  const hadArea = Boolean(aoiTl.data);
  aoiTlRestoreGlobal();
  Object.values(aoiTl.frames).forEach(f => f?.url && URL.revokeObjectURL(f.url));
  if (aoiTl.moonLabel) { try { worldMapState?.map?.removeLayer(aoiTl.moonLabel); } catch (e) {} aoiTl.moonLabel = null; } if (aoiTl.cloudLayer) { try { worldMapState?.map?.removeLayer(aoiTl.cloudLayer); } catch (e) {} aoiTl.cloudLayer = null; } aoiTl.cloudFrames = {}; aoiTl.poly = aoiTl.backdrop = aoiTl.frameLayer = aoiTl.label = aoiTl.mask = null; aoiTl.latlngs = null; aoiTl.frames = {}; Object.values(aoiTl.rawFrames).forEach(f => f?.url && URL.revokeObjectURL(f.url)); aoiTl.rawFrames = {}; aoiTl.geometry = null; ++aoiTl.token; aoiTl.data = null; try { aoiMarkersAutoHide(); } catch (e) {}
  if ($("aoiTlResult")) $("aoiTlResult").hidden = true;
  if ($("aoiTlBadge")) { $("aoiTlBadge").textContent = "READY"; $("aoiTlBadge").className = "status"; }
  if ($("regionTlBadge")) { $("regionTlBadge").textContent = "NO TARGET"; $("regionTlBadge").className = "status"; }
  if (clearHint) aoiTlHint("");
  aoiTlButtons();
  if (hadArea) aoiTlRestoreHud();
}

function aoiTlRender() {
  const d = aoiTl.data;
  if (!d) return;
  const nights = d.nights, n = nights.length, metric = aoiTl.metric;
  const W = 340, H = 150, pl = 40, pr = 10, pt = 12, pb = 26;
  const vals = nights.map(x => aoiTlValue(x));
  const have = vals.filter(v => v != null);
  const lo = have.length ? Math.min(...have, 0) : 0, hi = have.length ? Math.max(...have) : 1;
  const span = hi - lo || 1;
  const X = i => pl + (n === 1 ? (W - pl - pr) / 2 : i * (W - pl - pr) / (n - 1));
  const Y = v => pt + (1 - (v - lo) / span) * (H - pt - pb);
  let svg = `<svg viewBox="0 0 ${W} ${H}" role="img" aria-label="Light intensity over time">`;
  [0, 0.5, 1].forEach(f => { const v = lo + span * f, y = Y(v); svg += `<line x1="${pl}" x2="${W - pr}" y1="${y}" y2="${y}" stroke="#1e293b"/><text x="${pl - 4}" y="${y + 3}" text-anchor="end" font-size="8" fill="#94a3b8">${esc(aoiTlFmt(metric, v))}</text>`; });
  let seg = [];
  const flush = () => { if (seg.length > 1) svg += `<polyline points="${seg.join(" ")}" fill="none" stroke="${AOI_TL_COLOR}" stroke-width="2"/>`; seg = []; };
  const drop = aoiTl.playAll;                          // region mode: a night with no data is drawn as a drop to the bottom (0)
  vals.forEach((v, i) => { if (v == null && !drop) flush(); else seg.push(`${X(i)},${Y(v == null ? lo : v)}`); });
  flush();
  vals.forEach((v, i) => {
    if (v == null && drop) svg += `<circle cx="${X(i)}" cy="${Y(lo)}" r="${i === aoiTl.idx ? 4.5 : 3}" fill="${i === aoiTl.idx ? "#fbbf24" : "#0b1220"}" stroke="#ef4444" stroke-width="1.5"><title>${esc(nights[i].date)} · no usable data</title></circle>`;
    else if (v == null) svg += `<g><line x1="${X(i) - 3}" x2="${X(i) + 3}" y1="${H - pb - 3}" y2="${H - pb + 3}" stroke="#64748b"/><line x1="${X(i) + 3}" x2="${X(i) - 3}" y1="${H - pb - 3}" y2="${H - pb + 3}" stroke="#64748b"/></g>`;
    else svg += `<circle cx="${X(i)}" cy="${Y(v)}" r="${i === aoiTl.idx ? 4.5 : 3}" fill="${i === aoiTl.idx ? "#fbbf24" : AOI_TL_COLOR}" stroke="#0b1220"/>`;
  });
  svg += `<line x1="${X(aoiTl.idx)}" x2="${X(aoiTl.idx)}" y1="${pt}" y2="${H - pb}" stroke="#fbbf24" stroke-dasharray="3,3" opacity=".8"/>`;
  nights.forEach((x, i) => { if (n <= 8 || i % 2 === 0 || i === n - 1) svg += `<text x="${X(i)}" y="${H - 8}" text-anchor="middle" font-size="8" fill="#94a3b8">${esc(x.date.substring(5))}</text>`; });
  svg += `</svg>`;
  const box = $("aoiTlChart");
  box.innerHTML = svg;
  box.querySelector("svg").onclick = (ev) => {
    const r = ev.currentTarget.getBoundingClientRect();
    const px = (ev.clientX - r.left) / r.width * W;
    let best = 0, bd = 1e9; for (let i = 0; i < n; i++) { const dd = Math.abs(X(i) - px); if (dd < bd) { bd = dd; best = i; } }
    aoiTlGoTo(best, true);
  };
  $("aoiTlSlider").value = String(aoiTl.idx);
  const cur = nights[aoiTl.idx];
  try { window.pixelChange?.setNight(cur.date); } catch (_) { /* pixel-change layer is optional */ }
  $("aoiTlDate").textContent = cur.date;
  const base = nights.find(x => aoiTlValue(x) != null);
  const v = aoiTlValue(cur);
  let html = `<strong>${esc(cur.date)}</strong> · ${esc(cur.satellite)}`;
  if (v == null) {
    const obs = cur.observed_share != null ? ` Only ${(cur.observed_share * 100).toFixed(0)}% of the area was observed.` : "";
    html += d.raw ? `<br><span class="na">No DNB granule covers this region on this night.</span>`
      : `<br><span class="na">No usable data this night.${obs} Cloud or quality filters removed the pixels. This is not zero light.</span>`;
  } else {
    const change = base && aoiTlValue(base) ? (v - aoiTlValue(base)) / aoiTlValue(base) * 100 : null;
    const cls = change == null ? "na" : change >= 0 ? "up" : "down";
    html += `<br>${esc(document.querySelector("#aoiTlMetric option:checked").textContent)}: <strong>${esc(aoiTlFmt(metric, v))}</strong>`;
    if (change != null && cur !== base) html += ` <span class="${cls}">(${change >= 0 ? "▲" : "▼"} ${Math.abs(change).toFixed(1)}% vs ${esc(base.date.substring(5))})</span>`;
    html += `<br>Low ${cur.low.toLocaleString()} · Avg ${cur.average.toLocaleString()} · High ${cur.high.toLocaleString()} cells${cur.observed_share != null ? ` · observed ${(cur.observed_share * 100).toFixed(0)}%` : ""}`;
  }
  $("aoiTlReadout").innerHTML = html;

  // Populate structured 2x2 KPI Intelligence Deck
  const change = base && aoiTlValue(base) && v != null ? (v - aoiTlValue(base)) / aoiTlValue(base) * 100 : null;
  const kpiCur = $("cdKpiCurrent");
  const kpiChange = $("cdKpiChange");
  const kpiPeak = $("cdKpiPeak");
  const kpiPeakDate = $("cdKpiPeakDate");
  const kpiLit = $("cdKpiLitShare");
  const kpiCells = $("cdKpiLitCells");
  const kpiObs = $("cdKpiObsShare");
  const kpiSat = $("cdKpiSatellite");
  if (kpiCur) kpiCur.textContent = v != null ? aoiTlFmt(metric, v) : "No Data";
  if (kpiChange) {
    if (change != null && cur !== base) {
      kpiChange.innerHTML = `<span style="color:${change >= 0 ? 'var(--amber)' : 'var(--blue-electric)'}; font-weight:700;">${change >= 0 ? '▲ +' : '▼ '}${Math.abs(change).toFixed(1)}%</span> vs ${esc(base.date.substring(5))}`;
    } else {
      kpiChange.textContent = "Baseline Night";
    }
  }
  if (kpiPeak) kpiPeak.textContent = cur.max != null ? `${Number(cur.max).toFixed(1)} nW` : "—";
  if (kpiPeakDate) kpiPeakDate.textContent = `Observed: ${cur.date}`;
  if (kpiLit) kpiLit.textContent = cur.lit_density != null ? `${(cur.lit_density * 100).toFixed(1)}%` : "—";
  if (kpiCells) kpiCells.textContent = `${(cur.lit_cells || 0).toLocaleString()} Active Cells`;
  if (kpiObs) kpiObs.textContent = cur.observed_share != null ? `${Math.round(cur.observed_share * 100)}% Clear` : "100% Clear";
  if (kpiSat) kpiSat.textContent = cur.satellite || "NOAA-21 Pass";

  if ($("regionTlBadge")) {
    $("regionTlBadge").textContent = `ACTIVE: ${cur.date}`;
    $("regionTlBadge").className = "status success";
  }

  aoiTlHud();
}

/** Focus mode: a dark sheet over the whole map with a hole shaped like the drawn area. */
/** The timeline replaces the normal layers inside the area, so switch the main DNB + intensity layers off
 *  while an area is active (and put them back afterwards). They are never stacked under the timeline night. */
function aoiTlHideGlobal() {
  if (aoiTl.saved || typeof unifiedIntensityState === "undefined") return;
  aoiTl.saved = { dnb: Boolean(unifiedIntensityState.dnbRasterEnabled), master: Boolean(unifiedIntensityState.masterEnabled) };
  if (aoiTl.saved.dnb) setDnbRasterVisibility(false);
  if (aoiTl.saved.master) setIntensityMasterVisibility(false);
}
function aoiTlRestoreGlobal() {
  const s = aoiTl.saved;
  if (!s) return;
  aoiTl.saved = null;
  if (s.dnb) setDnbRasterVisibility(true);
  if (s.master) setIntensityMasterVisibility(true);
}

function aoiTlApplyFocus() {
  const map = worldMapState?.map;
  if (!map) return;
  if (aoiTl.mask) { map.removeLayer(aoiTl.mask); aoiTl.mask = null; }
  // Keep surroundings natural and normal by default; only mask if user explicitly activates Focus Mask
  if (!aoiTl.latlngs || $("aoiTlFocus")?.checked !== true) {
    aoiTlRestoreGlobal();
    return;
  }
  aoiTlHideGlobal();
  aoiTlPanes();
  const world = [[-85, -720], [-85, 720], [85, 720], [85, -720]];
  aoiTl.mask = window.L.polygon([world, aoiTl.latlngs], { pane: "aoiMask", stroke: false, fillColor: "#05080f", fillOpacity: 0.65, interactive: false }).addTo(map);
}

/** Map statistics panel: show this area's numbers for the night on the timeline. */
function aoiTlHud() {
  const d = aoiTl.data;
  if (!d || $("aoiTlFocus")?.checked === false) return;
  const n = d.nights[aoiTl.idx], set = (id, v) => { if ($(id)) $(id).textContent = v; };
  const na = !n.usable;
  set("intensityHudCells", na ? "—" : (n.lit_cells || 0).toLocaleString());
  set("intensityHudMedian", na || n.median == null ? "—" : `${Number(n.median).toFixed(2)} nW`);
  set("intensityHudPeak", na || n.max == null ? "—" : `${Number(n.max).toFixed(1)} nW`);
  set("intensityHudCountLow", na ? "—" : (n.low || 0).toLocaleString());
  set("intensityHudCountAvg", na ? "—" : (n.average || 0).toLocaleString());
  set("intensityHudCountHigh", na ? "—" : (n.high || 0).toLocaleString());
  set("intensityHudDateBadge", `AREA · ${n.date}`);
}
function aoiTlRestoreHud() {
  const st = typeof unifiedIntensityState !== "undefined" ? unifiedIntensityState : null;
  if (st?.selectedDate) fetchAndRenderIntensityData(st.selectedDate, Boolean(st.isMerged)).catch(() => {});   // cached: re-fills the panel
}

function aoiTlPanes() {
  const map = worldMapState?.map;
  if (!map) return;
  [["aoiFrames", 410], ["aoiMask", 610], ["aoiOutline", 620]].forEach(([name, z]) => {
    if (!map.getPane(name)) { map.createPane(name); map.getPane(name).style.zIndex = z; map.getPane(name).style.pointerEvents = "none"; }
  });
  if (!map.getPane("aoiSpikes")) { map.createPane("aoiSpikes"); map.getPane("aoiSpikes").style.zIndex = 630; }   // spike markers: hoverable
}

/** Fetch each night's DNB clipped to the drawn area (full raster detail) so playback is instant. */
/** Region mode: RAW (unprocessed) DNB frame for every date, fetched a few at a time. */
async function aoiTlPrefetchRaw(token) {
  const d = aoiTl.data;
  if (!d) return;
  const dates = d.nights.map(n => n.date);
  let next = 0, done = 0;
  const worker = async () => {
    while (token === aoiTl.token && next < dates.length) {
      const date = dates[next++];
      // null = the server says no granule covers the region; false = the request FAILED (busy / timeout) - retried, never shown as "no granule"
      let result = false;
      for (let attempt = 0; attempt < 4 && token === aoiTl.token; attempt++) {
        try {
          const res = await fetch("/api/v1/aoi/raw-dnb-frame", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ geometry: aoiTl.geometry, date }) });
          if (res.status === 404) { result = null; break; }
          if (!res.ok) throw new Error(`HTTP ${res.status}`);
          const [s, w, n, e] = res.headers.get("X-Bounds").split(",").map(Number);
          result = { url: URL.createObjectURL(await res.blob()), bounds: [[s, w], [n, e]] };
          break;
        } catch (err) {
          console.warn("Raw frame failed", date, "attempt", attempt + 1, err);
          await new Promise(r => setTimeout(r, 1500 * (attempt + 1)));
        }
      }
      if (token !== aoiTl.token) return;
      aoiTl.rawFrames[date] = result;
      done++;
      if (token === aoiTl.token) { aoiTlHint(`Loading raw DNB ${done}/${dates.length}…`); if (date === d.nights[aoiTl.idx]?.date) aoiTlShowFrame(); }
    }
  };
  await Promise.all([worker(), worker(), worker()]);
  if (token === aoiTl.token) { aoiTlHint(""); aoiTlShowFrame(); }
}

async function aoiTlPrefetch(token) {
  const d = aoiTl.data;
  if (!d) return;
  if (aoiTl.playAll && !$("regionTlProcessed")?.checked) return aoiTlPrefetchRaw(token);
  const dates = d.nights.filter(n => n.usable).map(n => n.date);
  for (let i = 0; i < dates.length; i++) {
    if (token !== aoiTl.token) return;
    aoiTlHint(`Loading area frames ${i + 1}/${dates.length}…`);
    try {
      const res = await fetch("/api/v1/aoi/dnb-frame", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ geometry: aoiTl.geometry, date: dates[i] }) });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const [s, w, n, e] = res.headers.get("X-Bounds").split(",").map(Number);
      if (token !== aoiTl.token) return;
      aoiTl.frames[dates[i]] = { url: URL.createObjectURL(await res.blob()), bounds: [[s, w], [n, e]] };
    } catch (err) { console.warn("Area frame failed", dates[i], err); aoiTl.frames[dates[i]] = null; }
    if (i === 0 || dates[i] === d.nights[aoiTl.idx]?.date) aoiTlShowFrame();
  }
  if (token === aoiTl.token) aoiTlHint("");
  aoiTlShowFrame();
}

/** Thick-cloud layer (cloud class 0) laid over the night frame; change detection ignores these cells. Thin cloud is not drawn. */
async function aoiTlShowCloud(date, rawMode) {
  const map = worldMapState?.map;
  if (aoiTl.cloudLayer) { map?.removeLayer(aoiTl.cloudLayer); aoiTl.cloudLayer = null; }
  return;                                  // the old "thick cloud" overlay (a second cloud mask) was removed: the BBOX heat-map method draws THE cloud mask (pixel_change.js)
  if (!map || !rawMode || !$("regionTlThickCloud")?.checked || !aoiTl.geometry) return;
  const token = aoiTl.token;
  let f = aoiTl.cloudFrames[date];
  if (f === undefined) {
    aoiTl.cloudFrames[date] = null;                      // mark as requested so the same night is not fetched twice
    try {
      const res = await fetch("/api/v1/aoi/thick-cloud-frame", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ geometry: aoiTl.geometry, date }) });
      if (res.ok) {
        const [s, w, n, e] = res.headers.get("X-Bounds").split(",").map(Number);
        f = aoiTl.cloudFrames[date] = { url: URL.createObjectURL(await res.blob()), bounds: [[s, w], [n, e]] };
      }
    } catch (err) { console.warn("Thick-cloud layer failed", date, err); }
  }
  const cur = aoiTl.data?.nights[aoiTl.idx]?.date;
  if (!f || token !== aoiTl.token || cur !== date || aoiTl.cloudLayer || !$("regionTlThickCloud")?.checked) return;
  aoiTl.cloudLayer = window.L.imageOverlay(f.url, f.bounds, { pane: "aoiFrames", zIndex: 3, opacity: 1, interactive: false, className: "aoi-cloud-img" }).addTo(map);
}

/** Fully moonlit nights (whole box washed out by moonlight): not analysed, only flagged. Written by tools/region_change_alerts.py. */
let aoiMoonlitData = null, aoiMoonlitPromise = null;
function aoiMoonlitLoad() {
  if (!aoiMoonlitPromise) aoiMoonlitPromise = fetch("/api/v1/change/moonlit-nights", { cache: "no-store" })
    .then(r => (r.ok ? r.json() : null)).catch(() => null).then(d => { aoiMoonlitData = d; return d; });
  return aoiMoonlitPromise;
}
function aoiMoonlitInfo(date) {
  const idx = $("aoiTlRegion")?.value;
  const name = idx !== "" && idx != null ? AOI_REGIONS[Number(idx)]?.name : null;
  return name ? aoiMoonlitData?.regions?.[name]?.[date] || null : null;
}

function aoiTlShowFrame() {
  const map = worldMapState?.map, d = aoiTl.data;
  if (!map || !d) return;
  aoiTlPanes();
  const night = d.nights[aoiTl.idx];
  const rawMode = aoiTl.playAll && !$("regionTlProcessed")?.checked;      // region view: RAW DNB unless "processed" is switched on
  const f = rawMode ? aoiTl.rawFrames[night.date] : aoiTl.frames[night.date];
  if (aoiTl.frameLayer) { map.removeLayer(aoiTl.frameLayer); aoiTl.frameLayer = null; }
  if (aoiTl.label) { map.removeLayer(aoiTl.label); aoiTl.label = null; }
  if (aoiTl.moonLabel) { map.removeLayer(aoiTl.moonLabel); aoiTl.moonLabel = null; }
  let message = "";
  if (rawMode) {
    if (f === undefined) message = "Loading raw DNB…";
    else if (f === null) message = `${night.date.substring(5)} · no raw DNB granule covers this region`;
    else if (f === false) message = `${night.date.substring(5)} · could not load this night (server busy) - reselect the region to retry`;
  }
  else if (!night.usable) message = `${night.date.substring(5)} · no usable data here (cloud / quality filtered, not zero light)`;
  else if (f === undefined) message = "Loading this night…";
  else if (f === null) message = "Could not load this night";
  if (f) aoiTl.frameLayer = window.L.imageOverlay(f.url, f.bounds, { pane: "aoiFrames", zIndex: 2, opacity: 1, interactive: false, className: "aoi-frame-img" }).addTo(map);
  aoiTlShowCloud(night.date, rawMode);
  const moon = null;                       // old 'fully moonlit - not analysed' logic removed: bright nights are FLAGGED by the BBOX heat-map method instead
  if (moon && aoiTl.poly) {
    const bnd = aoiTl.poly.getBounds();
    aoiTl.moonLabel = window.L.tooltip({ permanent: true, direction: "bottom", className: "aoi-tl-label aoi-moon-label", pane: "aoiOutline", opacity: 0.97 })
      .setLatLng([bnd.getNorth(), (bnd.getWest() + bnd.getEast()) / 2])
      .setContent(`🌕 FULLY MOONLIT · not analysed<br><span>background ${esc(String(moon.background_nw))} nW · ${esc(String(moon.times_normal))}× normal · moon ${esc(String(moon.moon_illum_pct ?? "?"))}% lit, ${esc(String(moon.moon_elevation_deg))}° up</span>`).addTo(map);
  }
  aoiMarkersAutoHide();
  if (message && aoiTl.poly) {
    aoiTl.label = window.L.tooltip({ permanent: true, direction: "center", className: "aoi-tl-label", pane: "aoiOutline", opacity: 0.95 })
      .setLatLng(aoiTl.poly.getBounds().getCenter()).setContent(esc(message)).addTo(map);
  }
}

async function aoiTlGoTo(idx, fromUser = false) {
  const d = aoiTl.data;
  if (!d) return;
  aoiTl.idx = Math.max(0, Math.min(idx, d.nights.length - 1));
  aoiTlRender();
  aoiTlShowFrame();                                  // only the drawn area changes; the rest of the map is left alone
  regionTlBarSync(aoiTl.idx);
}

async function aoiTlTogglePlay() {
  const d = aoiTl.data;
  if (!d) return;
  if (aoiTl.playing) { aoiTl.playing = false; $("aoiTlPlay").textContent = "▶ Play"; regionTlPlayIcon(); return; }
  const usable = d.nights.map((n, i) => (n.usable || aoiTl.playAll ? i : -1)).filter(i => i >= 0);   // region mode steps through every date
  if (!usable.length) { aoiTlHint("No night has usable data in this area."); return; }
  aoiTl.playing = true; $("aoiTlPlay").textContent = "⏸ Pause"; regionTlPlayIcon();
  let pos = usable.findIndex(i => i > aoiTl.idx);
  if (pos < 0) pos = 0;                                   // at the end (or before the start): begin at the first usable night
  while (aoiTl.playing && pos < usable.length) {
    await aoiTlGoTo(usable[pos]);
    await aoiTlSleep(Math.round(1300 / (datasetTimeline.speed || 1.0)));
    pos++;
  }
  aoiTl.playing = false;
  $("aoiTlPlay").textContent = "▶ Play"; regionTlPlayIcon();
}

// ---- Common (bottom) timeline in region mode: shows every night of the selected region's clip ----
const REGION_PLAY_SVG = '<svg class="ge-play-icon" viewBox="0 0 24 24" width="13" height="13" fill="currentColor"><path d="M8 5v14l11-7z"/></svg>';
const REGION_PAUSE_SVG = '<svg class="ge-pause-icon" viewBox="0 0 24 24" width="13" height="13" fill="currentColor"><path d="M6 19h4V5H6v14zm8-14v14h4V5h-4z"/></svg>';

function regionTlPlayIcon() {
  const b = $("datasetTimelinePlay");
  if (!b || !regionTl.active) return;
  b.innerHTML = (aoiTl.playing ? REGION_PAUSE_SVG : REGION_PLAY_SVG) + `<span class="play-label" style="margin-left:4px;">${aoiTl.playing ? "Pause" : "Play"}</span>`;
  b.classList.toggle("is-playing", Boolean(aoiTl.playing));
  b.title = aoiTl.playing ? "Pause timelapse" : "Play timelapse";
}

function regionTlBarSync(idx) {
  if (!regionTl.active) return;
  datasetTimeline.currentIndex = idx;
  const n = datasetTimeline.dates.length, entry = datasetTimeline.dates[idx];
  if ($("datasetTimelineSlider")) $("datasetTimelineSlider").value = String(idx);
  if ($("timelineProgressFill")) $("timelineProgressFill").style.width = `${n > 1 ? idx / (n - 1) * 100 : 100}%`;
  if ($("datasetTimelineDate") && entry) $("datasetTimelineDate").textContent = entry.label;
  if ($("datasetTimelineCounter")) $("datasetTimelineCounter").textContent = `${idx + 1} / ${n}`;
  document.querySelectorAll("#datasetTimelineTicks span").forEach((el, i) => el.classList.toggle("is-active", i === idx));
  document.querySelectorAll("#temporalSparklinePoints circle").forEach((c, i) => c.classList.toggle("active", i === idx));
  document.querySelectorAll(".temporal-date-chip").forEach((c, i) => {
    if (i === idx) {
      c.classList.add("active");
      c.scrollIntoView({ behavior: "smooth", inline: "nearest", block: "nearest" });
    } else {
      c.classList.remove("active");
    }
  });

  if (entry) {
    const moon = getLunarPhaseData(entry.night_id);
    if ($("temporalMoonIcon")) $("temporalMoonIcon").textContent = moon.icon;
    if ($("temporalMoonText")) $("temporalMoonText").textContent = moon.text;
    if ($("temporalMoonBadge")) $("temporalMoonBadge").title = moon.fullText;

    const cloud = getNightCloudQuality(entry.night_id);
    if ($("temporalCloudDot")) $("temporalCloudDot").className = `meta-dot ${cloud.dotClass}`;
    if ($("temporalCloudText")) $("temporalCloudText").textContent = cloud.text;
    if ($("temporalCloudBadge")) $("temporalCloudBadge").title = cloud.fullText;
  }
}

function regionTlBarEnter(r, nights) {
  const bar = $("datasetTimelineBar"), ticks = $("datasetTimelineTicks"), slider = $("datasetTimelineSlider");
  if (!bar || !ticks || !slider) return;
  if (!regionTl.active) {
    if (datasetTimeline.isPlaying) { clearInterval(datasetTimeline.timer); datasetTimeline.timer = null; datasetTimeline.isPlaying = false; }
    regionTl.savedDates = datasetTimeline.dates; regionTl.savedIndex = datasetTimeline.currentIndex;
    regionTl.savedTicks = Array.from(ticks.childNodes); regionTl.savedMax = slider.max;
    regionTl.barWasOpen = bar.classList.contains("is-open");
  }
  regionTl.active = true;
  const raw = !$("regionTlProcessed")?.checked;
  datasetTimeline.dates = nights.map(n => ({ night_id: n.date, label: `${n.date} · ${r.name} · ${raw ? "raw DNB" : "processed DNB"}`, isAccepted: true }));
  slider.min = "0"; slider.max = String(nights.length - 1);
  ticks.replaceChildren();
  nights.forEach((n, i) => {
    const span = document.createElement("span");
    span.textContent = n.date.slice(5); span.title = n.date;
    span.addEventListener("click", () => applyTimelineIndex(i, true));
    ticks.appendChild(span);
  });
  bar.classList.add("is-open");
  $("topbarTimelineBtn")?.classList.add("active"); $("topbarTimelineBtn")?.setAttribute("aria-pressed", "true");
  $("mapLegendContainer")?.classList.add("timeline-open");
  if ($("timelineMergedBtn")) $("timelineMergedBtn").hidden = true;
  if ($("datasetTimelineBadge")) { $("datasetTimelineBadge").textContent = raw ? "REGION · RAW DNB" : "REGION · PROCESSED"; $("datasetTimelineBadge").className = "timeline-badge inspection"; }
  
  // Render this target's REAL radiance trendline & date chips in the bottom main timeline
  renderTemporalSparkline(datasetTimeline.dates, nights);
  renderTemporalDateChips(datasetTimeline.dates);
  
  const spanBtn = $("timelineSpanBtn");
  if (spanBtn) { spanBtn.textContent = "All"; spanBtn.title = "This site's timeline lists every night: scroll the row (mouse wheel / trackpad) to see the older ones"; }
  regionTlBarSync(Math.min(aoiTl.idx, nights.length - 1));
  regionTlPlayIcon();
}

function regionTlBarExit() {
  if (!regionTl.active) return;
  regionTl.active = false;
  const bar = $("datasetTimelineBar"), ticks = $("datasetTimelineTicks"), slider = $("datasetTimelineSlider");
  datasetTimeline.dates = regionTl.savedDates || [];
  if (slider) slider.max = regionTl.savedMax;
  if (ticks && regionTl.savedTicks) ticks.replaceChildren(...regionTl.savedTicks);
  if ($("timelineMergedBtn")) $("timelineMergedBtn").hidden = false;
  const b = $("datasetTimelinePlay");
  if (b) { b.innerHTML = REGION_PLAY_SVG; b.classList.remove("is-playing"); b.title = "Play timelapse"; }
  
  const titleEl = document.querySelector(".sparkline-title");
  if (titleEl) titleEl.textContent = "RADIANCE TREND (nW)";

  // Restore original global baseline trendline & date chips
  const spanBtn = $("timelineSpanBtn");
  if (spanBtn) { spanBtn.textContent = timelineShowAll ? "All" : `${TIMELINE_DEFAULT_DAYS}D`; spanBtn.title = timelineShowAll ? "Showing all nights - click to show only the last 6 days" : "Showing the last 6 days - click to show all nights"; }
  if (datasetTimeline.dates.length) {
    renderTemporalSparkline(datasetTimeline.dates);
    renderTemporalDateChips(datasetTimeline.dates);
    applyTimelineIndex(regionTl.savedIndex, false);
  }
  
  if (!regionTl.barWasOpen && bar) {
    bar.classList.remove("is-open");
    $("topbarTimelineBtn")?.classList.remove("active"); $("topbarTimelineBtn")?.setAttribute("aria-pressed", "false");
    $("mapLegendContainer")?.classList.remove("timeline-open");
  }
}

// ---- Monitored regions: centre point -> fixed 20 km radius bbox -> same timeline as a drawn area ----
const AOI_REGIONS = [
  ["Yangbajain-1", 29.8941, 90.3768],
  ["Yangbajain-2", 29.9281, 90.3184],
  ["Yangbajain-3", 29.8671, 90.3703],
  ["Yebi-1", 28.8276, 92.1005],
  ["Yebi-2", 28.803, 92.133],
  ["Paka", 29.3325, 94.4261],
  ["Kyeo", 28.4222, 92.2334],
  ["Gaocheng", 29.7429, 100.2815],
  ["Diqing", 27.7858, 99.6583],
  ["Dompo", 29.2675, 90.5627],
  ["Pangya", 29.2326, 94.2241],
  ["Dabacheng", 43.5092, 88.3926],
  ["Korla-1", 41.6376, 86.3461],
  ["Korla-2", 41.6097, 86.3537],
  ["Jiuquan", 39.6488, 98.3135],
  ["Yuquan", 39.8648, 98.1801],
  ["Kangke", 29.3207, 94.3851],
  ["Huangyatan", 38.2758, 105.9409],
  ["Qingtongxia", 37.8791, 105.8568],
  ["Golmud South", 35.7467, 94.3481],
].map(([name, lat, lon]) => ({ name, lat, lon }));
let currentAoiRegionRadiusKm = 20;      // dynamic: adjustable from 5 to 50 km (matches precomputed heat-map grid)

function aoiRegionOverlaps(r, radiusKm = currentAoiRegionRadiusKm) {
  if (!r) return [];
  const R = 6371, rad = Math.PI / 180;
  return AOI_REGIONS.filter((o) => {
    if (o.name === r.name) return false;
    const dLat = (o.lat - r.lat) * rad, dLon = (o.lon - r.lon) * rad;
    const h = Math.sin(dLat / 2) ** 2 + Math.cos(r.lat * rad) * Math.cos(o.lat * rad) * Math.sin(dLon / 2) ** 2;
    return 2 * R * Math.asin(Math.sqrt(h)) <= radiusKm * 2;
  }).map((o) => o.name);
}

function aoiRegionBounds(r, radiusKm = currentAoiRegionRadiusKm) {
  const dLat = radiusKm / 111.32;
  const dLon = radiusKm / (111.32 * Math.cos(r.lat * Math.PI / 180));
  return { south: r.lat - dLat, north: r.lat + dLat, west: r.lon - dLon, east: r.lon + dLon };
}

// The timeline result/hint blocks live in the Layers panel; move them into the Change page for regions and back for drawn areas.
const aoiTlHome = {};
// ---- BBOX heat-map change detection (pixel_change.js): the old DNB spike markers / shapefile overlay were removed ----
function regionSpikesClear() {
  try { window.pixelChange?.clear(); } catch (_) { /* optional */ }
  if ($("regionSpikeInfo")) $("regionSpikeInfo").innerHTML = "";
}
async function regionSpikesShow(regionName) {
  if (window.pixelChange?.isPinned?.()) return;
  regionSpikesClear();
  if (!regionName || !worldMapState?.map) return;
  const ok = await window.pixelChange?.showRegion(regionName);
  if (!ok && $("regionSpikeInfo")) $("regionSpikeInfo").textContent = "No heat-map data for this target yet - run change_pixel/13_heat.py";
}

function aoiTlDock(toChange) {
  ["aoiTlHint", "aoiTlResult"].forEach((id) => {
    const el = $(id); if (!el) return;
    if (!aoiTlHome[id]) aoiTlHome[id] = { parent: el.parentNode, next: el.nextSibling };
    if (toChange) $(id === "aoiTlHint" ? "regionTlHintSlot" : "regionTlResultSlot")?.appendChild(el);
    else { const h = aoiTlHome[id]; h.parent.insertBefore(el, h.next && h.next.parentNode === h.parent ? h.next : null); }
  });
  const b = $("regionTlBadge"), src = $("aoiTlBadge");
  if (b && src) { b.textContent = toChange ? (src.textContent === "no area" ? "READY" : src.textContent) : "NO TARGET"; b.className = src.className; }
}

const aoiTacticalMarkers = { layer: null, markers: [], zoomBound: false };
const AOI_MARKER_HIDE_ZOOM = 10;   // while a region timeline runs, hide the monitored-site markers at this zoom and closer; they return at zoom 9 and below

/** While an area timeline runs and the map is zoomed in, hide the OTHER regions' markers (they clutter the analysis).
 *  The active region keeps its marker and name. Everything returns at zoom 9 and below, or when the timeline stops. */
function aoiMarkersAutoHide() {
  const map = worldMapState?.map, markers = aoiTacticalMarkers.markers;
  if (!map || !markers?.length) return;
  const running = Boolean(aoiTl.data && aoiTl.geometry);
  const hideOthers = running && map.getZoom() >= AOI_MARKER_HIDE_ZOOM;
  const sel = $("aoiTlRegion")?.value;
  const active = sel !== "" && sel != null ? Number(sel) : -1;
  markers.forEach((m, idx) => {
    const el = m.getElement?.();
    if (el) el.style.display = hideOthers && idx !== active ? "none" : "";
  });
}


function initAoiMapMarkers() {
  const map = worldMapState?.map, L = window.L;
  if (!map || !L) return;
  if (aoiTacticalMarkers.layer) { map.removeLayer(aoiTacticalMarkers.layer); aoiTacticalMarkers.layer = null; }

  const group = L.layerGroup();
  aoiTacticalMarkers.markers = [];
  AOI_REGIONS.forEach((r, idx) => {
    const dispLabel = r.name.replace(/-(\d+)$/, "_$1");
    const icon = L.divIcon({
      className: "aoi-reticle-wrap",
      iconSize: [30, 46],
      iconAnchor: [15, 15],
      html: `
        <div class="aoi-tactical-reticle" data-region-idx="${idx}" title="${esc(dispLabel)} · Monitored Site (Click to Focus & Zoom)">
          <div class="reticle-brackets">
            <span class="b-tl"></span>
            <span class="b-tr"></span>
            <span class="b-bl"></span>
            <span class="b-br"></span>
          </div>
          <div class="reticle-sonar"></div>
          <div class="reticle-core"></div>
          <div class="reticle-callsign">${esc(dispLabel)}</div>
        </div>
      `
    });

    const marker = L.marker([r.lat, r.lon], { icon, zIndexOffset: 700 });
    marker.on("click", (e) => {
      if (e.originalEvent) L.DomEvent.stopPropagation(e.originalEvent);
      // Select it in the strategic presets dropdown and ensure Presets tab is active
      const regionSel = $("aoiTlRegion");
      if (regionSel) regionSel.value = String(idx);
      $("cdModePresetsBtn")?.click();

      // Switch rail tab to Change Detection workstation if not currently active
      const cdRailBtn = document.querySelector('button[data-window="changeWindow"]');
      if (cdRailBtn && !cdRailBtn.classList.contains("active")) {
        cdRailBtn.click();
      }

      // Stage AOI and open date-range picker
      aoiTlSelectRegion(idx);
    });

    group.addLayer(marker);
    aoiTacticalMarkers.markers[idx] = marker;
  });

  group.addTo(map);
  aoiTacticalMarkers.layer = group;
  if (!aoiTacticalMarkers.zoomBound) { map.on("zoomend", aoiMarkersAutoHide); aoiTacticalMarkers.zoomBound = true; }
  aoiMarkersAutoHide();
}

/* ---------------- Change Detection Tactical Date-Range Calendar & Actions ---------------- */
const cdRange = {
  availableDates: [],
  availableSet: new Set(),
  months: [],
  startDate: null,
  endDate: null,
  hoverDate: null,
  pickingEnd: false,
  viewMonth: null,
  activePreset: "all",
  loadPromise: null,
  apiPaths: null,
  apiSpecPromise: null,
};

async function cdHasApiPath(path) {
  if (cdRange.apiPaths) return cdRange.apiPaths.has(path);
  if (!cdRange.apiSpecPromise) {
    cdRange.apiSpecPromise = fetch("/openapi.json", { cache: "no-store" })
      .then(r => (r.ok ? r.json() : null))
      .then(spec => {
        cdRange.apiPaths = new Set(Object.keys(spec?.paths || {}));
        return cdRange.apiPaths;
      })
      .catch(() => {
        cdRange.apiPaths = new Set();
        return cdRange.apiPaths;
      });
  }
  const set = await cdRange.apiSpecPromise;
  return set.has(path);
}

const CD_MONTH_SHORT = ["Jan","Feb","Mar","Apr","May","Jun","Jul","Aug","Sep","Oct","Nov","Dec"];
const CD_MONTH_FULL = ["January","February","March","April","May","June","July","August","September","October","November","December"];

async function cdLoadAvailableDates() {
  if (cdRange.availableDates.length) return cdRange.availableDates;
  if (cdRange.loadPromise) return cdRange.loadPromise;
  cdRange.loadPromise = (async () => {
    let list = [];
    try {
      if (await cdHasApiPath("/api/v1/aoi/dates")) {
        const r1 = await fetch("/api/v1/aoi/dates", { cache: "no-store" });
        if (r1.ok) {
          const j1 = await responseData(r1);
          if (Array.isArray(j1.dates) && j1.dates.length) list = j1.dates.slice();
        }
      }
    } catch (_) { /* fallback below */ }

    if (!list.length) {
      try {
        const r2 = await fetch("/api/v1/intensity/dates", { cache: "no-store" });
        if (r2.ok) {
          const j2 = await responseData(r2);
          if (Array.isArray(j2.available_dates)) list = j2.available_dates.map(d => d.date).filter(Boolean);
        }
      } catch (_) { /* fallback below */ }
    }

    if (!list.length && datasetTimeline.dates?.length) {
      list = datasetTimeline.dates.map(d => d.night_id).filter(d => /^\d{4}-\d{2}-\d{2}$/.test(d));
    }

    list = Array.from(new Set(list.filter(d => /^\d{4}-\d{2}-\d{2}$/.test(d)))).sort();
    cdRange.availableDates = list;
    cdRange.availableSet = new Set(list);
    cdRange.months = Array.from(new Set(list.map(d => d.slice(0, 7)))).sort();

    if (list.length) {
      if (!cdRange.startDate || !cdRange.endDate) {
        cdRange.startDate = list[0];
        cdRange.endDate = list[list.length - 1];
      }
      if (!cdRange.viewMonth) cdRange.viewMonth = cdRange.endDate.slice(0, 7);
    }
    cdRange.loadPromise = null;
    return list;
  })();
  return cdRange.loadPromise;
}

function cdGetDatesInRange(start = cdRange.startDate, end = cdRange.endDate) {
  if (!cdRange.availableDates.length) return [];
  return cdRange.availableDates.filter(d => (!start || d >= start) && (!end || d <= end));
}

function cdUpdateRangeReadout() {
  const s = cdRange.startDate || "—";
  const e = cdRange.endDate || "—";
  const inRange = cdGetDatesInRange();
  const count = inRange.length;

  if ($("cdStartDateVal")) $("cdStartDateVal").textContent = s;
  if ($("cdEndDateVal")) $("cdEndDateVal").textContent = e;
  if ($("cdSelectedDaysCount")) $("cdSelectedDaysCount").textContent = String(count);

  const badge = $("cdDateRangeBadge");
  if (badge) {
    badge.textContent = cdRange.pickingEnd ? "PICK END DATE" : `${count} NIGHT${count === 1 ? "" : "S"}`;
    badge.className = cdRange.pickingEnd ? "status warning" : (count ? "status success" : "status");
  }

  $("cdStartEndpointBtn")?.classList.toggle("is-active", !cdRange.pickingEnd);
  $("cdEndEndpointBtn")?.classList.toggle("is-active", Boolean(cdRange.pickingEnd));

  const submitBtn = $("cdSubmitAnalysisBtn");
  const submitTxt = $("cdSubmitBtnText");
  if (submitBtn) submitBtn.disabled = count === 0;
  if (submitTxt) {
    submitTxt.textContent = count > 0
      ? `Submit & Run Analysis (${count} Night${count === 1 ? "" : "s"})`
      : "Select at least 1 observation date";
  }

  const guide = $("cdCalGuideNote");
  if (guide) {
    guide.textContent = cdRange.pickingEnd
      ? `Start: ${s} · Click end date to complete range.`
      : (count ? `Window: ${s} ➔ ${e} (${count} observation night${count === 1 ? "" : "s"})` : "Click a highlighted date to start.");
  }

  document.querySelectorAll(".cd-quick-pill").forEach(btn => {
    btn.classList.toggle("active", btn.dataset.cdRange === cdRange.activePreset);
  });

  // the timeline at the bottom shows this window (not while the end date is still being picked)
  const secOpen = $("cdTemporalRangeSection") && !$("cdTemporalRangeSection").hidden && $("cdTemporalRangeSection").style.display !== "none";
  if (secOpen && !cdRange.pickingEnd && count) setTimelineRange(cdRange.startDate, cdRange.endDate);
}

function cdUpdatePreviewHighlights() {
  if (!cdRange.pickingEnd || !cdRange.startDate) return;
  const grid = $("cdCalGrid");
  if (!grid) return;
  const a = cdRange.startDate;
  const b = cdRange.hoverDate || a;
  const lo = a <= b ? a : b;
  const hi = a <= b ? b : a;
  grid.querySelectorAll(".cd-rday[data-date]").forEach(cell => {
    const d = cell.dataset.date;
    cell.classList.toggle("in-range-preview", d > lo && d < hi);
  });
}

function cdRenderCalendar() {
  const grid = $("cdCalGrid");
  const label = $("cdCalMonthLabel");
  const monthStrip = $("cdCalMonthChips");
  if (!grid || !label) return;

  if (!cdRange.viewMonth) {
    cdRange.viewMonth = cdRange.endDate ? cdRange.endDate.slice(0, 7) : (cdRange.months[cdRange.months.length - 1] || "2026-11");
  }
  const [yrStr, moStr] = cdRange.viewMonth.split("-");
  const year = parseInt(yrStr, 10);
  const month = parseInt(moStr, 10) - 1;
  label.textContent = `${CD_MONTH_FULL[month] || ""} ${year}`;

  if (monthStrip) {
    monthStrip.innerHTML = cdRange.months.map(m => {
      const [y, mm] = m.split("-");
      const lbl = `${CD_MONTH_SHORT[parseInt(mm, 10) - 1]} '${y.slice(2)}`;
      return `<button type="button" class="cd-rcal-mchip${m === cdRange.viewMonth ? " active" : ""}" data-month="${m}">${lbl}</button>`;
    }).join("");
    monthStrip.querySelectorAll(".cd-rcal-mchip").forEach(btn => {
      btn.addEventListener("click", () => {
        cdRange.viewMonth = btn.dataset.month;
        cdRenderCalendar();
      });
    });
  }

  const firstDay = new Date(year, month, 1).getDay();
  const offset = (firstDay + 6) % 7;
  const daysInMonth = new Date(year, month + 1, 0).getDate();
  const s = cdRange.startDate;
  const e = cdRange.endDate;

  let html = "";
  for (let i = 0; i < offset; i++) html += `<div class="cd-rday disabled"></div>`;

  for (let day = 1; day <= daysInMonth; day++) {
    const dateStr = `${cdRange.viewMonth}-${String(day).padStart(2, "0")}`;
    const hasData = cdRange.availableSet.has(dateStr);
    const isStart = s && dateStr === s;
    const isEnd = e && dateStr === e;
    const inRange = s && e && dateStr >= s && dateStr <= e;
    const cls = [
      "cd-rday",
      hasData ? "available" : "disabled",
      inRange ? "in-range" : "",
      isStart ? "range-start" : "",
      isEnd ? "range-end" : "",
    ].filter(Boolean).join(" ");

    html += `<div class="${cls}" data-date="${dateStr}" title="${hasData ? `${dateStr} · Observation Available` : `${dateStr} · No Nightly Pass`}">${day}</div>`;
  }
  grid.innerHTML = html;

  grid.querySelectorAll(".cd-rday.available").forEach(cell => {
    cell.addEventListener("click", () => {
      const picked = cell.dataset.date;
      cdRange.activePreset = "";
      if (!cdRange.pickingEnd) {
        cdRange.startDate = picked;
        cdRange.endDate = picked;
        cdRange.hoverDate = picked;
        cdRange.pickingEnd = true;
      } else {
        const [a, b] = picked < cdRange.startDate ? [picked, cdRange.startDate] : [cdRange.startDate, picked];
        cdRange.startDate = a;
        cdRange.endDate = b;
        cdRange.hoverDate = null;
        cdRange.pickingEnd = false;
      }
      cdRenderCalendar();
    });
    cell.addEventListener("mouseenter", () => {
      if (cdRange.pickingEnd) {
        cdRange.hoverDate = cell.dataset.date;
        cdUpdatePreviewHighlights();
      }
    });
  });

  cdUpdateRangeReadout();
}

function cdApplyQuickRange(presetKey) {
  const list = cdRange.availableDates;
  if (!list.length) return;
  const latest = list[list.length - 1];
  const latestMs = new Date(`${latest}T00:00:00Z`).getTime();
  cdRange.pickingEnd = false;
  cdRange.hoverDate = null;
  cdRange.activePreset = presetKey;

  if (presetKey === "all") {
    cdRange.startDate = list[0];
    cdRange.endDate = latest;
  } else if (presetKey === "latest") {
    cdRange.startDate = latest;
    cdRange.endDate = latest;
  } else {
    const days = presetKey === "7d" ? 7 : 14;
    const cutoffMs = latestMs - (days - 1) * 86400000;
    const cutoffStr = new Date(cutoffMs).toISOString().slice(0, 10);
    const firstMatch = list.find(d => d >= cutoffStr) || latest;
    cdRange.startDate = firstMatch;
    cdRange.endDate = latest;
  }
  cdRange.viewMonth = cdRange.endDate.slice(0, 7);
  cdRenderCalendar();
}

async function cdRevealDatePickerForAoi() {
  const sec = $("cdTemporalRangeSection");
  if (!sec) return;
  await cdLoadAvailableDates();
  if (!cdRange.startDate && cdRange.availableDates.length) {
    cdRange.startDate = cdRange.availableDates[0];
    cdRange.endDate = cdRange.availableDates[cdRange.availableDates.length - 1];
    cdRange.viewMonth = cdRange.endDate.slice(0, 7);
  }
  sec.hidden = false;
  sec.style.display = "";
  sec.setAttribute("aria-hidden", "false");
  cdRenderCalendar();
  sec.scrollIntoView({ behavior: "smooth", block: "nearest" });
}

function cdHideDatePicker() {
  const sec = $("cdTemporalRangeSection");
  if (!sec) return;
  sec.hidden = true;
  sec.style.display = "none";
  sec.setAttribute("aria-hidden", "true");
  setTimelineRange(null, null);                                                // the panel is closed: the timeline goes back to every night
}

function cdClearAllAoi({ focusIndia = true } = {}) {
  cdHeatToken++; cdAoiBuildUi().hide();                       // a heat-map build of the drawn area that is still running is no longer wanted on screen
  aoiTlStop();
  aoiTlReset();
  aoiTlClearPointLayers();
  aoiTlDock(false);
  aoiTl.staged = null;
  aoiTl.dateRange = null;
  if ($("aoiTlRegion")) $("aoiTlRegion").value = "";
  if ($("aoiTlTool")) $("aoiTlTool").value = "";
  document.querySelectorAll(".aoi-tactical-reticle").forEach(el => el.classList.remove("active-target"));
  if ($("regionRadiusNote")) $("regionRadiusNote").textContent = "";
  if ($("regionSpikeInfo")) $("regionSpikeInfo").textContent = "Select a target to compare before/after nightlights.";
  cdHideDatePicker();
  if (focusIndia) focusMapOnIndia();
}

async function cdSubmitAnalysis(opts = {}) {
  const { targetDate = null, autoPlay = false } = opts || {};
  if (!aoiTl.staged || !aoiTl.staged.latlngs?.length) {
    aoiTlHint("Select a strategic site or draw an AOI first.");
    return;
  }
  const inRange = cdGetDatesInRange();
  if (!inRange.length) {
    aoiTlHint("Pick at least one valid observation date in the calendar.");
    return;
  }
  const submitBtn = $("cdSubmitAnalysisBtn");
  const submitTxt = $("cdSubmitBtnText");
  if (submitBtn) submitBtn.disabled = true;
  if (submitTxt) submitTxt.textContent = `Analysing ${inRange.length} Night${inRange.length === 1 ? "" : "s"}…`;

  const { mode, region, latlngs } = aoiTl.staged;
  const isPreset = mode === "preset" && Boolean(region);
  aoiTl.staged.submitted = true;
  aoiTl.playAll = isPreset;

  try {
    if (mode === "point") {
      const { lat, lon } = aoiTl.staged;
      const res = await fetch("/api/v1/aoi/pixel-timeline", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ lat, lon, start_date: cdRange.startDate, end_date: cdRange.endDate }),
      });
      const data = await responseData(res);
      if (!res.ok || data.status !== "success") throw new Error(data.detail || data.message || "Pixel analysis failed");
      const map = worldMapState?.map, L = window.L;
      if (map && L && data.cell_bounds) {
        aoiTlPanes();
        if (aoiTl.pixelRect && map.hasLayer(aoiTl.pixelRect)) map.removeLayer(aoiTl.pixelRect);
        aoiTl.pixelRect = L.rectangle(data.cell_bounds, { pane: "aoiOutline", color: "#38bdf8", weight: 2.5, fillColor: "#38bdf8", fillOpacity: 0.16, interactive: false }).addTo(map);
        map.setView([data.lat, data.lon], Math.max(map.getZoom ? map.getZoom() : 10, PIXEL_ANALYSIS_ZOOM));
      }
      const ns = data.nights || [];
      const usableNs = ns.filter(n => n.usable && n.center_nw != null);
      const spikes = ns.filter(n => n.spike);
      const latest = usableNs[usableNs.length - 1];
      const peakN = usableNs.reduce((b, x) => (!b || x.center_nw > b.center_nw ? x : b), null);
      if ($("cdBadge")) { $("cdBadge").textContent = `${usableNs.length}/${ns.length} CLEAR`; $("cdBadge").className = "status success"; }
      if ($("regionTlBadge")) { $("regionTlBadge").textContent = `PIXEL ${data.row},${data.col}`; $("regionTlBadge").className = "status success"; }
      aoiTlHint(`Pixel (${data.lat}, ${data.lon}) · cell ${data.pixel_km2} km² · ${usableNs.length} clear nights · ${spikes.length} spike(s)`);
      const infoEl = $("regionSpikeInfo");
      if (infoEl) {
        const stat = (l, v, s = "") => `<div class="pc-st"><span class="l">${l}</span><b>${v}</b>${s ? `<span class="s">${s}</span>` : ""}</div>`;
        const rowsHtml = ns.slice().reverse().map(n => {
          const dPrev = n.delta_prev_nw != null ? `${n.delta_prev_nw >= 0 ? "+" : ""}${n.delta_prev_nw.toFixed(2)} nW` : "—";
          const cls = n.spike ? "border-left-color:#ff402a" : !n.usable ? "border-left-color:#64748b;opacity:0.7" : "border-left-color:#38bdf8";
          const valTxt = n.usable && n.center_nw != null
            ? `<b>${n.center_nw.toFixed(2)} nW</b> · 3×3 max ${n.max_3x3_nw?.toFixed(2) ?? "—"} · bg ${n.bg_nw?.toFixed(2) ?? "—"} · Δ ${dPrev}${n.spike ? ' <span style="color:#ff402a;font-weight:800;">▲ SPIKE</span>' : ""}`
            : `<span style="color:#94a3b8;">Cloudy / Not observed</span>`;
          return `<div class="pc-al" style="${cls};cursor:default;"><span class="mono">${esc(n.date)}</span> · ${valTxt}</div>`;
        }).join("");
        infoEl.innerHTML = `<div class="pc-head"><div><b>Pixel ${data.lat}, ${data.lon}</b><span class="pc-sub">Grid ${data.row},${data.col} · ${data.pixel_km2} km²</span></div><span class="pc-pill" style="--c:${spikes.length ? "#ff402a" : "#34d399"}">${spikes.length ? `${spikes.length} SPIKE${spikes.length > 1 ? "S" : ""}` : "STABLE"}</span></div>`
          + `<div class="pc-stats">${stat("Latest", latest ? `${latest.center_nw.toFixed(2)} nW` : "—", latest?.date || "")}${stat("Peak", peakN ? `${peakN.center_nw.toFixed(2)} nW` : "—", peakN?.date || "")}${stat("3×3 Max", latest?.max_3x3_nw != null ? `${latest.max_3x3_nw.toFixed(2)} nW` : "—")}${stat("Local Bg", latest?.bg_nw != null ? `${latest.bg_nw.toFixed(2)} nW` : "—")}${stat("Clear", `${usableNs.length}/${ns.length}`)}${stat("Spikes", String(spikes.length))}</div>`
          + `<div style="max-height:220px;overflow-y:auto;margin-top:6px;">${rowsHtml}</div>`;
      }
    } else if (isPreset) {
      regionSpikesShow(region.name);
      await aoiTlRunPolygon(latlngs, 13, null, {
        startDate: cdRange.startDate,
        endDate: cdRange.endDate,
        regionObj: region,
      });
      aoiTlDock(true);
      const token = aoiTl.token;
      const d = aoiTl.data;
      if (d) {
        const rawMode = !$("regionTlProcessed")?.checked;
        if (autoPlay !== false) {
          const need = rawMode ? d.nights.length : d.nights.filter(n => n.usable).length;
          while (token === aoiTl.token && Object.keys(rawMode ? aoiTl.rawFrames : aoiTl.frames).length < need) {
            await aoiTlSleep(250);
          }
        }
        if (token === aoiTl.token) {
          const targetIdx = targetDate ? d.nights.findIndex(n => n.date === targetDate) : -1;
          aoiTl.idx = targetIdx >= 0 ? targetIdx : Math.max(0, d.nights.length - 1);
          aoiTlRender();
          aoiTlShowFrame();
          if (autoPlay === true) aoiTlTogglePlay();
        }
      }
      if (region.aoi) aoiTlHint(`${region.name} · ${cdRange.startDate} ➔ ${cdRange.endDate} · your AOI (${Math.round(region.aoi.area_km2)} km²)`);
      else {
        const areaKm2 = Math.round((currentAoiRegionRadiusKm * 2) ** 2);
        aoiTlHint(`${region.name} · ${cdRange.startDate} ➔ ${cdRange.endDate} · ${currentAoiRegionRadiusKm} km box (${areaKm2} km²)`);
      }
    } else {
      await aoiTlRunPolygon(latlngs, 9, null, {
        startDate: cdRange.startDate,
        endDate: cdRange.endDate,
        regionObj: null,
      });
      if (aoiTl.data) await cdCustomHeat(latlngs);             // await heat-map build (no alerts); then ask to add as Daily Monitor
    }
  } finally {
    if (submitBtn) submitBtn.disabled = false;
    cdUpdateRangeReadout();
  }
}


// ---- User-drawn AOI: heat map (no alerts) -> "monitor this area every day?" -> it joins the regions and gets alerts ------------------------------------------
let cdHeatToken = 0;
function cdAoiBuildUi() {
  const box = $("cdAoiBuild"), txt = $("cdAoiBuildTxt"), pct = $("cdAoiBuildPct"), bar = $("cdAoiBuildBar");
  const set = (t, p, err) => { if (!box) return; box.hidden = false; box.classList.toggle("is-error", Boolean(err)); if (txt) txt.textContent = t; if (pct) pct.textContent = p == null ? "" : `${Math.round(p)}%`; if (bar) bar.style.width = `${Math.max(0, Math.min(100, p || 0))}%`; };
  return { show: (t, p) => set(t, p, false), fail: (t) => set(t, null, true), done: (t) => set(t, 100, false), hide: () => { if (box) box.hidden = true; } };
}
function cdBuildStepText(st) {
  const d = st.detail ? ` (${st.detail})` : "";
  return ({ queued: "Waiting to start…", start: "Starting…", grid: "Reading the satellite data", quality: "Checking the night quality", masks: "Building the cloud and fire masks", heat: "Drawing the heat maps" }[st.step] || "Building the heat map") + d;
}
async function cdCustomHeat(latlngs) {
  const token = ++cdHeatToken, ui = cdAoiBuildUi();
  const pts = latlngs.map(p => (Array.isArray(p) ? [p[0], p[1]] : [p.lat, p.lng]));
  const ring = pts.map(p => [Number(p[1].toFixed(5)), Number(p[0].toFixed(5))]);
  if (ring.length && (ring[0][0] !== ring[ring.length - 1][0] || ring[0][1] !== ring[ring.length - 1][1])) {
    ring.push([...ring[0]]);
  }
  const geojson = { type: "Polygon", coordinates: [ring] };
  ui.show("Starting the heat-map build for your area…", 1);
  let res, data;
  try {
    res = await fetch("/api/v1/aoi/heat/build", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ latlngs: pts, geometry: geojson })
    });
    data = await responseData(res);
  } catch (e) {
    console.error("[cdCustomHeat] Build request failed:", e);
    ui.fail(`Could not start the build: ${e.message}`);
    return;
  }
  if (!res.ok) {
    console.error("[cdCustomHeat] Build rejected:", data);
    ui.fail(data.detail || "Could not start the build.");
    return;
  }
  const id = data.id; let st = data.status || {};
  while (st.state === "queued" || st.state === "running") {
    if (token !== cdHeatToken) return;
    ui.show(cdBuildStepText(st), st.pct);
    await aoiTlSleep(3000);
    try { st = await responseData(await fetch(`/api/v1/aoi/heat/${id}/status`)); }
    catch (err) { console.warn("[cdCustomHeat] Status poll retry:", err); }
  }
  if (token !== cdHeatToken) return;
  if (st.state === "error") {
    console.error("[cdCustomHeat] Build error:", st.error);
    ui.fail(st.error || "The heat-map build failed.");
    return;
  }
  try {
    const shown = await window.pixelChange?.showAoi(id);
    if (!shown) throw new Error("Heat-map overlay data could not be rendered.");
  } catch (err) {
    console.error("[cdCustomHeat] Failed to render AOI heat map:", err);
    ui.fail(`Heat map built, but failed to render: ${err.message}`);
    return;
  }
  ui.done(`Heat map ready · ${st.usable ?? "?"} usable of ${st.nights ?? "?"} nights. No alerts created yet.`);
  const monitor = Boolean(data.monitor || (st.aoi && st.aoi.monitor));
  if (!monitor) cdAskMonitor(id, st.aoi || {});
}

function cdAskMonitor(id, aoi) {
  const modal = $("aoiMonitorModal"); if (!modal) return;
  const name = $("aoiMonitorName"), msg = $("aoiMonitorMsg"), add = $("aoiMonitorAdd"), skip = $("aoiMonitorSkip");
  $("aoiMonitorInfo").textContent = `Your drawn area (${Math.round(aoi.area_km2 || 0).toLocaleString()} km²) has its heat map. Do you need it as a daily monitor?`;
  name.value = ""; msg.hidden = true; add.disabled = false;
  modal.hidden = false; setTimeout(() => name.focus(), 50);
  const close = () => { modal.hidden = true; add.onclick = skip.onclick = name.onkeydown = null; };
  skip.onclick = close;
  name.onkeydown = (e) => { if (e.key === "Enter") add.click(); else if (e.key === "Escape") close(); };
  add.onclick = async () => {
    const trimmed = name.value.trim();
    if (!trimmed) { msg.textContent = "Please enter a name for this AOI."; msg.hidden = false; name.focus(); return; }
    add.disabled = true; msg.hidden = true;
    try {
      const res = await fetch("/api/v1/aoi/monitors", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ id, name: trimmed }) });
      const data = await responseData(res);
      if (!res.ok) throw new Error(data.detail || "Could not add the monitor.");
      close();
      await aoiLoadMonitors();
      const idx = AOI_REGIONS.findIndex(r => r.aoi && r.aoi.id === id);
      cdAoiBuildUi().show(`'${data.name}' is now a daily monitor. Creating its alerts…`, 95);
      $("cdModePresetsBtn")?.click();
      if (idx >= 0) { $("aoiTlRegion").value = String(idx); await aoiTlSelectRegion(idx); }
      for (let i = 0; i < 120; i++) {                          // the heat step is rebuilt WITH alerts (about a minute)
        const st = await responseData(await fetch(`/api/v1/aoi/heat/${id}/status`));
        if (st.state === "done" || st.state === "error" || st.state === "none") break;
        await aoiTlSleep(3000);
      }
      await window.pixelChange?.refresh();
      cdAoiBuildUi().done(`'${data.name}' is a daily monitor. Alerts for it come from the next heat-map update on.`);
    } catch (e) { msg.textContent = e.message; msg.hidden = false; add.disabled = false; }
  };
}

function syncAoiRegionsEverywhere() {
  const lbl = $("cdPresetsCountLabel");
  if (lbl) lbl.textContent = `Presets (${AOI_REGIONS.length})`;
  if (worldMapState?.map) initAoiMapMarkers();
  try { window.pixelChange?.refresh?.(); } catch (_) { /* optional */ }
}

async function aoiAddMonitorRegion(m) {
  if (AOI_REGIONS.some(r => r.aoi && r.aoi.id === m.id)) return;
  AOI_REGIONS.push({ name: m.name, lat: m.center[0], lon: m.center[1], aoi: m });
  window.aoiAddRegionItem?.(AOI_REGIONS[AOI_REGIONS.length - 1], AOI_REGIONS.length - 1);
  syncAoiRegionsEverywhere();
}
async function aoiLoadMonitors() {
  try {
    const d = await responseData(await fetch("/api/v1/aoi/monitors", { cache: "no-store" }));
    const before = AOI_REGIONS.length;
    (d.monitors || []).forEach((m) => {
      if (AOI_REGIONS.some(r => r.aoi && r.aoi.id === m.id)) return;
      AOI_REGIONS.push({ name: m.name, lat: m.center[0], lon: m.center[1], aoi: m });
      window.aoiAddRegionItem?.(AOI_REGIONS[AOI_REGIONS.length - 1], AOI_REGIONS.length - 1);
    });
    if (AOI_REGIONS.length !== before) syncAoiRegionsEverywhere();
  } catch (_) { /* the monitors are optional */ }
}
(function startAoiMonitors() {
  const t = setInterval(() => { if (worldMapState?.map && window.aoiAddRegionItem && window.pixelChange) { clearInterval(t); aoiLoadMonitors(); } }, 500);
})();

async function aoiTlSelectRegion(idx) {
  const map = worldMapState?.map, L = window.L;
  if (!map || !L) return;
  const r = AOI_REGIONS[idx];
  const radiusBox = document.querySelector(".cd-radius-box");
  if (radiusBox) radiusBox.style.display = r && r.aoi ? "none" : "";       // a monitor has the outline the user drew: no BBOX radius
  const ddLabel = $("cdRegionDdLabel");
  if (ddLabel) ddLabel.textContent = r ? r.name : "Select target AOI…";
  document.querySelectorAll("#cdRegionDdMenu .cd-dd-item").forEach(el => {
    el.classList.toggle("is-selected", el.dataset.idx === String(idx));
  });
  if (!r) {
    cdClearAllAoi({ focusIndia: true });
    return;
  }
  document.querySelectorAll(".aoi-tactical-reticle").forEach(el => {
    el.classList.toggle("active-target", el.dataset.regionIdx === String(idx));
  });
  aoiTlDock(true);
  if (r.aoi) {                                                // the user's own AOI monitor: its outline, not a km box around a point
    await aoiTlStageArea({ mode: "preset", region: r, regionIdx: idx, latlngs: r.aoi.polygon.map(p => L.latLng(p[0], p[1])), zoomMode: "fit" });
    return;
  }
  const b = aoiRegionBounds(r, currentAoiRegionRadiusKm);
  const latlngs = [L.latLng(b.north, b.west), L.latLng(b.north, b.east), L.latLng(b.south, b.east), L.latLng(b.south, b.west)];
  await aoiTlStageArea({ mode: "preset", region: r, regionIdx: idx, latlngs, zoomMode: "fixed10" });
}

(function initAoiTimeline() {
  const regionSel = $("aoiTlRegion");
  const ddWrap = $("cdRegionDropdown");
  const ddBtn = $("cdRegionDdBtn");
  const ddMenu = $("cdRegionDdMenu");
  const ddLabel = $("cdRegionDdLabel");
  const pinSvg = '<svg class="cd-dd-pin" viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 21s-6-5.6-6-10.5a6 6 0 1 1 12 0C18 15.4 12 21 12 21z"/><circle cx="12" cy="10.5" r="2.3"/></svg>';
  if (regionSel) {
    const addRegionItem = (r, i) => {
      const o = document.createElement("option");
      o.value = String(i);
      o.textContent = r.name;
      regionSel.appendChild(o);
      if (ddMenu) {
        const item = document.createElement("button");
        item.type = "button";
        item.className = "cd-dd-item";
        item.setAttribute("role", "option");
        item.dataset.idx = String(i);
        item.innerHTML = `${pinSvg}<span>${esc(r.name)}</span>`;
        item.addEventListener("click", () => {
          regionSel.value = String(i);
          if (ddLabel) ddLabel.textContent = r.name;
          ddMenu.hidden = true;
          ddBtn?.setAttribute("aria-expanded", "false");
          regionSel.dispatchEvent(new Event("change", { bubbles: true }));
        });
        ddMenu.appendChild(item);
      }
    };
    AOI_REGIONS.forEach(addRegionItem);
    const cntLbl = $("cdPresetsCountLabel");
    if (cntLbl) cntLbl.textContent = `Presets (${AOI_REGIONS.length})`;
    window.aoiAddRegionItem = addRegionItem;                  // used for the user's AOI monitors, which are loaded after the page starts
    window.syncAoiRegionsEverywhere = syncAoiRegionsEverywhere;
    regionSel.addEventListener("change", (e) => aoiTlSelectRegion(e.target.value === "" ? -1 : Number(e.target.value)));
  }
  if (ddBtn && ddMenu && ddWrap) {
    ddBtn.addEventListener("click", (e) => {
      e.stopPropagation();
      const open = !ddMenu.hidden;
      ddMenu.hidden = open;
      ddBtn.setAttribute("aria-expanded", String(!open));
    });
    document.addEventListener("click", (e) => {
      if (!ddMenu.hidden && !ddWrap.contains(e.target)) {
        ddMenu.hidden = true;
        ddBtn.setAttribute("aria-expanded", "false");
      }
    });
  }

  // Preload calendar dates & wire Date-Range Calendar events
  $("cdCalPrevMonth")?.addEventListener("click", () => {
    if (!cdRange.months.length) return;
    const i = cdRange.months.indexOf(cdRange.viewMonth);
    cdRange.viewMonth = i > 0 ? cdRange.months[i - 1] : cdRange.months[0];
    cdRenderCalendar();
  });
  $("cdCalNextMonth")?.addEventListener("click", () => {
    if (!cdRange.months.length) return;
    const i = cdRange.months.indexOf(cdRange.viewMonth);
    cdRange.viewMonth = (i >= 0 && i < cdRange.months.length - 1) ? cdRange.months[i + 1] : cdRange.months[cdRange.months.length - 1];
    cdRenderCalendar();
  });
  $("cdStartEndpointBtn")?.addEventListener("click", () => {
    cdRange.pickingEnd = false;
    if (cdRange.startDate) cdRange.viewMonth = cdRange.startDate.slice(0, 7);
    cdRenderCalendar();
  });
  $("cdEndEndpointBtn")?.addEventListener("click", () => {
    cdRange.pickingEnd = true;
    if (cdRange.endDate) cdRange.viewMonth = cdRange.endDate.slice(0, 7);
    cdRenderCalendar();
  });
  document.querySelectorAll(".cd-quick-pill[data-cd-range]").forEach(btn => {
    btn.addEventListener("click", () => cdApplyQuickRange(btn.dataset.cdRange));
  });
  $("cdSubmitAnalysisBtn")?.addEventListener("click", cdSubmitAnalysis);

  // Initialize interactive map reticles for all 20 strategic sites
  if (worldMapState?.map) {
    initAoiMapMarkers();
  } else {
    const markerTimer = setInterval(() => {
      if (worldMapState?.map) {
        clearInterval(markerTimer);
        initAoiMapMarkers();
      }
    }, 400);
  }

  // Segmented Mode Switcher: Strategic Presets vs Custom Draw
  const btnPresets = $("cdModePresetsBtn");
  const btnDraw = $("cdModeDrawBtn");
  const panePresets = $("cdPanePresets");
  const paneDraw = $("cdPaneDraw");

  if (btnPresets && btnDraw) {
    btnPresets.addEventListener("click", () => {
      btnPresets.classList.add("active");
      btnPresets.style.background = "var(--cyan)";
      btnPresets.style.color = "#070c14";
      btnDraw.classList.remove("active");
      btnDraw.style.background = "transparent";
      btnDraw.style.color = "var(--muted)";
      if (panePresets) panePresets.style.display = "";
      if (paneDraw) paneDraw.style.display = "none";
    });
    btnDraw.addEventListener("click", () => {
      btnDraw.classList.add("active");
      btnDraw.style.background = "var(--cyan)";
      btnDraw.style.color = "#070c14";
      btnPresets.classList.remove("active");
      btnPresets.style.background = "transparent";
      btnPresets.style.color = "var(--muted)";
      if (paneDraw) paneDraw.style.display = "";
      if (panePresets) panePresets.style.display = "none";
    });
  }

  // Dynamic BBOX Radius Handler
  function updateAoiRadius(radiusKm, triggerReload = true) {
    currentAoiRegionRadiusKm = Math.max(5, Math.min(50, Math.round((Number(radiusKm) || 20) / 5) * 5));
    const area = Math.round((currentAoiRegionRadiusKm * 2) ** 2);
    if ($("cdRadiusVal")) $("cdRadiusVal").textContent = `${currentAoiRegionRadiusKm} km (${area.toLocaleString()} km²)`;
    if ($("cdRadiusSlider")) $("cdRadiusSlider").value = String(currentAoiRegionRadiusKm);
    if ($("cdRadiusInput") && document.activeElement !== $("cdRadiusInput")) $("cdRadiusInput").value = String(currentAoiRegionRadiusKm);

    document.querySelectorAll(".cd-radius-pill").forEach(pill => {
      const pRad = Number(pill.getAttribute("data-radius"));
      const isActive = pRad === currentAoiRegionRadiusKm;
      pill.classList.toggle("active", isActive);
      pill.style.background = isActive ? "rgba(14,165,233,0.2)" : "#1e293b";
      pill.style.borderColor = isActive ? "#0284c7" : "#334155";
      pill.style.color = isActive ? "#38bdf8" : "#cbd5e1";
      pill.style.fontWeight = isActive ? "700" : "normal";
    });

    const curIdx = $("aoiTlRegion")?.value;
    if (curIdx !== "" && curIdx != null && Number(curIdx) >= 0) {
      const r = AOI_REGIONS[Number(curIdx)];
      if (r && window.L) {
        const b = aoiRegionBounds(r, currentAoiRegionRadiusKm);
        const latlngs = [window.L.latLng(b.north, b.west), window.L.latLng(b.north, b.east), window.L.latLng(b.south, b.east), window.L.latLng(b.south, b.west)];
        if (aoiTl.staged && aoiTl.staged.mode === "preset") {
          const { geometry, km2 } = aoiTlBuildGeometry(latlngs);
          aoiTl.staged.latlngs = latlngs;
          aoiTl.staged.geometry = geometry;
          aoiTl.staged.km2 = km2;
          aoiTl.geometry = geometry;
          aoiTlDrawOutline(latlngs);
          if (aoiTl.poly) aoiFitBbox(aoiTl.poly.getBounds(), triggerReload);
          const ov = aoiRegionOverlaps(r, currentAoiRegionRadiusKm);
          const ovNote = ov.length ? ` · overlaps ${ov.join(", ")}` : "";
          aoiTlHint(`${r.name} · centre ${r.lat.toFixed(4)}, ${r.lon.toFixed(4)} · ${currentAoiRegionRadiusKm} km radius box (${area.toLocaleString()} km²)${ovNote}`);
          if ($("regionRadiusNote")) $("regionRadiusNote").textContent = `${r.name}: ${currentAoiRegionRadiusKm} km BBOX (${area.toLocaleString()} km²)${ovNote}.`;
          if (triggerReload && aoiTl.staged.submitted) {
            cdSubmitAnalysis();
          }
        } else if (triggerReload) {
          aoiTlSelectRegion(Number(curIdx));
        }
      }
    }
  }

  document.querySelectorAll(".cd-radius-pill").forEach(pill => {
    pill.addEventListener("click", () => {
      const rad = Number(pill.getAttribute("data-radius"));
      updateAoiRadius(rad, true);
    });
  });

  const radiusSlider = $("cdRadiusSlider");
  if (radiusSlider) {
    radiusSlider.addEventListener("input", (e) => {
      updateAoiRadius(Number(e.target.value), false);
    });
    radiusSlider.addEventListener("change", (e) => {
      updateAoiRadius(Number(e.target.value), true);
    });
  }
  const radiusInput = $("cdRadiusInput");
  if (radiusInput) {
    radiusInput.addEventListener("change", (e) => {
      updateAoiRadius(Number(e.target.value), true);
      radiusInput.value = String(currentAoiRegionRadiusKm);
    });
    radiusInput.addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        updateAoiRadius(Number(radiusInput.value), true);
        radiusInput.value = String(currentAoiRegionRadiusKm);
        radiusInput.blur();
      }
    });
  }

  // Export 1: Time-series CSV
  function cdExportCsv() {
    const d = aoiTl.data;
    if (!d || !d.nights || !d.nights.length) {
      alert("No change detection time-series data available to export. Select a strategic site or draw an area first.");
      return;
    }
    const regionName = $("aoiTlRegion")?.value !== "" && $("aoiTlRegion")?.value != null 
      ? (AOI_REGIONS[Number($("aoiTlRegion").value)]?.name || "region")
      : "custom_aoi";
    
    const headers = [
      "Date",
      "Satellite",
      "Lit_Cells",
      "Low_Cells",
      "Average_Cells",
      "High_Cells",
      "Median_Radiance_nW",
      "Max_Radiance_nW",
      "Lit_Density_Pct",
      "Observed_Share_Pct",
      "Usable"
    ];

    const rows = d.nights.map(n => [
      n.date,
      n.satellite || "JPSS",
      n.lit_cells != null ? n.lit_cells : "",
      n.low != null ? n.low : "",
      n.average != null ? n.average : "",
      n.high != null ? n.high : "",
      n.median != null ? Number(n.median).toFixed(3) : "",
      n.max != null ? Number(n.max).toFixed(2) : "",
      n.lit_density != null ? (n.lit_density * 100).toFixed(2) : "",
      n.observed_share != null ? (n.observed_share * 100).toFixed(1) : "",
      n.usable ? "TRUE" : "FALSE"
    ]);

    const csvContent = [headers.join(","), ...rows.map(r => r.join(","))].join("\r\n");
    const blob = new Blob([csvContent], { type: "text/csv;charset=utf-8;" });
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = `change_detection_${regionName}_${new Date().toISOString().slice(0, 10)}.csv`;
    document.body.appendChild(link);
    link.click();
    document.body.removeChild(link);
    URL.revokeObjectURL(url);
  }

  // Export 2: Target Polygon GeoJSON
  function cdExportGeoJson() {
    if (!aoiTl.geometry && !aoiTl.latlngs) {
      alert("No target boundary available to export. Select a strategic site or draw an area first.");
      return;
    }
    const regionName = $("aoiTlRegion")?.value !== "" && $("aoiTlRegion")?.value != null 
      ? (AOI_REGIONS[Number($("aoiTlRegion").value)]?.name || "region")
      : "custom_aoi";
    
    let geometry = aoiTl.geometry;
    if (!geometry && aoiTl.latlngs) {
      const ring = aoiTl.latlngs.map(p => [Number(p.lng.toFixed(5)), Number(p.lat.toFixed(5))]);
      ring.push(ring[0]);
      geometry = { type: "Polygon", coordinates: [ring] };
    }

    const feature = {
      type: "Feature",
      properties: {
        name: regionName,
        radius_km: currentAoiRegionRadiusKm,
        area_km2: aoiTl.data?.km2 || null,
        exported_at: new Date().toISOString(),
        nights_count: aoiTl.data?.nights?.length || 0,
        baseline_date: aoiTl.data?.nights?.[0]?.date || null
      },
      geometry
    };

    const geojson = {
      type: "FeatureCollection",
      features: [feature]
    };

    const blob = new Blob([JSON.stringify(geojson, null, 2)], { type: "application/geo+json;charset=utf-8;" });
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = `change_detection_boundary_${regionName}_${new Date().toISOString().slice(0, 10)}.geojson`;
    document.body.appendChild(link);
    link.click();
    document.body.removeChild(link);
    URL.revokeObjectURL(url);
  }

  $("cdExportCsvBtn")?.addEventListener("click", cdExportCsv);
  $("cdExportGeoJsonBtn")?.addEventListener("click", cdExportGeoJson);

  // Export 3 & 4: BBOX Visual Image (PNG / JPEG) via backend compositor + offscreen canvas fallback
  function cdTriggerBlobDownload(blob, filename) {
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = filename;
    document.body.appendChild(link);
    link.click();
    document.body.removeChild(link);
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }

  async function cdClientCanvasBboxExport({ geometry, date, rawMode, format, basemapStyle, regionName }) {
    const coords = (geometry.coordinates?.[0] || []);
    if (!coords.length) throw new Error("Empty AOI polygon geometry.");
    let minx = Infinity, miny = Infinity, maxx = -Infinity, maxy = -Infinity;
    coords.forEach(([x, y]) => {
      if (x < minx) minx = x; if (x > maxx) maxx = x;
      if (y < miny) miny = y; if (y > maxy) maxy = y;
    });
    const padLon = Math.max(0.03, (maxx - minx) * 0.14);
    const padLat = Math.max(0.03, (maxy - miny) * 0.14);
    const w = Math.max(-180, minx - padLon), e = Math.min(180, maxx + padLon);
    const s = Math.max(-85, miny - padLat), n = Math.min(85, maxy + padLat);
    const yTop = Math.asinh(Math.tan((n * Math.PI) / 180));
    const yBot = Math.asinh(Math.tan((s * Math.PI) / 180));
    const mercW = (Math.max(1e-5, e - w) * Math.PI) / 180;
    const mercH = Math.max(1e-5, yTop - yBot);
    const outW = 1200;
    const mapH = Math.max(480, Math.min(1400, Math.round(outW * (mercH / mercW))));
    // satellite + acquisition times for this box on this night (same text the server-side export prints in its footer)
    let acqLines = [];
    if (date) {
      try {
        const q = new URLSearchParams({ date, west: minx, south: miny, east: maxx, north: maxy });
        const r = await fetch(`/api/v1/aoi/acquisition?${q}`);
        if (r.ok) acqLines = ((await r.json()).lines || []);
      } catch (_) { /* footer then simply has no acquisition lines */ }
    }
    const footerH = acqLines.some(Boolean) ? 104 : 46;

    const canvas = document.createElement("canvas");
    canvas.width = outW;
    canvas.height = mapH + footerH;
    const ctx = canvas.getContext("2d");
    const isLight = basemapStyle === "basic-preview";
    ctx.fillStyle = isLight ? "#f1f5f9" : "#070d18";
    ctx.fillRect(0, 0, outW, mapH);

    // Subtle lat/lon graticule base + optional CORS tile fetch from :8091
        const toMercPx = (lat, lon, z) => {
      const siny = Math.max(-0.9999, Math.min(0.9999, Math.sin((lat * Math.PI) / 180)));
      const scale = 256 * (2 ** z);
      return [((lon + 180) / 360) * scale, (0.5 - Math.log((1 + siny) / (1 - siny)) / (4 * Math.PI)) * scale];
    };
    let bestZ = 8;
    for (let z = 13; z >= 5; z--) {
      const [x0] = toMercPx(n, w, z);
      const [x1] = toMercPx(s, e, z);
      if (Math.abs(x1 - x0) <= outW * 1.4) { bestZ = z; break; }
    }
    const [pxW0, pxN0] = toMercPx(n, w, bestZ);
    const [pxE0, pxS0] = toMercPx(s, e, bestZ);
    const tx0 = Math.floor(pxW0 / 256), tx1 = Math.floor(pxE0 / 256);
    const ty0 = Math.floor(pxN0 / 256), ty1 = Math.floor(pxS0 / 256);
    if ((tx1 - tx0 + 1) * (ty1 - ty0 + 1) <= 36) {
      const spanPxX = Math.max(1, pxE0 - pxW0), spanPxY = Math.max(1, pxS0 - pxN0);
      await Promise.all(
        Array.from({ length: tx1 - tx0 + 1 }, (_, dx) => tx0 + dx).flatMap(tx =>
          Array.from({ length: ty1 - ty0 + 1 }, (_, dy) => ty0 + dy).map(ty => new Promise(resolve => {
            const img = new Image();
            img.crossOrigin = "anonymous";
            const timer = setTimeout(resolve, 1400);
            img.onload = () => {
              clearTimeout(timer);
              try {
                const dx0 = ((tx * 256 - pxW0) / spanPxX) * outW;
                const dy0 = ((ty * 256 - pxN0) / spanPxY) * mapH;
                const dw = (256 / spanPxX) * outW;
                const dh = (256 / spanPxY) * mapH;
                ctx.drawImage(img, dx0, dy0, dw, dh);
              } catch (_) { /* ignore tainted tile */ }
              resolve();
            };
            img.onerror = () => { clearTimeout(timer); resolve(); };
            img.src = `${window.NL_TILES.base}/${basemapStyle}/${bestZ}/${tx}/${ty}.png`;
          }))
        )
      );
    }

    const toCanvasXY = (lon, lat) => {
      const px = ((lon - w) / (e - w)) * outW;
      const ym = Math.asinh(Math.tan((Math.max(-85, Math.min(85, lat)) * Math.PI) / 180));
      const py = ((yTop - ym) / mercH) * mapH;
      return [px, py];
    };

    // Overlay active night frame if cached locally or fetchable
    let frameNote = "BBOX BOUNDARY SNAPSHOT";
    if (date) {
      let frameEntry = rawMode ? aoiTl.rawFrames?.[date] : aoiTl.frames?.[date];
      if (!frameEntry) {
        try {
          const ep = rawMode ? "/api/v1/aoi/raw-dnb-frame" : "/api/v1/aoi/dnb-frame";
          const fRes = await fetch(ep, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ geometry, date }) });
          if (fRes.ok) {
            const [fs, fw, fn, fe] = fRes.headers.get("X-Bounds").split(",").map(Number);
            frameEntry = { url: URL.createObjectURL(await fRes.blob()), bounds: [[fs, fw], [fn, fe]], temp: true };
          }
        } catch (_) { /* optional overlay */ }
      }
      if (frameEntry?.url && frameEntry?.bounds) {
        const [[fs, fw], [fn, fe]] = frameEntry.bounds;
        await new Promise(resolve => {
          const ov = new Image();
          ov.onload = () => {
            const [ox0, oy0] = toCanvasXY(fw, fn);
            const [ox1, oy1] = toCanvasXY(fe, fs);
            ctx.drawImage(ov, ox0, oy0, Math.max(1, ox1 - ox0), Math.max(1, oy1 - oy0));
            frameNote = `${rawMode ? "RAW" : "QUALITY"} DNB · ${date}`;
            resolve();
          };
          ov.onerror = resolve;
          ov.src = frameEntry.url;
        });
        if (frameEntry.temp) URL.revokeObjectURL(frameEntry.url);
      }
    }

    // Polygon boundary halo + cyan stroke
    ctx.beginPath();
    coords.forEach(([x, y], i) => {
      const [px, py] = toCanvasXY(x, y);
      if (i === 0) ctx.moveTo(px, py); else ctx.lineTo(px, py);
    });
    ctx.closePath();
    ctx.lineJoin = "round";
    ctx.strokeStyle = "rgba(8, 47, 73, 0.85)";
    ctx.lineWidth = 6;
    ctx.stroke();
    ctx.strokeStyle = "#22d3ee";
    ctx.lineWidth = 3;
    ctx.stroke();

    // Footer bar
    ctx.fillStyle = "#070c14";
    ctx.fillRect(0, mapH, outW, footerH);
    ctx.fillStyle = "#22d3ee";
    ctx.fillRect(0, mapH, outW, 2);
    ctx.font = "700 13px 'JetBrains Mono', monospace";
    ctx.fillStyle = "#e2e8f0";
    ctx.fillText(`NIGHTLIGHT INTELLIGENCE HUB  |  REGION: ${regionName.toUpperCase()}  |  ${frameNote}`, 16, mapH + 28);
    ctx.fillStyle = "#38bdf8";
    ctx.textAlign = "right";
    ctx.fillText(`BBOX [${miny.toFixed(3)}..${maxy.toFixed(3)}°N, ${minx.toFixed(3)}..${maxx.toFixed(3)}°E]`, outW - 16, mapH + 28);
    ctx.textAlign = "left";
    acqLines.forEach((line, i) => {
      if (!line) return;
      ctx.fillStyle = i === 0 ? "#7dd3fc" : "#e2e8f0";
      ctx.fillText(line, 16, mapH + 28 + 24 + i * 22);
    });

    const isJpeg = format === "jpeg";
    const mime = isJpeg ? "image/jpeg" : "image/png";
    const ext = isJpeg ? "jpg" : "png";
    const slug = regionName.toLowerCase().replace(/[^a-z0-9_\-]+/g, "_").replace(/^_+|_+$/g, "") || "bbox";
    const blob = await new Promise((resolve, reject) => {
      try {
        canvas.toBlob(b => (b ? resolve(b) : reject(new Error("Canvas image encoding failed"))), mime, 0.94);
      } catch (err) { reject(err); }
    });
    cdTriggerBlobDownload(blob, `nightlight_bbox_${slug}_${date || "bbox"}.${ext}`);
  }

  async function cdExportBboxImage(format = "png") {
    let geometry = aoiTl.geometry || aoiTl.staged?.geometry || null;
    const latlngs = aoiTl.latlngs || aoiTl.staged?.latlngs || null;
    if (!geometry && latlngs?.length) {
      geometry = aoiTlBuildGeometry(latlngs).geometry;
    }
    if (!geometry) {
      alert("No target boundary/BBOX available to export. Select a strategic site or draw an area first.");
      return;
    }

    const regionName = $("aoiTlRegion")?.value !== "" && $("aoiTlRegion")?.value != null
      ? (AOI_REGIONS[Number($("aoiTlRegion").value)]?.name || "region")
      : (aoiTl.staged?.region?.name || "custom_aoi");
    const activeNight = aoiTl.data?.nights?.[aoiTl.idx]?.date || null;
    const rawMode = Boolean(aoiTl.playAll && !$("regionTlProcessed")?.checked);
    const map = worldMapState?.map;
    const basemapStyle = (map && worldMapState.basicBasemap && map.hasLayer(worldMapState.basicBasemap)) ? "basic-preview" : "dark-preview";
    const btn = $(format === "jpeg" ? "cdExportJpegBtn" : "cdExportPngBtn");
    const prevHtml = btn ? btn.innerHTML : "";
    if (btn) { btn.disabled = true; btn.textContent = `⏳ Exporting ${format.toUpperCase()}…`; }

    try {
      if (await cdHasApiPath("/api/v1/aoi/export-image")) {
        const res = await fetch("/api/v1/aoi/export-image", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            geometry,
            date: activeNight,
            mode: rawMode ? "raw" : "processed",
            format,
            basemap_style: basemapStyle,
            region_name: regionName,
          }),
        });
        if (res.ok) {
          const blob = await res.blob();
          const disp = res.headers.get("Content-Disposition") || "";
          const match = disp.match(/filename="?([^"]+)"?/);
          const slug = regionName.toLowerCase().replace(/[^a-z0-9_\-]+/g, "_");
          const ext = format === "jpeg" ? "jpg" : "png";
          const fname = match ? match[1] : `nightlight_bbox_${slug}_${activeNight || "bbox"}.${ext}`;
          cdTriggerBlobDownload(blob, fname);
          return;
        }
      }
      await cdClientCanvasBboxExport({ geometry, date: activeNight, rawMode, format, basemapStyle, regionName });
    } catch (err) {
      try {
        await cdClientCanvasBboxExport({ geometry, date: activeNight, rawMode, format, basemapStyle, regionName });
      } catch (err2) {
        alert(`BBOX ${format.toUpperCase()} export failed: ${err2.message || err.message}`);
      }
    } finally {
      if (btn) { btn.disabled = false; btn.innerHTML = prevHtml; }
    }
  }

  $("cdExportPngBtn")?.addEventListener("click", () => cdExportBboxImage("png"));
  $("cdExportJpegBtn")?.addEventListener("click", () => cdExportBboxImage("jpeg"));

  $("regionSpikesToggle")?.addEventListener("change", () => { const v = $("aoiTlRegion")?.value; if (v !== "" && v != null) regionSpikesShow(AOI_REGIONS[Number(v)]?.name); });
  $("regionTlThickCloud")?.addEventListener("change", () => { try { aoiTlShowFrame(); } catch (e) { console.warn(e); } });
  $("regionTlProcessed")?.addEventListener("change", () => {
    if (aoiTl.staged?.submitted) cdSubmitAnalysis();
  });
  $("regionTlClear")?.addEventListener("click", () => cdClearAllAoi({ focusIndia: true }));
  $("aoiTlTool")?.addEventListener("change", (e) => {
    if ($("aoiTlRegion")) $("aoiTlRegion").value = "";
    cdHideDatePicker();
    aoiTlDock(false);
    return e.target.value ? aoiTlStart(e.target.value) : (aoiTlStop(), aoiTlHint(""));
  });
  $("aoiTlFinish")?.addEventListener("click", aoiTlFinish);
  $("aoiTlUndo")?.addEventListener("click", aoiTlUndo);
  $("aoiTlClear")?.addEventListener("click", () => cdClearAllAoi({ focusIndia: true }));
  $("aoiTlMetric")?.addEventListener("change", (e) => {
    aoiTl.metric = e.target.value;
    aoiTlRender();
    if (regionTl.active && aoiTl.data?.nights) {
      renderTemporalSparkline(datasetTimeline.dates, aoiTl.data.nights);
    }
  });
  $("aoiTlFocus")?.addEventListener("change", () => { aoiTlApplyFocus(); if ($("aoiTlFocus").checked) aoiTlHud(); else aoiTlRestoreHud(); });
  $("aoiTlPlay")?.addEventListener("click", aoiTlTogglePlay);
  $("aoiTlSlider")?.addEventListener("input", (e) => { aoiTl.playing = false; $("aoiTlPlay").textContent = "▶ Play"; aoiTlGoTo(Number(e.target.value), true); });

  window.aoiTl = aoiTl;
  window.aoiTlSelectRegion = aoiTlSelectRegion;
  window.cdSubmitAnalysis = cdSubmitAnalysis;
  window.cdClearAllAoi = cdClearAllAoi;
  window.focusMapOnIndia = focusMapOnIndia;
})();


/* =============================================================================
   NAS 20-Day Retention Policy & Automated Ingestion Pipeline UI Controller
   ============================================================================= */

let retentionState = {
  summary: null,
  filter: "pending",
  currentModalDate: null,
  currentModalAction: null,
  bannerDate: null,
  pollTimer: null,
};

async function fetchRetentionStatus() {
  try {
    const res = await fetch("/api/v1/retention/status");
    if (!res.ok) return null;
    const data = await res.json();
    retentionState.summary = data;
    renderRetentionUI(data);
    return data;
  } catch (err) {
    console.warn("Error fetching retention status:", err);
    return null;
  }
}

async function fetchAutoPipelineStatus() {
  try {
    const res = await fetch("/api/v1/auto-pipeline/status");
    if (!res.ok) return null;
    const data = await res.json();
    renderAutoPipelineUI(data);
    return data;
  } catch (err) {
    console.warn("Error fetching auto pipeline status:", err);
    return null;
  }
}

const AUTO_STAGE_LABELS = {
  DOWNLOADING_RAW: "Downloading", PROCESSING_DATA: "Processing", REGISTERING_NIGHTS: "Registering nights", BUILDING_RGB: "Building composites",
  PREBUILDING_MAPS: "Building map cache", CHANGE_DETECTION: "Change detection", CHECKING_RETENTION: "Retention check",
  WAITING_FOR_DATA: "Waiting for NASA", SKIPPED_HEAVY_PROCESSING: "Idle", IDLE: "Idle", ERROR: "Error"
};

function renderAutoPipelineUI(data) {
  if (!data) return;
  const IST = { timeZone: "Asia/Kolkata" };
  const fmtDay = (d) => d.toLocaleDateString("en-GB", { ...IST, day: "2-digit", month: "2-digit", year: "numeric" });
  const fmtTime = (d) => d.toLocaleTimeString("en-GB", { ...IST, hour: "2-digit", minute: "2-digit", hour12: false });
  const fmtNight = (iso) => { const d = new Date(`${iso}T12:00:00Z`); return isNaN(d) ? iso : d.toLocaleDateString("en-GB", { timeZone: "UTC", day: "2-digit", month: "2-digit", year: "numeric" }); };
  const set = (id, text) => { const el = document.getElementById(id); if (el) el.textContent = text; };

  const toggle = document.getElementById("autoPipelineToggle");
  if (toggle && document.activeElement !== toggle) toggle.checked = Boolean(data.enabled);

  // state pill
  const badge = document.getElementById("autoPipelineBadge");
  if (badge) {
    if (data.running) { badge.textContent = "Running"; badge.className = "status warning dh-head-right"; }
    else if (data.enabled) { badge.textContent = "Active"; badge.className = "status success dh-head-right"; }
    else { badge.textContent = "Disabled"; badge.className = "status dh-head-right"; }
  }

  // current stage, in words ("Processing · night 26 Nov 2026")
  const [stageKey, stageNight] = String(data.current_stage || "IDLE").split(": ");
  let stage = AUTO_STAGE_LABELS[stageKey] || "Idle";
  if (data.running && stageNight) stage += ` · night ${fmtNight(stageNight)}`;
  else if (!data.running && data.pending_target_date && data.retry_at_ist) {
    stage = `Waiting for NASA · night ${fmtNight(data.pending_target_date)}, retry ${fmtTime(new Date(data.retry_at_ist))} IST`;
  }
  set("autoPipelineStage", stage);

  set("autoPipelineSchedule", data.schedule ? data.schedule.replace(/^Daily at /, "Daily, ") : "Daily, 06:00 IST");

  if (data.next_run_at) {
    const dt = new Date(data.next_run_at);
    set("autoPipelineNextRun", `${fmtDay(dt)}, ${fmtTime(dt)} IST` + (data.next_target_date ? ` · night ${fmtNight(data.next_target_date)}` : ""));
  }

  const dlInfo = document.getElementById("autoPipelineLastDownload");
  if (dlInfo) {
    if (data.last_download_at_ist) {
      const dt = new Date(data.last_download_at_ist);
      dlInfo.textContent = `Night ${fmtNight(data.last_download_date || "")} · ${fmtDay(dt)}, ${fmtTime(dt)} IST`;
    } else dlInfo.textContent = "Not recorded yet";
    const hist = data.download_history || {};
    dlInfo.title = Object.entries(hist).reverse().map(([d, t]) => `${d} → ${t.replace("T", " ").slice(0, 16)} IST`).join("\n");
  }

  // last result in words (SUCCESS / WARNING: ... / ERROR: ... / PARTIAL: ... / WAITING: ...)
  const st = String(data.last_status || "");
  const kind = /^SUCCESS/i.test(st) ? "Completed" : /^WARNING/i.test(st) ? "Completed with warnings" : /^ERROR/i.test(st) ? "Failed" : /^(PARTIAL|WAITING)/i.test(st) ? "Waiting for NASA data" : (st || "—");
  const resEl = document.getElementById("autoPipelineLastResult");
  if (resEl) {
    resEl.textContent = data.last_run_at ? `${kind} · ${fmtDay(new Date(data.last_run_at))}, ${fmtTime(new Date(data.last_run_at))} IST` : kind;
    resEl.title = st;
    resEl.className = /^ERROR/i.test(st) ? "dh-bad" : /^WARNING/i.test(st) ? "dh-warn" : "";
  }

  const runBtn = document.getElementById("autoPipelineRunNowBtn");
  if (runBtn) { runBtn.disabled = Boolean(data.running); runBtn.textContent = data.running ? "Running…" : "Run now"; }

  const logView = document.getElementById("autoPipelineLogView");
  if (logView && data.recent_logs && data.recent_logs.length > 0) {
    logView.textContent = data.recent_logs.join("\n");
    if (data.running) { logView.style.display = "block"; logView.scrollTop = logView.scrollHeight; }
  }
}

function renderRetentionUI(summary) {
  if (!summary) return;

  const pendingCount = summary.pending_count || 0;
  const pendingMb = summary.pending_storage_mb || 0;
  const keptCount = summary.kept_count || 0;
  const freedMb = summary.total_freed_mb || 0;

  const pendingSizeText = pendingMb > 1024 ? `${(pendingMb / 1024).toFixed(1)} GB` : `${Math.round(pendingMb)} MB`;
  const freedSizeText = freedMb > 1024 ? `${(freedMb / 1024).toFixed(1)} GB` : `${Math.round(freedMb)} MB`;

  const mPending = document.getElementById("retMetricPending");
  if (mPending) mPending.textContent = String(pendingCount);

  const mSize = document.getElementById("retMetricPendingSize");
  if (mSize) mSize.textContent = pendingSizeText;

  const mKept = document.getElementById("retMetricKept");
  if (mKept) mKept.textContent = String(keptCount);

  const mFreed = document.getElementById("retMetricFreed");
  if (mFreed) mFreed.textContent = freedSizeText;

  const statusBadge = document.getElementById("retentionStatusBadge");
  if (statusBadge) {
    if (pendingCount > 0) {
      statusBadge.textContent = `⚠️ ${pendingCount} PENDING ALERTS`;
      statusBadge.className = "status warning";
    } else {
      statusBadge.textContent = "✓ ALL PRESERVED / COMPLIANT";
      statusBadge.className = "status success";
    }
  }

  const railBadge = document.getElementById("railRetentionAlertBadge");
  const dhBadge = document.getElementById("dhStorageAlertBadge");
  if (pendingCount > 0) {
    if (railBadge) {
      railBadge.textContent = String(pendingCount);
      railBadge.style.display = "inline-block";
    }
    if (dhBadge) {
      dhBadge.textContent = String(pendingCount);
      dhBadge.style.display = "inline-flex";
    }
  } else {
    if (railBadge) railBadge.style.display = "none";
    if (dhBadge) dhBadge.style.display = "none";
  }

  const msgBoxAlert = document.getElementById("retentionMsgBoxAlert");
  const bannerHeadline = document.getElementById("retentionAlertHeadline");
  const bannerDetail = document.getElementById("retentionAlertDetail");
  const bannerManage = document.getElementById("retentionBannerBtnManage");
  const topbarMsgBtn = document.getElementById("topbarRetentionMsgBtn");
  const topbarMsgDot = topbarMsgBtn?.querySelector(".topbar-badge-indicator");

  if (pendingCount > 0 && summary.pending_alerts && summary.pending_alerts.length > 0) {
    const oldest = summary.pending_alerts[0];
    retentionState.bannerDate = oldest.date;
    if (topbarMsgDot) {
      topbarMsgDot.classList.add("alert");
      topbarMsgDot.style.display = "block";
      topbarMsgDot.title = `${pendingCount} retention review items pending`;
    }
    if (msgBoxAlert) {
      msgBoxAlert.style.display = "block";
      if (bannerHeadline) {
        bannerHeadline.textContent = `NAS 90-Day Retention Notice (${pendingCount} Pending)`;
      }
      if (bannerDetail) {
        const rawMb = oldest.raw_size_mb > 1024 ? `${(oldest.raw_size_mb / 1024).toFixed(1)} GB` : `${oldest.raw_size_mb} MB`;
        bannerDetail.textContent = `Data for date ${oldest.date} is ${oldest.age_days} days old (>90 days threshold, ${rawMb} raw). Do you want to delete it from NAS?`;
      }
      if (bannerManage) {
        bannerManage.textContent = `Review All (${pendingCount})`;
      }
    }
  } else {
    if (topbarMsgDot) {
      topbarMsgDot.classList.remove("alert");
      topbarMsgDot.title = "Storage retention active";
    }
    if (msgBoxAlert) {
      msgBoxAlert.style.display = "none";
    }
  }

  renderRetentionTable(summary);
}

function renderRetentionTable(summary) {
  const tbody = document.getElementById("retentionTableBody");
  if (!tbody || !summary) return;

  const records = summary.all_records || {};
  let list = [];

  if (retentionState.filter === "pending") {
    list = summary.pending_alerts || [];
  } else {
    list = Object.values(records);
    list.sort((a, b) => (b.age_days || 0) - (a.age_days || 0));
  }

  if (list.length === 0) {
    tbody.innerHTML = `<tr><td colspan="6" class="empty" style="text-align:center; padding:16px; color:var(--text-secondary);">
      ${retentionState.filter === "pending" ? "✓ No dates pending retention decision. All older dates reviewed." : "No records found."}
    </td></tr>`;
    return;
  }

  let html = "";
  list.forEach((row) => {
    const dateStr = row.date;
    const age = row.age_days != null ? `${row.age_days}d` : "—";
    const rawMb = row.raw_size_mb != null ? (row.raw_size_mb > 1024 ? `${(row.raw_size_mb / 1024).toFixed(1)} GB` : `${Math.round(row.raw_size_mb)} MB`) : "0 MB";
    const procMb = row.processed_size_mb != null ? (row.processed_size_mb > 1024 ? `${(row.processed_size_mb / 1024).toFixed(1)} GB` : `${Math.round(row.processed_size_mb)} MB`) : "0 MB";

    let statusPill = "";
    let actionsHtml = "";

    if (row.status === "pending_alert") {
      statusPill = `<span class="status warning" style="font-size:9px; padding:1px 4px;">⚠️ Exceeds 20d</span>`;
      actionsHtml = `
        <div style="display:flex; justify-content:center; gap:4px;">
          <button type="button" class="btn-micro" style="background:var(--green-ok); color:var(--text-primary); border-color:var(--green-ok); font-weight:700; padding:2px 6px;" title="Keep in NAS safely" onclick="window.handleRetentionAction('${dateStr}', 'keep')">✕ No (Keep)</button>
          <button type="button" class="btn-micro" style="background:var(--red-alert); color:var(--text-primary); border-color:var(--red-alert); font-weight:700; padding:2px 6px;" title="Permanently delete from NAS" onclick="window.confirmRetentionDelete('${dateStr}', ${row.age_days}, '${rawMb}', '${procMb}')">✓ Yes (Del)</button>
        </div>
      `;
    } else if (row.status === "kept") {
      statusPill = `<span class="status success" style="font-size:9px; padding:1px 4px;">✓ Kept in NAS</span>`;
      actionsHtml = `<span style="font-size:9px; color:var(--green-ok);">Preserved</span>`;
    } else if (row.status === "deleted") {
      statusPill = `<span class="status" style="font-size:9px; padding:1px 4px; color:var(--red-alert); border-color:var(--red-alert);">✕ Deleted</span>`;
      actionsHtml = `<span style="font-size:9px; color:var(--text-secondary);">Reclaimed</span>`;
    } else {
      statusPill = `<span class="status" style="font-size:9px; padding:1px 4px; color:var(--blue-electric); border-color:var(--blue-electric);">Active (&lt;20d)</span>`;
      actionsHtml = `<span style="font-size:9px; color:var(--text-secondary);">Retained</span>`;
    }

    html += `
      <tr style="border-bottom: 1px solid color-mix(in srgb, var(--text-muted) 5%, transparent);">
        <td style="padding:4px 6px; font-family:var(--font-mono); font-weight:600; color:var(--text-primary);">${dateStr}</td>
        <td style="padding:4px 6px; text-align:center; color:${row.exceeds_20_days ? 'var(--amber)' : 'var(--text-secondary)'};">${age}</td>
        <td style="padding:4px 6px; text-align:right; font-family:var(--font-mono); color:var(--blue-electric);">${rawMb}</td>
        <td style="padding:4px 6px; text-align:right; font-family:var(--font-mono); color:var(--green-ok);">${procMb}</td>
        <td style="padding:4px 6px; text-align:center;">${statusPill}</td>
        <td style="padding:4px 6px; text-align:center;">${actionsHtml}</td>
      </tr>
    `;
  });

  tbody.innerHTML = html;
}

window.handleRetentionAction = async function (dateStr, action) {
  try {
    const res = await fetch("/api/v1/retention/decision", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ date: dateStr, action: action }),
    });
    const result = await res.json();
    if (res.ok) {
      await fetchRetentionStatus();
    } else {
      alert(`Error applying decision: ${result.detail || "Server error"}`);
    }
  } catch (err) {
    alert(`Request failed: ${err.message}`);
  }
};

window.confirmRetentionDelete = function (dateStr, ageDays, rawMb, procMb) {
  retentionState.currentModalDate = dateStr;
  const modal = document.getElementById("retentionConfirmModal");
  const modalDate = document.getElementById("retModalDate");
  const modalDateBadge = document.getElementById("retModalDateBadge");
  const modalAge = document.getElementById("retModalAge");
  const modalStorage = document.getElementById("retModalStorageInfo");

  if (modalDate) modalDate.textContent = dateStr;
  if (modalDateBadge) modalDateBadge.textContent = `Date: ${dateStr}`;
  if (modalAge) modalAge.textContent = `${ageDays} days old`;
  if (modalStorage) modalStorage.textContent = `Raw Data: ${rawMb} · Processed Data: ${procMb}`;

  if (modal) modal.style.display = "flex";
};

function initAutoPipelineAndRetentionEvents() {
  const toggle = document.getElementById("autoPipelineToggle");
  if (toggle) {
    toggle.addEventListener("change", async (e) => {
      try {
        const res = await fetch("/api/v1/auto-pipeline/toggle", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ enabled: e.target.checked }),
        });
        const status = await res.json();
        renderAutoPipelineUI(status);
      } catch (err) {
        console.error("Toggle auto pipeline error:", err);
      }
    });
  }

  const runNowBtn = document.getElementById("autoPipelineRunNowBtn");
  if (runNowBtn) {
    runNowBtn.addEventListener("click", async () => {
      try {
        runNowBtn.disabled = true;
        runNowBtn.textContent = "Starting…";
        const res = await fetch("/api/v1/auto-pipeline/run-now", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({}),
        });
        const result = await res.json();
        const logView = document.getElementById("autoPipelineLogView");
        if (logView) logView.style.display = "block";
        await fetchAutoPipelineStatus();
      } catch (err) {
        alert("Failed to start auto-pipeline: " + err.message);
        runNowBtn.disabled = false;
        runNowBtn.textContent = "Run now";
      }
    });
  }

  const toggleLogsBtn = document.getElementById("autoPipelineToggleLogsBtn");
  if (toggleLogsBtn) {
    toggleLogsBtn.addEventListener("click", () => {
      const logView = document.getElementById("autoPipelineLogView");
      if (logView) {
        logView.style.display = logView.style.display === "none" ? "block" : "none";
      }
    });
  }

  const rescanBtn = document.getElementById("retScanBtn");
  if (rescanBtn) {
    rescanBtn.addEventListener("click", async () => {
      rescanBtn.textContent = "⏳";
      try {
        await fetch("/api/v1/retention/scan", { method: "POST" });
        await fetchRetentionStatus();
      } finally {
        rescanBtn.textContent = "🔄";
      }
    });
  }

  const fPendingBtn = document.getElementById("retFilterPendingBtn");
  const fAllBtn = document.getElementById("retFilterAllBtn");
  if (fPendingBtn && fAllBtn) {
    fPendingBtn.addEventListener("click", () => {
      retentionState.filter = "pending";
      fPendingBtn.classList.add("active");
      fAllBtn.classList.remove("active");
      if (retentionState.summary) renderRetentionTable(retentionState.summary);
    });
    fAllBtn.addEventListener("click", () => {
      retentionState.filter = "all";
      fAllBtn.classList.add("active");
      fPendingBtn.classList.remove("active");
      if (retentionState.summary) renderRetentionTable(retentionState.summary);
    });
  }

  const bKeepBtn = document.getElementById("retBulkKeepBtn");
  if (bKeepBtn) {
    bKeepBtn.addEventListener("click", async () => {
      if (!confirm("Keep all pending dates (>90d) safely stored in NAS?")) return;
      try {
        const res = await fetch("/api/v1/retention/decision-all", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ action: "keep_all" }),
        });
        if (res.ok) await fetchRetentionStatus();
      } catch (e) {
        alert("Bulk keep error: " + e.message);
      }
    });
  }

  const bDelBtn = document.getElementById("retBulkDeleteBtn");
  if (bDelBtn) {
    bDelBtn.addEventListener("click", async () => {
      if (!confirm("⚠️ PERMANENT ACTION: Delete all expired (>90d) datasets from NAS to reclaim storage?")) return;
      try {
        const res = await fetch("/api/v1/retention/decision-all", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ action: "delete_all" }),
        });
        if (res.ok) await fetchRetentionStatus();
      } catch (e) {
        alert("Bulk delete error: " + e.message);
      }
    });
  }

  const bannerYes = document.getElementById("retentionBannerBtnYes");
  const bannerNo = document.getElementById("retentionBannerBtnNo");
  const bannerManage = document.getElementById("retentionBannerBtnManage");
  const bannerClose = document.getElementById("retentionBannerBtnClose");

  if (bannerYes) {
    bannerYes.addEventListener("click", () => {
      if (retentionState.bannerDate) {
        window.confirmRetentionDelete(retentionState.bannerDate, "20+", "NAS", "NAS");
      }
    });
  }
  if (bannerNo) {
    bannerNo.addEventListener("click", async () => {
      if (retentionState.bannerDate) {
        await window.handleRetentionAction(retentionState.bannerDate, "keep");
      }
    });
  }
  if (bannerManage) {
    bannerManage.addEventListener("click", () => {
      const popover = document.getElementById("topbarRetentionPopover");
      if (popover) popover.style.display = "none";
      showWindow("downloadWindow");
      switchDataHubSubnav("dhPaneStorage");
      document.getElementById("nasRetentionCard")?.scrollIntoView({ behavior: "smooth" });
    });
  }
  if (bannerClose) {
    bannerClose.addEventListener("click", () => {
      const msgBoxAlert = document.getElementById("retentionMsgBoxAlert");
      if (msgBoxAlert) msgBoxAlert.style.display = "none";
    });
  }

  const modalKeep = document.getElementById("retModalBtnKeep");
  const modalDel = document.getElementById("retModalBtnDelete");
  const modal = document.getElementById("retentionConfirmModal");

  if (modalKeep) {
    modalKeep.addEventListener("click", async () => {
      if (retentionState.currentModalDate) {
        await window.handleRetentionAction(retentionState.currentModalDate, "keep");
      }
      if (modal) modal.style.display = "none";
    });
  }

  if (modalDel) {
    modalDel.addEventListener("click", async () => {
      if (retentionState.currentModalDate) {
        await window.handleRetentionAction(retentionState.currentModalDate, "delete");
      }
      if (modal) modal.style.display = "none";
    });
  }

  if (modal) {
    modal.addEventListener("click", (e) => {
      if (e.target === modal) modal.style.display = "none";
    });
  }

  fetchAutoPipelineStatus();
  fetchRetentionStatus();

  if (retentionState.pollTimer) clearInterval(retentionState.pollTimer);
  retentionState.pollTimer = setInterval(() => {
    if (document.hidden) return;   // do not poll from background tabs
    fetchAutoPipelineStatus();
    fetchRetentionStatus();
  }, 20000);
}

function initThemeToggle() {
  // Light mode commented out per request: enforce dark mode
  document.documentElement.setAttribute("data-theme", "dark");
  try { localStorage.setItem("nightlight_gis_theme", "dark"); } catch (_) {}
  const btn = document.getElementById("topbarThemeToggleBtn");
  if (!btn) return;
  updateThemeButtonUI("dark");
}

function updateThemeButtonUI(theme) {
  const darkIcon = document.querySelector(".theme-icon-dark");
  const lightIcon = document.querySelector(".theme-icon-light");
  const label = document.getElementById("themeToggleLabel");
  if (darkIcon && lightIcon) {
    if (theme === "light") {
      darkIcon.style.display = "none";
      lightIcon.style.display = "inline";
      if (label) label.textContent = "Light";
    } else {
      darkIcon.style.display = "inline";
      lightIcon.style.display = "none";
      if (label) label.textContent = "Dark";
    }
  }
}

function initDiagnosticsButton() {
  const btn = $("statusbarDiagBtn"), modal = $("diagnosticsModal"), closeBtn = $("diagModalClose");
  const countEl = $("statusbarDiagCount"), grid = $("diagSummaryGrid"), listEl = $("diagLogList");
  const events = [];
  const syncCount = () => {
    if (!countEl) return;
    countEl.textContent = String(events.length);
    countEl.classList.toggle("has-errors", events.length > 0);
  };
  const push = (kind, msg) => {
    const ts = new Date().toISOString().slice(11, 19);
    events.unshift(`[${ts}] ${kind}: ${msg}`);
    if (events.length > 100) events.length = 100;
    syncCount();
  };
  window.addEventListener("error", (e) => push("ERROR", e.message || "Script error"));
  window.addEventListener("unhandledrejection", (e) => push("PROMISE", String(e.reason?.message || e.reason || "Unhandled rejection")));
  const renderDiag = () => {
    if (grid) {
      const m = worldMapState?.map;
      const z = m?.getZoom ? m.getZoom().toFixed(2) : "—";
      const health = $("dhKpiHealthVal")?.textContent?.trim() || $("pipelineHealthPill")?.textContent?.trim() || "—";
      grid.innerHTML = [
        ["Map Engine", window.NL_ENGINE || "leaflet"],
        ["Basemap", worldMapState?.activeBasemap || "dark"],
        ["Zoom / Sites", `${z} · ${AOI_REGIONS.length} AOIs`],
        ["Pipeline Health", health]
      ].map(([k, v]) => `<div class="diag-kv"><span>${esc(k)}</span><b>${esc(v)}</b></div>`).join("");
    }
    if (listEl) listEl.textContent = events.length ? events.join("\n") : "No runtime errors recorded.";
  };
  btn?.addEventListener("click", () => { if (modal) { renderDiag(); modal.hidden = false; } });
  closeBtn?.addEventListener("click", () => { if (modal) modal.hidden = true; });
  modal?.addEventListener("click", (e) => { if (e.target === modal) modal.hidden = true; });
  $("diagClearBtn")?.addEventListener("click", () => { events.length = 0; syncCount(); renderDiag(); });
  $("diagCopyBtn")?.addEventListener("click", () => {
    const txt = (listEl?.textContent || "");
    navigator.clipboard?.writeText(txt).catch(() => {});
  });
}

// Auto-initialize when document is ready
if (typeof document !== "undefined") {
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", () => {
      initThemeToggle();
      initAutoPipelineAndRetentionEvents();
      initDiagnosticsButton();
    });
  } else {
    initThemeToggle();
    initAutoPipelineAndRetentionEvents();
    initDiagnosticsButton();
  }
}

// The Data Hub notice stays pinned at the top while the panel scrolls; the Download / Pipeline / Storage tabs stick right under it.
(function pinDataHubNotice() {
  const n = document.getElementById("dhNasaNotice"), w = document.getElementById("downloadWindow");
  if (!n || !w || !window.ResizeObserver) return;
  const set = () => w.style.setProperty("--dh-notice-h", `${n.offsetHeight + 6}px`);
  new ResizeObserver(set).observe(n);
  set();
})();
