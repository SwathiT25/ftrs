// E2E: GeoInt-style control stack (zoom, compass, globe, base map, search) + overlay clipping under rotate/tilt/globe.
// Usage: node e2e/controls.mjs
import { launch, check, failed } from "./lib.mjs";
const { browser, page, errors } = await launch("maplibre");
const urls = []; page.on("request", (r) => urls.push(r.url()));
await page.waitForFunction(() => window.worldMapState?.map?._m && document.querySelector(".nl-globe-ctrl") && document.querySelector(".basemap-control") && document.querySelector(".nl-ctrl-slot"), null, { timeout: 40000 });
await page.waitForTimeout(2500);
const ev = (f, a) => page.evaluate(f, a);
const mapZoom = () => ev(() => worldMapState.map._m.getZoom());

// 1. stack order + layout
const rects = await ev(() => { const r = (s) => { const e = document.querySelector(s); if (!e) return null; const b = e.getBoundingClientRect(); return { x: b.x, y: b.y, w: b.width, h: b.height }; }; const map = document.querySelector(".ml-map").getBoundingClientRect(); return { map: { x: map.x, y: map.y, w: map.width, h: map.height }, zin: r(".maplibregl-ctrl-zoom-in"), zout: r(".maplibregl-ctrl-zoom-out"), compass: r(".maplibregl-ctrl-compass"), globe: r("#mapGlobeBtn"), base: r("#mapLayersBtn"), search: r("#mapSearchBtn"), oldGlobe: !!document.getElementById("openGlobeBtn") }; });
const order = ["zin", "zout", "compass", "globe", "base", "search"];
check("all six controls present", order.every((k) => rects[k]), JSON.stringify(order.filter((k) => !rects[k])));
check("order top→bottom: zoom+, zoom−, compass, globe, base map, search", order.every((k, i) => !i || rects[k].y > rects[order[i - 1]].y), order.map((k) => Math.round(rects[k]?.y)).join(","));
check("no control overlaps another", order.every((k, i) => order.every((k2, j) => j <= i || rects[k].y + rects[k].h <= rects[k2].y + 1)));
check("stack is inside the map, top-right", order.every((k) => rects[k].x + rects[k].w <= rects.map.x + rects.map.w + 1 && rects[k].x >= rects.map.x + rects.map.w / 2));
check("old overlapping 'Globe view' button is gone", !rects.oldGlobe);

// 2. zoom
const z0 = await mapZoom();
await page.click(".maplibregl-ctrl-zoom-in"); await page.waitForTimeout(900);
const z1 = await mapZoom(); check("zoom in +1", Math.abs(z1 - z0 - 1) < 0.15, `${z0.toFixed(2)}→${z1.toFixed(2)}`);
await page.click(".maplibregl-ctrl-zoom-out"); await page.waitForTimeout(900); await page.click(".maplibregl-ctrl-zoom-out"); await page.waitForTimeout(1200);
const z2 = await mapZoom(); check("zoom out −2", Math.abs(z1 - z2 - 2) < 0.2, `${z1.toFixed(2)}→${z2.toFixed(2)}`);

// 3. compass: rotate / tilt, icon follows, click resets
await ev(() => worldMapState.map._m.jumpTo({ bearing: 40, pitch: 45 })); await page.waitForTimeout(600);
const tf = await ev(() => getComputedStyle(document.querySelector(".maplibregl-ctrl-compass .maplibregl-ctrl-icon")).transform);
check("compass icon rotates with the map", tf !== "none" && !/^matrix\(1, 0, 0, 1/.test(tf), tf);
await page.click(".maplibregl-ctrl-compass"); await page.waitForTimeout(1500);
const cam = await ev(() => { const m = worldMap = worldMapState.map._m; return { b: m.getBearing(), p: m.getPitch() }; });
check("compass click resets bearing and pitch to 0", Math.abs(cam.b) < 0.5 && Math.abs(cam.p) < 0.5, JSON.stringify(cam));
// right-drag rotates (mouse)
await page.mouse.move(900, 450); await page.mouse.down({ button: "right" }); await page.mouse.move(980, 450, { steps: 8 }); await page.mouse.up({ button: "right" }); await page.waitForTimeout(500);
check("right-drag rotates the map", Math.abs(await ev(() => worldMapState.map._m.getBearing())) > 3);
await page.click(".maplibregl-ctrl-compass"); await page.waitForTimeout(1200);

// 4. globe toggle
await page.click("#mapGlobeBtn"); await page.waitForTimeout(2500);
check("globe button → globe projection", await ev(() => worldMapState.map._m.getProjection()?.type) === "globe");
check("globe button shows pressed state", await page.getAttribute("#mapGlobeBtn", "aria-pressed") === "true");
await ev(() => worldMapState.map._m.jumpTo({ zoom: 2, center: [80, 22] })); await page.waitForTimeout(2500);
await page.screenshot({ path: "e2e/out/controls-globe.png" });
import { PNG } from "pngjs";
const png = PNG.sync.read(await page.screenshot({ clip: { x: 700, y: 300, width: 250, height: 250 } }));
let lum = 0; for (let i = 0; i < png.data.length; i += 4) lum += (png.data[i] + png.data[i + 1] + png.data[i + 2]) / 3; lum /= png.data.length / 4;
const edge = PNG.sync.read(await page.screenshot({ clip: { x: 470, y: 60, width: 60, height: 60 } })); let el = 0; for (let i = 0; i < edge.data.length; i += 4) el += edge.data[i]; el /= edge.data.length / 4;
check("globe renders the earth (centre not black)", lum > 12, `lum=${lum.toFixed(1)}`);
check("space around the globe is dark, not light gray", el < 60, `corner=${el.toFixed(0)}`);
await page.click("#mapGlobeBtn"); await page.waitForTimeout(2000);
check("second click → flat (mercator)", await ev(() => worldMapState.map._m.getProjection()?.type) === "mercator");

// 5. basemap chooser modal + Layers panel multi-basemap cards (QGIS/ArcGIS style)
await page.click("#mapLayersBtn"); await page.waitForSelector("#basemapPickerModal:not([hidden])", { timeout: 3000 });
check("base map modal opens with 4 preset choices + custom URL", await page.locator("#basemapPickerModal .basemap-preset-btn").count() === 4 && await page.locator("#basemapCustomUrlInput").isVisible());
const n0 = urls.length; await page.click("#btnBaseLight"); await page.waitForTimeout(3500);
check("Light OSM loads light tiles from the local server", urls.slice(n0).some((u) => /\/styles\/basic-preview\//.test(u)));
check("OSM Light card checked in Layers panel", await page.isChecked("#panelBasemapLightCb"));
await page.click("#mapLayersBtn"); const n1 = urls.length; await page.click("#btnBaseDark"); await page.waitForTimeout(3500);
check("Dark OSM loads dark tiles", urls.slice(n1).some((u) => /\/styles\/dark-preview\//.test(u)));
await page.click("#mapLayersBtn"); const n2 = urls.length; await page.click("#btnBaseImagery"); await page.waitForTimeout(2500);
check("Satellite requests Esri imagery (online-only layer)", urls.slice(n2).some((u) => /arcgisonline/.test(u)));
// Enable OSM Dark simultaneously with ESRI Satellite (1+ basemaps)
await page.click('[data-basemap-card="dark"] .layer-toggle-wrap');
check("multiple basemaps can be active simultaneously", (await page.isChecked("#panelBasemapImageryCb")) && (await page.isChecked("#panelBasemapDarkCb")));
await page.click("#panelOpenBasemapBtn"); await page.waitForSelector("#basemapPickerModal:not([hidden])", { timeout: 3000 });
await page.click("#btnBaseBlank"); await page.waitForTimeout(500);
check("Blank basemap unchecks all basemap cards", !(await page.isChecked("#panelBasemapDarkCb")) && !(await page.isChecked("#panelBasemapLightCb")) && !(await page.isChecked("#panelBasemapImageryCb")));
await page.click("#mapLayersBtn"); await page.click("#btnBaseDark"); await page.waitForTimeout(1500);

// 6. search still opens from the stack
await page.click("#mapSearchBtn"); check("search opens from the stack", await page.locator("#mapSearchPanel").isVisible());
await page.keyboard.press("Escape");

check("no JS errors", errors.length === 0, [...new Set(errors)].slice(0, 3).join(" | "));
await browser.close(); process.exit(failed() ? 1 : 0);
